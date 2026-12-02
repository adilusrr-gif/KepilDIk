"""Build a portable, Cyrillic PDF with a vector QR for that immutable revision."""

import io
import os
import re
import threading
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.graphics.barcode import qr
from reportlab.graphics.shapes import Drawing
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Flowable, Paragraph, SimpleDocTemplate


_font_lock = threading.Lock()


def _fonts():
    with _font_lock:
        if "AgreementRegular" in pdfmetrics.getRegisteredFontNames():
            return
        windows = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
        dejavu = Path("/usr/share/fonts/truetype/dejavu")
        for regular, bold in [(windows / "arial.ttf", windows / "arialbd.ttf"),
                              (dejavu / "DejaVuSans.ttf", dejavu / "DejaVuSans-Bold.ttf"),
                              (Path("/Library/Fonts/Arial.ttf"), Path("/Library/Fonts/Arial Bold.ttf"))]:
            if regular.is_file() and bold.is_file():
                pdfmetrics.registerFont(TTFont("AgreementRegular", str(regular)))
                pdfmetrics.registerFont(TTFont("AgreementBold", str(bold)))
                return
        raise RuntimeError("Для PDF на сервере требуется шрифт Arial или DejaVu Sans.")


def build_pdf(terms, parties, version, created, verify_url, *, details=None):
    _fonts()
    out = io.BytesIO()
    pdf = SimpleDocTemplate(out, pagesize=A4, leftMargin=23*mm, rightMargin=23*mm,
                            topMargin=31*mm, bottomMargin=24*mm,
                            title="Согласованные условия работ", author="KepilDik.kz")
    ink = "#022826"
    accent = "#006446"
    def style(name, size, leading, font="AgreementRegular", color=ink, **other):
        return ParagraphStyle(name, fontName=font, fontSize=size, leading=leading,
                              textColor=colors.HexColor(color), splitLongWords=1, **other)
    title = style("title", 24, 29, "AgreementBold", spaceAfter=10, keepWithNext=1)
    h2 = style("section", 14, 18, "AgreementBold", spaceBefore=13, spaceAfter=4, keepWithNext=1)
    name = style("line", 11, 15, "AgreementBold", spaceBefore=7, spaceAfter=2, keepWithNext=1)
    body = style("body", 10, 15, spaceAfter=2)
    small = style("small", 9, 13, color="#59685E", spaceAfter=3)
    def para(value, fmt):
        plain = re.sub(r"[\x00-\x08\x0b-\x1f]", " ", str(value))
        return Paragraph(escape(plain).replace("\n", "<br/>"), fmt)
    def amount(n):
        return f"{n:,}".replace(",", " ") + " KZT"
    blocks: list[Flowable] = [
        para("Согласованные условия работ", title),
        para(f"Редакция {version}   ·   Выпущено {created} UTC", small),
        para("Стороны", h2),
    ]
    for role, label in (("customer", "Заказчик"), ("contractor", "Исполнитель")):
        info = (details or {}).get(role, {})
        blocks.append(para(label + (" — " + info["name"] if info.get("name") else ""), name))
        if info.get("signer"):
            blocks.append(para("Представитель — " + info["signer"], body))
        if info.get("authority"):
            blocks.append(para("Основание полномочий — " + info["authority"], body))
        blocks.append(para("Согласовавшая учётная запись — " + parties[role], small))
    blocks.extend([para("Предмет договора", h2), para(terms["subject"], body),
                   para("Объём работ и критерии приёмки", h2)])
    for index, row in enumerate(terms["scope"], 1):
        blocks.extend([para(f"{index}. {row['name']}", name),
                       para(f"{row['quantity']} {row['unit']} × {amount(row['rate'])} = {amount(row['total'])}", body),
                       para("Приёмка — " + row["acceptance"], body)])
    blocks += [para("Общая стоимость", h2), para(amount(terms["amount"]), title),
               para("Проверка редакции", h2),
               para("QR-код открывает запись этой редакции и контрольную сумму PDF. "
                    "Электронные подписи сторон передаются отдельными контейнерами CMS.", small)]
    qr_image = qr.QrCodeWidget(verify_url, barLevel="M")
    left, bottom, right, top = qr_image.getBounds()
    side = 32 * mm
    drawing = Drawing(side, side, transform=[side/(right-left), 0, 0, side/(top-bottom), 0, 0])
    drawing.add(qr_image)
    drawing.hAlign = "LEFT"
    blocks.extend([drawing, para(verify_url, small)])
    def furniture(canvas, doc):
        width, height = A4
        canvas.setFont("AgreementBold", 10)
        canvas.setFillColor(colors.HexColor(accent))
        canvas.drawString(23*mm, height-17*mm, "KEPILDIK.KZ")
        canvas.setStrokeColor(colors.HexColor("#D8CCBA"))
        canvas.line(23*mm, height-21*mm, width-23*mm, height-21*mm)
        canvas.setFont("AgreementRegular", 8)
        canvas.drawRightString(width-23*mm, 13*mm, f"Редакция {version}   /   Страница {doc.page}")
    pdf.build(blocks, onFirstPage=furniture, onLaterPages=furniture)
    return out.getvalue()
