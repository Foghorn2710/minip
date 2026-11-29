"""ReportLab A4 PDF for the free-form invoice builder in the Invoices tab."""

from datetime import date
import io

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

ORANGE = HexColor("#ff4f1f")
INK = HexColor("#14141a")
MUTED = HexColor("#6b6b76")
LINE = HexColor("#e5e5ec")
TINT = HexColor("#ffe8de")

CURRENCIES = ("INR", "USD", "EUR", "GBP")


def _s(v, n):
    return str(v if v is not None else "")[:n]


def _num(v, lo, hi):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return 0.0
    if x != x:  # NaN
        return 0.0
    return min(hi, max(lo, x))


def clean_invoice(raw: dict) -> dict:
    raw = raw if isinstance(raw, dict) else {}

    def party(p):
        p = p if isinstance(p, dict) else {}
        return {"name": _s(p.get("name"), 120), "email": _s(p.get("email"), 120), "addr": _s(p.get("addr"), 400)}

    items = []
    for it in (raw.get("items") if isinstance(raw.get("items"), list) else [])[:200]:
        it = it if isinstance(it, dict) else {}
        items.append({"desc": _s(it.get("desc"), 300), "qty": _num(it.get("qty"), 0, 1e6), "rate": _num(it.get("rate"), 0, 1e9)})
    cur = raw.get("currency")
    return {
        "from": party(raw.get("from")),
        "to": party(raw.get("to")),
        "number": _s(raw.get("number"), 40) or "INV-0001",
        "issue": _s(raw.get("issue"), 10),
        "due": _s(raw.get("due"), 10),
        "currency": cur if cur in CURRENCIES else "INR",
        "tax_label": _s(raw.get("taxLabel"), 30) or "Tax",
        "tax_rate": _num(raw.get("taxRate"), 0, 100),
        "discount": _num(raw.get("discount"), 0, 100),
        "notes": _s(raw.get("notes"), 1000),
        "items": items,
    }


def _money(cur: str, n: float) -> str:
    # Built-in PDF fonts have no rupee/euro/pound glyphs, so the currency code is printed.
    return f"{cur} {n:,.2f}"


def _fmt_date(s: str) -> str:
    try:
        return date.fromisoformat(s).strftime("%d %b %Y")
    except ValueError:
        return s


def _wrap(text: str, font: str, size: float, width: float) -> list[str]:
    lines: list[str] = []
    for para in (text or "-").split("\n"):
        words = para.split(" ")
        cur = ""
        for w in words:
            trial = (cur + " " + w).strip()
            if stringWidth(trial, font, size) <= width or not cur:
                cur = trial
            else:
                lines.append(cur)
                cur = w
        lines.append(cur)
    return lines or ["-"]


