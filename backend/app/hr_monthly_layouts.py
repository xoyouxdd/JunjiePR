"""Named layout filling; no business scoring, Office, Node, or network at runtime."""
from collections import Counter
from copy import deepcopy
from io import BytesIO
import hashlib
import json
import math
import unicodedata
import zipfile
import xml.etree.ElementTree as ET

from openpyxl import Workbook
from app.branding import BRAND_EN
from app.hr_monthly_pptx import NS, ROOT, tag, xml, set_text, pack_report
from app.hr_monthly_report import report_status

EMU = 9525
WIDTHS = {4: [110, 530, 230, 282], 5: [80, 350, 350, 160, 212], 7: [75, 265, 140, 155, 155, 155, 207]}


def units(value):
    return sum(1 if unicodedata.east_asian_width(c) in "WF" else .56 for c in str(value))


def wrap(value, width, point=18):
    lines = []
    for paragraph in str(value).split("\n"):
        line = ""
        for char in paragraph:
            if ord(char) < 32 and char != "\t":
                continue
            if line and units(line + char) > width / (point * 4 / 3):
                lines.append(line)
                line = ""
            line += char
        lines.append(line)
    return lines


def chunks(rows, size):
    return [rows[i:i + size] for i in range(0, len(rows), size)]


def chart_rows(categories, series, reverse):
    # Keep the role buckets and colors stable when one bucket is zero.
    if series[0][0] not in {"CM/TR", "LEAD/其他"}:
        series = [(name, values) for name, values in series if any(v not in (None, 0) for v in values)] or series
    if reverse:
        return list(reversed(categories)), [(name, list(reversed(values))) for name, values in series]
    return categories, series


def shape(slide, name):
    for item in slide.findall(".//p:sp", NS):
        node = item.find("p:nvSpPr/p:cNvPr", NS)
        if node is not None and node.get("name") == name:
            return item
    raise ValueError(f"月报模板缺少命名区域：{name}")


def put(slide, name, value):
    if isinstance(slide, dict):
        slide["text"][name] = str(value)
    else:
        set_text(shape(slide, name), str(value))


def paginate(rows, widths):
    pages, page, used = [], [], 0
    for row in rows:
        cells = [wrap(value, width - 28) for value, width in zip(row, widths)]
        # Long fields continue on subsequent rows without truncation or tiny text.
        for segment in range(math.ceil(max(map(len, cells)) / 9)):
            values = ["\n".join(c[segment * 9:(segment + 1) * 9]) for c in cells]
            height = max(48, max(v.count("\n") + 1 for v in values) * 30 + 14)
            if page and used + height > 300:
                pages.append(page)
                page, used = [], 0
            page.append((values, height))
            used += height
    if page:
        pages.append(page)
    return pages


