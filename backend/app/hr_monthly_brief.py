"""Editable, six-topic meeting brief composed from the monthly report aggregates."""
from xml.etree import ElementTree as ET

from app.branding import BRAND_EN
from app.hr_monthly_layouts import EMU, LayoutReport, wrap
from app.hr_monthly_pptx import NS, tag
from app.hr_monthly_report import report_status

INK = "163730"
PAPER = "F5F2E9"
FOREST = "102F29"
TEAL = "226454"
LIGHT = "DCEBE3"
MUTED = "4D625A"
AMBER = "88512D"


def brief_pages(data, notes):
    s = data["summary"]
    people = data["personnel"]
    attendance = data["attendance"]
    training = data["engagement"]
    backlog = data["backlog"]
    opening, closing = (sum(r[key] for r in people) for key in ("opening", "closing"))
    hires, departed = (sum(r[key] for r in people) for key in ("hired", "departed"))
    transfers_in, transfers_out = (sum(r[key] for r in people) for key in ("in", "out"))
    perfect = sum(r["perfect"] or 0 for r in attendance)
    eligible = sum(r["eligible"] for r in attendance)
    new_materials, carried_materials, new_reviews, carried_reviews = (
        sum(r[key] for r in backlog) for key in ("materials_new", "materials_carried", "reviews_new", "reviews_carried"))
    materials, pending = new_materials + carried_materials, new_reviews + carried_reviews
    unverified = sum(r["closing_unverified"] for r in people)
    assigned, done = (sum(r[key] for r in training) for key in ("assigned_tasks", "done_tasks"))
    letters = sum(r["guest_letters"] for r in training)
    coverage = f'{s["recognition_coverage"]:.1f}%' if s["recognition_coverage"] is not None else "—"
    per_employee = f'{s["recognitions_per_employee"]:.2f} 次' if s["recognitions_per_employee"] is not None else "—"
    full_attendance = (f"{perfect} / {eligible} 人" if eligible else "本期无可评人员") if data["period_elapsed"] else "统计期未结束"
    status = report_status(data)
    year, month = data["month"].split("-")
    new_training = assigned - done
    carried_training = sum(r["training_carried"] for r in training)
    pending_training = new_training + carried_training
    backlog_unverified = sum(r["unverified"] for r in backlog) + sum(r["training_unverified"] for r in training)
    tasks = []
    if materials:
        tasks.append(f"联系相关人员补齐 {materials} 条处分材料。")
    if pending:
        tasks.append(f"跟进 {pending} 条审核中的处分。")
    if pending_training:
        tasks.append(f"安排 {pending_training} 项未完成培训的补训。")
    actions = [line.strip() for line in notes.splitlines() if line.strip()] or tasks
    if not actions:
        actions = ["请核对缺少历史状态的待办。" if backlog_unverified else "截至统计日，暂无已确认的未结事项。"]

    return [
        {"layout": "brief-cover", "title": "HR 月报", "subtitle": f"{year} 年 {int(month)} 月",
         "scope": data["scope_name"], "context": f'{status} · 数据截至 {data["data_cutoff"]}'},
        {"layout": "brief-overview", "title": "本月速览",
         "rows": [["人员", f"{'期末' if data['period_elapsed'] else '截至当日'} {closing} 人", f"期初 {opening} 人"],
                  ["认可", f"覆盖率 {coverage}", f"获认可 {s['recognized_people']} 人"],
                  ["跟进", f"{materials + pending} 条处分待跟进", f"另有 {pending_training} 项培训待完成"]],
         "context": "未结事项含前期遗留。"},
        {"layout": "brief-metric", "title": "人员与出勤", "value": str(closing), "caption": "期末在岗人数" if data["period_elapsed"] else "截至当日在岗人数",
         "rows": [["人员变动", f"入职 {hires} · 离职 {departed} · 调入 {transfers_in} · 调出 {transfers_out}"],
                  ["全勤达标", full_attendance],
                  ["免计分", f"LOA {data['loa_count']} · STA {data['sta_count']} · 去重 {data['excluded_count']} 人"]],
         "context": (f"另有 {unverified} 人缺在岗日期证据，待核实。" if unverified else "历史归属优先使用组织快照及有记录的调动。")},
        {"layout": "brief-metric", "title": "认可与宾客反馈", "value": coverage, "caption": "获认可覆盖率",
         "rows": [["获认可人员", f"{s['recognized_people']} / {s['employee_count']} 名计分人员" if s["employee_count"] else "本期无计分人员"],
                  ["人均认可", per_employee],
                  ["宾客来信", f"{letters} 封"]],
         "context": f"确认认可 {s['recognition_count']} 条，纳入指标 {s['scoring_recognition_count']} 条。"},
        {"layout": "brief-overview", "title": "待处理事项",
         "rows": [["待补材料", f"{materials} 条", f"本月 {new_materials} · 前期 {carried_materials}"],
                  ["审核中", f"{pending} 条", f"本月 {new_reviews} · 前期 {carried_reviews}"],
                  ["培训待完成", f"{pending_training} 项", f"本月 {new_training} · 前期 {carried_training}"]],
         "context": (f"另有 {backlog_unverified} 项缺少历史状态证据，待核实。" if backlog_unverified else "处分按工作产生时间分月，培训按应完成月份分月。")},
        {"layout": "brief-actions", "title": "下月安排", "rows": [[line] for line in actions],
         "context": "" if notes.strip() else "按本月待处理事项整理，可在制作页补充具体排期。"},
    ]


