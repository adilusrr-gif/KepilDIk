"""Validate a voluntary attachment before it is stored with a qualification record."""

import base64
import binascii
import hashlib
import re
import struct
import unicodedata
from pathlib import PureWindowsPath


MAX_BYTES = 1024 * 1024
_TYPES = {".pdf": "application/pdf", ".png": "image/png"}
_PNG = b"\x89PNG\r\n\x1a\n"


def _filename(value):
    if not isinstance(value, str):
        raise ValueError("Укажите имя файла с расширением .pdf или .png.")
    name = unicodedata.normalize("NFC", value.strip())
    forbidden = '<>:"/\\|?*'
    path = PureWindowsPath(name)
    if (not name or len(name) > 120 or not name.isprintable() or name.startswith(".")
            or any(char in forbidden for char in name) or path.is_reserved()):
        raise ValueError("Укажите обычное имя файла без пути и служебных символов (до 120 знаков).")
    return name


def _check_png(content):
    # Walk bounded chunks without decompressing image data.
    if not content.startswith(_PNG):
        return False
    offset = len(_PNG)
    image_data = False
    while offset + 12 <= len(content):
        length, kind = struct.unpack_from(">I4s", content, offset)
        data_at = offset + 8
        crc_at = data_at + length
        if crc_at + 4 > len(content):
            return False
        crc, = struct.unpack_from(">I", content, crc_at)
        if crc != binascii.crc32(content[offset + 4:crc_at]):
            return False
        if offset == len(_PNG):
            if kind != b"IHDR" or length != 13:
                return False
            width, height = struct.unpack_from(">II", content, data_at)
            if not width or not height:
                return False
        elif kind == b"IHDR":
            return False
        if kind == b"IDAT" and length:
            image_data = True
        offset = crc_at + 4
        if kind == b"IEND":
            return length == 0 and image_data and offset == len(content)
    return False


def validate_attachment(raw):
    """Return a canonical JSON-ready attachment, None, or raise a Russian ValueError."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("Передайте один файл PDF или PNG.")
    name = _filename(raw.get("name"))
    media_type = _TYPES.get(PureWindowsPath(name).suffix.lower())
    if not media_type or raw.get("content_type") != media_type:
        raise ValueError("Расширение и тип файла должны совпадать. Поддерживаются PDF и PNG.")
    encoded = raw.get("data")
    if not isinstance(encoded, str) or not encoded:
        raise ValueError("Данные файла отсутствуют.")
    if len(encoded) > 4 * ((MAX_BYTES + 2) // 3):
        raise ValueError("Размер файла превышает 1 МиБ.")
    try:
        data = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("Не удалось прочитать данные файла в формате base64.") from None
    if len(data) > MAX_BYTES:
        raise ValueError("Размер файла превышает 1 МиБ.")

    if media_type == "image/png":
        if not _check_png(data):
            raise ValueError("Файл PNG повреждён или его содержимое не соответствует формату.")
    elif not (re.match(rb"%PDF-(?:1\.[0-7]|2\.0)(?:\r|\n)", data)
              and data.rstrip(b"\r\n\t ").endswith(b"%%EOF")):
        raise ValueError("У файла PDF отсутствует допустимый заголовок или признак окончания.")
    return {"name": name, "content_type": media_type, "data": base64.b64encode(data).decode("ascii"),
            "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
