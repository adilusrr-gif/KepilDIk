import base64
import io
import json
import os
from pathlib import Path
import shutil
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import scan_ocr as scan
from PIL import Image, ImageDraw, ImageFont
import pypdfium2 as pdf
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas


def attachment(raw, media):
    return {"name": "sample", "content_type": media, "data": base64.b64encode(raw).decode("ascii")}


def text_pdf():
    # Small fixture with real PDF cross-references and an original text layer.
    stream = b"BT /F1 18 Tf 50 700 Td (Agreement: 12 desks at 40000 KZT) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream",
    ]
    data = bytearray(b"%PDF-1.4\n")
    offsets = []
    for num, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data += f"{num} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(data)
    data += b"xref\n0 6\n0000000000 65535 f \n"
    for off in offsets:
        data += f"{off:010d} 00000 n \n".encode()
    data += f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    return bytes(data)


def photo(format):
    img = Image.new("RGB", (1450, 340), "white")
    font = ImageFont.truetype("arial.ttf" if os.name == "nt" else "DejaVuSans.ttf", 52)
    draw = ImageDraw.Draw(img)
    draw.text((50, 45), "Монтаж мебели. Объём 12 шкафов.", fill="black", font=font)
    draw.text((50, 135), "Сумма 480000 тенге.", fill="black", font=font)
    target = io.BytesIO()
    img.save(target, format, resolution=160.0)
    return target.getvalue()


class ScanRecognition(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt" or shutil.which("tesseract"), "Requires a local OCR engine")
    def test_pdf_with_typed_heading_and_photographed_estimate(self):
        buffer = io.BytesIO()
        canvas = Canvas(buffer, pagesize=(600, 350))
        canvas.drawString(30, 300, "Technical specification and estimated cost of installation")
        canvas.drawImage(ImageReader(io.BytesIO(photo("PNG"))), 25, 100, 550, 150)
        canvas.save()
        result = scan.extract_scan(attachment(buffer.getvalue(), "application/pdf"))
        self.assertIn("12 шкафов", result["text"].lower())
        self.assertIn("480000", result["text"])

    def test_text_layer_avoids_ocr(self):
        with patch.object(scan, "_recognize", side_effect=AssertionError("unexpected OCR")):
            result = scan.extract_scan(attachment(text_pdf(), "application/pdf"))
        self.assertEqual(result["method"], "pdf_text")
        self.assertEqual(result["text"], "Agreement: 12 desks at 40000 KZT")

    def test_text_limit_counts_only_separators_between_pages(self):
        pages = [{"page": 1, "method": "pdf_text", "text": "x" * (scan.MAX_TEXT - 3)},
                 {"page": 2, "method": "pdf_text", "text": "y"}]
        data = attachment(text_pdf(), "application/pdf")
        def decoded():
            return SimpleNamespace(returncode=0, stdout=json.dumps(pages).encode())
        with patch.object(scan, "_run", return_value=decoded()):
            self.assertEqual(len(scan.extract_scan(data)["text"]), scan.MAX_TEXT)
        pages[1]["text"] += "z"
        with patch.object(scan, "_run", return_value=decoded()), self.assertRaisesRegex(ValueError, "много текста"):
            scan.extract_scan(data)

    @unittest.skipUnless(os.name == "nt" or shutil.which("tesseract"), "Requires a local OCR engine")
    def test_actual_russian_png_jpeg_and_scanned_pdf(self):
        for format, media in (("PNG", "image/png"), ("JPEG", "image/jpeg"), ("PDF", "application/pdf")):
            with self.subTest(format=format):
                result = scan.extract_scan(attachment(photo(format), media))
                self.assertEqual(result["method"], "ocr")
                self.assertEqual(result["pages"], 1)
                self.assertIn("12 шкафов", result["text"].lower())
                self.assertIn("480000", result["text"])

    def test_mixed_pdf_keeps_page_origins(self):
        out = io.BytesIO()
        with pdf.PdfDocument.new() as mixed, pdf.PdfDocument(text_pdf()) as typed, pdf.PdfDocument(photo("PDF")) as copy:
            mixed.import_pages(typed)
            mixed.import_pages(copy)
            mixed.save(out)
        with patch.object(scan, "_recognize", return_value="Сумма 480000 тенге."):
            result = scan.extract_scan(attachment(out.getvalue(), "application/pdf"))
        self.assertEqual(result["method"], "mixed")
        self.assertEqual([(p["page"], p["method"]) for p in result["page_results"]], [(1, "pdf_text"), (2, "ocr")])

    def test_rejects_invalid_file_and_page_overflow(self):
        with self.assertRaises(ValueError):
            scan.extract_scan(attachment(b"%PDF-x", "image/png"))
        out = io.BytesIO()
        with pdf.PdfDocument.new() as long_document:
            for _ in range(6):
                long_document.new_page(200, 200).close()
            long_document.save(out)
        with self.assertRaisesRegex(ValueError, "пяти страниц"):
            scan.extract_scan(attachment(out.getvalue(), "application/pdf"))

    def test_reports_unavailable_engine_and_accepts_retry(self):
        image = attachment(photo("PNG"), "image/png")
        with patch.object(scan, "_recognize", side_effect=scan.OcrUnavailable("Движок недоступен")):
            with self.assertRaises(scan.OcrUnavailable):
                scan.extract_scan(image)
        with patch.object(scan, "_recognize", return_value="Повтор"):
            self.assertEqual(scan.extract_scan(image)["text"], "Повтор")
