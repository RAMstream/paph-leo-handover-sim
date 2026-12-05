"""One Chinese manuscript, rendered into both Markdown and native Word content."""
from __future__ import annotations

from math import isfinite
from os.path import relpath
from pathlib import Path
import re
from shutil import copyfile
from statistics import fmean
import subprocess
from tempfile import TemporaryFile
from urllib.parse import quote

from docx import Document
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.shared import Cm, Pt, RGBColor
from matplotlib import rc_context

from paph.io import file_hash, member
from paph.materials._report_figures import (
    _Comparison, _FIGURE_CM, _NAMES, _PAIR_KEY, _PAIR_STEMS, _PLOT_STYLE, _VARIANTS,
    _paired_plot,
)
from paph.materials._system_plate import _system_model
from paph.materials.report_sources import worked_case
from paph.materials.study_context import write_study_context


_NEW = 'risk_aware_mpc'
_SCENES = {'nominal': '均匀负载', 'hotspot': '站点热点', 'congestion': '业务突增', 'rain': '同站雨衰', 'gateway': '馈电降容'}
_METRICS = {
    'p10_satisfaction': ('终端满足率 p10', '%', '百分点', 100),
    'critical_loss': ('关键损失', '%', '百分点', 100),
    'goodput_bps': ('总有效吞吐', 'Mbps', 'Mbps', 1e-6),
    'p95_one_way_delay_ms': ('已交付 bit 单向时延 p95', 'ms', 'ms', 1),
    'critical_pending_ratio': ('关键期末待处理', '%', '百分点', 100),
    'critical_unserved_ue_time_ratio': ('关键需求未服务时间占比', '%', '百分点', 100),
    'critical_shortage_ue_s': ('关键服务不足时间', 'UE·s', 'UE·s', 1),
    'worst_satisfaction': ('最差终端满足率', '%', '百分点', 100), 'jain': ('Jain 指数', '无量纲', '无量纲', 1),
    'service_debt_bits': ('累计服务欠账', 'Mbit', 'Mbit', 1e-6),
    'satellite_switch_count': ('成功星间切换', '次', '次', 1), 'gateway_switch_count': ('网关切换', '次', '次', 1),
    'reconnection_count': ('重新接入', '次', '次', 1), 'confirmation_failure_count': ('确认失败', '次', '次', 1),
    'physical_path_loss_count': ('物理路径失效', '次', '次', 1), 'capacity_rejection_count': ('容量拒绝', '次', '次', 1),
    'constraint_violation_count': ('执行预算违例', '次', '次', 1),
}
_PRIMARY = tuple(_METRICS)[:4]
_STATUS = {'passed': '通过', 'failed': '未通过', 'indeterminate': '不可判定'}
_TITLE = '容量竞争下的低轨卫星切换：多终端联合滚动规划的配对实验'
_SERIF = 'Noto Serif CJK SC'
_SANS = 'Noto Sans CJK SC'
_MONO = 'Noto Sans Mono CJK SC'
_INK = '161616'
_BLUE = '0043CE'
_MUTED = '525252'


def _f(x, factor=1, digits=5):
    if x is None or not isfinite(x):
        return '未定义'
    return format(x * factor if x else 0, f'.{digits}g')


def _interval(ci, factor=1):
    return '未定义' if ci is None else f'[{_f(ci[0], factor)}, {_f(ci[1], factor)}]'


def _effect(r, relative=False):
    factor = 100 if relative else _METRICS[r['metric']][3]
    prefix = 'relative' if relative else 'absolute'
    return f"{_f(r[prefix + '_diff'], factor)} {_interval(r[prefix + '_ci'], factor)}"


def _n(r):
    return f"{r['n']}/{r['expected_n']}"


def _counts(rows, metrics):
    counts = tuple(_n(rows[k]) for k in metrics)
    return counts[0] if all(n == counts[0] for n in counts) else ' · '.join(counts)


def _font(style, family, points, color=_INK):
    style.font.name = family
    style.font.size = Pt(points)
    style.font.color.rgb = RGBColor.from_string(color)
    # Theme font attributes override explicit family names in several Word renderers.
    fonts = style.element.get_or_add_rPr().rFonts
    for name in ('asciiTheme', 'hAnsiTheme', 'eastAsiaTheme', 'cstheme'):
        fonts.attrib.pop(qn('w:' + name), None)
    for name in ('ascii', 'hAnsi', 'eastAsia', 'cs'):
        fonts.set(qn('w:' + name), family)


def _rule(edge, size, color=_INK, *, space=None):
    line = OxmlElement('w:' + edge)
    line.set(qn('w:val'), 'single' if size else 'nil')
    if size:
        line.set(qn('w:sz'), str(size))  # eighths of a point
        line.set(qn('w:color'), color)
    if space is not None:
        line.set(qn('w:space'), str(space))
    return line


def _paragraph_rule(item, edge, *, space):
    props = item._element.get_or_add_pPr()
    border = OxmlElement('w:pBdr')
    border.append(_rule(edge, 4, 'A8A8A8', space=space))
    props.insert_element_before(border, 'w:tabs', 'w:spacing', 'w:ind', 'w:jc', 'w:outlineLvl')


def _accent(paragraph, text):
    run = paragraph.add_run(text)
    run.bold = True
    run.font.color.rgb = RGBColor.from_string(_BLUE)
    return run


