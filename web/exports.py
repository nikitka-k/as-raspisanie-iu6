from io import BytesIO
from xml.sax.saxutils import escape

from django.conf import settings
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Table, TableStyle


def workbook(title, headers, rows):
    wb = Workbook()
    sheet = wb.active
    sheet.title = "Расписание"
    sheet.append([title])
    sheet.merge_cells(start_row=1, end_row=1, start_column=1, end_column=len(headers))
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
    sheet.freeze_panes = "B3"
    for cells in sheet.iter_rows():
        for cell in cells:
            if isinstance(cell.value, str):
                cell.data_type = "s"
            cell.alignment = Alignment(wrap_text=True, vertical="top")
            if cell.row <= 2:
                cell.font = Font(color="FFFFFF", bold=True)
                cell.fill = PatternFill("solid", fgColor="233C53")
    for index in range(1, len(headers) + 1):
        sheet.column_dimensions[get_column_letter(index)].width = 23 if index == 1 else 34
    for index, row in enumerate(rows, start=3):
        lines = max((value.count("\n") + 1 for value in row), default=1)
        sheet.row_dimensions[index].height = min(400, max(35, 17 * lines))
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def pdf(title, headers, rows):
    font = "ScheduleUnicode"
    if font not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(font, settings.PDF_FONT))
    size = landscape(A4)
    out = BytesIO()
    doc = SimpleDocTemplate(out, pagesize=size, leftMargin=25, rightMargin=25, topMargin=25, bottomMargin=25)
    normal = ParagraphStyle("cell", fontName=font, fontSize=8, leading=10, splitLongWords=True)
    heading = ParagraphStyle("heading", parent=normal, textColor=colors.white)
    title_style = ParagraphStyle("title", parent=normal, fontSize=15, leading=19, spaceAfter=12)

    def paragraph(value, style):
        return Paragraph(escape(value).replace("\n", "<br/>"), style)

    data = [[paragraph(value, heading) for value in headers]]
    data.extend([[paragraph(value, normal) for value in row] for row in rows])
    first_width = 65
    width = (size[0] - 50 - first_width) / (len(headers) - 1)
    table = Table(data, colWidths=[first_width] + [width] * (len(headers) - 1), repeatRows=1, splitInRow=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#233c53")),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#c0cbd1")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    doc.build([paragraph(title, title_style), table])
    return out.getvalue()


def calendar(entries, version_id, start_date, end_date, parity_anchor):
    """Form a calendar with explicit dates and a Monday that starts an even week."""
    from datetime import UTC, date, datetime, timedelta
    from zoneinfo import ZoneInfo

    def literal(value):
        return (value.replace("\\", "\\\\").replace("\r\n", "\n")
                .replace("\r", "\n").replace("\n", "\\n")
                .replace(",", "\\,").replace(";", "\\;"))

    def fold(line):
        sections = []
        current = b""
        for char in line:
            part = char.encode("utf-8")
            if len(current) + len(part) > 75:
                sections.append(current)
                current = b" "
            current += part
        sections.append(current)
        return b"\r\n".join(sections)

    def utc(value):
        return value.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")

    stamp = utc(datetime.now(UTC))
    zone = ZoneInfo("Europe/Moscow")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//AS Schedule//Schedule 1.0//RU",
             "CALSCALE:GREGORIAN", "METHOD:PUBLISH"]
    day = start_date
    while day <= end_date:
        week = "even" if (day - parity_anchor).days // 7 % 2 == 0 else "odd"
        for event in entries:
            if event["day"] != day.weekday() or event["weeks"] not in ("every", week):
                continue
            if event.get("block_start"):
                begin_block = date.fromisoformat(event["block_start"])
                if not 0 <= (day - begin_block).days < 56:
                    continue
            if event.get("period_start") and day < date.fromisoformat(event["period_start"]):
                continue
            if event.get("period_end") and day > date.fromisoformat(event["period_end"]):
                continue
            begin, end = (datetime.fromisoformat(f"{day}T{value}").replace(tzinfo=zone)
                          for value in event["times"])
            lines.extend([
                "BEGIN:VEVENT", f'UID:{version_id}-{event["id"]}-{day}@as-raspisanie.local', f"DTSTAMP:{stamp}",
                f"DTSTART:{utc(begin)}", f"DTEND:{utc(end)}", f'SUMMARY:{literal(event["subject"])}',
                f'LOCATION:{literal(event["room"])}',
                f'DESCRIPTION:{literal(event["kind"] + " · " + event["details"])}', "END:VEVENT",
            ])
        day += timedelta(days=1)
    lines.append("END:VCALENDAR")
    return b"\r\n".join(fold(line) for line in lines) + b"\r\n"
