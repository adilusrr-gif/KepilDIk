import base64
import binascii
import hashlib
import struct
import unittest
import zlib

from app.evidence import MAX_BYTES, validate_attachment


def _file(data, name="Пример.pdf", mime="application/pdf"):
    return {"name": name, "content_type": mime, "data": base64.b64encode(data).decode("ascii")}


def _chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", binascii.crc32(kind + data))


def _png():
    header = struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", header)
            + _chunk(b"IDAT", zlib.compress(b"\x00\xff")) + _chunk(b"IEND", b""))


class EvidenceTests(unittest.TestCase):
    def test_optional_and_metadata_computed_from_bytes(self):
        self.assertIsNone(validate_attachment(None))
        binary = _png()
        raw = _file(binary, "  Образец.PNG  ", "image/png")
        stored = validate_attachment({**raw, "sha256": "forged"})
        self.assertEqual(stored["name"], "Образец.PNG")
        self.assertEqual(stored["size"], len(binary))
        self.assertEqual(stored["sha256"], hashlib.sha256(binary).hexdigest())
        self.assertEqual(base64.b64decode(stored["data"]), binary)

    def test_limit_checks_decoded_size_at_boundary(self):
        start, end = b"%PDF-1.4\n", b"\n%%EOF"
        size = MAX_BYTES - len(start) - len(end)
        self.assertEqual(validate_attachment(_file(start + b" " * size + end))["size"], MAX_BYTES)
        with self.assertRaisesRegex(ValueError, "1 МиБ"):
            validate_attachment(_file(start + b" " * (size + 1) + end))

    def test_unsafe_names_and_mime_mismatch(self):
        raw = _file(_png(), "Пример.png", "image/png")
        for name in ["../page.png", "demo\\page.png", "CON.png", "x\r\nheader.png", "x\u202E.png", "x.pdf"]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                validate_attachment({**raw, "name": name})

    def test_corruption_truncation_and_wrong_formats(self):
        png = _png()
        for attachment in [_file(b"%PDF-1.4\ntruncated"), _file(png),
                           _file(png[:-1], "one.png", "image/png"),
                           _file(png[:-8] + b"junkcrc!", "one.png", "image/png"),
                           {**_file(b""), "data": "ä==="}, [], ""]:
            with self.subTest(attachment=repr(attachment)[:30]), self.assertRaises(ValueError):
                validate_attachment(attachment)