class _Manuscript:
    def __init__(self, output, link_root=None, *, source_links: dict[str, str] | None = None):
        self.output, self.md, self.link_root = output, [], link_root
        self.source_links = source_links or {}
        self.doc = doc = Document()
        (output / 'figures').mkdir(exist_ok=True)
        doc.core_properties.title = _TITLE
        doc.core_properties.subject = '星地接入、馈电容量与经验风险的可复算实验'
        doc.core_properties.language = 'zh-CN'
        doc.core_properties.author = ''
        doc.core_properties.last_modified_by = ''
        doc.core_properties.comments = ''
        section = doc.sections[0]
        section.page_width, section.page_height = Cm(21), Cm(29.7)
        section.top_margin = section.bottom_margin = Cm(2.1)
        section.left_margin = section.right_margin = Cm(2.2)
        self.measure = section.page_width - section.left_margin - section.right_margin
        section.header_distance = section.footer_distance = Cm(1)
        section.different_first_page_header_footer = True
        for name, size in [('Normal', 11), ('Title', 22), ('Heading 1', 16), ('Heading 2', 13),
                           ('Caption', 9.5), ('Header', 9), ('Footer', 9)]:
            _font(doc.styles[name], _SERIF if name == 'Normal' else _SANS, size)
        normal = doc.styles['Normal'].paragraph_format
        normal.space_after, normal.line_spacing = Pt(6), 1.3
        normal.widow_control = True
        for name in ('Title', 'Heading 1', 'Heading 2'):
            style = doc.styles[name]
            style.font.bold = True
            style.paragraph_format.keep_with_next = style.paragraph_format.keep_together = True
            style.paragraph_format.space_before = Pt(0 if name == 'Title' else 10)
            style.paragraph_format.space_after = Pt(6)
            style.paragraph_format.line_spacing = 1.05
            props = style.element.get_or_add_pPr()
            for border in props.findall(qn('w:pBdr')):
                props.remove(border)
        _paragraph_rule(doc.styles['Heading 1'], 'top', space=5)
        caption = doc.styles['Caption']
        caption.font.italic = caption.font.bold = False
        caption.paragraph_format.space_before, caption.paragraph_format.space_after = Pt(3), Pt(6)
        caption.paragraph_format.line_spacing = 1.12
        caption.paragraph_format.keep_together = True
        caption.paragraph_format.keep_with_next = False
        for name in ('Header', 'Footer'):
            doc.styles[name].paragraph_format.tab_stops.clear_all()
        header = section.header.paragraphs[0]
        header.paragraph_format.tab_stops.add_tab_stop(self.measure, WD_TAB_ALIGNMENT.RIGHT)
        _accent(header, 'PAPH')
        header.add_run('　/　低轨星地网络\t多终端服务与切换')
        for footer in (section.first_page_footer, section.footer):
            foot = footer.paragraphs[0]
            foot.paragraph_format.tab_stops.add_tab_stop(self.measure, WD_TAB_ALIGNMENT.RIGHT)
            foot.paragraph_format.space_after = Pt(0)
            _paragraph_rule(foot, 'top', space=4)
            foot.add_run('PAPH　/　配对实验报告\t')
            number = OxmlElement('w:fldSimple')
            number.set(qn('w:instr'), 'PAGE')
            foot._p.append(number)

        series = 'PAPH　/　低轨网络研究报告'
        masthead = doc.add_paragraph()
        masthead.paragraph_format.keep_with_next = True
        masthead.paragraph_format.space_after = Pt(8)
        _font(_accent(masthead, series), _SANS, 10, _BLUE)
        topic, separator, study = _TITLE.partition('：')
        self.md.extend([f'**{series}**', f'# {topic}{separator}<br>{study}'])
        title = doc.add_heading(level=0)
        title.add_run(topic + separator).add_break()
        subtitle = title.add_run(study)
        _font(subtitle, _SANS, 18)
        subtitle.bold = False

    def h(self, text, level=1):
        self.md.append('#' * (level + 1) + ' ' + text)
        heading = self.doc.add_heading(level=level)
        number, space, name = text.partition('　')
        if space and re.fullmatch(r'\d+(?:\.\d+)*', number):
            _accent(heading, number + space)
            heading.add_run(name)
        else:
            heading.add_run(text)

    def p(self, text, *, source=None, label=None, footnote=None):
        p = self.doc.add_paragraph()
        if label:
            _font(_accent(p, label + '　'), _SANS, 11, _BLUE)
        for i, fragment in enumerate(re.split(r'([0-9a-f]{64})', text)):
            run = p.add_run(fragment)
            if i % 2:
                _font(run, _MONO, 9)
        if footnote:
            p.add_run('*').font.superscript = True
            p.paragraph_format.keep_with_next = True
            text += '<sup>*</sup>'
        if source is not None:
            p.add_run(' ')
            text += ' ' + self._link(p, *source)
        self.md.append(f'**{label}**　{text}' if label else text)
        if footnote:
            self.doc.add_paragraph('* ' + footnote, style='Caption')
            self.md.append(r'\* ' + footnote)

    def link(self, label, target):
        p = self.doc.add_paragraph()
        p.paragraph_format.keep_together = True
        p.paragraph_format.line_spacing = 1.12
        self.md.append(self._link(p, label, target))

    def _link(self, p, label, target):
        portable = self.source_links.get(target)
        if self.link_root is not None and not target.startswith(('https://', 'http://')):
            # Visible citations are project-relative; Markdown destinations resolve
            # from the report itself. Do not feed local file URLs to the PDF renderer.
            dest = portable or Path(relpath(self.link_root / target, self.output)).as_posix()
            _font(p.add_run(f'{label}：'), _SANS, 10, _MUTED)
            _font(p.add_run(target), _MONO, 9)
            return f'[{label}：{target}](<{quote(dest)}>)'
        hl = OxmlElement('w:hyperlink')
        hl.set(qn('r:id'), p.part.relate_to(target, RT.HYPERLINK, is_external=True))
        run = p.add_run(label)
        run.font.color.rgb = RGBColor.from_string(_BLUE)
        run.underline = True
        hl.append(run._r)
        p._p.append(hl)
        return f'[{label}](<{quote(portable) if portable else target}>)'

    def _caption(self, text, *, above=False):
        label, gap, description = text.partition('　')
        p = self.doc.add_paragraph(style='Caption')
        p.paragraph_format.keep_with_next = above
        _accent(p, label + gap)
        p.add_run(description)
        self.md.append(f'**{label}**{gap}{description}')

    def table(self, caption, headings, values, widths=None, *, text_columns=(0,), code_columns=()):
        def cell(text):
            return str(text).replace('|', '\\|').replace('\n', '<br>')
        def line(row):
            return '| ' + ' | '.join(map(cell, row)) + ' |'
        alignment = ['---' if i in text_columns else '---:' for i in range(len(headings))]
        self._caption(caption, above=True)
        rows = [line(headings), line(alignment)]
        table = self.doc.add_table(rows=0, cols=len(headings))
        # Native three-rule table: outside horizontal rules, plus the header baseline.
        rules = OxmlElement('w:tblBorders')
        for edge in ('top', 'left', 'bottom', 'right', 'insideH', 'insideV'):
            rules.append(_rule(edge, 8 if edge in ('top', 'bottom') else 0))
        table._tbl.tblPr.insert_element_before(rules, 'w:tblLayout', 'w:tblLook')
        table.autofit = False
        sizes = widths or [1] * len(headings)
        total = sum(sizes)
        for col, weight in zip(table.columns, sizes, strict=True):
            col.width = round(self.measure * weight / total)
        def add(values, header):
            row = table.add_row()
            props = row._tr.get_or_add_trPr()
            props.append(OxmlElement('w:cantSplit'))
            if header:
                props.append(OxmlElement('w:tblHeader'))
            for i, (c, val) in enumerate(zip(row.cells, values, strict=True)):
                c.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
                p = c.paragraphs[0]
                p.alignment = WD_ALIGN_PARAGRAPH.LEFT if i in text_columns else WD_ALIGN_PARAGRAPH.RIGHT
                p.paragraph_format.space_before = p.paragraph_format.space_after = Pt(2 if header else 1.5)
                p.paragraph_format.line_spacing = 1.15
                run = p.add_run(str(val))
                run.bold = header
                code = not header and i in code_columns
                _font(run, _SANS if header else _MONO if code else _SERIF, 9 if code else 9.5)
                if header:
                    p.paragraph_format.keep_with_next = True
                    rules = OxmlElement('w:tcBorders')
                    rules.append(_rule('bottom', 4))
                    c._tc.get_or_add_tcPr().append(rules)
        add(headings, True)
        for row in values:
            rows.append(line(row))
            add(row, False)
        self.md.append('\n'.join(rows))

    def fig(self, source, entry, name, caption):
        dest = self.output / 'figures' / name
        copyfile(member(source, entry['path']), dest)
        if file_hash(dest) != entry['sha256']:
            raise ValueError('Figure changed since evidence verification: ' + name)
        self._embed(dest, caption)

    def generated_figure(self, fig, stem, caption):
        dest = self.output / 'figures' / (stem + '.png')
        with rc_context(_PLOT_STYLE):
            fig.savefig(dest, dpi=450)
            fig.savefig(dest.with_suffix('.svg'))
            # Noto's CJK collections use CFF outlines. Matplotlib's type-42
            # writer labels these as TrueType; Poppler re-embeds the original
            # vector glyphs with their correct type and Unicode mapping.
            with TemporaryFile() as raw:
                fig.savefig(raw, format='pdf')
                raw.seek(0)
                rendered = subprocess.run(['pdftocairo', '-pdf', '-origpagesizes', '-', dest.with_suffix('.pdf')],
                                          stdin=raw, stderr=subprocess.PIPE, text=True)
                if rendered.returncode:
                    raise ValueError(f'Cannot export vector figure {stem}: {rendered.stderr.strip()}')
        self._embed(dest, caption)

    def paired_figure(self, summary, caption, *, comparison: _Comparison, strongest_baseline: str | None = None):
        fig = _paired_plot(summary, comparison=comparison, strongest_baseline=strongest_baseline)
        self.generated_figure(fig, _PAIR_STEMS[comparison], caption + _PAIR_KEY[comparison])

    def _embed(self, dest, caption):
        self.md.append(f'![{caption}](figures/{dest.name})')
        p = self.doc.add_paragraph()
        p.paragraph_format.keep_with_next = True
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.line_spacing, p.paragraph_format.space_after = 1.0, Pt(0)
        picture = p.add_run().add_picture(str(dest), width=Cm(_FIGURE_CM))
        picture._inline.docPr.set('descr', caption)
        self._caption(caption)

    def commands(self, lines):
        self.md.append('```sh\n' + '\n'.join(lines) + '\n```')
        for line in lines:
            p = self.doc.add_paragraph()
            p.paragraph_format.space_after = Pt(2)
            p.paragraph_format.keep_together = True
            p.paragraph_format.line_spacing = 1.05
            run = p.add_run(line)
            _font(run, _MONO, 9)

    def save(self):
        (self.output / 'report.md').write_text('\n\n'.join(self.md) + '\n', encoding='utf-8')
        self.doc.save(self.output / 'report.docx')