def add_text(tree, name, body, x, y, width, height, size, *, color=INK, bold=False):
    node = ET.SubElement(tree, tag("p", "sp"))
    meta = ET.SubElement(node, tag("p", "nvSpPr"))
    ET.SubElement(meta, tag("p", "cNvPr"), {"id": str(len(tree)), "name": name})
    ET.SubElement(meta, tag("p", "cNvSpPr"), txBox="1")
    ET.SubElement(meta, tag("p", "nvPr"))
    properties = ET.SubElement(node, tag("p", "spPr"))
    geometry = ET.SubElement(properties, tag("a", "xfrm"))
    ET.SubElement(geometry, tag("a", "off"), x=str(x * EMU), y=str(y * EMU))
    ET.SubElement(geometry, tag("a", "ext"), cx=str(width * EMU), cy=str(height * EMU))
    ET.SubElement(properties, tag("a", "noFill"))
    text = ET.SubElement(node, tag("p", "txBody"))
    ET.SubElement(text, tag("a", "bodyPr"), wrap="square", lIns="0", tIns="0", rIns="0", bIns="0")
    ET.SubElement(text, tag("a", "lstStyle"))
    for line in str(body).splitlines() or [""]:
        paragraph = ET.SubElement(text, tag("a", "p"))
        run = ET.SubElement(paragraph, tag("a", "r"))
        style = ET.SubElement(run, tag("a", "rPr"), lang="zh-CN", sz=str(100 * size), b=str(int(bold)))
        fill = ET.SubElement(style, tag("a", "solidFill"))
        ET.SubElement(fill, tag("a", "srgbClr"), val=color)
        for kind in ("latin", "ea"):
            ET.SubElement(style, tag("a", kind), typeface="Microsoft YaHei")
        ET.SubElement(run, tag("a", "t")).text = line


def paper_slide(report, page, index, month, footer):
    root, rels = report.add("text", "")
    root.set("showMasterSp", "0")
    for rel in list(rels):
        if not rel.get("Type", "").endswith("/slideLayout"):
            rels.remove(rel)
    common = root.find("p:cSld", NS)
    tree = common.find("p:spTree", NS)
    for item in list(tree)[2:]:
        tree.remove(item)
    dark = page["layout"] in {"brief-cover", "brief-actions"}
    bg = common.find("p:bg", NS)
    if bg is not None:
        common.remove(bg)
    bg = ET.Element(tag("p", "bg"))
    fill = ET.SubElement(ET.SubElement(bg, tag("p", "bgPr")), tag("a", "solidFill"))
    ET.SubElement(fill, tag("a", "srgbClr"), val=FOREST if dark else PAPER)
    common.insert(0, bg)
    primary, secondary = ("FFFFFF", LIGHT) if dark else (INK, MUTED)
    add_text(tree, "month", month, 78, 54, 300, 32, 14, color=secondary, bold=True)
    add_text(tree, "footer", f"{BRAND_EN}   {footer}", 78, 672, 1000, 24, 10, color=secondary)
    add_text(tree, "page", f"{index:02}", 1154, 662, 48, 40, 16, color=secondary)
    if page["layout"] == "brief-cover":
        add_text(tree, "title", page["title"], 75, 170, 1110, 150, 78, color=primary, bold=True)
        add_text(tree, "period", page["subtitle"], 79, 333, 1100, 74, 32, color=secondary)
        add_text(tree, "scope", page["scope"], 79, 457, 1100, 90, 24, color=primary)
        add_text(tree, "status", page["context"], 79, 569, 1100, 34, 17, color=secondary)
        return
    add_text(tree, "title", page["title"], 78, 105, 1120, 90, 45, color=primary, bold=True)
    if page.get("context"):
        add_text(tree, "context", page["context"], 78, 620, 1120, 36, 13, color=secondary)
    if page["layout"] == "brief-overview":
        for row_number, (label, value, detail) in enumerate(page["rows"], 1):
            top = 237 + (row_number - 1) * 111
            add_text(tree, f"label-{row_number}", label, 79, top + 9, 232, 45, 20, color=secondary)
            add_text(tree, f"value-{row_number}", value, 316, top, 488, 63, 31, color=TEAL if row_number < 3 else AMBER, bold=True)
            if detail:
                add_text(tree, f"detail-{row_number}", detail, 826, top + 11, 374, 65, 17, color=secondary)
    elif page["layout"] == "brief-metric":
        value_size = 61 if len(page["value"]) > 5 else 78
        add_text(tree, "key-value", page["value"], 74, 238, 470, 140, value_size, color=TEAL, bold=True)
        add_text(tree, "key-label", page["caption"], 80, 381, 450, 70, 24, color=secondary)
        for row_number, (label, value) in enumerate(page["rows"], 1):
            top = 221 + (row_number - 1) * 115
            add_text(tree, f"label-{row_number}", label, 600, top, 600, 37, 17, color=secondary)
            add_text(tree, f"value-{row_number}", value, 600, top + 37, 604, 64, 22, bold=True)
    else:
        y = 226
        for index, (line,) in enumerate(page["rows"], 1):
            lines = wrap(line, 1090, 25)
            add_text(tree, f"action-{index}", "\n".join(lines), 80, y, 1120, 46 * len(lines), 25, color=primary)
            y += 46 * len(lines) + 13


def build_brief(data, notes, label):
    footer = f'{report_status(data)}   {label}'
    report = LayoutReport("minimal", footer, data["month"])
    for page_number, page in enumerate(brief_pages(data, notes), 1):
        paper_slide(report, page, page_number, data["month"], footer)
    return report.finish()
