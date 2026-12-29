"""Downloading franchise invoices as CSV, Excel or PDF -- one invoice or many.

CSV and Excel list every item of every invoice (one row per item) with each invoice's
subtotal, GST and total; the PDF has each invoice on its own page(s). Only the final
rate and amount appear -- never the food cost or margin behind them. Written with the
standard library plus openpyxl (already a dependency), so the server needs nothing new."""
from __future__ import annotations

import csv
import io

from app.services.franchise import invoice_sections

KIND_NAMES = {"DISH": "Dish", "GROCERY": "Grocery and utility"}
FORMATS = {"csv": ("text/csv; charset=utf-8", "csv"),
           "xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx"),
           "pdf": ("application/pdf", "pdf")}

_ITEM_HEAD = ["Invoice", "Date", "Outlet", "Location", "Shipment", "Item", "Type", "Qty", "Unit", "Rate", "Amount"]
_INVOICE_HEAD = ["Invoice", "Date", "Outlet", "Location", "Shipment", "Items", "Food", "Lunch", "Utility and groceries", "Subtotal", "GST %", "GST amount",
                 "Total", "Payment", "Paid on"]


def _unit(line: dict) -> str:
    return "kg" if (line.get("kind") or "DISH") == "DISH" else ""


def _type(line: dict) -> str:
    return KIND_NAMES.get(line.get("kind") or "DISH", "Dish")


def _item_row(inv: dict, line: dict) -> list:
    return [inv["invoiceNumber"], inv["invoiceDate"], inv["franchiseName"], inv["location"], inv["shipmentName"],
            line["dishName"], _type(line), line["qtyKg"], _unit(line), line["ratePerKg"], line["amount"]]


def _part(inv: dict, title: str) -> float:
    return next((s["subtotal"] for s in invoice_sections(inv["lines"]) if s["title"] == title), 0)


def _invoice_row(inv: dict) -> list:
    return [inv["invoiceNumber"], inv["invoiceDate"], inv["franchiseName"], inv["location"], inv["shipmentName"],
            len(inv["lines"]), _part(inv, "Food"), _part(inv, "Lunch"), _part(inv, "Utility and groceries"), inv["subtotal"], inv["gstRate"], inv["gstAmount"], inv["total"],
            "Paid" if inv["paymentStatus"] == "PAID" else "Unpaid", inv.get("paidOn") or ""]


def to_csv(invoices: list[dict]) -> bytes:
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(_ITEM_HEAD)
    for inv in invoices:
        base = [inv["invoiceNumber"], inv["invoiceDate"], inv["franchiseName"], inv["location"], inv["shipmentName"]]
        for section in invoice_sections(inv["lines"]):
            for line in section["lines"]:
                w.writerow(_item_row(inv, line))
            w.writerow(base + [f"{section['title']} subtotal", "", "", "", "", section["subtotal"]])
        w.writerow(base + ["Subtotal", "", "", "", "", inv["subtotal"]])
        w.writerow(base + [f"GST {inv['gstRate']:g}%", "", "", "", "", inv["gstAmount"]])
        w.writerow(base + ["Total", "", "", "", "", inv["total"]])
    return ("﻿" + out.getvalue()).encode("utf-8")  # BOM so Excel reads rupee names and accents correctly


def to_xlsx(invoices: list[dict]) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    summary = wb.active
    summary.title = "Invoices"
    items = wb.create_sheet("Items")
    summary.append(_INVOICE_HEAD)
    items.append(_ITEM_HEAD)
    for inv in invoices:
        summary.append(_invoice_row(inv))
        for section in invoice_sections(inv["lines"]):
            for line in section["lines"]:
                items.append(_item_row(inv, line))
    for ws, widths, money_cols in ((summary, [12, 12, 24, 22, 18, 7, 12, 12, 22, 12, 7, 12, 12, 9, 12], (7, 8, 9, 10, 12, 13)),
                                   (items, [12, 12, 24, 22, 18, 30, 20, 9, 6, 11, 12], (10, 11))):
        for cell in ws[1]:
            cell.font = Font(bold=True)
        ws.freeze_panes = "A2"
        for i, width in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(i)].width = width
        for row in ws.iter_rows(min_row=2):
            for col in money_cols:
                row[col - 1].number_format = "#,##0.00"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# --- PDF (hand-written: Helvetica text and ruled lines, A4) ---

_W, _H, _LEFT, _RIGHT = 595, 842, 40, 555
_ROWS_PER_PAGE = 30


def _safe(text) -> str:
    """Latin-1 only (the PDF's built-in font has no rupee sign), with (), \\ escaped."""
    text = str(text).replace("₹", "Rs.")
    text = text.encode("latin-1", "replace").decode("latin-1")
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _money(n) -> str:
    return f"{float(n):,.2f}"


def _qty(line: dict) -> str:
    q = f"{line['qtyKg']:.3f}".rstrip("0").rstrip(".")
    return f"{q} kg" if _unit(line) else q


def _text_width(s: str, size: float, bold: bool) -> float:
    """Approximate width of s in Helvetica (per-character widths, in 1/1000 em)."""
    total = 0
    for ch in s.replace("\\", ""):
        if ch.isdigit():
            total += 556
        elif ch in " .,;:!'|":
            total += 278
        elif ch in "()-":
            total += 333
        elif ch in "ilIjt":
            total += 250
        elif ch in "mwMW":
            total += 830
        elif ch.isupper():
            total += 700
        else:
            total += 560 if bold else 520
    return total * size / 1000


