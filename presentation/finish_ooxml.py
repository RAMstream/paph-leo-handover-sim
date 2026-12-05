"""Finish the v4 deck in its private staging directory, before publication.

The error bars point to numeric cells in the same embedded workbook as the native
chart. Absolute endpoints remain editable; deltas and the hidden interval anchor
are formulas, not independent pictures or visually estimated line lengths.
"""
from __future__ import annotations

import argparse
from io import BytesIO
import json
import math
from pathlib import Path
import posixpath
from urllib.parse import unquote, urlsplit
from zipfile import ZIP_DEFLATED, ZipFile

from defusedxml.minidom import parseString

C = 'http://schemas.openxmlformats.org/drawingml/2006/chart'
A = 'http://schemas.openxmlformats.org/drawingml/2006/main'
S = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
P = 'http://schemas.openxmlformats.org/presentationml/2006/main'
R = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
PKG = 'http://schemas.openxmlformats.org/package/2006/relationships'


def children(el, ns, tag):
    return [n for n in el.childNodes if n.namespaceURI == ns and n.localName == tag]


def only(items):
    if len(items) != 1:
        raise ValueError(f'Expected one OOXML item, found {len(items)}')
    return items[0]


def add(parent, ns, name, attrs=None, text=None):
    doc = parent.ownerDocument
    node = doc.createElementNS(ns, name)
    for k, v in (attrs or {}).items():
        node.setAttribute(k, str(v))
    if text is not None:
        node.appendChild(doc.createTextNode(str(text)))
    parent.appendChild(node)
    return node


def replaced(src, changes, out):
    missing = set(changes).difference(src.namelist())
    if missing:
        raise ValueError(f'Missing OOXML parts: {missing}')
    with ZipFile(out, 'w', ZIP_DEFLATED) as dest:
        for item in src.infolist():
            if not item.is_dir():
                dest.writestr(item.filename, changes[item.filename] if item.filename in changes else src.read(item))


def relationship(src, part, rid):
    folder, name = posixpath.split(part)
    doc = parseString(src.read(posixpath.join(folder, '_rels', name + '.rels')))
    rel = only([r for r in doc.getElementsByTagNameNS(PKG, 'Relationship') if r.getAttribute('Id') == rid])
    target = urlsplit(rel.getAttribute('Target'))
    if rel.getAttribute('TargetMode') == 'External' or target.scheme or target.netloc or target.query or target.fragment:
        raise ValueError('Chart evidence must be embedded, not external')
    # OPC part URIs may start at the package root; the ZIP member never has that leading slash.
    path = unquote(target.path)
    member = posixpath.normpath(path[1:] if path.startswith('/') else posixpath.join(folder, path))
    if not path or '\\' in path or member in ('.', '..') or member.startswith(('/', '../')):
        raise ValueError('Invalid embedded chart part')
    return member


def xml(doc):
    return doc.toxml(encoding='UTF-8')


def edited_workbook(data, points, sheetname):
    output = BytesIO()
    with ZipFile(BytesIO(data)) as wb:
        doc = parseString(wb.read('xl/workbook.xml'))
        sheet = only([s for s in doc.getElementsByTagNameNS(S, 'sheet') if s.getAttribute('name') == sheetname])
        path = relationship(wb, 'xl/workbook.xml', sheet.getAttributeNS(R, 'id'))
        sheetdoc = parseString(wb.read(path))
        rows = children(only(sheetdoc.getElementsByTagNameNS(S, 'sheetData')), S, 'row')
        if len(rows) != len(points) + 1:
            raise ValueError('Native chart workbook and interval labels have different lengths')
        n = len(rows)
        for i, row in enumerate(rows, start=1):
            if i != int(row.getAttribute('r')):
                raise ValueError('Unexpected sparse native chart input rows')
            if row.hasAttribute('spans'):
                row.setAttribute('spans', '1:7')
            existing = {cell.getAttribute('r'): cell for cell in children(row, S, 'c')}
            if set(existing) != {f'{col}{i}' for col in 'ABC'}:
                raise ValueError('Unexpected native chart input columns')
            if i == 1:
                for col, name in zip('DEFG', ('正误差', '负误差', '95% CI 下界', '95% CI 上界'), strict=True):
                    cell = add(row, S, 'c', {'r': col + '1', 't': 'inlineStr'})
                    add(add(cell, S, 'is'), S, 't', text=name)
                continue
            p = points[i - 2]
            lo, hi, anchor, value = (p[k] for k in ('low', 'high', 'anchor', 'value'))
            if not all(map(math.isfinite, (lo, hi, anchor, value))) or not lo <= anchor <= hi:
                raise ValueError('Invalid registered confidence interval')
            for col, expected in [('B', value), ('C', anchor)]:
                cell = existing[f'{col}{i}']
                cached = only(children(cell, S, 'v'))
                # v4 writes zero as <v/> in XLSX (but correctly as 0 in the chart cache).
                if not cached.firstChild and expected == 0:
                    cached.appendChild(sheetdoc.createTextNode('0'))
                if float(cached.firstChild.data) != expected:
                    raise ValueError('Chart workbook point does not match registered estimate')
                if col == 'C':
                    formula = add(cell, S, 'f', text=f'MEDIAN(B{i},F{i},G{i})')
                    cell.insertBefore(formula, cached)
            for col, val, formula in (('D', hi - anchor, f'G{i}-C{i}'), ('E', anchor - lo, f'C{i}-F{i}'),
                                      ('F', lo, None), ('G', hi, None)):
                cell = add(row, S, 'c', {'r': f'{col}{i}'})
                if formula:
                    add(cell, S, 'f', text=formula)
                add(cell, S, 'v', text=val)
        for dim in sheetdoc.getElementsByTagNameNS(S, 'dimension'):
            dim.setAttribute('ref', f'A1:G{n}')
        replaced(wb, {path: xml(sheetdoc)}, output)
    return output.getvalue()


