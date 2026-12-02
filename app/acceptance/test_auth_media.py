"""Verify the optional login background over HTTP, using isolated media and accounts."""

from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server


class AuthBackground(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (folder / "auth.html").write_bytes(server.WEB.with_name("auth.html").read_bytes())
        self.media = folder / "media"
        self.media.mkdir()
        self.enterContext(patch.object(server, "WEB", folder / "index.html"))
        httpd = self.enterContext(server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler))
        httpd.database = folder / "accounts.sqlite3"
        server.initialize(httpd.database)
        thread = threading.Thread(target=httpd.serve_forever)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(httpd.shutdown)
        self.origin = f"http://127.0.0.1:{httpd.server_port}"

    def fetch(self, path, *, method="GET", headers=None, status=200):
        req = Request(self.origin + path, method=method, headers=headers or {})
        try:
            response = urlopen(req, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            self.assertEqual(response.status, status)
            return response.read(), response.headers

    def test_optional_source_and_streaming(self):
        mp4_url = "/media/auth-background.mp4"
        webm_url = "/media/auth-background.webm"
        paths = ["/", "/room/" + "A" * 43]
        for path in paths:
            html, _ = self.fetch(path)
            self.assertIn(b"data-optional-background", html)
            self.assertNotIn(b"/media/auth-background", html)
        self.fetch(mp4_url, status=404)

        sample = bytes(range(256)) * 512
        (self.media / "auth-background.webm").write_bytes(sample)
        html, _ = self.fetch("/")
        self.assertIn(b'data-src="/media/auth-background.webm"', html)
        self.assertEqual(self.fetch(webm_url)[1].get_content_type(), "video/webm")

        (self.media / "auth-background.mp4").write_bytes(sample)
        for path in paths:
            html, _ = self.fetch(path)
            self.assertIn(b'data-src="/media/auth-background.mp4"', html)
        data, headers = self.fetch(mp4_url)
        self.assertEqual(data, sample)
        self.assertEqual(headers.get_content_type(), "video/mp4")
        self.assertEqual(headers["Accept-Ranges"], "bytes")
        data, headers = self.fetch(mp4_url, method="HEAD")
        self.assertEqual(data, b"")
        self.assertEqual(int(headers["Content-Length"]), len(sample))
        for request, start, stop in [("100-100000", 100, 100001), ("131050-", 131050, len(sample)), ("-8", len(sample)-8, len(sample))]:
            data, headers = self.fetch(mp4_url, headers={"Range": "bytes=" + request}, status=206)
            self.assertEqual(data, sample[start:stop])
            self.assertEqual(headers["Content-Range"], f"bytes {start}-{stop-1}/{len(sample)}")
        _, headers = self.fetch(mp4_url, headers={"Range": "bytes=140000-"}, status=416)
        self.assertEqual(headers["Content-Range"], f"bytes */{len(sample)}")
        (self.media / "private.mp4").write_bytes(sample)
        self.fetch("/media/private.mp4", status=404)
