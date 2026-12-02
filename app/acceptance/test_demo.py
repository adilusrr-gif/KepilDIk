"""Exercise the two-party demo through the public HTTP interface and a fresh database."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from demo_sessions import DemoSessions


class FirstOrder(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        entry = Path(__file__).resolve().parents[1] / "server.py"
        server = subprocess.Popen(
            [sys.executable, str(entry), "--port", "0", "--db", str(Path(temp.name) / "order.db")],
            cwd=temp.name, stdout=subprocess.PIPE, text=True,
        )
        self.addCleanup(server.stdout.close)
        self.addCleanup(server.wait, 5)
        self.addCleanup(server.terminate)
        self.origin = server.stdout.readline().strip().rstrip("/")
        self.assertTrue(self.origin.startswith("http://127.0.0.1:"))
        self.sessions = DemoSessions(self.origin)

    def request(self, method, path, payload=None, expected=200):
        body = None if payload is None else json.dumps(payload).encode()
        req = Request(self.origin + path, method=method, data=body,
                      headers=self.sessions.headers(path))
        try:
            response = urlopen(req, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            value = json.load(response)
            self.assertEqual(response.status, expected, value)
            return value

    def test_welcome_and_auth_assets_are_served_without_account(self):
        for attempt in range(2):
            with urlopen(self.origin + "/", timeout=5) as response:
                page = response.read().decode("utf-8")
                self.assertIn('id="welcome"', page)
                self.assertIn('id="intro-start"', page)
                self.assertIn('id="auth-form"', page)
            for path, content in [("/auth.js", 'new Audio(`/audio/intro-${current + 1}.mp3`)'),
                                  ("/auth.css", "@media(max-width:420px)")]:
                with urlopen(self.origin + path, timeout=5) as response:
                    self.assertIn(content, response.read().decode("utf-8"))

    def test_recorded_narration_matches_manifest_and_repeats_without_generation(self):
        folder = Path(__file__).resolve().parents[1] / "web" / "audio"
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(len(manifest["clips"]), 5)
        self.assertEqual(manifest["voice"], "Alexey")
        for clip in manifest["clips"]:
            for attempt in range(2):
                with urlopen(self.origin + "/audio/" + clip["file"], timeout=5) as response:
                    audio = response.read()
                    self.assertEqual(response.headers.get_content_type(), "audio/mpeg")
                    self.assertEqual(hashlib.sha256(audio).hexdigest(), clip["sha256"])
                    self.assertGreater(len(audio), 1000)
        for invalid in ("/audio/intro-0.mp3", "/audio/intro-6.mp3", "/audio/manifest.json", "/audio/../server.py"):
            with self.assertRaises(HTTPError) as error:
                urlopen(self.origin + invalid, timeout=5)
            self.assertEqual(error.exception.code, 404)

    def test_two_people_qualify_negotiate_approve_then_change_scope(self):
        urls = self.request("POST", "/api/rooms", {}, 201)
        self.sessions.accept(urls)
        buyer = "/api" + urls["customer_url"]
        provider = "/api" + urls["contractor_url"]
        version = self.request("GET", buyer)["version"]
        evidence = dict(specialty="Дизайн каталога", evidence_title="Образец карточки",
                        evidence="Учебный пример с PNG и макетом Figma")
        state = self.request("PUT", provider + "/qualification", dict(version=version, **evidence))
        review = {"version": state["version"], "decision": "changes_requested", "comment": "Укажите размер PNG"}
        self.request("POST", provider + "/qualification/review", review, 403)
        state = self.request("POST", buyer + "/qualification/review", review)
        self.assertEqual(state["qualification"]["status"], "changes_requested")
        evidence["evidence"] += ". Размер PNG 1200×1200."
        state = self.request("PUT", provider + "/qualification", dict(version=state["version"], **evidence))

        form = {"subject": "Подготовка карточек товаров для каталога", "currency": "KZT", "items": [
            {"name": "Карточка товара", "quantity": 6, "unit": "шт.", "rate": 8000,
             "acceptance": "На каждую карточку переданы PNG 1200×1200 и исходник Figma."}]}
        state = self.request("PUT", buyer, {"version": state["version"], "form": form})
        form["items"][0]["rate"] = 10000
        state = self.request("PUT", provider, {"version": state["version"], "form": form})
        self.assertIsNone(state["draft"]["amount"])
        self.assertTrue(state["draft"]["issues"])
        state = self.request("PUT", buyer, {"version": state["version"], "form": form})
        self.assertEqual(state["draft"]["amount"], 60000)
        self.request("POST", buyer + "/approve", {"version": state["version"]}, 409)
        state = self.request("POST", buyer + "/qualification/review",
                             {"version": state["version"], "decision": "approved", "comment": ""})
        version = state["version"]
        state = self.request("POST", provider + "/approve", {"version": version})
        self.assertEqual(state["status"], "draft")
        state = self.request("POST", buyer + "/approve", {"version": version})
        self.assertEqual(state["status"], "agreed")
        self.assertEqual(self.request("GET", provider)["approvals"], {"customer": True, "contractor": True})

        issued = self.request("POST", buyer + "/document", {"version":version})["documents"][0]
        pdf_path = provider + f"/document/{version}/pdf"
        with urlopen(Request(self.origin + pdf_path, headers=self.sessions.headers(pdf_path)), timeout=5) as result:
            self.assertEqual(hashlib.sha256(result.read()).hexdigest(), issued["sha256"])
        with urlopen(self.origin + issued["verify"], timeout=5) as result:
            self.assertIn("Актуальная редакция", result.read().decode("utf-8"))
        with self.assertRaises(HTTPError) as anonymous:
            urlopen(self.origin + pdf_path, timeout=5)
        self.assertEqual(anonymous.exception.code, 401)
        anonymous.exception.close()

        form["items"][0]["quantity"] = 7
        state = self.request("PUT", buyer, {"version": version, "form": form})
        self.assertFalse(any(state["approvals"].values()))
        self.assertIsNone(state["draft"]["amount"])
        self.request("POST", provider + "/approve", {"version": version}, 409)
        with urlopen(self.origin + issued["verify"], timeout=5) as result:
            self.assertIn("Архивная редакция", result.read().decode("utf-8"))
