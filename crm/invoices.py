"""Invoice PDF generation for deals."""

from decimal import Decimal
from io import BytesIO

from django.utils import timezone
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

TOYOTA_RED = HexColor("#EB0A1E")
INK = HexColor("#111111")
MUTED = HexColor("#64748B")
RULE = HexColor("#E2E8F0")


def format_sum(amount):
    value = int(Decimal(amount).quantize(Decimal("1")))
    return f"{value:,}".replace(",", " ") + " so‘m"


def invoice_number(deal):
    return f"{deal.pk:05d}"


def build_invoice_pdf(deal, issued_by):
    """Return the invoice for ``deal`` as PDF bytes."""
    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4
    left, right = 56, width - 56
    issued_at = timezone.localtime()
    number = invoice_number(deal)

    pdf.setTitle(f"Invoice #{number} — {deal.customer.name}")
    pdf.setAuthor("Toyota CRM")

    # Header band
    pdf.setFillColor(INK)
    pdf.rect(0, height - 120, width, 120, stroke=0, fill=1)
    pdf.setFillColor(TOYOTA_RED)
    pdf.roundRect(left, height - 88, 40, 40, 8, stroke=0, fill=1)
    pdf.setFillColor(HexColor("#FFFFFF"))
    pdf.setFont("Helvetica-Bold", 22)
    pdf.drawCentredString(left + 20, height - 76, "T")
    pdf.setFont("Helvetica-Bold", 18)
    pdf.drawString(left + 56, height - 66, "TOYOTA")
    pdf.setFont("Helvetica", 10)
    pdf.drawString(left + 56, height - 82, "Dilerlik markazi · CRM")
    pdf.setFont("Helvetica-Bold", 26)
    pdf.drawRightString(right, height - 70, "INVOICE")
    pdf.setFont("Helvetica", 11)
    pdf.drawRightString(right, height - 88, f"#{number}")

    # Parties
    y = height - 170
    pdf.setFillColor(MUTED)
    pdf.setFont("Helvetica-Bold", 9)
    pdf.drawString(left, y, "MIJOZ")
    pdf.drawString(width / 2, y, "HUJJAT")
    pdf.setFillColor(INK)
    pdf.setFont("Helvetica-Bold", 13)
    pdf.drawString(left, y - 20, deal.customer.name)
    pdf.setFont("Helvetica", 11)
    pdf.drawString(left, y - 38, deal.customer.phone)
    manager = deal.manager.get_full_name() or deal.manager.username
    pdf.drawString(width / 2, y - 20, f"Sana: {issued_at:%d.%m.%Y %H:%M}")
    pdf.drawString(width / 2, y - 38, f"Menejer: {manager}")
    pdf.drawString(width / 2, y - 56, f"Bitim bosqichi: {deal.get_stage_display()}")

    # Line items
    y -= 110
    pdf.setFillColor(HexColor("#F1F5F9"))
    pdf.rect(left, y - 8, right - left, 28, stroke=0, fill=1)
    pdf.setFillColor(MUTED)
    pdf.setFont("Helvetica-Bold", 9)
    pdf.drawString(left + 12, y + 2, "AVTOMOBIL")
    pdf.drawString(left + 260, y + 2, "RANG")
    pdf.drawRightString(right - 12, y + 2, "SUMMA")

    car = deal.display_car
    y -= 34
    pdf.setFillColor(INK)
    pdf.setFont("Helvetica", 11)
    pdf.drawString(left + 12, y, f"Toyota {car.model_name}" if car else "Avtomobil tanlanmagan")
    if car and car.vin:
        pdf.setFillColor(MUTED)
        pdf.setFont("Helvetica", 8)
        pdf.drawString(left + 12, y - 11, f"VIN: {car.vin}")
        pdf.setFillColor(INK)
        pdf.setFont("Helvetica", 11)
    pdf.drawString(left + 260, y, car.color if car else "—")
    pdf.drawRightString(right - 12, y, format_sum(deal.total_price))
    pdf.setStrokeColor(RULE)
    pdf.line(left, y - 14, right, y - 14)

    y -= 50
    pdf.setFont("Helvetica-Bold", 14)
    pdf.drawString(left + 260, y, "Jami to‘lov:")
    pdf.setFillColor(TOYOTA_RED)
    pdf.drawRightString(right - 12, y, format_sum(deal.total_price))

    # Footer
    pdf.setFillColor(MUTED)
    pdf.setFont("Helvetica", 9)
    issuer = issued_by.get_full_name() or issued_by.username
    pdf.drawString(left, 72, f"Hujjat Toyota CRM tizimida yaratildi · {issuer}")
    pdf.drawString(left, 58, "Ushbu invoice bitim summasini tasdiqlaydi va to‘lov uchun asos hisoblanadi.")

    pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def contract_number(deal):
    return f"S-{deal.pk:05d}"