def _overall(summary, baseline, *, variant='main', base_variant=None, scene=None, policy=_NEW):
    return {r['metric']: r for r in summary['statistics'] if r['variant'] == variant and r['policy_id'] == policy
            and r['baseline_variant'] == (base_variant or variant) and r['baseline_id'] == baseline
            and r['scope'] == ('scenario' if scene else 'overall') and r['scenario_id'] == scene}


def _source(w, profile, ev, key, label):
    rel = ev['profiles'][profile]['manifest']['summary_artifacts'][key]['path']
    w.link(f'{profile}：{label}', f'artifacts/benchmarks/{profile}/{rel}')


def _verdict(gates):
    criteria = gates['criteria']
    passed = sum(c['status'] == 'passed' for c in criteria.values())
    labels = {k: spec[0] for k, spec in _METRICS.items()} | {'planning_p95_s': '规划耗时'}
    parts = [f'首次云端完整实测 {passed}/{len(criteria)} 项达标']
    for status, label in [('failed', '未达标项'), ('indeterminate', '不可判定项')]:
        names = [labels[k] for k, c in criteria.items() if c['status'] == status]
        if names:
            parts.append(label + '：' + '、'.join(names))
    if gates['status'] == 'indeterminate':
        parts.append('联合判定不可判定')
    return '；'.join(parts) + '。'


def _planning_estimate(w, t):
    gate = t['cloud_gate']
    speed = f"{t['assumed_speedup']:.2f}"
    w.p('通过' if t['estimate_below_threshold'] else '未通过', label='规划时限（条件估算）',
        footnote=f"换算后：假定同一完整负载下每次规划均提速 {speed} 倍，"
                 f"云端实测 p95 {gate['value']:.2f} s ÷ {speed} = {t['estimated_p95_s']:.2f} s"
                 f"（门槛 {gate['operator']} {_f(gate['threshold'])} s）。")


