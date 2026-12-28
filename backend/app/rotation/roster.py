# -*- coding: utf-8 -*-
"""名单解析：ZTP 周班表或标准模板（工号、姓名、日期、班次、备注），只用 Python 标准库读取 .xlsx。"""
import re
import zipfile
import datetime as dt
import xml.etree.ElementTree as ET
from app.employee_numbers import employee_number_cell

NS = {'m': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
REL = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id'
WEEKDAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat']
SHIFT_RE = re.compile(r'^\s*(\d{1,2}:\d{2})\s*[-–—－]\s*(\d{1,2}:\d{2})(.*)$', re.S)
SICK_LEAVE_RE = re.compile(r'(?<![A-Z])SL(?![A-Z])|病假', re.I)
TRAINING_NAME_NOTE = re.compile(r'新人(?:评估|复训)')
TIME_RANGE = re.compile(r'(?<!\d)([01]?\d|2[0-3]):?([0-5]\d)\s*[-–—－]\s*'
                        r'([01]?\d|2[0-3]|24(?=:?00)):?([0-5]\d)(?!\d)')
WTP_TRANSFER = re.compile(TIME_RANGE.pattern + r'\s+TO\s+WTP\b', re.I)
TRAINING = re.compile(r'Talent\s+Pool|Trainer\s+Fundamental@DU', re.I)
KAPA = re.compile(r'\bkapa\b', re.I)
OTHER_AWAY_WORK = re.compile(r'电子轮岗测试|' + KAPA.pattern, re.I)
NAME_NOTE_SEPARATORS = ' \t\r\n　-—_·•:：,，;；/、()（）[]【】{}'

# 注释中出现这些词：当天不进入轮岗，单独列出
EXCLUDE_WORDS = ['OJT', 'ZPD', '考试', 'AP M&G', 'summer break', '不轮岗']
# 周表整格标记：休假、借调、培训或尚未排班。
WEEKLY_NON_SHIFT_MARKERS = frozenset(word.casefold() for word in (
    'OFF', 'AL', 'ML', 'LOA', 'NA', 'TA LEAD', 'WTP', 'SDMT', 'SL', 'PH',
    'MAZE', 'CCL', 'TBD', 'Open', '离职', '病假', '放休', '轮休', '休假', '休息', '不在本区', *EXCLUDE_WORDS,
))


def weekly_shift_match(value):
    match = SHIFT_RE.match(value)
    if not match or re.match(r'[\d:]', match.group(3)):
        return None
    sh, sm = map(int, match.group(1).split(':'))
    eh, em = map(int, match.group(2).split(':'))
    if sh < 24 and sm < 60 and em < 60 and (eh < 24 or (eh, em) == (24, 0)):
        return match
    return None


def unrecognized_weekly_shifts(parsed, dates):
    if parsed.get('source_format') != 'ztp':
        return []
    errors = []
    for day in dates:
        for pid, raw in sorted(parsed['days'][day].items()):
            value = raw.strip()
            marker = ' '.join(value.split()).casefold()
            if marker and marker not in WEEKLY_NON_SHIFT_MARKERS and not weekly_shift_match(value):
                errors.append({'date': day, 'employee_no': pid, 'raw': raw})
    return errors


def _col_index(ref):
    letters = re.match(r'[A-Z]+', ref).group(0)
    n = 0
    for ch in letters:
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def _text(node):
    return ''.join(t.text or '' for t in node.iter('{%s}t' % NS['m']))


def _strike_enabled(strike):
    return strike is not None and strike.get('val', '1').lower() not in ('0', 'false', 'off')


def _strike_styles(z):
    if 'xl/styles.xml' not in z.namelist():
        return set()
    root = ET.fromstring(z.read('xl/styles.xml'))
    fonts = {str(i) for i, font in enumerate(root.findall('m:fonts/m:font', NS))
             if _strike_enabled(font.find('m:strike', NS))}
    return {str(i) for i, style in enumerate(root.findall('m:cellXfs/m:xf', NS))
            if style.get('fontId', '0') in fonts}


def _strike_implies_sick(shift):
    note = shift.group(3)
    return not (SICK_LEAVE_RE.search(note) or '离职' in note or WTP_TRANSFER.search(note))


def _rich_shift_text(node):
    value = _text(node)
    match = weekly_shift_match(value)
    if not match or not _strike_implies_sick(match):
        return value
    times = (match.span(1), match.span(2))
    offset = 0
    for run in node.findall('m:r', NS):
        end = offset + len(_text(run))
        # The separator may have different formatting from the two times.
        overlaps_time = any(offset < stop and end > start for start, stop in times)
        if overlaps_time and not _strike_enabled(run.find('m:rPr/m:strike', NS)):
            return value
        if end >= match.end(2):
            return value + '\nSL'
        offset = end
    return value


def read_xlsx(path_or_file):
    """返回 {sheet_name: [[cell,...], ...]}，数值保持 float，字符串保持 str。"""
    z = zipfile.ZipFile(path_or_file)
    strike_styles = _strike_styles(z)
    shared = []
    if 'xl/sharedStrings.xml' in z.namelist():
        root = ET.fromstring(z.read('xl/sharedStrings.xml'))
        shared = [_rich_shift_text(si) for si in root.findall('m:si', NS)]
    wb = ET.fromstring(z.read('xl/workbook.xml'))
    rels = ET.fromstring(z.read('xl/_rels/workbook.xml.rels'))
    target = {r.get('Id'): r.get('Target') for r in rels}
    out = {}
    for sh in wb.find('m:sheets', NS):
        t = target[sh.get(REL)]
        t = t.lstrip('/')
        if not t.startswith('xl/'):
            t = 'xl/' + t
        root = ET.fromstring(z.read(t))
        rows = []
        for row in root.iter('{%s}row' % NS['m']):
            r = int(row.get('r')) - 1
            while len(rows) <= r:
                rows.append([])
            cells = rows[r]
            for c in row.findall('m:c', NS):
                ci = _col_index(c.get('r'))
                typ = c.get('t')
                v = c.find('m:v', NS)
                if typ == 's' and v is not None:
                    val = shared[int(v.text)]
                elif typ == 'inlineStr':
                    inline = c.find('m:is', NS)
                    val = _rich_shift_text(inline) if inline is not None else ''
                elif v is None:
                    val = None
                elif typ in ('str', 'e'):
                    val = v.text
                elif typ == 'b':
                    val = v.text == '1'
                else:
                    try:
                        val = float(v.text)
                    except (TypeError, ValueError):
                        val = v.text
                if c.get('s', '0') in strike_styles and isinstance(val, str):
                    shift = weekly_shift_match(val)
                    if shift and _strike_implies_sick(shift):
                        val += '\nSL'
                while len(cells) <= ci:
                    cells.append(None)
                cells[ci] = val
        out[sh.get('name')] = rows
    return out


def serial_to_date(x):
    return dt.date(1899, 12, 30) + dt.timedelta(days=int(x))


def hm(s):
    h, m = s.split(':')
    return int(h) * 60 + int(m)


def fmt(m):
    m = int(round(m))
    return '%02d:%02d' % ((m // 60) % 24, m % 60)


def shift_end(start, end_time):
    """用上班所在日期和下班钟点还原工作日分钟数，支持次日起班再跨夜。"""
    end = (start // 1440) * 1440 + end_time
    return end + 1440 if end <= start else end


def _interval(match):
    sh, sm, eh, em = map(int, match.groups())
    start, end = 60 * sh + sm, 60 * eh + em
    return start, end if end > start else end + 1440


def _shift_interval(match, start, end):
    begin, finish = _interval(match)
    if end > 1440 and begin < start and finish <= end - 1440:
        return begin + 1440, finish + 1440
    return begin, finish


def kapa_periods(absence):
    """Read the KAPA time from the saved shift reasons, including existing live days."""
    start, end = absence['start'], absence['end']
    for line in (absence.get('label') or '').splitlines():
        if KAPA.search(line):
            ranges = list(TIME_RANGE.finditer(line))
            if not ranges:
                yield start, end
            for match in ranges:
                begin, finish = _shift_interval(match, start, end)
                if begin < end and start < finish:
                    yield max(begin, start), min(finish, end)


def _shift_absences(note, start, end):
    if not note:
        return []
    lines = [line.strip() for line in note.splitlines() if line.strip()]
    reasons = [line for line in lines if not re.fullmatch(r'Open(?:\s+TR)?|0\.5\s*AL', line, re.I)]
    label = '\n'.join(reasons)
    ranges = list(TIME_RANGE.finditer(label))
    activities = [line for line in reasons if TRAINING.search(line) or OTHER_AWAY_WORK.search(line)]
    # A full-shift activity and a timed activity in the same cell are one
    # continuous absence. Returning manually consumes that absence once.
    untimed = [line for line in activities if not TIME_RANGE.search(line)]
    timed = [_shift_interval(match, start, end) for match in ranges]
    periods = [(start, end)] if untimed else timed
    reason = label if activities else TIME_RANGE.sub('', label).strip() or '固定暂离'
    absences = []
    for begin, finish in periods:
        absence = dict(start=begin, end=finish, label=reason)
        if activities:
            absence['direct'] = True
        if untimed and not any(TRAINING.search(line) for line in untimed):
            # The work shift bounds availability. Only a written activity end is a return deadline.
            absence['returnAt'] = max((stop for _, stop in timed), default=None)
        absences.append(absence)
    return absences


def classify(cell):
    """把一个单元格解释为当天安排。"""
    s = '' if cell is None else str(cell).strip()
    if not s:
        return {'kind': 'off', 'label': ''}
    m = SHIFT_RE.match(s)
    if not m:
        return {'kind': 'off', 'label': '病假' if SICK_LEAVE_RE.search(s) else s.replace('\n', ' ')}
    start, end = hm(m.group(1)), hm(m.group(2))
    if end <= start:
        end += 1440
    note = m.group(3).strip()
    # Previously imported struck shifts may already contain a synthesized SL.
    if '离职' in note:
        return dict(kind='excluded', label='离职', start=start, end=end)
    transfer = WTP_TRANSFER.search(note)
    if transfer:
        start, end = _interval(transfer)
        return dict(kind='excluded', label=f'TO WTP 借调 {fmt(start)}–{fmt(end)}', start=start, end=end)
    if SICK_LEAVE_RE.search(note):
        return {'kind': 'off', 'label': '病假', 'start': start, 'end': end}
    info = {'start': start, 'end': end, 'note': note, 'tags': [], 'absences': []}
    low = note.lower()
    if note.startswith('(s)') or note.startswith('(m)'):
        info.update(kind='off', label='SDMT ' + fmt(start) + '-' + fmt(end))
        return info
    if '放休' in note:
        info.update(kind='off', label='放休')
        return info
    for w in EXCLUDE_WORDS:
        if w.lower() in low:
            info.update(kind='excluded', label=note)
            return info
    if '嚎叫节' in note:
        info['tags'].append('嚎叫节')
    info['absences'] = _shift_absences(note, start, end)
    info['kind'] = 'rotation'
    return info


def parse_roster(path_or_file):
    """读取 ZTP 周班表并保留上传预检所需的班次原文。"""
    sheets = read_xlsx(path_or_file)
    rows = None
    for name, rs in sheets.items():
        if any(r and 'Name' in [str(x).strip() for x in r if x is not None] for r in rs[:20]):
            rows = rs
            break
    if rows is None:
        raise ValueError('没有找到包含 Name 列的工作表')
    hdr_i = next(i for i, r in enumerate(rows)
                 if r and 'Name' in [str(x).strip() for x in r if x is not None])
    H = [None if x is None else str(x).strip() for x in rows[hdr_i]]
    col = {name: H.index(name) for name in ('Name', 'ID') if name in H}
    if 'Name' not in col or 'ID' not in col:
        raise ValueError('表头缺少 Name 或 ID 列')
    c_type = next((i for i, header in enumerate(H) if header and header.casefold() == 'type'), None)
    c_mark = H.index('Mark') if 'Mark' in H else None
    date_row = rows[hdr_i - 1] if hdr_i > 0 else []
    # 找到所有 Sun 开头的连续 7 列
    blocks = []
    for j, x in enumerate(H):
        if x == 'Sun' and H[j:j + 7] == WEEKDAYS:
            first = None
            for k in range(7):
                v = date_row[j + k] if j + k < len(date_row) else None
                if isinstance(v, float) and 30000 < v < 80000:
                    first = serial_to_date(v) - dt.timedelta(days=k)
                    break
            if first is None:
                continue
            blocks.append((j, first))
    if not blocks:
        raise ValueError('没有找到带日期的 Sun–Sat 班次列')
    hours = {}
    for back in (2, 3):
        if hdr_i - back < 0:
            continue
        hr = rows[hdr_i - back]
        for j, first in blocks:
            for k in range(7):
                v = hr[j + k] if j + k < len(hr) else None
                m = re.match(r'^\s*(\d{2})(\d{2})\s*-\s*(\d{2})(\d{2})', str(v or ''))
                if m:
                    d = (first + dt.timedelta(days=k)).isoformat()
                    hours.setdefault(d, {'open': '%s:%s' % m.group(1, 2), 'close': '%s:%s' % m.group(3, 4)})
    people, days, source_numbers = {}, {}, {}
    for r in rows[hdr_i + 1:]:
        if not r or len(r) <= col['ID']:
            continue
        name, pid = r[col['Name']], r[col['ID']]
        if not name or pid is None:
            continue
        source_number = str(int(pid)) if isinstance(pid, float) and pid.is_integer() else str(pid).strip()
        pid = employee_number_cell(pid)
        if pid in source_numbers and source_numbers[pid] != source_number:
            raise ValueError('班表员工号重复（七位与前导0写法混用）：%s' % pid)
        source_numbers[pid] = source_number
        people[pid] = {
            'pid': pid,
            'name': str(name).strip(),
            'type': (str(r[c_type]).strip() if c_type is not None and c_type < len(r) and r[c_type] else ''),
            'mark': (str(r[c_mark]).replace('\n', ' ').strip() if c_mark is not None and c_mark < len(r) and r[c_mark] else ''),
        }
        for j, first in blocks:
            for k in range(7):
                d = (first + dt.timedelta(days=k)).isoformat()
                v = r[j + k] if j + k < len(r) else None
                days.setdefault(d, {})[pid] = '' if v is None else str(v)
    return {'people': people, 'days': days, 'hours': hours, 'source_format': 'ztp'}


# ---------------------------------------------------------------- 标准模板与自动识别

TEMPLATE_HEADERS = ('工号', '姓名', '日期', '班次', '备注')


def _template_date(value):
    if isinstance(value, float) and 30000 < value < 80000:
        return serial_to_date(value).isoformat()
    text = str(value or '').strip().replace('/', '-').replace('.', '-')
    try:
        return dt.date.fromisoformat(text[:10]).isoformat()
    except ValueError:
        parts = text.split('-')
        if len(parts) == 3 and all(p.isdigit() for p in parts):
            return dt.date(int(parts[0]), int(parts[1]), int(parts[2])).isoformat()
    raise ValueError('日期格式无法识别：%s' % value)


def name_and_remark(value, registered_name=None):
    """Split a roster-only annotation without changing the matched person's name."""
    if registered_name and registered_name in value:
        before, _, after = value.partition(registered_name)
        notes = (part.strip(NAME_NOTE_SEPARATORS) for part in (before, after))
        return registered_name, '\n'.join(part for part in notes if part)
    notes = TRAINING_NAME_NOTE.findall(value)
    if not notes:
        return value, ''
    name = TRAINING_NAME_NOTE.sub('', value).strip(NAME_NOTE_SEPARATORS)
    return name, '\n'.join(dict.fromkeys(notes))


def parse_template(sheets):
    """标准模板：一行一人一天，列为 工号、姓名、日期、班次、备注。"""
    for rows in sheets.values():
        for hdr_i, r in enumerate(rows[:10]):
            H = [None if x is None else str(x).strip() for x in (r or [])]
            if all(h in H for h in TEMPLATE_HEADERS[:4]):
                col = {h: H.index(h) for h in TEMPLATE_HEADERS if h in H}
                people, days, source_numbers = {}, {}, {}
                names_by_day, name_remarks = {}, {}
                for r2 in rows[hdr_i + 1:]:
                    if not r2:
                        continue
                    get = (lambda h: r2[col[h]] if h in col and col[h] < len(r2) else None)
                    pid, name = get('工号'), get('姓名')
                    if pid is None or not name:
                        continue
                    source_number = str(int(pid)) if isinstance(pid, float) and pid.is_integer() else str(pid).strip()
                    pid = employee_number_cell(pid)
                    d = _template_date(get('日期'))
                    cell = str(get('班次') or '').strip()
                    note = str(get('备注') or '').strip()
                    name_remark = note if TRAINING_NAME_NOTE.fullmatch(note) else ''
                    if note and not name_remark:
                        cell = (cell + '\n' + note).strip()
                    key = (d, pid)
                    if key in source_numbers and source_numbers[key] != source_number:
                        raise ValueError('同日员工号重复（七位与前导0写法混用）：%s' % pid)
                    source_numbers[key] = source_number
                    name = str(name).strip()
                    people[pid] = {'pid': pid, 'name': name, 'type': '', 'mark': ''}
                    days.setdefault(d, {})[pid] = cell
                    names_by_day.setdefault(d, {})[pid] = name
                    name_remarks.setdefault(d, {})[pid] = name_remark
                if not days:
                    raise ValueError('模板里没有任何人员数据')
                return {'people': people, 'days': days, 'hours': {},
                        'names_by_day': names_by_day, 'name_remarks': name_remarks}
    return None


def parse_any(path_or_file):
    """自动识别 ZTP 周班表或标准模板。"""
    sheets = read_xlsx(path_or_file)
    result = parse_template(sheets)
    if result is not None:
        return result
    if hasattr(path_or_file, 'seek'):
        path_or_file.seek(0)
    return parse_roster(path_or_file)
