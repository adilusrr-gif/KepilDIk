"""HTTP regression checks for persistence, permissions and competing edits."""
import base64
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import psycopg
import subprocess
import sys
import unittest
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP.parent / "tools"))
from demo_sessions import DemoSessions, start_demo_server
from test_database import temporary_database
EVIDENCE = {"specialty": "Дизайн", "evidence_title": "Пример карточки", "evidence": "Макет 1200×1200"}
FORM = {"subject": "Каталог", "currency": "KZT", "items": [
    {"name": "Карточка", "quantity": 6, "unit": "шт", "rate": 10000, "acceptance": "Файл размером 1200×1200"}
]}


class RoomApiTests(unittest.TestCase):
    def setUp(self):
        self.database = self.enterContext(temporary_database())
        self.start()
        self.addCleanup(self.stop)
        self.sessions = DemoSessions(self.base)
        code, urls = self.call("/api/rooms", "POST", {})
        self.assertEqual(code, 201)
        self.sessions.accept(urls)
        self.customer = "/api" + urls["customer_url"]
        self.contractor = "/api" + urls["contractor_url"]

    def start(self):
        self.server = start_demo_server(self.database)
        self.base = self.server.stdout.readline().strip().rstrip("/")
        self.assertTrue(self.base.startswith("http://127.0.0.1:"))

    def stop(self):
        self.server.terminate()
        self.server.wait(timeout=10)
        self.server.stdout.close()

    def call(self, path, method="GET", payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        req = Request(self.base + path, data=data, method=method, headers=self.sessions.headers(path))
        try:
            response = urlopen(req, timeout=5)
        except HTTPError as exc:
            response = exc
        with response:
            return response.status, json.load(response)

    def test_competing_edits_preserve_one_full_revision_after_restart(self):
        def edit(path):
            return self.call(path, "PUT", {"version": 1, "form": FORM})

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(edit, (self.customer, self.contractor)))
        self.assertEqual(sorted(code for code, data in results), [200, 409])
        previous = self.call(self.customer)[1]
        self.assertEqual(previous["version"], 2)
        self.assertEqual(sum(previous[r] == FORM for r in ("customer", "contractor")), 1)
        self.stop()
        self.start()
        self.assertEqual(self.call(self.customer), (200, previous))

    def test_locking_one_contract_allows_other_participants_to_edit_a_different_contract(self):
        _, links = self.call("/api/rooms", "POST", {})
        other = "/api" + links["customer_url"]
        with psycopg.connect(self.database) as writer:
            locked = writer.execute("SELECT id FROM rooms ORDER BY id LIMIT 1 FOR UPDATE").fetchone()
            self.assertIsNotNone(locked)
            code, changed = self.call(other, "PUT", {"version": 1, "form": FORM})
            self.assertEqual((code, changed["version"], changed["customer"]), (200, 2, FORM))
        self.assertEqual(self.call(self.customer)[1]["version"], 1)

    def test_invalid_database_configuration_prevents_http_startup(self):
        process = subprocess.run([sys.executable, str(APP / "server.py"), "--port", "0"], timeout=10,
                                 env={**os.environ, "DATABASE_URL": "service=kepildik_missing_test_service"},
                                 capture_output=True)
        self.assertNotEqual(process.returncode, 0)
        self.assertNotIn(b"http://127.0.0.1:", process.stdout)

    def test_demo_process_releases_its_http_port_on_stop(self):
        previous_origin = self.base
        self.stop()
        try:
            with self.assertRaises(URLError):
                with urlopen(previous_origin, timeout=3):
                    pass
        finally:
            self.start()

    def test_qualification_review_permissions_and_changed_evidence(self):
        update = {**EVIDENCE, "version": 1}
        self.assertEqual(self.call(self.customer + "/qualification", "PUT", update)[0], 403)
        self.assertEqual(self.call(self.contractor + "/qualification", "PUT", update)[0], 200)
        def review(path, decision, version, comment=""):
            return self.call(path + "/qualification/review", "POST",
                             {"decision": decision, "version": version, "comment": comment})

        self.assertEqual(review(self.contractor, "approved", 2)[0], 403)
        self.assertEqual(review(self.customer, "changes_requested", 2)[0], 400)
        self.assertEqual(review(self.customer, "changes_requested", 2, "Укажите размер")[0], 200)
        update.update(version=3, evidence="Макет и второй пример 1200×1200")
        self.assertEqual(self.call(self.contractor + "/qualification", "PUT", update)[0], 200)
        self.assertEqual(review(self.customer, "approved", 4)[1]["version"], 5)
        self.assertEqual(review(self.customer, "approved", 5)[1]["version"], 5)
        for role, version in ((self.customer, 5), (self.contractor, 6)):
            self.assertEqual(self.call(role, "PUT", {"version": version, "form": FORM})[0], 200)
        for role in (self.customer, self.contractor):
            self.assertEqual(self.call(role + "/approve", "POST", {"version": 7})[0], 200)
        self.assertEqual(self.call(self.customer)[1]["status"], "agreed")
        update.update(version=7, evidence="Новый образец 1200×1200")
        code, result = self.call(self.contractor + "/qualification", "PUT", update)
        self.assertEqual(code, 200)
        self.assertEqual(result["qualification"]["status"], "submitted")
        self.assertEqual(result["approvals"], {"customer": False, "contractor": False})
        self.assertEqual(self.call(self.customer + "/approve", "POST", {"version": 8})[0], 409)

    def test_malformed_form_cannot_change_either_role(self):
        wrong = {**FORM, "items": [{**FORM["items"][0], "rate": -1}]}
        self.assertEqual(self.call(self.customer, "PUT", {"version": 1, "form": wrong})[0], 400)
        self.assertEqual(self.call(self.contractor)[1]["version"], 1)
        self.assertEqual(self.call(self.customer)[1]["customer"]["items"], [])

    def test_attachment_download_is_scoped_and_matches_reviewed_bytes(self):
        content = b"%PDF-1.4\n" + b" " * (300 * 1024) + b"%%EOF"
        file = {"name": "Пример.pdf", "content_type": "application/pdf", "data": base64.b64encode(content).decode()}
        submission = {**EVIDENCE, "evidence": "", "attachment": file, "version": 1}
        code, result = self.call(self.contractor + "/qualification", "PUT", submission)
        self.assertEqual(code, 200)
        meta = result["qualification"]["attachment"]
        self.assertNotIn("data", meta)
        self.assertEqual(meta["sha256"], hashlib.sha256(content).hexdigest())
        with urlopen(Request(self.base + self.customer + "/evidence", headers=self.sessions.headers(self.customer))) as response:
            self.assertEqual(response.read(), content)
            self.assertEqual(response.headers.get_content_type(), "application/pdf")
            self.assertIn("attachment;", response.headers["Content-Disposition"])
        _, second_room = self.call("/api/rooms", "POST", {})
        self.assertEqual(self.call("/api" + second_room["customer_url"] + "/evidence")[0], 404)
        # Keeping the same proof while updating the text must retain the bytes.
        code, kept = self.call(self.contractor + "/qualification", "PUT", {**EVIDENCE, "version": 2})
        self.assertEqual(code, 200)
        self.assertEqual(kept["qualification"]["attachment"], meta)
        code, removed = self.call(self.contractor + "/qualification", "PUT",
                                  {**EVIDENCE, "version": 3, "attachment": None})
        self.assertEqual(code, 200)
        self.assertIsNone(removed["qualification"]["attachment"])
        self.assertEqual(self.call(self.customer + "/evidence")[0], 404)