def _methods(w, ev):
    selection = ev['selection']
    w.h('1　问题与已有方法')
    w.p('两个终端都能看见同一颗卫星，剩余接入时间却可能只够服务一个。如果第二个终端只有这条路，把第一个终端分配给稍远的卫星，就能为两者都保留服务机会。本文检验这种联合选择对低满足率用户的收益和计算代价。')
    for p in ev['references']:
        w.p(p['method'], label=f"[{p['id']}]")
    w.p('本文在同一执行器上比较六种路径选择策略。多个终端争用卫星和网关的容量，切换准备也占用预算。联合规划同时考虑预测误差和各终端累积的服务欠账。')
    write_study_context(w)
    w.h('2　一次交付，两份预算')
    w.p('合成主实验采用 36 轨道面 × 24 颗星的 550 km、53° Walker 星座。32 个终端分布在北京附近四个站点，同站共享几何和共同衰减。接入仰角至少 25°，网关馈电仰角至少 15°；卫星必须直连可用网关。每个决策选择卫星、网关与请求档位。')
    w.p('每颗卫星的接入带宽 B = 5 MHz，三个网关的常态容量各为 100 Mbps。可解调时，满额速率 R = B × min(log₂(1 + 10^(SNR/10)), 6)，单位 bit/s；不可达、故障或低于门限时速率为零。在长度为 Δτ 的事件段内，每交付 x bit 扣除 x/R 秒接入时间和 x bit 馈电容量。每颗卫星满足 Σ(x/R) + 预留秒数 ≤ (1 − 背景占用)Δτ；每个网关满足 Σx + 预留 bit ≤ 容量 × Δτ。')
    w.p('每个微步开始时，终端按业务率生成带时间戳的关键、普通两批数据；常态速率分别为 64 kbit/s、1 Mbit/s。两类 FIFO 队列的截止时间分别为 0.5 s、2 s，普通队列另有容量上限。调度先满足关键业务，再按需求满足率对普通业务做渐进式 max-min 分配；两轮都受双预算约束。评分结束时尚未过期的队列余量计为待处理：生成量 = 交付量 + 丢弃量 + 待处理量。')
    w.p('仿真每 0.5 s 推进一步，控制器通常每 5 s 批量决策。物理失效、确认失败或连续预测偏差可提前触发决策。执行器先释放取消项，再依关键欠账和轮转 ID 顺序准入。先建后拆（MBB）保留旧路，同时为目标准备关键业务的最低容量；同星换网关共用一份接入预留。确认默认需 0.5 s，成功后中断 35 ms；先拆后建（BBM）的中断参数为 0.5 s。执行器按确认、恢复与到期的绝对时刻分段服务。')
    w.generated_figure(_system_model(), 'system-model',
                       '图 1　一次成功的先建后拆。a，旧路服务，目标路径预留容量；b，确认后释放旧路；c，中断结束，新路开始交付。'
                       '每交付 x bit 占用卫星接入时间 x/R 秒和网关容量 x bit，R 为该段接入速率（bit/s）。')
    w.h('3　从可行路径列到多终端提案')
    w.p('公共预测器使用截至决策时刻的遥测、先验和公开几何；到达预测目标时刻后更新 AR 状态与残差。H 层预测的第 0 层对应当前可执行区间。每次决策抽取 32 个联合样本，用长度为四个规划步的创新块驱动递推，保留站点衰减与卫星负载的同步变化。预测中，已观测到的硬故障持续到下一次遥测确认恢复。')
    w.p('风险策略用负载的上分位数和速率的下分位数构造预算。每层保留 K 颗候选星及仍可行的当前或准备目标；每星保留所有可行网关。对每条首选链路，按“全量”和“仅关键”两档分别用分层动态规划生成候选路径，还可保留原关联、按绝对时刻对齐的旧路径尾段和未服务路径。脱离动作（detach）取消目标并释放旧承诺。各段的可服务时间扣除确认与中断所占时间；备份按主路径失败时的条件可用率排序，使用时也受双预算约束。')
    w.p('在保留的候选列中，主问题为每个终端恰选一列，逐事件段约束各卫星和网关的总资源。第一目标最大化各终端关键需求的预测交付比例之和。第二目标保留第一级目标值，在有需求的终端中最大化最低满足率；满足率用历史与预测窗口合计的交付量除以生成量。第三目标保留前两级值，最小化 0.05 × 路径成本 − (1 + 欠账比例) × 普通需求交付比例的总和；欠账参照累计生成量的 95%。即使不可达终端的满足率固定为零，向其他终端交付普通业务仍可改善第三级目标。')
    w.p('路径成本按 AHP 权重合并归一化的时延、切换、接入时间与样本失败率。段代价可加，整条路径的失败率则在同一批联合样本上直接计数。选定组合另报样本内的联合容量超限率；执行期间的硬预算违例从实际账本独立计数。')
    w.p('三级目标依次求解，每级至多搜索 256 个分支节点，前级目标容差为 10⁻⁷。后一级未找到合格整数解时，返回已验证的前级解；若第一级也没有可行整数解，按公共优先顺序尝试保持、仅关键或脱离。每次只执行首动作。双终端测试用穷举核对保留列上的三级目标：一人只能用 A，另一人可改用 B；每人需要 0.6，而 A 只剩 0.8，两人无法同选 A。删去候选列后，穷举得到的第三级最优值可以改变。')
    w.h('4　预注册设计：先选基线，再开测试集')
    w.p('验证种子 101–105 与相位 0、300、600、900、1200 s 一一配对。每个场景用每例前 300 s 拟合先验和临时创新库；后 300 s 保留原外生输入，用新建的执行器、队列和预测器评分。对各策略的有效参数搜索 H ∈ {6,12}、K ∈ {4,6}、q ∈ {0.8,0.9,0.95}。先最小化五场景等权的关键损失，再最大化终端满足率 p10；两者均相同时，按固定的参数和策略顺序选择。')
    w.table('表 1　验证阶段选定的参数（— 表示该策略未使用此参数）。来源：paper/calibration/selection.json。',
            ['选择器', '策略 ID', 'H', 'K', 'q'],
            [(_NAMES[p], p, v.get('horizon_steps', '—'), v.get('candidate_limit', '—'), v.get('risk_quantile', '—'))
             for p, v in selection['policies'].items()], [2.8, 3.15, .6, .6, .85], text_columns=(0, 1), code_columns=(1,))
    w.p(f"验证集固定基线是{_NAMES[selection['strongest_baseline']]}（{selection['strongest_baseline']}）。最高仰角以仰角代理信号；最长可见按几何剩余寿命改选；当前加权代价只看当前状态；独立滚动规划分别为各终端选路径。点预测协同与风险策略共用路径、请求档位和主问题。六种策略使用相同的准入、调度、触发与初始未接入状态。")
    w.p('正式合成创新库使用种子 201–210，起始相位 1800 + 173i s（i 从 0 起）；参数与先验沿用验证结果。测试使用另十个种子 3001–3010 与相位 1850 + 211i s，各例 600 s。每个外生案例共享一份几何、负载、天气、故障与到达序列；六个策略以打散的顺序分别运行，队列和预留账本各自独立。')
    w.p('五个预设场景为：均匀负载；75% 的终端集中在首站；所有业务在 [240,360) s 翻倍；首站同期额外衰减 8 dB；北网关同期降至 5 Mbps。')
    w.p('终端满足率为交付量除以生成量，在有需求的终端间取线性第 10 百分位（p10）。关键损失为丢弃的关键 bit 占关键生成量的比例。关键未服务时间指有关键需求而关键服务率为零的时长，部分满足的时长另计。有效吞吐（goodput）为交付总量除以评分时长。单向时延含接入和馈电传播、固定地面段及实际排队，以已交付 bit 为权重取 p95；丢弃慢业务也可能使这个分位数下降。', label='服务指标')
    w.p('Jain 指数在有需求的终端间计算；这些终端的交付量全为零时，指数未定义。服务欠账为各终端 max(0, 0.95 × 累计生成量 − 累计交付量) 之和。')
    w.p('对每项指标，在匹配种子内等权平均五个场景的“风险策略 − 基线”差值。满足率和损失差以百分点计，吞吐差以 Mbps 计，时延差以 ms 计。相对差为均值差除以基线均值；基线均值为零时未定义。以种子为块有放回重抽 10,000 次（随机种子 20261202），取 2.5% 和 97.5% 分位数为 95% 置信区间（CI）。逐场景区间用于探索，未作多重比较校正。', label='配对估计')


