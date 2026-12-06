"""Preserve legacy roster overwrites; reject only mixed aliases for one slot."""
from io import BytesIO

import pytest
from openpyxl import Workbook
from openpyxl.cell.rich_text import CellRichText, TextBlock
from openpyxl.cell.text import InlineFont
from openpyxl.styles import Font
from app.rotation.roster import classify, parse_any, parse_roster, unrecognized_weekly_shifts


def workbook(rows):
    wb = Workbook()
    for row in rows:
        wb.active.append(row)
    out = BytesIO()
    wb.save(out)
    out.seek(0)
    return out


def template(rows):
    return workbook([['工号', '姓名', '日期', '班次', '备注'], *rows])


@pytest.mark.parametrize('number', ['1234567', 1234567, 1234567.0, '01234567'])
def test_same_spelling_duplicate_day_keeps_last_shift_and_name(number):
    parsed = parse_any(template([
        [number, '张三', '2026-10-31', '08:00-16:00', '早班'],
        [number, '张三 Zhang', '2026-10-31', '09:00-17:00', '修正版'],
    ]))
    assert parsed['people'] == {'1234567': {'pid': '1234567', 'name': '张三 Zhang', 'type': '', 'mark': ''}}
    assert parsed['days'] == {'2026-10-31': {'1234567': '09:00-17:00\n修正版'}}


@pytest.mark.parametrize('second_number', ['1234567', '01234567'])
def test_cross_date_name_changes_keep_both_days_and_last_name(second_number):
    parsed = parse_any(template([
        ['1234567', '张三', '2026-10-30', '08:00-16:00', ''],
        [second_number, '张三 Zhang', '2026-10-31', '09:00-17:00', ''],
    ]))
    assert parsed['people']['1234567']['name'] == '张三 Zhang'
    assert parsed['days'] == {'2026-10-30': {'1234567': '08:00-16:00'},
                              '2026-10-31': {'1234567': '09:00-17:00'}}


@pytest.mark.parametrize('numbers', [('1234567', '01234567'), ('01234567', '1234567')])
def test_mixed_aliases_on_same_day_are_still_rejected(numbers):
    with pytest.raises(ValueError, match='混用'):
        parse_any(template([[no, '张三', '2026-10-31', '08:00-16:00', ''] for no in numbers]))


def ztp(rows):
    return workbook([
        ['', '', '', '', 46000, 46001, 46002, 46003, 46004, 46005, 46006],
        ['Name', 'ID', 'Type', 'Mark', 'Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'],
        *rows,
    ])


@pytest.mark.parametrize('header', ['Type', 'type'])
def test_weekly_import_retains_tr_type(header):
    parsed = parse_roster(workbook([
        ['', '', '', '', 46000, 46001, 46002, 46003, 46004, 46005, 46006],
        ['Name','ID',header,'Mark','Sun','Mon','Tue','Wed','Thu','Fri','Sat'],
        ['员工甲','1234567','TR','',*(['07:15-16:00']*7)],
    ]))
    assert parsed['people']['1234567']['type'] == 'TR'


@pytest.mark.parametrize('number', ['1234567', '01234567'])
def test_ztp_same_spelling_repeated_row_preserves_last_row(number):
    parsed = parse_roster(ztp([
        ['张三', number, 'CM', '旧', *(['08:00-16:00'] * 7)],
        ['张三 Zhang', number, 'TR', '新', *(['09:00-17:00'] * 7)],
    ]))
    assert parsed['people']['1234567'] == {'pid': '1234567', 'name': '张三 Zhang', 'type': 'TR', 'mark': '新'}
    assert len(parsed['days']) == 7
    assert all(day == {'1234567': '09:00-17:00'} for day in parsed['days'].values())