def render_custom_invoice(raw: dict) -> bytes:
    inv = clean_invoice(raw)
    cur = inv["currency"]
    sub = sum(i["qty"] * i["rate"] for i in inv["items"])
    disc = sub * inv["discount"] / 100
    base = sub - disc
    tax = base * inv["tax_rate"] / 100
    total = base + tax

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setTitle("Invoice " + inv["number"])
    w, h = A4
    left, right = 48, w - 48

    def header():
        c.setFillColor(ORANGE)
        c.rect(0, h - 8, w, 8, stroke=0, fill=1)
        c.setFillColor(INK)
        c.setFont("Helvetica-Bold", 28)
        c.drawString(left, h - 60, "INVOICE")
        c.setFont("Helvetica", 10)
        c.setFillColor(MUTED)
        c.drawString(left, h - 76, inv["number"])
        c.setFont("Helvetica-Bold", 12)
        c.setFillColor(INK)
        c.drawRightString(right, h - 52, inv["from"]["name"])
        c.setFont("Helvetica", 10)
        c.setFillColor(MUTED)
        c.drawRightString(right, h - 68, inv["from"]["email"])

    header()
    y = h - 120
    col_w = (right - left - 24) / 2

    def party(label, p, x, y0):
        c.setFont("Helvetica-Bold", 8)
        c.setFillColor(MUTED)
        c.drawString(x, y0, label.upper())
        c.setFont("Helvetica-Bold", 11)
        c.setFillColor(INK)
        c.drawString(x, y0 - 15, p["name"])
        c.setFont("Helvetica", 10)
        c.setFillColor(MUTED)
        yy = y0 - 29
        for line in [p["email"]] + p["addr"].split("\n"):
            if line.strip():
                c.drawString(x, yy, line[:70])
                yy -= 13
        return yy

    ya = party("From", inv["from"], left, y)
    yb = party("Billed to", inv["to"], left + col_w + 24, y)
    y = min(ya, yb) - 16

    for label, value, x in (("Issued", _fmt_date(inv["issue"]), left), ("Due", _fmt_date(inv["due"]), left + col_w + 24)):
        c.setFont("Helvetica-Bold", 8)
        c.setFillColor(MUTED)
        c.drawString(x, y, label.upper())
        c.setFont("Helvetica-Bold", 11)
        c.setFillColor(INK)
        c.drawString(x, y - 15, value or "-")
    y -= 44

    qty_r, rate_r, amt_r = left + 300, left + 390, right

    def table_head(yy):
        c.setFont("Helvetica-Bold", 8)
        c.setFillColor(MUTED)
        c.drawString(left, yy, "DESCRIPTION")
        c.drawRightString(qty_r, yy, "QTY")
        c.drawRightString(rate_r, yy, "RATE")
        c.drawRightString(amt_r, yy, "AMOUNT")
        c.setStrokeColor(LINE)
        c.setLineWidth(0.7)
        c.line(left, yy - 7, right, yy - 7)
        return yy - 22

    y = table_head(y)
    rows = [i for i in inv["items"] if i["desc"] or i["rate"]]
    if not rows:
        c.setFont("Helvetica", 10)
        c.setFillColor(MUTED)
        c.drawString(left, y, "No items")
        y -= 22
    for it in rows:
        lines = _wrap(it["desc"], "Helvetica", 10, 250)
        need = 14 * len(lines) + 12
        if y - need < 150:
            c.showPage()
            header()
            y = table_head(h - 110)
        c.setFont("Helvetica", 10)
        c.setFillColor(INK)
        for k, line in enumerate(lines):
            c.drawString(left, y - 14 * k, line)
        qty = f"{it['qty']:g}"
        c.drawRightString(qty_r, y, qty)
        c.drawRightString(rate_r, y, _money(cur, it["rate"]))
        c.drawRightString(amt_r, y, _money(cur, it["qty"] * it["rate"]))
        y -= 14 * len(lines) + 4
        c.setStrokeColor(LINE)
        c.setLineWidth(0.5)
        c.line(left, y, right, y)
        y -= 14

    if y < 200:
        c.showPage()
        header()
        y = h - 120
    tx = left + 290
    c.setFont("Helvetica", 10)

    def line(label, value):
        nonlocal y
        c.setFillColor(MUTED)
        c.drawString(tx, y, label)
        c.setFillColor(INK)
        c.drawRightString(right, y, value)
        y -= 18

    line("Subtotal", _money(cur, sub))
    if inv["discount"]:
        line(f"Discount ({inv['discount']:g}%)", "-" + _money(cur, disc))
    if inv["tax_rate"]:
        line(f"{inv['tax_label']} ({inv['tax_rate']:g}%)", _money(cur, tax))
    y -= 4
    c.setFillColor(TINT)
    c.roundRect(tx - 8, y - 12, right - tx + 16, 32, 6, stroke=0, fill=1)
    c.setFillColor(INK)
    c.setFont("Helvetica-Bold", 13)
    c.drawString(tx, y - 2, "Total")
    c.drawRightString(right, y - 2, _money(cur, total))
    y -= 50

    if inv["notes"]:
        if y < 110:
            c.showPage()
            header()
            y = h - 120
        c.setFont("Helvetica-Bold", 8)
        c.setFillColor(MUTED)
        c.drawString(left, y, "NOTES")
        c.setFont("Helvetica", 10)
        yy = y - 15
        for ln in _wrap(inv["notes"], "Helvetica", 10, right - left):
            c.drawString(left, yy, ln)
            yy -= 13

    c.save()
    return buf.getvalue()
