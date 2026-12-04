"""Exercise v4's empty-zero workbook convention without generating a research deck."""
from io import BytesIO
from zipfile import ZipFile

import pytest
from defusedxml import ElementTree as ET

from finish_ooxml import PKG, R, S, edited_workbook


@pytest.mark.parametrize('target', ['worksheets/sheet1.xml', '/xl/worksheets/sheet1.xml'])
def test_edit_data_keeps_zero_marker_and_independent_asymmetric_uncertainty(target):
    native = BytesIO()
    with ZipFile(native, 'w') as workbook:
        workbook.writestr('xl/workbook.xml', f'<workbook xmlns="{S}" xmlns:r="{R}"><sheets>'
                          '<sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>')
        workbook.writestr('xl/_rels/workbook.xml.rels', f'<Relationships xmlns="{PKG}"><Relationship '
                          f'Id="rId1" Target="{target}"/></Relationships>')
        workbook.writestr('xl/worksheets/sheet1.xml', f'<worksheet xmlns="{S}"><dimension ref="A1:C2"/>'
                          '<sheetData><row r="1"><c r="A1"/><c r="B1"/><c r="C1"/></row>'
                          '<row r="2"><c r="A2"/><c r="B2"><v/></c><c r="C2"><v/></c></row>'
                          '</sheetData></worksheet>')
    result = edited_workbook(native.getvalue(), [{'low': -1.5, 'high': 3.0, 'value': 0.0, 'anchor': 0.0}], 'Sheet1')
    with ZipFile(BytesIO(result)) as workbook:
        root = ET.fromstring(workbook.read('xl/worksheets/sheet1.xml'))
    cells = {cell.get('r'): cell for cell in root.iter(f'{{{S}}}c')}
    value = lambda key: float(cells[key].findtext(f'{{{S}}}v'))
    formula = lambda key: cells[key].findtext(f'{{{S}}}f')
    assert value('B2') == value('C2') == 0
    assert value('C2') - value('E2') == value('F2') == -1.5
    assert value('C2') + value('D2') == value('G2') == 3
    assert formula('C2') == 'MEDIAN(B2,F2,G2)'
    assert formula('E2') == 'C2-F2' and formula('D2') == 'G2-C2'
