"""Turn any report into CSV, Excel or PDF bytes."""
import csv
import io
import re
from xml.sax.saxutils import escape


from .core import BooksError, money

# openpyxl and reportlab are imported where used, so the rest of the app runs without them.


def _clean(text) -> str:
    """Spreadsheet and PDF writers reject control characters."""
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", " ", str(text))


def _safe(text) -> str:
    """Stop spreadsheet programs treating imported text as a formula."""
    text = "" if text is None else _clean(text)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def to_csv(report) -> bytes:
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow([_safe(c["label"]) for c in report["columns"]])
    for r in report["rows"]:
        w.writerow([(f"{r[c['key']] / 100:.2f}" if r.get(c["key"]) is not None else "")
                    if c["type"] == "money" else _safe(r.get(c["key"])) for c in report["columns"]])
    return out.getvalue().encode("utf-8-sig")


def _missing(library):
    return BooksError(f"this download needs the {library} library, which is not installed", 501)


def to_xlsx(report) -> bytes:
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    except ImportError:
        raise _missing("openpyxl")
    wb = Workbook()
    ws = wb.active
    ws.title = report["title"].replace("/", "-")[:31]
    ws.sheet_view.showGridLines = False
    for text, font in ((report["company"], Font(bold=True, size=14)), (report["title"], Font(size=12)),
                       (report["subtitle"], Font(size=9, color="5B6472"))):
        ws.append([_safe(text)])
        ws.cell(ws.max_row, 1).font = font
    ws.append([])
    cols = report["columns"]
    ws.append([_safe(c["label"]) for c in cols])
    header = ws.max_row
    for i, c in enumerate(cols, 1):
        cell = ws.cell(header, i)
        cell.font, cell.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="111827")
        cell.alignment = Alignment(horizontal="right" if c["type"] == "money" else "left")
    for r in report["rows"]:
        ws.append([(r[c["key"]] / 100 if r.get(c["key"]) is not None else None) if c["type"] == "money"
                   else _safe(r.get(c["key"])) for c in cols])
        for i, c in enumerate(cols, 1):
            cell = ws.cell(ws.max_row, i)
            if c["type"] == "money":
                cell.number_format = '$#,##0.00_);($#,##0.00);"-"_)'
            if r["style"]:
                cell.font = Font(bold=True)
            if r["style"] == "total":
                cell.border = Border(top=Side(style="thin"), bottom=Side(style="double"))
    for i, c in enumerate(cols, 1):
        longest = max([len(str(r.get(c["key"]) or "")) for r in report["rows"] if r["style"] != "section"] + [12])
        ws.column_dimensions[ws.cell(header, i).column_letter].width = 16 if c["type"] == "money" else min(longest + 2, 60)
    ws.freeze_panes = ws.cell(header + 1, 1)
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_title_rows = f"{header}:{header}"
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def to_pdf(report) -> bytes:
    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import landscape, letter
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    except ImportError:
        raise _missing("reportlab")
    styles = getSampleStyleSheet()
    cols = report["columns"]
    size = landscape(letter) if len(cols) > 4 else letter
    small = 5.5 if len(cols) > 10 else 8
    cell = styles["BodyText"].clone("cell", fontSize=small, leading=small + 2)
    data = [[_clean(c["label"]) for c in cols]]
    commands = [("FONT", (0, 0), (-1, -1), "Helvetica", small), ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", small),
                ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor("#e8eaef")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 3),
                ("RIGHTPADDING", (0, 0), (-1, -1), 3)]
    for i, c in enumerate(cols):
        if c["type"] == "money":
            commands.append(("ALIGN", (i, 0), (i, -1), "RIGHT"))
    for n, r in enumerate(report["rows"], 1):
        line = []
        for c in cols:
            v = r.get(c["key"])
            if c["type"] == "money":
                line.append(money(v) if v is not None else "")
            else:
                line.append(Paragraph(escape(_clean(v or "")), cell))
        data.append(line)
        if r["style"]:
            commands.append(("FONT", (0, n), (-1, n), "Helvetica-Bold", small))
        if r["style"] == "total":
            commands.append(("LINEABOVE", (0, n), (-1, n), 0.8, colors.black))
        if r["style"] == "section" and not any(r.get(c["key"]) is not None for c in cols[1:]):
            commands.append(("SPAN", (0, n), (-1, n)))
    out = io.BytesIO()
    doc = SimpleDocTemplate(out, pagesize=size, leftMargin=36, rightMargin=36, topMargin=36, bottomMargin=36)
    width = size[0] - 72
    money_cols = sum(c["type"] == "money" for c in cols)
    text_cols = len(cols) - money_cols
    money_w = min(78, width * 0.72 / max(money_cols, 1)) if money_cols else 0
    widths = [money_w if c["type"] == "money" else (width - money_w * money_cols) / max(text_cols, 1) for c in cols]
    table = Table(data, colWidths=widths, repeatRows=1)
    table.setStyle(TableStyle(commands))
    doc.build([Paragraph(escape(_clean(report["company"])), styles["Title"]), Paragraph(escape(_clean(report["title"])), styles["Heading2"]),
               Paragraph(escape(_clean(report["subtitle"])), styles["BodyText"]), Spacer(1, 10), table])
    return out.getvalue()


FORMATS = {"csv": (to_csv, "text/csv"),
           "xlsx": (to_xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
           "pdf": (to_pdf, "application/pdf")}