def chart_patch(src, slide_number, points):
    slidepath = f'ppt/slides/slide{slide_number}.xml'
    slide = parseString(src.read(slidepath))
    ref = only(slide.getElementsByTagNameNS(C, 'chart'))
    chartpath = relationship(src, slidepath, ref.getAttributeNS(R, 'id'))
    chart = parseString(src.read(chartpath))
    series = chart.getElementsByTagNameNS(C, 'ser')
    if len(series) != 2:
        raise ValueError('Expected numeric estimate and interval-anchor chart series')
    for idx, s in enumerate(series):
        # v4 emits a bar-only invertIfNegative and puts its marker after dLbls.
        # Normalize CT_LineSer order before adding custom intervals.
        for old in children(s, C, 'invertIfNegative'):
            s.removeChild(old)
        marker = only(children(s, C, 'marker'))
        s.insertBefore(marker, only(children(s, C, 'dLbls')))
        if idx == 1:
            only(children(marker, C, 'symbol')).setAttribute('val', 'none')
    anchor = series[1]
    external = only(chart.getElementsByTagNameNS(C, 'externalData'))
    wbpath = relationship(src, chartpath, external.getAttributeNS(R, 'id'))
    values = only(children(anchor, C, 'val'))
    formula = only(values.getElementsByTagNameNS(C, 'f')).firstChild.data
    sheet, span = formula.rsplit('!', 1)
    n = len(points)
    if span != f'$C$2:$C${n + 1}':
        raise ValueError(f'Unexpected chart range: {formula}')
    bars = add(anchor, C, 'c:errBars')
    anchor.insertBefore(bars, only(children(anchor, C, 'cat')))
    for tag, val in [('errDir', 'y'), ('errBarType', 'both'), ('errValType', 'cust'), ('noEndCap', '0')]:
        add(bars, C, 'c:' + tag, {'val': val})
    for name, col in [('plus', 'D'), ('minus', 'E')]:
        ref = add(add(bars, C, 'c:' + name), C, 'c:numRef')
        add(ref, C, 'c:f', text=f'{sheet}!${col}$2:${col}${n + 1}')
        cache = add(ref, C, 'c:numCache')
        add(cache, C, 'c:formatCode', text='General')
        add(cache, C, 'c:ptCount', {'val': n})
        for i, p in enumerate(points):
            delta = p['high'] - p['anchor'] if name == 'plus' else p['anchor'] - p['low']
            add(add(cache, C, 'c:pt', {'idx': i}), C, 'c:v', text=delta)
    line = add(add(bars, C, 'c:spPr'), A, 'a:ln', {'w': 19050})
    add(add(line, A, 'a:solidFill'), A, 'a:schemeClr', {'val': 'tx1'})
    return {chartpath: xml(chart), wbpath: edited_workbook(src.read(wbpath), points, sheet.strip("'").replace("''", "'"))}


def finish(deck, specification):
    # Keep appendix in the PDF/slide sorter; set the ordinary slide show to the 10 talk slides.
    dest = deck.with_suffix('.finished.pptx')
    with ZipFile(deck) as src:
        changes = {}
        for ci in specification['charts']:
            changes.update(chart_patch(src, ci['slide'], ci['points']))
        # v4 hard-codes id 25 for the slide-number placeholder, which collides
        # with the 24th editable object on denser slides. Only renumber that footer.
        for i in range(1, 15):
            part = f'ppt/slides/slide{i}.xml'
            raw = src.read(part)
            if raw.count(b'<p:cNvPr id="25"') > 1:
                doc = parseString(raw)
                props = doc.getElementsByTagNameNS(P, 'cNvPr')
                footer = only([n for n in props if n.getAttribute('name') == 'Slide Number Placeholder 0'])
                footer.setAttribute('id', str(1 + max(int(n.getAttribute('id')) for n in props)))
                changes[part] = xml(doc)
        theme = parseString(src.read('ppt/theme/theme1.xml'))
        for role, font in [('majorFont', specification['headFontFace']), ('minorFont', specification['bodyFontFace'])]:
            collection = only(theme.getElementsByTagNameNS(A, role))
            only(children(collection, A, 'ea')).setAttribute('typeface', font)
            for entry in children(collection, A, 'font'):
                if entry.getAttribute('script') in ('Hans', 'Hant'):
                    entry.setAttribute('typeface', font)
        changes['ppt/theme/theme1.xml'] = xml(theme)
        showdoc = parseString(src.read('ppt/presProps.xml'))
        root = showdoc.documentElement
        shows = children(root, P, 'showPr')
        if shows:
            show = only(shows)
        else:
            show = add(root, P, 'p:showPr')
            following = [e for e in root.childNodes if e.namespaceURI == P and e.localName in ('clrMru', 'extLst')]
            if following:
                root.insertBefore(show, following[0])
        for old in list(show.childNodes):
            if old.namespaceURI == P and old.localName in ('sldAll', 'sldRg', 'custShow'):
                show.removeChild(old)
        show.setAttribute('useTimings', '0')
        rng = add(show, P, 'p:sldRg', {'st': 1, 'end': 10})
        after = [e for e in show.childNodes if e.namespaceURI == P and e.localName in ('penClr', 'extLst')]
        if after:
            show.insertBefore(rng, after[0])
        changes['ppt/presProps.xml'] = xml(showdoc)
        replaced(src, changes, dest)
    dest.replace(deck)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('deck', type=Path)
    parser.add_argument('specification', type=Path)
    args = parser.parse_args()
    finish(args.deck, json.loads(args.specification.read_text(encoding='utf-8')))