def build_contract_pdf(deal, issued_by):
    """Return a purchase-sale agreement for ``deal`` as PDF bytes."""
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from xml.sax.saxutils import escape

    buffer = BytesIO()
    number = contract_number(deal)
    issued_at = timezone.localtime()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=20 * mm,
        rightMargin=20 * mm,
        topMargin=18 * mm,
        bottomMargin=18 * mm,
        title=f"Shartnoma {number} — {deal.customer.name}",
        author="Toyota CRM",
    )
    base = ParagraphStyle("base", fontName="Helvetica", fontSize=10.5, leading=15)
    title = ParagraphStyle("title", parent=base, fontName="Helvetica-Bold", fontSize=15,
                           leading=20, alignment=1)
    centered = ParagraphStyle("centered", parent=base, alignment=1, textColor=MUTED)
    heading = ParagraphStyle("heading", parent=base, fontName="Helvetica-Bold",
                             spaceBefore=8, spaceAfter=2)

    def p(text, style=base):
        return Paragraph(text, style)

    car = deal.display_car
    customer = deal.customer
    manager = deal.manager.get_full_name() or deal.manager.username
    car_line = "Avtomobil tanlanmagan"
    if car:
        car_line = f"Toyota {escape(car.model_name)}"
        if car.trim:
            car_line += f", {escape(car.trim)}"
        if car.year:
            car_line += f", {car.year}-yil"
        car_line += f", rangi: {escape(car.color)}"
        if car.vin:
            car_line += f", VIN: {escape(car.vin)}"
    paid = deal.paid_total

    story = [
        p(f"AVTOMOBIL OLDI-SOTDI SHARTNOMASI No. {number}", title),
        p(f"Sana: {issued_at:%d.%m.%Y}", centered),
        Spacer(1, 10),
        p(
            "<b>Sotuvchi:</b> Toyota dilerlik markazi (keyingi o‘rinlarda “Sotuvchi”), "
            f"vakili — menejer {escape(manager)}."
        ),
        p(
            f"<b>Xaridor:</b> {escape(customer.name)}, telefon: {escape(customer.phone)}"
            + (f", manzil: {escape(customer.address)}" if customer.address else "")
            + " (keyingi o‘rinlarda “Xaridor”)."
        ),
        p("1. Shartnoma predmeti", heading),
        p(f"1.1. Sotuvchi Xaridorga quyidagi avtomobilni sotadi: {car_line}."),
        p("1.2. Avtomobil yangi, texnik jihatdan soz holatda, barcha hujjatlari bilan topshiriladi."),
        p("2. Narx va to‘lov tartibi", heading),
        p(f"2.1. Avtomobilning umumiy narxi: <b>{format_sum(deal.total_price)}</b>."),
        p(f"2.2. To‘lov turi: {deal.get_payment_type_display()}."),
        p(
            f"2.3. Shartnoma tuzilgan kunga qadar to‘langan: {format_sum(paid)}; "
            f"qolgan summa: {format_sum(max(deal.total_price - paid, Decimal('0')))}."
        ),
        p("2.4. To‘lov to‘liq amalga oshirilgach avtomobil Xaridorga topshiriladi."),
        p("3. Tomonlarning majburiyatlari", heading),
        p("3.1. Sotuvchi avtomobilni kelishilgan muddatda va to‘liq komplektda topshiradi."),
        p("3.2. Xaridor 2-bo‘limda ko‘rsatilgan summani belgilangan tartibda to‘laydi."),
        p("3.3. Avtomobilga ishlab chiqaruvchining kafolati beriladi."),
        p("4. Yakuniy qoidalar", heading),
        p("4.1. Shartnoma ikki nusxada tuzilib, imzolangan kundan kuchga kiradi."),
        p("4.2. Nizolar muzokara yo‘li bilan, kelishilmasa qonunchilikka muvofiq hal qilinadi."),
        Spacer(1, 26),
    ]
    signatures = Table(
        [
            [p("<b>Sotuvchi</b>"), p("<b>Xaridor</b>")],
            [p(escape(manager)), p(escape(customer.name))],
            [p("_______________________ (imzo)"), p("_______________________ (imzo)")],
        ],
        colWidths=[85 * mm, 85 * mm],
    )
    signatures.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                                    ("TOPPADDING", (0, 2), (-1, 2), 18)]))
    story.append(signatures)
    story.append(Spacer(1, 24))
    issuer = issued_by.get_full_name() or issued_by.username
    story.append(p(f"Hujjat Toyota CRM tizimida tayyorlandi · {escape(issuer)}", centered))
    doc.build(story)
    return buffer.getvalue()
