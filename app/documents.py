"""PDF receipts (classic / modern / minimal), UPI QR and the Excel sales tracker."""
import io
from xml.sax.saxutils import escape
from urllib.parse import urlencode

from openpyxl import Workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.styles import Font, PatternFill
from reportlab.graphics.barcode import qr
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

FONTS = {"Helvetica": "Helvetica-Bold", "Times-Roman": "Times-Bold", "Courier": "Courier-Bold"}
TEMPLATES = {"1": "Classic", "2": "Modern", "3": "Minimal"}


def gstin(cfg):
    return (cfg.get("store_gstin") or "").replace("GSTIN:", "").strip()


def invoice_pdf(bill, items, cfg):
    """Built-in PDF fonts lack the rupee sign (and Indic scripts), so amounts use 'Rs.'."""
    kind = cfg.get("receipt_template", "1")
    font = cfg.get("receipt_font", "Helvetica")
    font = font if font in FONTS else "Helvetica"
    try:
        accent = colors.HexColor(cfg.get("receipt_color", "#7C6EF8"))
    except ValueError:
        accent = colors.HexColor("#7C6EF8")
    if kind == "3":
        accent = colors.black
    width = 58 * mm if kind == "3" else 182 * mm
    size = 6.5 if kind == "3" else 10
    body = ParagraphStyle("b", fontName=font, fontSize=size, leading=size * 1.35)
    head = ParagraphStyle("h", parent=body, fontName=FONTS[font], fontSize=size * 1.7,
                          leading=size * 2.2, textColor=colors.white if kind == "2" else accent)
    sub = ParagraphStyle("s", parent=body, textColor=colors.white if kind == "2" else colors.black)
    P = lambda text, style=body: Paragraph(escape(str(text)), style)

    header = [[P(cfg.get("store_name", ""), head)], [P(cfg.get("store_address", ""), sub)],
              [P("Phone: " + cfg.get("store_phone", ""), sub)]]
    if gstin(cfg):
        header.append([P("GSTIN: " + gstin(cfg), sub)])
    top = Table(header, colWidths=[width])
    if kind == "2":
        top.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), accent)]))
    meta = f"Invoice {bill['bill_no']}   {bill['date']:%d-%m-%Y %H:%M}   {bill['method']}"
    story = [top, Spacer(1, 6), P(meta)]
    if bill.get("customer_name"):
        story.append(P(f"Customer: {bill['customer_name']} ({bill['customer_phone']})"))
    story.append(Spacer(1, 6))

    fractions = [.40, .10, .24, .26] if kind == "3" else [.34, .08, .14, .09, .11, .11, .13]
    names = ["Item", "Qty", "Rate", "Amount"] if kind == "3" else \
        ["Item", "Qty", "Rate", "GST%", "CGST", "SGST", "Amount"]
    data = [names]
    for i in items:
        row = [P(i["name"]), i["qty"], f"{i['price']:.2f}"]
        if kind != "3":
            row += [f"{i['gst_rate']:g}", f"{i['cgst_amt']:.2f}", f"{i['sgst_amt']:.2f}"]
        data.append(row + [f"{i['line_total']:.2f}"])
    table = Table(data, colWidths=[width * f for f in fractions], repeatRows=1)
    style = [("FONTNAME", (0, 0), (-1, -1), font), ("FONTSIZE", (0, 0), (-1, -1), size),
             ("FONTNAME", (0, 0), (-1, 0), FONTS[font]), ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
             ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, 0), 1, accent),
             ("LINEBELOW", (0, -1), (-1, -1), .5, colors.grey)]
    if kind != "3":
        fill = accent if kind == "1" else colors.HexColor("#222222")
        style += [("BACKGROUND", (0, 0), (-1, 0), fill), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white)]
    table.setStyle(TableStyle(style))
    totals = [["Subtotal", bill["subtotal"]], ["Discount", bill["discount"]],
              ["Taxable value", bill["taxable"]], ["CGST", bill["cgst"]], ["SGST", bill["sgst"]],
              ["TOTAL", bill["total"]]]
    summary = Table([[k, f"Rs. {v:.2f}"] for k, v in totals], colWidths=[width * .7, width * .3])
    summary.setStyle(TableStyle([("FONTNAME", (0, 0), (-1, -1), font), ("FONTSIZE", (0, 0), (-1, -1), size),
                                 ("FONTNAME", (0, -1), (-1, -1), FONTS[font]),
                                 ("ALIGN", (0, 0), (-1, -1), "RIGHT")]))
    story += [table, Spacer(1, 6), summary, Spacer(1, 10), P("Thank you, visit again!")]

    out = io.BytesIO()
    if kind == "3":
        page, margin = (64 * mm, (100 + 9 * len(items)) * mm), 3 * mm
    else:
        page, margin = A4, 14 * mm
    SimpleDocTemplate(out, pagesize=page, leftMargin=margin, rightMargin=margin, topMargin=margin,
                      bottomMargin=margin, title=bill["bill_no"]).build(story)
    out.seek(0)
    return out


def upi_qr_svg(upi_id, name, amount, note):
    link = "upi://pay?" + urlencode(dict(pa=upi_id, pn=name, am=f"{amount:.2f}", cu="INR", tn=note))
    code = qr.QrCodeWidget(link).qr
    code.make()
    n = code.getModuleCount()
    path = "".join(f"M{c + 4} {r + 4}h1v1h-1z" for r in range(n) for c in range(n) if code.isDark(r, c))
    return (f'<svg viewBox="0 0 {n + 8} {n + 8}" width="220" height="220" role="img" aria-label="UPI QR">'
            f'<rect width="100%" height="100%" fill="#fff"/><path d="{path}" fill="#000"/></svg>')


def excel_tracker(sales, daily, top):
    wb = Workbook()

    def sheet(ws, title, headers, data):
        ws.title = title
        ws.append(headers)
        for row in data:
            ws.append(row)
            for cell in ws[ws.max_row]:
                if isinstance(cell.value, str):
                    cell.data_type = "s"  # never let a product name become a formula
        for cell in ws[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="4F46E5")
        for col in ws.columns:
            ws.column_dimensions[col[0].column_letter].width = 18
        ws.freeze_panes = "A2"
        return ws

    sheet(wb.active, "Sales Log",
          ["Bill No", "Date", "Cashier", "Subtotal", "Discount", "CGST", "SGST", "Total", "Method"], sales)
    ws = sheet(wb.create_sheet(), "Daily Summary", ["Date", "Bills", "Revenue", "GST"], daily)
    if daily:
        chart = BarChart()
        chart.title = "Daily revenue"
        chart.add_data(Reference(ws, min_col=3, min_row=1, max_row=len(daily) + 1), titles_from_data=True)
        chart.set_categories(Reference(ws, min_col=1, min_row=2, max_row=len(daily) + 1))
        ws.add_chart(chart, "F2")
    sheet(wb.create_sheet(), "Top Products", ["Product", "Qty sold", "Sales value"], top)
    out = io.BytesIO()
    wb.save(out)
    out.seek(0)
    return out