def _main_results(w, ev):
    profile = ev['profiles']['paper']
    s, baseline = profile['summary'], ev['selection']['strongest_baseline']
    overall = _overall(s, baseline)
    w.h('5　独立合成测试集：服务表现与规划用时')
    w.table(f'表 2　五场景等权的服务指标：风险策略减去冻结基线（{_NAMES[baseline]}）。各行使用该指标的匹配种子。',
            ['指标（均值单位）', '风险策略', '冻结基线', '绝对差 [95% CI]', '相对差 % [95% CI]', 'n/预期'],
            [(_METRICS[k][0] + ' / ' + _METRICS[k][1], _f(overall[k]['new_mean'], _METRICS[k][3]),
              _f(overall[k]['baseline_mean'], _METRICS[k][3]), _effect(overall[k]), _effect(overall[k], True), _n(overall[k])) for k in _PRIMARY],
            [2.1, 1.05, 1.15, 2.3, 2.3, .95])
    nominal = _overall(s, 'coordinated_nominal')['p10_satisfaction']
    w.p(f"与{_NAMES['coordinated_nominal']}相比，风险策略的 p10 差为 {_effect(nominal)} 个百分点（均值差及 95% CI）。图 2 列出五个基线的比较。")
    gates = s['gates']
    labels = {'p10_satisfaction': ('p10 绝对差下界', '百分点', 100), 'critical_loss': ('关键损失绝对差上界', '百分点', 100),
              'goodput_bps': ('goodput 相对差下界', '%', 100), 'p95_one_way_delay_ms': ('已交付时延相对差上界', '%', 100),
              'planning_p95_s': ('合并规划墙钟 p95', 's', 1)}
    w.table('表 3　首次云端主实验的五项联合门槛。前四项比较风险策略与冻结基线，第五项检验风险策略的规划用时；各项均按未舍入值判定。',
            ['检验量', '门槛', '实际检验值', '实测判定'],
            [(label, f"{c['operator']} {_f(c['threshold'], factor)} {unit}", f"{_f(c['value'], factor, 8)} {unit}",
              '超时' if k == 'planning_p95_s' and c['status'] == 'failed' else _STATUS[c['status']])
             for k, (label, unit, factor) in labels.items() for c in [gates['criteria'][k]]], [2.7, 1.4, 1.55, 1], text_columns=(0, 3))
    w.p(('关键损失差的总体 CI 上界严格小于零，关键连续性改善。' if gates['critical_continuity_improved'] is True else
         '关键连续性改善未获证实（改善条件：关键损失差的总体 CI 上界严格小于零）。') +
        f"规划墙钟 p95 汇总风险策略从预测开始到选择结束的 {gates['planning_decision_count']:,} 次用时。")
    w.paired_figure(s, '图 2　冻结基线与风险策略的逐种子比较。', comparison='main', strongest_baseline=baseline)
    w.h('5.1　场景异质性与策略排序', 2)
    w.table(f'表 4　分场景的探索性结果；各场景内以种子配对，比较对象均为{_NAMES[baseline]}。',
            ['场景', '指标', '风险 / 基线均值', '绝对差 [95% CI]', 'n/预期'],
            [(name, _METRICS[k][0], f"{_f(r['new_mean'], _METRICS[k][3])} / {_f(r['baseline_mean'], _METRICS[k][3])} {_METRICS[k][1]}",
              _effect(r) + ' ' + _METRICS[k][2], _n(r)) for scene, name in _SCENES.items() for k, r in _overall(s, baseline, scene=scene).items() if k in _PRIMARY],
            [1.15, 1.7, 2.15, 2.55, .82], text_columns=(0, 1))
    rows = s['rows']
    means = {}
    for p in _NAMES:
        group = [r for r in rows if r['policy_id'] == p]
        means[p] = {k: None if any(r[k] is None for r in group) else fmean(r[k] for r in group) for k in _PRIMARY}
    def rank(p):
        x = means[p]['p10_satisfaction']
        return None if x is None else 1 + sum(m['p10_satisfaction'] is not None and m['p10_satisfaction'] > x for m in means.values())
    w.table('表 5　六种选择器在完整均衡矩阵上的场景等权均值。p10 按未舍入值降序，同值并列。',
            ['策略', 'p10 名次', 'p10 / %', '关键损失 / %', '吞吐 / Mbps', '已交付 p95 / ms'],
            [(_NAMES[p], rank(p) or '未定义', *(_f(means[p][k], _METRICS[k][3]) for k in _PRIMARY))
             for p in sorted(means, key=lambda p: rank(p) or 999)], [2, .8, 1, 1.15, 1.2, 1.45])
    directions = {}
    for scene, name in _SCENES.items():
        ci = _overall(s, baseline, scene=scene)['p10_satisfaction']['absolute_ci']
        direction = ('区间未定义' if ci is None or not all(x is not None and isfinite(x) for x in ci) else
                     '区间高于零' if ci[0] > 0 else '区间低于零' if ci[1] < 0 else '区间包含零')
        directions.setdefault(direction, []).append(name)
    w.p('风险策略相对冻结基线的 p10 差（表 4）：' + '；'.join('、'.join(names) + '的' + direction
          for direction, names in directions.items()) + '。')
    w.h('5.2　服务不足、执行失败与预测风险', 2)
    w.table('表 6　服务不足与切换事件。次数和 UE·s 先按外生案例统计，再按场景等权取均值。',
            ['指标', '风险策略', '冻结基线', '绝对差 [95% CI]', 'n/预期'],
            [(name + ' / ' + unit, _f(r['new_mean'], mult), _f(r['baseline_mean'], mult), _effect(r), _n(r))
             for k, (name, unit, _, mult) in _METRICS.items() if k not in _PRIMARY for r in [overall[k]]], [2.65, 1, 1.05, 2.25, .9])
    new = [r for r in rows if r['policy_id'] == _NEW]
    reason = [sum(r['critical_outage_by_cause_ue_s'][k] for r in new) for k in ('physical', 'capacity', 'switch')]
    w.p(f"风险策略在全部主实验案例中，由物理失效、容量不足和切换引起的关键未服务时间分别为 {_f(reason[0])}、{_f(reason[1])}、{_f(reason[2])} UE·s。多种原因可同时出现；对每个终端合并重叠时段后，合计 {_f(sum(r['critical_unserved_ue_s'] for r in new))} UE·s。")
    w.table('表 7　风险策略的预测诊断。各项取所有有定义案例的均值。',
            ['案例级诊断', '均值 / %', '有定义 / 全部案例'],
            [(name, _f(fmean(values), 100) if values else '未定义', f'{len(values)}/{len(new)}')
             for k, name in [('predicted_joint_capacity_violation_rate', '选定组合的样本容量超限率'),
                             ('observed_load_upper_coverage', '已成熟预测的背景负载上界覆盖率'),
                             ('observed_rate_lower_coverage', '已成熟预测的链路速率下界覆盖率')]
             for values in [[r[k] for r in new if r[k] is not None]]], [3.2, 1.1, 1.7])
    w.p(f"主实验失败案例 {s['failures']['cases']}，失败策略运行 {s['failures']['policies']}，计时失败 {s['failures']['timings']}。风险策略有 {sum(r['solver_limit_count'] for r in new)} 次决策触及求解限制，{sum(r['solver_fallback_count'] for r in new)} 次使用首级可行启发式；同次决策可计入两项。")
    _source(w, 'paper', ev, 'statistics', '全部策略、场景、指标、配对种子与区间（CSV）')
    _source(w, 'paper', ev, 'policy_metrics', '逐案服务指标、求解状态与计时（CSV）')
    first = worked_case(rows)
    w.p('卫星利用率以已用和预留的接入时间为分子，网关利用率以已用和预留的 bit 为分子，各自除以对应资源的可用预算；零预算时比值未定义。下例取上述逐案 CSV 中按种子、场景 ID 排序的首个风险策略案例。')
    w.link(f"原始分资源利用率与逐终端账本：{first['case_id']} / {first['policy_id']}",
           'artifacts/benchmarks/paper/' + first['summary'])