class LayoutReport:
    def __init__(self, theme, footer, month):
        with zipfile.ZipFile(ROOT / f"{theme}.pptx") as source:
            self.parts = {n: source.read(n) for n in source.namelist()}
        self.layouts = json.loads((ROOT / f"{theme}-layouts.json").read_text(encoding="utf8"))["layouts"]
        self.types = ET.fromstring(self.parts["[Content_Types].xml"])
        self.overrides = {r.get("PartName").lstrip("/"): r.get("ContentType") for r in self.types if r.tag == tag("ct", "Override")}
        self.slides, self.media = [], {}
        self.footer, self.month = f"{BRAND_EN} · {footer}", month
        self.section_id = "cover"

    def add(self, layout, title, subtitle="", context="", section=""):
        source = f'ppt/slides/slide{self.layouts[layout]}.xml'
        root = ET.fromstring(self.parts[source])
        rels = ET.fromstring(self.parts[f'ppt/slides/_rels/slide{self.layouts[layout]}.xml.rels'])
        import posixpath
        for rel in list(rels):
            if rel.get("Type", "").endswith("/notesSlide"):
                rels.remove(rel)
            elif rel.get("TargetMode") != "External":
                rel.set("Target", "/" + posixpath.normpath(posixpath.join(posixpath.dirname(source), rel.get("Target"))).lstrip("/"))
        root.find("p:cSld/p:spTree", NS).remove(shape(root, "layout-key"))
        title_width = int(shape(root, "title").find("p:spPr/a:xfrm/a:ext", NS).get("cx")) / EMU
        if layout == "cover":
            put(root, "brand", BRAND_EN)
        chapter = "小组积分" if layout.startswith('group-') else "活动记录" if layout.startswith('photo') else "人员数据" if title.startswith(('PR排名', '优秀员工', '认可发放')) else "数据明细" if layout.startswith('table') else "月度数据" if layout in {'overview', 'trend', 'classification'} else "团队记录"
        for name, value in {"title": "\n".join(wrap(title, title_width, 48 if layout == "cover" else 33)), "subtitle": "\n".join(wrap(subtitle, 1140, 18)), "context": "\n".join(wrap(context, 1140, 11)), "section": section or chapter, "footer": self.footer, "month": self.month, "page": str(len(self.slides) + 1).zfill(2)}.items():
            put(root, name, value)
        self.slides.append((root, rels))
        return root, rels

    def tables(self, headers, rows, title, subtitle="", context=""):
        if not rows:
            return
        widths = WIDTHS[len(headers)]
        if headers[0] == "景点圈" and len(headers) == 7:
            widths = [228, 146, 146, 160, 146, 160, 166]
        if headers[0] == "景点圈" and len(headers) == 5:
            widths = [280, 218, 218, 218, 218]
        if headers[0] == "月份":
            widths = [160, 156, 176, 160, 165, 165, 170]
        if len(headers) == 4:
            widths = [90, 360, 470, 232] if headers[0] == "排名" else [120, 380, 400, 252] if headers[0] == "类别" else [330, 230, 360, 232]
        if headers[-1] == "提名依据":
            widths = [120, 230, 245, 557]
        pages = paginate(rows, widths)
        for index, page in enumerate(pages):
            root, _ = self.add("table" + str(len(headers)), title, subtitle + (f"  {index + 1}/{len(pages)}" if len(pages) > 1 else ""), context)
            self.fill_table(root, headers, page, widths)

    def fill_table(self, root, headers, page, widths):
        table = root.find(".//a:tbl", NS)
        for col, width in zip(table.findall("a:tblGrid/a:gridCol", NS), widths):
            col.set("w", str(width * EMU))
        old = table.findall("a:tr", NS)
        header, prototype = deepcopy(old[0]), deepcopy(old[1])
        for row in old:
            table.remove(row)
        header.set("h", str(46 * EMU))
        for cell, value in zip(header.findall("a:tc", NS), headers):
            set_text(cell, value)
        table.append(header)
        for values, height in page:
            row = deepcopy(prototype)
            row.set("h", str(height * EMU))
            for cell, value in zip(row.findall("a:tc", NS), values):
                set_text(cell, value)
            table.append(row)
        frame = next(f for f in root.findall(".//p:graphicFrame", NS) if f.find(".//a:tbl", NS) is not None)
        frame.find("p:xfrm/a:ext", NS).set("cy", str((46 + sum(h for _, h in page)) * EMU))

    def chart(self, rels, categories, series, fmt="0", reverse=False):
        rel = next(r for r in rels if r.get("Type", "").endswith("/chart"))
        root = ET.fromstring(self.parts[rel.get("Target").lstrip("/")])
        categories, series = chart_rows(categories, series, reverse)
        nodes = root.findall(".//c:ser", NS)
        parent = next(p for p in root.iter() if nodes[0] in list(p))
        for node in nodes[len(series):]:
            parent.remove(node)
        book = Workbook()
        sheet = book.active
        sheet.title = "Chart Data"
        from openpyxl.utils import get_column_letter
        for i, ((name, values), node) in enumerate(zip(series, nodes)):
            tx = node.find("c:tx", NS)
            tx.clear()
            ET.SubElement(tx, tag("c", "v")).text = name
            for kind, refkind, cachekind, vals, col in (("cat", "strRef", "strCache", categories, i * 2 + 1), ("val", "numRef", "numCache", values, i * 2 + 2)):
                holder = node.find(f"c:{kind}", NS)
                holder.clear()
                ref = ET.SubElement(holder, tag("c", refkind))
                letter = get_column_letter(col)
                ET.SubElement(ref, tag("c", "f")).text = f"'Chart Data'!${letter}$2:${letter}${len(categories) + 1}"
                cache = ET.SubElement(ref, tag("c", cachekind))
                if kind == "val":
                    ET.SubElement(cache, tag("c", "formatCode")).text = fmt
                ET.SubElement(cache, tag("c", "ptCount"), val=str(len(vals)))
                sheet.cell(1, col, "类别" if kind == "cat" else name)
                for j, value in enumerate(vals):
                    cell = sheet.cell(j + 2, col, value)
                    if isinstance(value, str):
                        cell.data_type = "s"
                    if value is not None:
                        point = ET.SubElement(cache, tag("c", "pt"), idx=str(j))
                        ET.SubElement(point, tag("c", "v")).text = str(value)
        nums = [v for _, values in series for v in values if v is not None]
        high, low = max([0, *nums]), min([0, *nums])
        span = high - low or 1
        exponent = 10 ** math.floor(math.log10(span / 4))
        step = next(n * exponent for n in (1, 2, 5, 10) if n * exponent >= span / 4)
        if fmt == '0':
            step = max(1, step)
        axis_min, axis_max = math.floor(low / step) * step, math.ceil((high + .1 * span) / step) * step or step
        if '%' in fmt:
            axis_min, axis_max, step = 0, 100, 25
            for element in root.findall('.//c:smooth', NS):
                element.set('val', '0')
        for axis in root.findall(".//c:valAx", NS):
            scaling = axis.find("c:scaling", NS)
            for key, value in (("min", axis_min), ("max", axis_max)):
                element = scaling.find(f"c:{key}", NS)
                if element is None:
                    element = ET.SubElement(scaling, tag("c", key))
                element.set("val", str(value))
            unit = axis.find("c:majorUnit", NS)
            if unit is None:
                unit = ET.SubElement(axis, tag("c", "majorUnit"))
            unit.set("val", str(step))
            axis_format = axis.find('c:numFmt', NS)
            if axis_format is None:
                axis_format = ET.SubElement(axis, tag('c', 'numFmt'))
            decimals = max(0, math.ceil(-math.log10(step)))
            axis_format.set('formatCode', ('0' + ('.' + '0' * decimals if decimals else '')) + ('"%"' if '%' in fmt else ''))
            axis_format.set('sourceLinked', '0')
        for item in root.findall(".//c:dLbls/c:numFmt", NS):
            item.set("formatCode", '0;-0;;' if fmt == '0' else fmt)
            item.set('sourceLinked', '0')
        chart = root.find("c:chart", NS)
        if len(series) == 1 and chart.find("c:legend", NS) is not None:
            chart.remove(chart.find("c:legend", NS))
        elif chart.find('c:legend', NS) is not None:
            legend = chart.find('c:legend', NS)
            old = legend.find('c:txPr', NS)
            if old is not None:
                legend.remove(old)
            text_style = deepcopy(root.find('.//c:catAx/c:txPr', NS))
            for style in text_style.findall('.//a:defRPr', NS):
                style.set('sz', '1800')
            legend.append(text_style)
        blanks = chart.find("c:dispBlanksAs", NS)
        if blanks is None:
            blanks = ET.SubElement(chart, tag("c", "dispBlanksAs"))
        blanks.set("val", "gap")
        i = len(self.slides)
        chart_path, book_path = f"ppt/charts/report{i}.xml", f"ppt/embeddings/report{i}.xlsx"
        root.find("c:externalData", NS).set(tag("r", "id"), "reportData")
        self.parts[chart_path] = xml(root)
        out = BytesIO()
        book.save(out)
        self.parts[book_path] = out.getvalue()
        relations = ET.Element(tag("rel", "Relationships"))
        ET.SubElement(relations, tag("rel", "Relationship"), Id="reportData", Type=NS["r"] + "/package", Target="/" + book_path)
        self.parts[f"ppt/charts/_rels/report{i}.xml.rels"] = xml(relations)
        rel.set("Target", "/" + chart_path)
        self.overrides[chart_path] = "application/vnd.openxmlformats-officedocument.drawingml.chart+xml"
        self.overrides[book_path] = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

    def photo(self, root, rels, photo, index):
        slot = shape(root, f"photo-slot-{index}")
        trans = slot.find("p:spPr/a:xfrm", NS)
        off, ext = trans.find("a:off", NS), trans.find("a:ext", NS)
        x, y, w, h = map(int, (off.get("x"), off.get("y"), ext.get("cx"), ext.get("cy")))
        factor = min(w / photo["width"], h / photo["height"])
        pw, ph = int(photo["width"] * factor), int(photo["height"] * factor)
        key = hashlib.sha256(photo["bytes"]).hexdigest()
        if key not in self.media:
            self.media[key] = f'activity-{len(self.media) + 1}.{photo.get("extension", "png")}'
            path = "ppt/media/" + self.media[key]
            self.parts[path] = photo["bytes"]
            self.overrides[path] = photo.get("content_type", "image/png")
        rid = f"activity{index}"
        ET.SubElement(rels, tag("rel", "Relationship"), Id=rid, Type=NS["r"] + "/image", Target="/ppt/media/" + self.media[key])
        parent = root.find("p:cSld/p:spTree", NS)
        pic = ET.SubElement(parent, tag("p", "pic"))
        nv = ET.SubElement(pic, tag("p", "nvPicPr"))
        ET.SubElement(nv, tag("p", "cNvPr"), id=str(9000 + index), name="活动照片")
        ET.SubElement(nv, tag("p", "cNvPicPr"))
        ET.SubElement(nv, tag("p", "nvPr"))
        fill = ET.SubElement(pic, tag("p", "blipFill"))
        ET.SubElement(fill, tag("a", "blip"), {tag("r", "embed"): rid})
        ET.SubElement(ET.SubElement(fill, tag("a", "stretch")), tag("a", "fillRect"))
        props = ET.SubElement(pic, tag("p", "spPr"))
        trans = ET.SubElement(props, tag("a", "xfrm"))
        ET.SubElement(trans, tag("a", "off"), x=str(x + (w - pw) // 2), y=str(y + (h - ph) // 2))
        ET.SubElement(trans, tag("a", "ext"), cx=str(pw), cy=str(ph))
        ET.SubElement(ET.SubElement(props, tag("a", "prstGeom"), prst="rect"), tag("a", "avLst"))
        parent.remove(slot)

    def finish(self):
        return pack_report(self.parts, self.slides, self.overrides, self.types)


class LayoutPreview(LayoutReport):
    """Collect the same pages, text and data without packing an Office document."""

    def __init__(self, theme, footer, month):
        self.slides = []
        self.section_id = "cover"

    def add(self, layout, title, subtitle="", context="", section=""):
        page = {"layout": layout, "section": self.section_id, "title": title, "subtitle": subtitle,
                "context": context, "text": {}, "photos": []}
        self.slides.append(page)
        return page, page

    def fill_table(self, root, headers, page, widths):
        root["table"] = {"headers": headers, "rows": [row for row, _ in page]}

    def chart(self, rels, categories, series, fmt="0", reverse=False):
        categories, series = chart_rows(categories, series, reverse)
        rels["chart"] = {"categories": categories, "series": series, "percent": "%" in fmt}

    def photo(self, root, rels, photo, index):
        root["photos"].append(photo)

    def finish(self):
        return self.slides


def metric(value, suffix=""):
    return f"{value}{suffix}" if value is not None else "—"


def change(value):
    return f"{value:+d}" if value is not None else "—"


def export_report(data, theme, sections, excellent_ids, notes, birthday, photos, caption, label, *, reasons=None, preview=False):
    status = report_status(data)
    report = (LayoutPreview if preview else LayoutReport)(theme, f"{status}  {label}", data["month"])
    scope, summary = data["scope_name"], data["summary"]
    root, _ = report.add("cover", {"forest": "团队运营月报", "minimal": "团队运营数据简报", "warm": "团队月刊"}[theme], section="")
    put(root, "section", "")
    put(root, "scope", "\n".join(wrap(scope, 535, 24)))
    put(root, "status", f'{status}\n数据截至 {data["data_cutoff"]}')
    if "overview" in sections:
        report.section_id = "overview"
        root, rels = report.add("overview", f'本月确认认可{summary["recognition_count"]}条' if theme == 'forest' else '月度数据概览',
                               f'{scope}  实际加分 {summary["recognition_score"]} · 实际扣分 {summary["deduction_score"]} · 有效处分 {summary["deduction_count"]} 条',
                               f'纳入认可指标 {summary["scoring_recognition_count"]} 条，获认可 {summary["recognized_people"]} 人。LOA {data["loa_count"]} 人，STA {data["sta_count"]} 人，免计分去重 {data["excluded_count"]} 人。')
        put(root, "hero", summary["recognition_count"])
        put(root, "metrics", f'{summary["employee_count"]} 人\n覆盖率 {metric(summary["recognition_coverage"], "%")}\n人均 {metric(summary["recognitions_per_employee"], " 次")}')
        totals = Counter()
        for row in data["recognitions"]:
            totals[row["type"]] += row["count"]
        items = totals.most_common(5)
        if len(totals) > 5:
            items.append(("其他类型", sum(totals.values()) - sum(v for _, v in items)))
        report.chart(rels, [k for k, _ in items] or ["暂无认可"], [("确认认可次数", [v for _, v in items] or [0])], reverse=theme == "minimal")
    if "personnel" in sections:
        report.section_id = "personnel"
        rows = data["personnel"]
        report.tables(["景点圈", "期初", "期末", "入职", "离职", "调入 / 调出", "角色变更"],
                      [[r["name"], r["opening"], r["closing"], r["hired"], r["departed"], f'{r["in"]} / {r["out"]}', r["role_changes"]] for r in rows],
                      "人员结构与变动", scope, "人数按月初前一日和月末在岗口径。归属优先采用封存或有记录的调动，缺历史证据时使用当前资料。")
        report.tables(["景点圈", "CM", "TR", "主管", "其他"],
                      [[r["name"], *[f'{r["opening_roles"].get(role, 0)} → {r["closing_roles"].get(role, 0)}' for role in ("CM", "TR", "主管", "其他")]] for r in rows],
                      "分角色在岗人数", "期初 → 期末", "其他包括管理等角色。人员口径与 PR 计分人数分别统计。")
    if "attendance" in sections:
        report.section_id = "attendance"
        rows = data["attendance"]
        report.tables(["景点圈", "可评全勤", "全勤", "全勤环比", "缺勤", "缺勤环比", "病假"],
                      [[r["name"], r["eligible"], metric(r["perfect"]), change(r["perfect_change"]), r["absence"], change(r["absence_change"]), r["sick"]] for r in rows],
                      "出勤人数与环比", scope, "同圈按人去重。全勤在统计期结束后显示，无可比值以横线显示。")
        report.tables(["景点圈", "LOA", "STA", "免计分去重"],
                      [[r["name"], r["loa"], r["sta"], r["excluded"]] for r in rows], "免计分人数", scope)
    for section, title in (("deductions", "减分"), ("recognitions", "加分")):
        report.section_id = section
        if section == "deductions" and section in sections:
            report.tables(["景点圈", "本月待补", "前期待补", "本月审核", "前期审核"],
                          [[r["name"], r["materials_new"], r["materials_carried"], r["reviews_new"], r["reviews_carried"]] for r in data.get("backlog", [])],
                          "截至统计日的未结处分", scope, "本月和前期遗留分别列示。")
            report.tables(["景点圈", "处分等级", "业务状态", "次数"],
                          [[r["circle"], r["level"], r["status"], r["count"]] for r in data["deduction_breakdown"]],
                          "处分状态与等级", scope, "含待补材料及审核中。沿用声明统计对升级关联记录的去重规则。")
        records = data[section]
        if section not in sections or not records:
            continue
        totals = Counter()
        for row in records:
            totals[row["type"]] += row["count"]
        for page in chunks(totals.most_common(), 6):
            categories = [k for k, _ in page]
            root, rels = report.add("classification", title + "类型分布", "有效记录次数", "分类按记录次数展示，不代表实际计分；景点圈与人员类别见明细。")
            series = [(role, [sum(r["count"] for r in records if r["type"] == c and (r["category"] in {"CM", "TR"}) == cm) for c in categories]) for role, cm in (("CM/TR", True), ("LEAD/其他", False))]
            report.chart(rels, categories, series, reverse=theme == "minimal")
        report.tables(["景点圈", "人员类别", "类型", "次数"], [[r["attraction_name"], r["category"], r["type"], r["count"]] for r in records], title + "分类明细", "有效记录次数")
    if "issuers" in sections:
        report.section_id = "issuers"
        issuers = data['issuers']
        if all(units(r['name']) < 15 for r in issuers):
            for index, page in enumerate(chunks(issuers, 6)):
                _, rels = report.add('issuer-chart', '认可发放排名', scope, '按签卡人身份合并，使用员工档案姓名。')
                report.chart(rels, [f'{index * 6 + i + 1} {r["name"]}' for i, r in enumerate(page)], [('认可发放次数', [r['count'] for r in page])], reverse=True)
        else:
            report.tables(["排名", "签卡人", "发放范围", "次数"], [[i + 1, r["name"], scope, r["count"]] for i, r in enumerate(issuers)], "认可发放排名", "按签卡人归属，不重复累计代录人")
    if "recognition_stats" in sections:
        report.section_id = "recognition_stats"
        circles = data["circles"]
        recognition_rows = ([{"name": "范围合计", **summary}, *circles] if data["attraction_id"] is None else circles)
        report.tables(["景点圈", "确认次数", "纳入次数", "获认可人数", "计分人数", "覆盖率", "人均次数"],
                      [[r["name"], r["recognition_count"], r["scoring_recognition_count"], r["recognized_people"], r["employee_count"],
                        metric(r["recognition_coverage"], "%"), metric(r["recognitions_per_employee"])] for r in recognition_rows],
                      "认可统计", scope, "分圈取同圈计分人员的认可。范围合计亦计入跨圈且仍在范围内的计分人员，同一人只计一次覆盖。")
        report.tables(["景点圈", "月结状态", "封存归属", "当前归属"],
                      [[r["name"], "已月结" if r["closed"] else "草稿", r["snapshot_count"], r["current_count"]] for r in circles],
                      "计分人员归属核对", scope, data["organization_basis"])
        points = data["trend"]
        if any(r["rate"] is not None for r in points):
            _, rels = report.add("trend", "获认可覆盖率趋势", scope, "缺失月份留空。月份后的 * 表示该报告范围未全部月结。")
            report.chart(rels, [r["month"][2:] + ("*" if r["draft"] else "") for r in points], [("覆盖率（%）", [r["rate"] for r in points])], '0.00"%"')
        for circle in circles:
            series = [(p["month"], next((r for r in p["circles"] if r["id"] == circle["id"]), None)) for p in points]
            report.tables(["月份", "覆盖率", "获认可人数", "计分人数", "确认认可", "有效处分", "月结"],
                          [[month, metric(r["recognition_coverage"], "%"), r["recognized_people"], r["employee_count"],
                            r["recognition_count"], r["deduction_count"], "草稿" if r["draft"] else "已月结"] for month, r in series if r],
                          "景点圈月度趋势", circle["name"])
    if "engagement" in sections:
        report.section_id = "engagement"
        report.tables(["景点圈", "应完成人数", "完成人数", "应完成项", "完成项", "宾客来信", "受表扬人数"],
                      [[r["name"], r["training_people"], r["trained_people"], r["assigned_tasks"], r["done_tasks"], r["guest_letters"], r["praised_people"]] for r in data["engagement"]],
                      "培训与宾客反馈", scope, "培训按应完成月份归集，无截止日时按派发月。完成指月末前完成该圈所有当月应完成项。来信按发生圈和认可日期统计。")
        report.tables(["景点圈", "本月待完成", "前期未完成", "历史待核实"],
                      [[r["name"], r["assigned_tasks"] - r["done_tasks"], r["training_carried"], r["training_unverified"]] for r in data["engagement"]],
                      "截至统计日的培训未结项", scope)
    if "groups" in sections:
        report.section_id = "groups"
        rows = data["groups"]
        context = "展示顺序沿用系统规则；月度积分不代表员工综合能力。"
        if theme == "minimal" and all(units(r["name"] + r["attraction_name"]) < 18 for r in rows):
            for index, page in enumerate(chunks(rows, 6)):
                _, rels = report.add("group-chart", "小组分排名", f"{scope}  {index + 1}/{math.ceil(len(rows) / 6)}", context)
                report.chart(rels, [f'{index * 6 + i + 1} {r["name"]} / {r["attraction_name"]} / {r["employee_count"]}人' for i, r in enumerate(page)], [("平均分", [r["average"] for r in page])], "0.00", True)
        elif theme == "warm" and all(units(r["name"]) < 15 and units(r["attraction_name"]) < 14 for r in rows):
            for index, page in enumerate(chunks(rows, 6)):
                root, _ = report.add("group-editorial", "小组积分一览", f"{scope}  {index + 1}/{math.ceil(len(rows) / 6)}", context)
                for i in range(6):
                    r = page[i] if i < len(page) else None
                    values = {"order": str(index * 6 + i + 1).zfill(2), "name": r["name"] + "\n" + r["attraction_name"] if r else "", "score": f'{r["average"]:.2f}' if r else "", "people": str(r["employee_count"]) + "人计分" if r else ""}
                    for key, value in values.items():
                        put(root, f"group-{key}-{i}", value if r else "")
        else:
            report.tables(["顺序", "小组", "景点圈", "人数", "均分"], [[i + 1, r["name"], r["attraction_name"], r["employee_count"], f'{r["average"]:.2f}'] for i, r in enumerate(rows)], "小组分排名", scope, context)
    if "excellent" in sections:
        report.section_id = "excellent"
        reasons = reasons or {}
        selected = [r for group in data["rankings"] for r in group["rows"] if r["employee_id"] in excellent_ids]
        if not reasons and all(units(r['employee_name']) < 17 and units(r['attraction_name']) < 14 for r in selected):
            for page in chunks(selected, 6):
                root, _ = report.add('excellent-editorial', '优秀员工', '本月人工确认名单', '名单由制作者确认，不自动生成获奖事迹。')
                for i in range(6):
                    r = page[i] if i < len(page) else None
                    for key, value in {'category': r['category'] if r else '', 'name': '\n'.join(wrap(r['employee_name'],360,26)) if r else '', 'scope': r['attraction_name'] if r else ''}.items():
                        put(root, f'excellent-{key}-{i}', value)
        else:
            report.tables(["类别", "员工", "景点圈", "提名依据"], [[r["category"], r["employee_name"], r["attraction_name"], reasons.get(r["employee_id"], "排名推荐，由制作者确认")] for r in selected], "优秀员工", "本月人工确认名单")
    if "rankings" in sections:
        report.section_id = "rankings"
        for ranking in data["rankings"]:
            report.tables(["排名", "员工", "工号", "实际加分", "实际扣分", "全勤分", "综合分"], [[r["rank"], r["employee_name"], r["employee_no"], *[f'{r[key]:.2f}' for key in ('recognition_score', 'deduction_score', 'attendance_score', 'total_score')]] for r in ranking["rows"]], "PR排名：" + ranking["category"], ranking["attraction_name"], "沿用当月计分与排序，保留现有同分顺序。")
    for section, content, title in (("notes", notes, "工作与规则说明"), ("birthdays", birthday, "生日祝福")):
        if section in sections and content.strip():
            report.section_id = section
            lines = wrap(content, 1120, 23)
            for index, page in enumerate(chunks(lines, 8)):
                root, _ = report.add("text", title, f"{index + 1}/{math.ceil(len(lines) / 8)}")
                put(root, "body", "\n".join(page))
    if "photos" in sections and photos:
        report.section_id = "photos"
        capacity = 4 if len(photos) > 8 else 2
        for index, page in enumerate(chunks(photos, capacity)):
            layout = "photo1" if len(page) == 1 else "photo2" if len(page) == 2 else "photo4"
            root, rels = report.add(layout, "团队活动", f"{index + 1}/{math.ceil(len(photos) / capacity)}", caption)
            for i, photo in enumerate(page):
                report.photo(root, rels, photo, i)
            if layout == "photo1" and theme != "warm":
                put(root, "photo-side", "\n".join(wrap(caption or "团队活动记录", 275, 23)))
            if not preview:
                parent = root.find("p:cSld/p:spTree", NS)
                for item in list(parent):
                    nv = item.find("p:nvSpPr/p:cNvPr", NS)
                    if nv is not None and nv.get("name", "").startswith("photo-slot-"):
                        parent.remove(item)
    if "closing" in sections:
        report.section_id = "closing"
        root, _ = report.add("closing", "本月报告结束")
        put(root, "closing-scope", "\n".join(wrap(scope, 1120, 30)))
        put(root, "closing-status", status)
    return report.finish()
