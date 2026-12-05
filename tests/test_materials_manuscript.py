from pathlib import Path
import re
from urllib.parse import unquote

from docx import Document

from paph.materials.report import _Manuscript, _counts, _effect


def test_relocated_manuscript_keeps_the_paired_table_and_its_registered_source(tmp_path):
    project = tmp_path / 'workspace'
    output = project / 'publication'
    original = 'artifacts/benchmarks/paper/statistics.csv'
    packaged = 'sources/paper/配对差.csv'
    copy = output / packaged
    copy.parent.mkdir(parents=True)
    copy.write_text('metric,difference\np10,-2\n', encoding='utf-8')

    manuscript = _Manuscript(output, project, source_links={original: packaged})
    manuscript.table('表 2　配对差', ('指标', '差值 / 百分点'), [('p10', '−2'), ('关键损失', '未定义')])
    manuscript.link('配对统计', original)
    manuscript.save()

    delivered = output.rename(tmp_path / 'delivered')
    md = (delivered / 'report.md').read_text(encoding='utf-8')
    [href] = re.findall(r'\[配对统计[^\]]*\]\(<([^>]+)>\)', md)
    assert (delivered / Path(unquote(href))).read_text(encoding='utf-8') == 'metric,difference\np10,-2\n'
    word = Document(delivered / 'report.docx')
    [table] = word.tables  # The comparison must not be flattened to a picture.
    assert [[cell.text for cell in row.cells] for row in table.rows] == [
        ['指标', '差值 / 百分点'], ['p10', '−2'], ['关键损失', '未定义'],
    ]
    assert table.rows[0]._tr.xpath('./w:trPr/w:tblHeader')
    assert any(original in p.text for p in word.paragraphs)
    assert str(project) not in md


def test_comparison_table_keeps_metric_specific_denominators_and_partial_interval(tmp_path):
    rows = {
        'p10_satisfaction': dict(metric='p10_satisfaction', absolute_diff=.01, absolute_ci=[0, .02], n=3, expected_n=3),
        'critical_loss': dict(metric='critical_loss', absolute_diff=None, absolute_ci=[float('nan'), .001], n=1, expected_n=3),
    }
    fields = ('p10_satisfaction', 'critical_loss')
    manuscript = _Manuscript(tmp_path)
    manuscript.table('配对差', ('p10 / 百分点', '关键损失 / 百分点', 'n/预期'),
                     [(*(_effect(rows[k]) for k in fields), _counts(rows, fields))])
    manuscript.save()
    [table] = Document(tmp_path / 'report.docx').tables
    assert [cell.text for cell in table.rows[1].cells] == ['1 [0, 2]', '未定义 [未定义, 0.1]', '3/3 · 1/3']