@pytest.mark.parametrize('numbers', [('1234567', '01234567'), ('01234567', '1234567')])
def test_ztp_mixed_alias_rows_are_still_rejected(numbers):
    with pytest.raises(ValueError, match='混用'):
        parse_roster(ztp([['张三', no, 'CM', '', *(['08:00-16:00'] * 7)] for no in numbers]))


def test_ztp_sick_shift_accepts_cell_font_rich_text_and_attached_sl():
    wb = Workbook()
    sheet = wb.active
    sheet.append(['', '', '', '', 46000, 46001, 46002, 46003, 46004, 46005, 46006])
    sheet.append(['Name', 'ID', 'Type', 'Mark', 'Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'])
    struck = InlineFont(strike=True)
    sheet.append(['合成测试', '1234567', 'CM', '', '07:15-16:00', '09:00-18:00sl',
                  CellRichText(TextBlock(struck, '07:15-13:45'), ' 备注'),
                  CellRichText('07:15-16:00', TextBlock(struck, ' 备注')), 'OFF'])
    sheet['E3'].font = Font(strike=True)
    sheet['F3'].font = Font(strike=True)
    out = BytesIO()
    wb.save(out)
    parsed = list(parse_any(out)['days'].values())
    shifts = [classify(day['1234567']) for day in parsed]
    assert [(x['label'], x['start'], x['end']) for x in shifts[:3]] == [
        ('病假', 435, 960), ('病假', 540, 1080), ('病假', 435, 825),
    ]
    assert all(x['kind'] == 'off' for x in shifts[:3])
    assert shifts[3]['kind'] == 'rotation'
    assert shifts[4] == {'kind': 'off', 'label': 'OFF'}


def test_struck_shift_with_replacement_keeps_reason_and_new_transfer_hours():
    strike = InlineFont(strike=True)
    parsed = parse_roster(ztp([['甲', '1234567', 'CM', 'SDMT',
        CellRichText(TextBlock(strike, '07:15-16:00'), '\n离职'),
        CellRichText(TextBlock(strike, '15:15-21:45'), '\n15:00-21:00 TO WTP'),
        '09:00-17:00\nOpen', '07:15-11:15\n0.5AL', '13:15-22:15\n疏散练习',
        '13:15-22:15\n疏散练习SL', 'OFF']]))
    cells = [rows['1234567'] for rows in parsed['days'].values()]
    assert all('SL' not in cell for cell in cells[:2])
    for legacy_suffix in ('', '\nSL'):
        assert classify(cells[0] + legacy_suffix)['label'] == '离职'
        loan = classify(cells[1] + legacy_suffix)
        assert (loan['kind'], loan['start'], loan['end']) == ('excluded', 900, 1260)
    open_shift, half, drill, sick = map(classify, cells[2:6])
    assert all(p['kind'] == 'rotation' and not p['absences'] for p in (open_shift, half, drill))
    assert (open_shift['note'], half['end'], half['note'], drill['note']) == ('Open', 675, '0.5AL', '疏散练习')
    assert sick['label'] == '病假'


def test_ztp_preflight_retains_raw_values_and_checks_only_selected_dates():
    weekly = ztp([
        ['甲', '01234567', 'CM', '', ' 08点半到十七点 ', '08:60-16:00', '08:00-16:000',
         '08:00-25:00', '16:15-00:30', '16:00-24:00', '09:00-18:00 1030-1100 固定出圈'],
        ['乙', '1234568', 'CM', '', '', ' off ', 'TA LEAD', 'CCL', 'MAZE', 'TBD', 'SL'],
    ])
    parsed = parse_any(weekly)
    dates = sorted(parsed['days'])

    assert unrecognized_weekly_shifts(parsed, dates) == [
        {'date': day, 'employee_no': '1234567', 'raw': raw}
        for day, raw in zip(dates[:4], [' 08点半到十七点 ', '08:60-16:00', '08:00-16:000', '08:00-25:00'])
    ]
    assert unrecognized_weekly_shifts(parsed, dates[4:]) == []
