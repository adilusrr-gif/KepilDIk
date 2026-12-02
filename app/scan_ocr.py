"""Extract a small document locally. Native PDF/image decoding runs in a short-lived worker."""

import base64
import binascii
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import closing
from pathlib import Path


MAX_BYTES = 5 * 1024 * 1024
MAX_PAGES = 5
MAX_PIXELS = 25_000_000
MAX_TEXT = 24000
MAX_EDGE = 2500
TIMEOUT = 60
TYPES = {"application/pdf": b"%PDF-", "image/png": b"\x89PNG\r\n\x1a\n", "image/jpeg": b"\xff\xd8\xff"}
LANGS = {"ru": "rus", "en": "eng", "kk": "kaz"}
_slots = threading.BoundedSemaphore(2)


class OcrUnavailable(Exception):
    """Recognition is unavailable, busy or timed out; the input may still be valid."""


def _run(argv, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise OcrUnavailable("Истекло время распознавания. Загрузите меньше страниц.")
    try:
        return subprocess.run(argv, capture_output=True, timeout=remaining, check=False,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise OcrUnavailable("Распознавание заняло больше минуты. Загрузите меньше страниц.") from None
    except OSError:
        raise OcrUnavailable("Не удалось запустить локальный движок распознавания.") from None


def _recognize(image, language, deadline):
    if os.name == "nt":
        loader = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        result = _run([str(loader), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                       "-File", str(Path(__file__).with_name("scan_windows.ps1")),
                       "-ImagePath", str(image), "-LanguageTag", language], deadline)
        if result.returncode == 3:
            raise OcrUnavailable(f"Для языка {language} установите компонент OCR в языковых параметрах Windows.")
    else:
        tesseract = shutil.which("tesseract")
        if not tesseract:
            raise OcrUnavailable("Установите Tesseract OCR с соответствующим языковым пакетом.")
        result = _run([tesseract, str(image), "stdout", "-l", LANGS[language]], deadline)
    if result.returncode:
        raise OcrUnavailable("Движок OCR не смог прочитать страницу. Проверьте языковой пакет.")
    return result.stdout.decode("utf-8-sig").strip()


def _decode_attachment(attachment):
    if not isinstance(attachment, dict):
        raise ValueError("Передайте один PDF, PNG или JPEG.")
    media = attachment.get("content_type")
    lang = attachment.get("language", "ru")
    if not isinstance(media, str) or media not in TYPES:
        raise ValueError("Поддерживаются сканы в формате PDF, PNG или JPEG.")
    if not isinstance(lang, str) or lang not in LANGS:
        raise ValueError("Выберите язык ru, en или kk.")
    data = attachment.get("data")
    if not isinstance(data, str) or not data or len(data) > 4 * ((MAX_BYTES + 2) // 3):
        raise ValueError("Передайте непустой файл размером до 5 МиБ.")
    try:
        raw = base64.b64decode(data, validate=True)
    except (ValueError, binascii.Error):
        raise ValueError("Повреждены данные файла.") from None
    if len(raw) > MAX_BYTES or not raw.startswith(TYPES[media]):
        raise ValueError("Формат или размер файла не соответствует заявленному.")
    return media, lang, raw


def extract_scan(attachment):
    """Return text, extraction method, language, page count and page-level text for review."""
    media, language, raw = _decode_attachment(attachment)
    if not _slots.acquire(blocking=False):
        raise OcrUnavailable("Сканер занят. Повторите через несколько секунд.")
    try:
        return _extract(media, language, raw)
    finally:
        _slots.release()


def _extract(media, language, raw):
    deadline = time.monotonic() + TIMEOUT
    with tempfile.TemporaryDirectory(prefix="agreement-scan-") as tmp:
        folder = Path(tmp)
        (folder / "source").write_bytes(raw)
        decoder = _run([sys.executable, "-X", "utf8", str(Path(__file__).resolve()), str(folder), media], deadline)
        if decoder.returncode == 3:
            raise OcrUnavailable("Для загрузки сканов установите Python-пакеты Pillow и pypdfium2.")
        if decoder.returncode:
            # Only the worker's own controlled messages are passed to the UI.
            message = decoder.stdout.decode("utf-8", errors="replace").strip()
            raise ValueError(message or "Не удалось прочитать документ. Проверьте формат, размер и пароль PDF.")
        pages = json.loads(decoder.stdout)
        total = 0
        for index, page in enumerate(pages):
            if page["method"] == "ocr":
                page["text"] = _recognize(folder / f"page-{page['page']}.png", language, deadline)
            total += len(page["text"]) + (2 if index else 0)
            if total > MAX_TEXT:
                raise ValueError("Документ содержит слишком много текста. Разделите его на части.")
        text = "\n\n".join(p["text"] for p in pages).strip()
        if not text:
            raise ValueError("Текст не найден. Выберите подходящий язык или загрузите более чёткий скан.")
        methods = {p["method"] for p in pages}
        return {"text": text, "method": next(iter(methods)) if len(methods) == 1 else "mixed",
                "language": language, "pages": len(pages), "page_results": pages}


def _bounded_pixels(width, height):
    if width <= 0 or height <= 0 or width * height > MAX_PIXELS or max(width, height) > 16000:
        raise ValueError("Изображение превышает предел 25 мегапикселей или 16 000 пикселей по стороне.")


def _prepare_image(folder):
    from PIL import Image, ImageOps

    with Image.open(folder / "source") as img:
        _bounded_pixels(*img.size)
        if getattr(img, "n_frames", 1) != 1:
            raise ValueError("Для многостраничного скана используйте PDF.")
        img = ImageOps.exif_transpose(img).convert("RGBA")
        img.thumbnail((MAX_EDGE, MAX_EDGE), Image.Resampling.LANCZOS)
        white = Image.new("RGB", img.size, "white")
        white.paste(img, mask=img.getchannel("A"))
        white.save(folder / "page-1.png")
    return [{"page": 1, "method": "ocr", "text": ""}]


def _prepare_pdf(folder):
    import pypdfium2 as pdf
    import pypdfium2.raw as pdfraw

    pages = []
    total = 0
    with pdf.PdfDocument(folder / "source") as document:
        if not 1 <= len(document) <= MAX_PAGES:
            raise ValueError("Загрузите PDF от одной до пяти страниц.")
        for index in range(len(document)):
            with closing(document[index]) as page, closing(page.get_textpage()) as textpage:
                if textpage.count_chars() > MAX_TEXT - total:
                    raise ValueError("Разделите документ на части длиной до 24 000 символов.")
                text = textpage.get_text_bounded().replace("\r\n", "\n").strip()
                # A typed heading can sit above a photographed estimate. Inspect the text
                # over sizeable images as well as the page's overall text layer.
                images = page.get_objects(filter=[pdfraw.FPDF_PAGEOBJ_IMAGE])
                needs_ocr = not text
                sparse_page = sum(ch.isalnum() for ch in text) < 30
                w, h = page.get_size()
                for image in images:
                    if not isinstance(image, pdf.PdfImage):
                        continue
                    _bounded_pixels(*image.get_px_size())
                    left, bottom, right, top = image.get_bounds()
                    image_area = (right - left) * (top - bottom)
                    if sparse_page:
                        needs_ocr = True
                    elif not needs_ocr and image_area >= w * h / 8:
                        overlay = textpage.get_text_bounded(left, bottom, right, top)
                        needs_ocr = sum(ch.isalnum() for ch in overlay) < 30
                if needs_ocr:
                    if not all(math.isfinite(v) and v > 0 for v in (w, h)):
                        raise ValueError("Неверный размер страницы PDF.")
                    with closing(page.render(scale=min(2.8, MAX_EDGE / max(w, h)))) as bitmap:
                        bitmap.to_pil().save(folder / f"page-{index+1}.png")
                pages.append({"page": index + 1, "method": "ocr" if needs_ocr else "pdf_text", "text": text})
                total += len(text)
    return pages


def _worker():
    try:
        folder, media = Path(sys.argv[1]), sys.argv[2]
        pages = _prepare_pdf(folder) if media == "application/pdf" else _prepare_image(folder)
        print(json.dumps(pages))
        return 0
    except ImportError:
        return 3
    except ValueError as exc:
        # Native decoders may raise ValueError with untrusted details.
        message = str(exc)
        safe_prefixes = ("Загрузите PDF", "Разделите документ", "Неверный размер страницы",
                         "Изображение превышает", "Для многостраничного скана")
        print(message if message.startswith(safe_prefixes) else "Не удалось обработать содержимое файла.")
    except Exception:
        print("Не удалось открыть или прочитать документ. Проверьте формат и пароль PDF.")
    return 2


if __name__ == "__main__":
    raise SystemExit(_worker())