def _supplement(w, ev):
    profiles = ev['profiles']
    s = profiles['ablation']['summary']
    w.h('6　机制消融与执行对照')
    w.p('热点和同站雨衰场景各运行 300 s。每个变体与完整风险策略使用相同的五个种子。三个变体依次考察预算分位数、公平目标与欠账补偿、规划中的准备预留。关闭公平目标与欠账补偿时保留普通业务交付项；规划忽略准备预留时，执行器照常扣账。表 8、9 的 n/预期为各指标的匹配种子数与预期数，依指标列序排列，相同时列一次。')
    w.table('表 8　变体减完整风险策略的均值差 [95% CI]；两个场景在种子内等权。',
            ['单项改动', 'p10 / 百分点', '关键损失 / 百分点', '吞吐 / Mbps', 'n/预期'],
            [(label, *(_effect(rows[k]) for k in _PRIMARY[:3]), _counts(rows, _PRIMARY[:3]))
             for v, label in _VARIANTS.items() for rows in [_overall(s, _NEW, variant=v, base_variant='reference')]], [2, 1.8, 1.8, 1.8, .8])
    w.paired_figure(s, '图 3　三项消融的逐种子差值。', comparison='mechanism')
    for v, label in _VARIANTS.items():
        row = _overall(s, _NEW, variant=v, base_variant='reference')['p10_satisfaction']
        ci = row['absolute_ci']
        interpretation = ('未定义' if ci is None or not all(x is not None and isfinite(x) for x in ci) else '包含零'
                          if ci[0] <= 0 <= ci[1] else '低于零' if ci[1] < 0 else '高于零')
        w.p(f'{label}：p10 差的 95% 配对区间{interpretation}。')
    w.p('执行对照只改变切换顺序：六种选择器各在先拆后建（BBM）和先建后拆（MBB）下运行，使用热点场景、120 s 和相同的三个种子。')
    execution_metrics = ('p10_satisfaction', 'critical_loss', 'p95_one_way_delay_ms')
    w.table('表 9　MBB 减 BBM 的均值差 [95% CI]。关键损失差为正表示 MBB 丢弃的关键业务占比更高。',
            ['选择器', 'p10 / 百分点', '关键损失 / 百分点', '已交付 p95 / ms', 'n/预期'],
            [(_NAMES[p], *(_effect(rows[k]) for k in execution_metrics), _counts(rows, execution_metrics))
             for p in _NAMES for rows in [_overall(s, p, variant='execution_mbb', base_variant='execution_bbm', policy=p)]], [2, 1.8, 1.8, 1.8, .8])
    w.paired_figure(s, '图 4　六种选择器在两种切换顺序下的满足率和关键损失差。', comparison='execution')
    _source(w, 'ablation', ev, 'statistics', '所有消融与执行对照的逐指标配对结果（CSV）')
    _source(w, 'ablation', ev, 'policy_metrics', '逐种子消融和执行指标（CSV）')
    w.h('7　冻结决策快照的计算开销')
    data = profiles['scaling']['summary']
    plan = data['profile']
    w.p(f"在 {plan['scenario_id']}、种子 {plan['seed']}、相位 {plan['phase_s']} s 的第 {plan['snapshot_tick']} 个微步边界冻结状态。最高仰角策略先建立接入。每次计时重建选择器，从预测持续到首次无事件段的准入和分配。逐一改变 U、H 或 K，轮转配置顺序，每点预热 {plan['warmup']} 次，再用 {plan['samples']} 次独立计时描述同一快照的墙钟分布。")
    w.table('表 10　风险策略单次计算的描述性分位（ms）与各独立子进程常驻内存（MiB）。',
            ['U/H/K', 'n', '中位', 'p95', 'p99', '最大', 'RSS 基线 / 峰值'],
            [(f"{c['U']}/{c['H']}/{c['K']}", d['n'], *(_f(d[k]) for k in ('median', 'p95', 'p99', 'max')),
              f"{_f(c['memory']['baseline_rss_kib']/1024)} / {_f(c['memory']['peak_rss_kib']/1024)}")
             for c in data['configs'] for d in [c['phases_ms']['decision_ms']]], [1.3, .55, 1, 1, 1, 1, 1.85], text_columns=())
    w.table('表 11　同一快照各阶段用时的 p95（ms），按阶段分别取分位数。整次决策的 p95 见表 10。',
            ['U/H/K', '预测', '候选路径', '求解', '准入与调度'],
            [(f"{c['U']}/{c['H']}/{c['K']}", *(_f(c['phases_ms'][k]['p95'])
              for k in ('prediction_ms', 'path_generation_ms', 'solve_ms', 'admission_schedule_ms')))
             for c in data['configs']], text_columns=())
    worst = max(data['configs'], key=lambda c: c['phases_ms']['decision_ms']['p95'])
    w.p(f"整次决策 p95 最高的配置为 {worst['config_id']}（{_f(worst['phases_ms']['decision_ms']['p95'])} ms）。另计一次性预计算 {_f(data['precomputation_ms'])} ms、样本写入 {_f(data['sample_file_write_ms'])} ms。")
    _source(w, 'scaling', ev, 'scaling_samples', '含预热标记、配置顺序与阶段计时的原始样本（CSV）')
    if t := ev.get('timing_followup'):
        gate, cases = t['cloud_gate'], t['laptop_cases']
        original = profiles['paper']['summary']['gates']['criteria']['planning_p95_s']['value']
        w.h('7.1　完整实验计时复测与硬件条件估算', 2)
        w.table(f'表 11a　从预测开始到选择结束的规划墙钟 p95；{cases} 个共同算例的场景、随机种子和配置相同。',
                ['运行环境', f'{cases} 个共同算例 / 秒', f"{t['cloud_cases']} 个完整算例 / 秒"],
                [('首次云端', f"{t['original_subset_p95_s']:.2f}", f'{original:.2f}'),
                 ('新云端（优化版 v3）', f"{t['cloud_subset_p95_s']:.2f}", f"{gate['value']:.2f}"),
                 ('笔记本（优化版 v3）', f"{t['laptop_p95_s']:.2f}", '未完成')], [2, 1.5, 1.55])
        scenes = '、'.join(f'{_SCENES[k]} {n} 例' for k, n in t['laptop_scenarios'].items())
        w.p(f"新云端复测覆盖 {t['cloud_cases']} 个案例、{t['cloud_decisions']:,} 次规划，"
            f"p95 为 {gate['value']:.2f} s（门槛 {gate['operator']} {_f(gate['threshold'])} s）。", label='完整实测')
        w.p(f"笔记本完成 {cases} 例（{scenes}），p95 为 {t['laptop_p95_s']:.2f} s；"
            f"{t['laptop_decisions']:,} 次决策中有 {t['laptop_under_5_s']:,} 次低于 5 秒。", label='子集观测')
        _planning_estimate(w, t)
        w.link('完整复测清单（含原始计时索引）', t['cloud_manifest']['path'])
        w.link('笔记本断点输入清单', t['laptop_context']['path'])
    w.h('8　冻结 TLE 下的两个轨道窗口')
    tle = ev['tle']
    w.p(f"数据集 {tle['dataset_id']} 的共同基准时刻为 {tle['t0_utc']}。对距参考历元不超过 7 天的 {tle['eligible_count']} 颗星，在两个预定窗口及预测尾段采样；取各站可见并集后冻结 {tle['selected_count']} 个 NORAD ID。筛选网格记录了 {tle['sgp4_error_samples']} 个 SGP4 错误样本。传播采用 Skyfield 的内置时间表与 ITRS 地固坐标，失败样本不可分配。")
    w.p('TLE 校准沿用合成验证的 H、K、风险分位和基线；针对独立的 NORAD 身份轴，用种子 201–210、t₀ 前 1200 s 的前后半段分别拟合先验、生成创新库。t₀ 与 t₀ + 5400 s 的两个 600 s 窗口共用种子 4001–4005。轨道根数取自公开快照，负载、天气、速率、队列与控制时延采用前述模型。')
    baseline = ev['selection']['strongest_baseline']
    s = profiles['tle']['summary']
    w.table('表 12　两个固定轨道窗口内风险策略减冻结基线的配对差。',
            ['相对 t₀', '指标', '风险 / 基线均值', '绝对差 [95% CI]', 'n/预期'],
            [(phase + ' s', _METRICS[k][0], f"{_f(r['new_mean'], _METRICS[k][3])} / {_f(r['baseline_mean'], _METRICS[k][3])} {_METRICS[k][1]}",
              _effect(r) + ' ' + _METRICS[k][2], _n(r)) for phase in ('0', '5400') for k, r in _overall(s, baseline, variant='phase_' + phase).items() if k in _PRIMARY],
            [.85, 1.85, 2.1, 2.5, .85], text_columns=(1,))
    r0, r1 = (_overall(s, baseline, variant=v)['p10_satisfaction'] for v in ('phase_0', 'phase_5400'))
    w.p(f"风险策略减去冻结基线的 p10 差，在第一窗口为 {_f(r0['absolute_diff'], 100)} 个百分点，在第二窗口为 {_f(r1['absolute_diff'], 100)} 个百分点。")
    _source(w, 'tle', ev, 'statistics', '两时段全部策略与指标（CSV）')


