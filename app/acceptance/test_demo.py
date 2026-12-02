"""Exercise the two-party demo through the public HTTP interface and a fresh database."""

import hashlib
from html.parser import HTMLParser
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


class RoomMarkup(HTMLParser):
    """Record which controls belong to inert templates in the served room."""

    def __init__(self):
        super().__init__()
        self.templates = []
        self.controls = []

    def handle_starttag(self, tag, attrs):
        element_id = dict(attrs).get("id")
        if tag == "template":
            self.templates.append(element_id)
        if element_id in ("manager", "manager-form", "manager-send"):
            self.controls.append((tag, element_id, tuple(self.templates)))

    def handle_endtag(self, tag):
        if tag == "template":
            self.templates.pop()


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

    def test_room_chat_is_only_present_in_the_assistant_template(self):
        room = self.request("POST", "/api/rooms", {}, 201)
        self.sessions.accept(room)
        for role, cookie in (("customer", self.sessions.buyer_cookie), ("contractor", self.sessions.vendor_cookie)):
            with self.subTest(role=role), urlopen(
                Request(self.origin + room[role + "_url"], headers={"Cookie": cookie}), timeout=5
            ) as page:
                markup = RoomMarkup()
                markup.feed(page.read().decode("utf-8"))
                markup.close()
                self.assertNotIn(("details", "manager", ()), markup.controls)
                for tag, element_id in (("form", "manager-form"), ("button", "manager-send")):
                    locations = [place for element, ident, place in markup.controls
                                 if (element, ident) == (tag, element_id)]
                    self.assertEqual(locations, [("room-chat-template",)])

    def test_welcome_and_auth_assets_are_served_without_account(self):
        for attempt in range(2):
            with urlopen(self.origin + "/", timeout=5) as response:
                page = response.read().decode("utf-8")
                self.assertIn('id="welcome"', page)
                self.assertIn('id="intro-start"', page)
                self.assertIn('id="auth-form"', page)
            for path, content in [("/auth.js", 'new Audio(`/audio/intro-${current + 1}.mp3`)'),
                                  ("/auth.css", ".welcome")]:
                with urlopen(self.origin + path, timeout=5) as response:
                    self.assertIn(content, response.read().decode("utf-8"))

    def test_five_welcome_photos_are_distinct_and_public(self):
        digests = set()
        for step in ("qualification", "scope", "manager", "scan", "approval"):
            url = f"{self.origin}/media/welcome/{step}.webp"
            with self.subTest(step=step):
                with urlopen(url, timeout=5) as response:
                    self.assertEqual(response.headers.get_content_type(), "image/webp")
                    photo = response.read()
                    self.assertEqual(photo[:4], b"RIFF")
                    self.assertEqual(photo[8:12], b"WEBP")
                    self.assertEqual(int.from_bytes(photo[4:8], "little") + 8, len(photo))
                    digests.add(hashlib.sha256(photo).digest())
                with urlopen(Request(url, method="HEAD"), timeout=5) as headers:
                    self.assertEqual(headers.headers.get_content_type(), "image/webp")
                    self.assertEqual(int(headers.headers["Content-Length"]), len(photo))
                    self.assertEqual(headers.read(), b"")
        self.assertEqual(len(digests), 5)
        with self.assertRaises(HTTPError) as error:
            urlopen(self.origin + "/media/welcome/other.webp", timeout=5)
        self.assertEqual(error.exception.code, 404)
        error.exception.close()

    def test_brand_links_open_public_welcome_and_preserve_session(self):
        class BrandLinks(HTMLParser):
            def __init__(self):
                super().__init__()
                self.link = None
                self.destinations = []

            def handle_starttag(self, tag, attrs):
                attr = dict(attrs)
                if tag == "a":
                    self.link = attr.get("href")
                if tag == "img" and attr.get("src") == "/logo-mark.png":
                    self.destinations.append(self.link)

            def handle_endtag(self, tag):
                if tag == "a":
                    self.link = None

        member = {"Cookie": self.sessions.buyer_cookie}
        room = self.request("POST", "/api/rooms", {}, 201)
        for route, headers in (("/", {}), (room["contractor_url"], {}), ("/", member),
                               (room["customer_url"], member), ("/terms/2026-12-02", {})):
            with self.subTest(route=route, signed_in=bool(headers)):
                with urlopen(Request(self.origin + route, headers=headers), timeout=5) as response:
                    logos = BrandLinks()
                    logos.feed(response.read().decode("utf-8"))
                    self.assertTrue(logos.destinations)
                    self.assertEqual(set(logos.destinations), {"/welcome"})
                with urlopen(Request(self.origin + logos.destinations[0], headers=headers), timeout=5) as welcome:
                    self.assertIn("Договоритесь.", welcome.read().decode("utf-8"))
        self.assertEqual(self.request("GET", "/api/auth/me")["login"], "demo-buyer")

    def test_assistant_is_on_authenticated_screens_and_uses_local_animation(self):
        rooms = self.request("POST", "/api/rooms", {}, 201)
        for route in ("/", rooms["customer_url"], rooms["contractor_url"], "/terms/2026-12-02"):
            for authenticated in (False, True):
                with self.subTest(route=route, authenticated=authenticated):
                    headers = {"Cookie": self.sessions.buyer_cookie} if authenticated else {}
                    with urlopen(Request(self.origin + route, headers=headers), timeout=5) as response:
                        self.assertEqual(b'src="/bot.js"' in response.read(), authenticated)
        for path, mime in [("/bot.js", "text/javascript"), ("/bot.css", "text/css"),
                           ("/media/kepildik-bot-poster.webp", "image/webp")]:
            with urlopen(self.origin + path, timeout=5) as response:
                self.assertEqual(response.headers.get_content_type(), mime)
                self.assertTrue(response.read(1))
        request = Request(self.origin + "/media/kepildik-bot.webm", headers={"Range": "bytes=0-3"})
        with urlopen(request, timeout=5) as response:
            self.assertEqual(response.status, 206)
            self.assertEqual(response.headers.get_content_type(), "video/webm")
            self.assertEqual(response.read(), bytes.fromhex("1a45dfa3"))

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

    def test_contract_history_is_private_and_links_reopen_same_room(self):
        def get(path, cookie=None, expected=200):
            headers = {"Cookie": cookie} if cookie else {}
            try:
                response = urlopen(Request(self.origin + path, headers=headers), timeout=5)
            except HTTPError as error:
                response = error
            with response:
                self.assertEqual(response.status, expected)
                return json.load(response)
        buyer_cookie = self.sessions.buyer_cookie
        vendor_cookie = self.sessions.vendor_cookie
        self.assertEqual(get("/api/contracts", buyer_cookie)["contracts"], [])
        urls = self.request("POST", "/api/rooms", {}, 201)
        before = get("/api/contracts", buyer_cookie)
        self.assertEqual(len(before["contracts"]), 1)
        self.assertEqual(get("/api/contracts", vendor_cookie)["contracts"], [])
        self.sessions.accept(urls)
        buyer = get("/api/contracts", buyer_cookie)["contracts"][0]
        vendor = get("/api/contracts", vendor_cookie)["contracts"][0]
        self.assertEqual(buyer["id"], vendor["id"])
        self.assertEqual((buyer["role"], vendor["role"]), ("customer", "contractor"))
        self.assertEqual(buyer["status"], "draft")
        self.assertIsNone(buyer["total"])
        self.assertEqual(get("/api/contracts", buyer_cookie), before)
        self.assertEqual(get("/api" + buyer["url"], buyer_cookie)["role"], "customer")
        self.assertEqual(get("/api" + vendor["url"], vendor_cookie)["role"], "contractor")
        outsider = self.sessions.register("outsider")
        self.assertEqual(get("/api/contracts", outsider)["contracts"], [])
        get("/api" + buyer["url"], outsider, 403)
        get("/api" + buyer["url"], vendor_cookie, 403)
        get("/api/contracts", expected=401)
        get("/api/room/invalid", buyer_cookie, 404)
        with urlopen(Request(self.origin + "/", headers={"Cookie":buyer_cookie}), timeout=5) as page:
            self.assertIn('id="history-toggle"', page.read().decode("utf-8"))
        for asset in ("/contracts.css", "/contracts.js"):
            with urlopen(self.origin + asset, timeout=5) as response:
                self.assertGreater(len(response.read()), 100)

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
        summary = self.request("GET", "/api/contracts")["contracts"][0]
        self.assertEqual((summary["status"], summary["total"], summary["subject"]),
                         ("agreed", 60000, form["subject"]))
        self.assertEqual(self.request("GET", provider)["approvals"], {"customer": True, "contractor": True})

        issued = self.request("POST", buyer + "/document", {"version":version})["documents"][0]
        for headers, has_assistant in [({}, False), (self.sessions.headers(buyer), True)]:
            with urlopen(Request(self.origin + issued["verify"], headers=headers), timeout=5) as result:
                self.assertEqual(b'src="/bot.js"' in result.read(), has_assistant)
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
