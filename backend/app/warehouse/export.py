"""Per-site inventory snapshots and a combined workbook for authorized sites."""
from collections import defaultdict
from io import BytesIO

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.drawing.image import Image
from openpyxl.styles import Font
from sqlalchemy.orm import Session

from app.excel_export_utils import style_sheet
from app.warehouse.models import WarehouseBalance, WarehouseIssue, WarehouseIssueLine, WarehouseItem, WarehousePhoto, WarehousePosition
from app.warehouse.photo_tasks import open_photo_tasks
from app.warehouse.scope import warehouse_name, WAREHOUSES, current, using
from app.warehouse.schemas import EXCEL_ITEM_COLUMNS


def _append(sheet, values):
    sheet.append([ILLEGAL_CHARACTERS_RE.sub("", value) if isinstance(value, str) else value for value in values])


def _style_sheet(sheet):
    # Write names starting with '=' and similar user data as literal strings.
    for row in sheet.iter_rows():
        for cell in row:
            if isinstance(cell.value, str):
                cell.data_type = "s"
    style_sheet(sheet, landscape=True)


def _inventory_sheet(db: Session, snapshot_time: str, sheet) -> dict[int, int]:
    # Read all quantities and their associated photos from the same SQLite snapshot.
    with db.begin_nested():
        items = db.query(WarehouseItem).order_by(WarehouseItem.name, WarehouseItem.spec, WarehouseItem.id).all()
        counts = {(row.item_id, row.position_id): row.quantity for row in db.query(WarehouseBalance)}
        issues = set(db.query(WarehouseIssueLine.item_id, WarehouseIssueLine.position_id)
                     .join(WarehouseIssue).filter(WarehouseIssue.status != "closed").distinct().all())
        pending_photos = {task.position_id for task in open_photo_tasks(db)}
        positions = db.query(WarehousePosition, WarehousePhoto, WarehousePhoto.content).outerjoin(
            WarehousePhoto, WarehousePhoto.id == WarehousePosition.latest_photo_id,
        ).order_by(WarehousePosition.shelf, WarehousePosition.level.desc()).all()

    by_position = defaultdict(list)
    positions_by_item = defaultdict(set)
    for item_id, position_id in counts.keys() | issues:
        positions_by_item[item_id].add(position_id)
    unplaced = []
    for item in items:
        item_positions = positions_by_item[item.id]
        if not item_positions:
            unplaced.append(item)
        for position_id in item_positions:
            key = (item.id, position_id)
            status = "待核对" if key in issues else "已停用" if not item.active else None
            by_position[position_id].append((item.name, counts.get(key, 0), item.unit, status))

    _append(sheet, (*EXCEL_ITEM_COLUMNS, "账面数量", "单位", "库存备注", "货位现场照", "照片说明"))
    image_heights = {}
    for position, photo, content in positions:
        inventory = by_position[position.id]
        first_row = sheet.max_row + 1
        note = "暂无现场照片"
        if photo is not None:
            moment = photo.captured_at.strftime("%Y-%m-%d %H:%M:%S")
            note = f"{photo.owner_name}\n{moment}"
        if position.id in pending_photos:
            note += "\n待补最新现场照"
            if photo is not None and position.updated_at and position.latest_photo_set_at and position.updated_at > position.latest_photo_set_at:
                note += "\n拍照后库存有变动"
        elif photo is not None and position.latest_photo_version != position.version:
            note += "\n拍照后库存有变动"
        for index, (name, quantity, unit, status) in enumerate(inventory or [(None, None, None, "无库存记录")]):
            _append(sheet, (name, position.label, quantity, unit, status, None, note if index == 0 else None))
        if photo is not None:
            image = Image(BytesIO(content))
            scale = min(250 / image.width, 190 / image.height, 1)
            image.width, image.height = round(image.width * scale), round(image.height * scale)
            sheet.add_image(image, f"F{first_row}")
            image_heights[first_row] = image.height * 0.75 + 6
    for item in unplaced:
        _append(sheet, (item.name, "未分配货位", 0, item.unit, "已停用" if not item.active else None))

    _style_sheet(sheet)
    sheet.auto_filter.ref = None  # Keep each photo with the following rows for its location.
    sheet.column_dimensions["F"].width = 39
    sheet.column_dimensions["G"].width = max(25, sheet.column_dimensions["G"].width)
    for row, height in image_heights.items():
        sheet.row_dimensions[row].height = max(sheet.row_dimensions[row].height, height)
    sheet.append([])
    sheet.merge_cells(start_row=sheet.max_row + 1, start_column=1, end_row=sheet.max_row + 1, end_column=7)
    footer = sheet.cell(sheet.max_row, 1, f"{warehouse_name(db, current(db))} · 库存快照时间（北京时间）  {snapshot_time}")
    footer.font = Font(name="Microsoft YaHei", color="52647B")
    totals = defaultdict(int)
    for (item_id, _), quantity in counts.items():
        totals[item_id] += quantity
    return totals


def _output(book: Workbook) -> BytesIO:
    output = BytesIO()
    book.save(output)
    output.seek(0)
    return output


def inventory_workbook(db: Session, snapshot_time: str) -> BytesIO:
    book = Workbook()
    book.active.title = "库存现场表"
    _inventory_sheet(db, snapshot_time, book.active)
    return _output(book)


def combined_workbook(db: Session, snapshot_time: str, codes) -> BytesIO:
    """Codes are selected by the route from the operator's current manager assignments."""
    from app.warehouse.transfers import WarehouseTransfer

    codes = tuple(dict.fromkeys(codes))
    if not codes or not set(codes).issubset(WAREHOUSES):
        raise ValueError("Missing or unknown authorized warehouses")
    book = Workbook()
    summary = book.active
    summary.title = "库存汇总"
    _append(summary, ("物资名称", "单位", *(warehouse_name(db, code) for code in codes), "在库合计", "调出在途", "含在途合计"))
    with db.begin_nested():
        totals = []
        for code in codes:
            with using(db, code):
                totals.append(_inventory_sheet(db, snapshot_time, book.create_sheet(warehouse_name(db, code))))
        transit = book.create_sheet("在途物资")
        _append(transit, ("调拨单", "调出仓", "调入仓", "物资名称", "单位", "剩余数量", "状态", "调出时间"))
        pending = defaultdict(int)
        labels = {"transit": "在途", "difference": "差异待核对", "returning": "退回中"}
        transfers = db.query(WarehouseTransfer).filter(
            WarehouseTransfer.remaining > 0,
            WarehouseTransfer.source.in_(codes) | WarehouseTransfer.target.in_(codes),
        ).order_by(WarehouseTransfer.id)
        for row in transfers:
            # Only the source owns pending units until receipt. Never count both sides.
            if row.source in codes:
                pending[row.item_id] += row.remaining
            _append(transit, (row.id, warehouse_name(db, row.source), warehouse_name(db, row.target), row.name,
                              row.unit, row.remaining, labels.get(row.status, row.status), row.created_at))
        for item in db.query(WarehouseItem).order_by(WarehouseItem.name, WarehouseItem.id):
            amounts = [site.get(item.id, 0) for site in totals]
            total = sum(amounts)
            _append(summary, (item.name, item.unit, *amounts, total, pending[item.id], total + pending[item.id]))
    for sheet in (summary, transit):
        _style_sheet(sheet)
    return _output(book)