def _reproduce(w, ev, ui_dir):
    w.h('9　回放记录与实验复现')
    ui = ev['ui']
    image = ui['images']['replay_1440']
    run = image.get('run_id', ui['run_id'])
    policy = image.get('policy_id', ui['policy_id'])
    w.p('工作台按运行 ID 和时段读取切换记录，可按事件编号定位到对应帧。图 5 中的连线表示该帧的服务关联。')
    manifest = (Path(relpath(ui_dir / 'manifest.json', w.link_root)).as_posix()
                if w.link_root is not None else 'artifacts/ui/manifest.json')
    w.fig(ui_dir, image, 'replay-1440.png', f"图 5　切换事件回放（{image['width']} × {image['height']} 像素）。"
          f"运行 {run}，策略 {_NAMES.get(policy, policy)}（{policy}）。来源：{manifest}，条目 replay_1440。")
    if w.link_root is not None:
        w.link('回放截图清单', manifest)
    scope = '主实验' if ui['benchmark_id'] == ev['profiles']['paper']['manifest']['benchmark_id'] else '工作台功能验证'
    w.p(f"界面截图清单中的{scope}基准 ID：{ui['benchmark_id']}。")
    w.h('复现入口与输入指纹', 2)
    w.p('defense-evidence.json 收录四组实验的发布标识、统计行和判据。figures/ 提供图 1–4 的 SVG、PDF 和 PNG；'
        'DOCX 使用原生正文和表格，插图为 PNG。逐案复算使用原离线包中的轨迹。', label='复现文件')
    if w.source_links:
        w.p('CSV、核验记录和界面清单均链接到随报告分发的副本；来源表记录原项目路径及 SHA-256。',
            label='随附来源', source=('文件目录与来源', 'sources/manifest.json'))
    w.table('表 13　用于本文的发布清单；SHA-256 显示前 16 个十六进制位，完整摘要见 defense-evidence.json。',
            ['研究分组', 'benchmark ID', 'manifest 哈希前缀'],
            [(k, p['manifest']['benchmark_id'], p['manifest_sha256'][:16]) for k, p in ev['profiles'].items()], [1.1, 3.4, 1.7],
            text_columns=(0, 1, 2), code_columns=(1, 2))
    pm = ev['profiles']['paper']['manifest']
    env = pm['environment']
    w.p(f"主研究环境：{env['implementation']} {env['python']}，{env['system']} {env['release']}（{env['machine']}）。数值依赖：" + '；'.join(f'{k} {v}' for k, v in sorted(pm['dependencies'].items())) + '。线程设置：' + '，'.join(f'{k}={v}' for k, v in sorted(env['threads'].items())) + '。')
    w.table('表 14　输入与数值实现的 SHA-256。各案例的清单指向冻结的 TLE 原文及筛选子集。',
            ['核对对象', 'SHA-256'], [('数值源码', pm['code_hash']), ('依赖', pm['dependency_hash']),
            ('合成参数选择', pm['selection_hash']), ('合成预测校准', pm['calibration_hash']),
            ('TLE 原文', ev['tle']['raw_sha256']), ('TLE 选中子集', ev['tle']['selected_sha256'])],
            [1, 4], text_columns=(0, 1), code_columns=(1,))
    w.p(('第 7.1 节的云端复测和笔记本断点各有独立清单。' if 'timing_followup' in ev else '') +
        '解压原离线包，在含 pyproject.toml 的目录执行下列命令。先将去重输入恢复到案例清单指定的位置，再校验文件树。装好依赖后即可离线从保存的轨迹重算指标。')
    w.commands(['python scripts/restore_inputs.py --root .', 'sha256sum -c SHA256SUMS',
                'uv run --offline --frozen paph replay artifacts/benchmarks/paper --verify',
                'uv run --offline --frozen paph replay artifacts/benchmarks/tle --verify'])
    w.p('从头运行时固定数值库线程，将校准和实验结果写入新目录。frozen 指向包内的轨道快照；墙钟时间取本次运行的实测值。')
    case = next(iter(ev['profiles']['tle']['manifest']['expected_case_ids']))
    w.commands(['export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1',
                'uv run paph calibrate --profile research --output reproduce/calibration/research',
                'for p in paper ablation scaling; do',
                '  uv run paph benchmark --profile "$p" --calibration reproduce/calibration/research --output "reproduce/benchmarks/$p"', 'done',
                f'frozen=artifacts/benchmarks/tle/cases/{case}/dataset/manifest.json',
                'uv run paph calibrate --profile tle --dataset "$frozen" --selection reproduce/calibration/research/selection.json --output reproduce/calibration/tle',
                'uv run paph benchmark --profile tle --dataset "$frozen" --calibration reproduce/calibration/tle --output reproduce/benchmarks/tle'])
    w.p('每个案例的 config.json 保存实际参数，exogenous.npz 保存共享输入。各策略的 trace.npz、events.jsonl、timing.csv 和 summary.json 分别保存账本、事件、计算时间与指标。配对表汇总逐案指标。')
    w.h('10　结论与局限')
    w.p(_verdict(ev['profiles']['paper']['summary']['gates']), label='实测判据')
    if t := ev.get('timing_followup'):
        _planning_estimate(w, t)
    w.p('联合规划用历史和预测窗口内的最低满足率选择路径，执行后用终端满足率 p10、最差满足率和 Jain 指数评估服务分配。风险策略同时选择卫星、网关和请求档位，主实验测得的是这三项决策的合计效果。')
    w.p('模型假设全部卫星的背景负载和故障遥测实时可得，省略星间路由、协议级信令、真实干扰和终端移动。离线联合创新块可能低估未见过的区域共同故障。轨道测试限于两个固定的 600 s 窗口。')
    w.h('参考文献与原文')
    restricted = [p['id'] for p in ev['references'] if p['redistributable'] is False]
    if restricted:
        w.p('、'.join(restricted) + ' 随包提供固定链接和原文校验记录，原文不随包分发。')
    for p in ev['references']:
        authors = '，'.join(p['authors'])
        citation = (f"[{p['id']}] {authors}. {p['title']}. {p['publication']}，{p['year']}，{p['version']}。" +
                    (f"DOI：{p['doi']}。" if p.get('doi') else '') + f"引用位置：{p['section']}。许可：{p['license']}。")
        if p['status'] == 'available':
            origin = '源工作区记录的原文' if p.get('original_verification') == 'source_workspace_receipt' else '原文'
            citation += f"{origin} SHA-256：{p['sha256']}。"
        else:
            citation += '原文未取得。'
        w.p(citation, source=('固定版本原文入口：' + p['id'], p['url']))
    w.link('文献元数据、许可与获取记录', 'references/manifest.json')
    w.link('文献条目（BibTeX）', 'references/papers.bib')
    w.link('同领域研究、科学图形与报告版式的出处及取舍', 'references/report-edition.md')