class _Page:
    def __init__(self):
        self.ops: list[str] = []

    def text(self, x, y, s, size=10, bold=False, right=False):
        s = _safe(s)
        if right:
            x -= _text_width(s, size, bold)
        self.ops.append(f"BT /{'F2' if bold else 'F1'} {size} Tf {x:.1f} {y:.1f} Td ({s}) Tj ET")

    def line(self, y, x1=_LEFT, x2=_RIGHT, width=0.5):
        self.ops.append(f"{width} w {x1} {y:.1f} m {x2} {y:.1f} l S")

    def stream(self) -> bytes:
        return "\n".join(self.ops).encode("latin-1", "replace")


def _invoice_pages(inv: dict) -> list[_Page]:
    rows, number = [], 0
    for section in invoice_sections(inv["lines"]):
        rows.append(("heading", section))
        for line in section["lines"]:
            number += 1
            rows.append(("line", (number, line)))
        rows.append(("subtotal", section))
    chunks = [rows[i:i + _ROWS_PER_PAGE] for i in range(0, len(rows), _ROWS_PER_PAGE)] or [[]]
    pages = []
    for n, chunk in enumerate(chunks):
        p = _Page()
        y = _H - 50
        p.text(_LEFT, y, "INVOICE", 18, bold=True)
        p.text(_RIGHT, y, inv["invoiceNumber"], 14, bold=True, right=True)
        y -= 20
        p.text(_LEFT, y, f"Date: {inv['invoiceDate']}")
        p.text(_RIGHT, y, f"Shipment: {inv['shipmentName']}", right=True)
        if inv.get("supplierGstNumber"):
            y -= 14
            p.text(_LEFT, y, f"Our GST number: {inv['supplierGstNumber']}")
        y -= 22
        p.text(_LEFT, y, "Bill to", 9, bold=True)
        y -= 14
        p.text(_LEFT, y, inv["franchiseName"] + (f" - {inv['location']}" if inv["location"] else ""), 11, bold=True)
        for extra in (inv.get("companyName"), f"Owner: {inv['ownerName']}" if inv.get("ownerName") else "",
                      f"Phone: {inv['phone']}" if inv.get("phone") else "",
                      f"GST number: {inv['franchiseGstNumber']}" if inv.get("franchiseGstNumber") else ""):
            if extra:
                y -= 13
                p.text(_LEFT, y, extra)
        y -= 26
        p.line(y + 14, width=1)
        for x, label, right in ((_LEFT, "#", False), (_LEFT + 24, "Item", False), (360, "Qty", True),
                                (450, "Rate", True), (_RIGHT, "Amount", True)):
            p.text(x, y, label, 9, bold=True, right=right)
        y -= 6
        p.line(y)
        for kind, item in chunk:
            y -= 16
            if kind == "heading":
                p.text(_LEFT, y, item["title"], 11, bold=True)
            elif kind == "subtotal":
                p.text(450, y, f"{item['title']} subtotal", 10, bold=True, right=True)
                p.text(_RIGHT, y, _money(item["subtotal"]), 10, bold=True, right=True)
            else:
                i, line = item
                p.text(_LEFT, y, i)
                p.text(_LEFT + 24, y, line["dishName"][:48])
                p.text(360, y, _qty(line), right=True)
                p.text(450, y, _money(line["ratePerKg"]), right=True)
                p.text(_RIGHT, y, _money(line["amount"]), right=True)
        y -= 8
        p.line(y)
        if n == len(chunks) - 1:
            for label, value, bold in (("Subtotal", inv["subtotal"], False),
                                       (f"GST ({inv['gstRate']:g}%)" if inv["gstRate"] else "GST (none)", inv["gstAmount"], False),
                                       ("Total", inv["total"], True)):
                y -= 17
                p.text(450, y, label, 10, bold=bold, right=True)
                p.text(_RIGHT, y, "Rs. " + _money(value), 10, bold=bold, right=True)
            y -= 24
            p.text(_LEFT, y, "Payment: " + ("Paid" + (f" on {inv['paidOn']}" if inv.get("paidOn") else "")
                                             if inv["paymentStatus"] == "PAID" else "Unpaid"), 10)
        p.text(_RIGHT, 28, f"Page {n + 1} of {len(chunks)}", 8, right=True)
        pages.append(p)
    return pages


def to_pdf(invoices: list[dict]) -> bytes:
    pages: list[_Page] = []
    for inv in invoices:
        pages += _invoice_pages(inv)
    if not pages:
        p = _Page()
        p.text(_LEFT, _H - 60, "No invoices to show.", 12)
        pages = [p]
    objects: list[bytes] = []

    def add(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    add(b"<< /Type /Catalog /Pages 2 0 R >>")
    add(b"")  # pages tree, filled in below
    f1 = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    f2 = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")
    kids = []
    for p in pages:
        data = p.stream()
        content = add(b"<< /Length %d >>\nstream\n" % len(data) + data + b"\nendstream")
        page = add(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {_W} {_H}] /Resources << /Font << /F1 {f1} 0 R /F2 {f2} 0 R >> >> "
                   f"/Contents {content} 0 R >>".encode())
        kids.append(f"{page} 0 R")
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>".encode()

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def build(fmt: str, invoices: list[dict]) -> bytes:
    return {"csv": to_csv, "xlsx": to_xlsx, "pdf": to_pdf}[fmt](invoices)