def write_report(evidence: dict, ui_dir: Path, output: Path, *, link_root: Path | None = None,
                 source_links: dict[str, str] | None = None) -> None:
    """Render already verified evidence; the caller owns staging and PDF conversion."""
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    w = _Manuscript(output, link_root, source_links=source_links)
    s = evidence['profiles']['paper']['summary']
    baseline = evidence['selection']['strongest_baseline']
    p10 = _overall(s, baseline)['p10_satisfaction']
    w.h('摘要')
    w.p('多个终端争用接入时间和网关容量时，联合规划能否提高低满足率终端的需求满足率，同时使规划墙钟时间的 p95 低于 5 s？'
        f'本文在同一模拟执行器上比较六种选择器，以验证集选出的{_NAMES[baseline]}为基线。', label='研究问题')
    sign = '+' if p10['absolute_diff'] is not None and p10['absolute_diff'] > 0 else ''
    w.p(f"在五场景等权的合成测试中，风险策略减去冻结基线的终端满足率第 10 百分位（p10）差为 {sign}{_f(p10['absolute_diff'], 100)} 个百分点"
        f"（95% 配对种子 bootstrap CI：{_interval(p10['absolute_ci'], 100)} 个百分点；匹配种子 {_n(p10)}）。", label='主要发现')
    w.p(_verdict(s['gates']), label='实测判据')
    if followup := evidence.get('timing_followup'):
        _planning_estimate(w, followup)
    w.p('低轨卫星；共享馈电；确认式切换；滚动规划；配对种子实验。', label='关键词')
    _methods(w, evidence)
    _main_results(w, evidence)
    _supplement(w, evidence)
    _reproduce(w, evidence, Path(ui_dir))
    w.save()
