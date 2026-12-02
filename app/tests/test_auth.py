"""Account and role boundaries exercised using public HTTP endpoints."""
from concurrent.futures import ThreadPoolExecutor
import base64
import hashlib
import json
import secrets
import psycopg
import time
from pathlib import Path
import os
import sys
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_manager_api import background_server
from test_database import temporary_database
import database
from auth import TERMS_VERSION


class RoomRoles(unittest.TestCase):
    def setUp(self):
        self.db = self.enterContext(temporary_database())
        self.origin = self.enterContext(background_server(self.db))
        self.password = secrets.token_urlsafe(24)

    def call(self, method, path, cookie=None, data=None, status=200):
        headers = {"Content-Type": "application/json"}
        if cookie:
            headers["Cookie"] = cookie
        body = json.dumps(data).encode() if data is not None else None
        try:
            result = urlopen(Request(self.origin + path, data=body, headers=headers, method=method), timeout=6)
        except HTTPError as error:
            result = error
        with result:
            value = result.read()
            self.assertEqual(result.status, status, value[:512])
            if result.headers.get_content_type() == "application/json":
                value = json.loads(value)
            return value, result.headers

    def register(self, login):
        _, headers = self.call("POST", "/api/auth/register", data=self.credentials(login), status=201)
        cookie = headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        return cookie.split(";", 1)[0]

    def credentials(self, login, password=None):
        return {"login": login, "password": self.password if password is None else password,
                "accepted_terms_version": TERMS_VERSION}

    def test_room_creation_retry_is_atomic_private_and_survives_restart(self):
        first = self.register("demo-first")
        second = self.register("demo-second")
        data = {"request_id": secrets.token_hex(32)}

        def create(cookie):
            return self.call("POST", "/api/rooms", cookie, data, status=201)[0]

        with ThreadPoolExecutor(2) as pool:
            first_links, retry = list(pool.map(create, [first, first]))
        self.assertEqual(first_links, retry)
        second_links = create(second)
        self.assertNotEqual(first_links, second_links)
        self.call("GET", "/api" + first_links["customer_url"], second, status=403)
        for invalid in ({"request_id": ""}, {"request_id": None}, {"request_id": "bad"}):
            self.call("POST", "/api/rooms", first, invalid, status=400)
        for cookie in (first, second):
            listing, _ = self.call("GET", "/api/contracts", cookie)
            self.assertEqual(len(listing["contracts"]), 1)
        with background_server(self.db) as restarted:
            self.origin = restarted
            self.assertEqual(create(first), first_links)
            self.call("POST", "/api" + first_links["contractor_url"] + "/join", second, {})

    def test_terms_required_for_each_authentication_and_first_acceptance_is_preserved(self):
        creds = self.credentials("demo-terms")
        without_consent = {name: value for name, value in creds.items() if name != "accepted_terms_version"}
        with psycopg.connect(self.db, autocommit=True) as conn:
            for data in (without_consent, dict(creds, accepted_terms_version="1999-01-01"),
                         dict(creds, accepted_terms_version=True)):
                _, headers = self.call("POST", "/api/auth/register", data=data, status=400)
                self.assertNotIn("Set-Cookie", headers)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0], 0)
            started = int(time.time())
            user, _ = self.call("POST", "/api/auth/register", data=creds, status=201)
            stored = conn.execute("SELECT account_id,version,accepted_at_utc FROM account_terms_acceptances").fetchall()
            self.assertEqual(len(stored), 1)
            self.assertEqual(stored[0][:2], (user["id"], TERMS_VERSION))
            self.assertLessEqual(started, stored[0][2])
            self.assertLessEqual(stored[0][2], int(time.time()))
            # Simulate an account from the previous edition, and keep its historic record.
            conn.execute("UPDATE account_terms_acceptances SET version='1999-01-01', accepted_at_utc=42")
            self.call("POST", "/api/auth/login", data=without_consent, status=400)
            self.call("POST", "/api/auth/login", data=dict(creds, accepted_terms_version="1999-01-01"), status=400)
            self.call("POST", "/api/auth/login", data=dict(creds, password="incorrect"), status=401)
            self.assertEqual(conn.execute("SELECT version FROM account_terms_acceptances").fetchall(), [("1999-01-01",)])
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM auth_sessions").fetchone()[0], 1)
            self.call("POST", "/api/auth/login", data=creds)
            conn.execute("UPDATE account_terms_acceptances SET accepted_at_utc=84 WHERE version=%s", (TERMS_VERSION,))
            self.call("POST", "/api/auth/login", data=creds)
            self.assertEqual(conn.execute(
                "SELECT version,accepted_at_utc FROM account_terms_acceptances ORDER BY version").fetchall(),
                [("1999-01-01", 42), (TERMS_VERSION, 84)])

    def test_terms_public_and_version_matches_authentication_form(self):
        path = "/terms/" + TERMS_VERSION
        page, _ = self.call("GET", "/")
        self.assertIn(f'href="{path}"'.encode(), page)
        self.assertIn(f'value="{TERMS_VERSION}"'.encode(), page)
        self.assertNotIn(b"__TERMS_VERSION__", page)
        terms, headers = self.call("GET", path)
        self.assertTrue(terms)
        self.assertEqual(headers.get_content_type(), "text/html")
        self.call("GET", "/terms/1999-01-01", status=404)
        self.call("GET", "/terms/private", status=404)

    def test_registration_recovers_if_terms_cannot_be_stored(self):
        with psycopg.connect(self.db) as conn:
            conn.execute("DROP TABLE account_terms_acceptances")
        creds = self.credentials("terms-retry")
        _, headers = self.call("POST", "/api/auth/register", data=creds, status=503)
        self.assertNotIn("Set-Cookie", headers)
        with psycopg.connect(self.db) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM auth_sessions").fetchone()[0], 0)
        import server
        server.initialize(self.db)
        self.call("POST", "/api/auth/register", data=creds, status=201)

    def test_history_links_survive_reinitialization_and_another_server(self):
        buyer = self.register("history-buyer")
        self.call("POST", "/api/rooms", buyer, {}, 201)
        first, _ = self.call("GET", "/api/contracts", buyer)
        import server
        server.initialize(self.db)
        server.initialize(self.db)
        with background_server(self.db) as second_origin:
            old_origin = self.origin
            try:
                self.origin = second_origin
                second, _ = self.call("GET", "/api/contracts", buyer)
                self.assertEqual(first, second)
                self.call("GET", "/api" + first["contracts"][0]["url"], buyer)
            finally:
                self.origin = old_origin

    def test_membership_guards_all_room_surfaces(self):
        self.call("POST", "/api/rooms", data={}, status=401)
        buyer, seller, outsider = (self.register(name) for name in ("Покупатель", "Подрядчик", "Третий"))
        urls, _ = self.call("POST", "/api/rooms", buyer, {}, 201)
        left, right = ["/api" + urls[k] for k in ("customer_url", "contractor_url")]
        self.call("GET", right, seller, status=403)
        self.call("POST", right + "/join", buyer, {}, 403)
        self.call("POST", right + "/join", seller, {})
        self.call("POST", right + "/join", seller, {})
        self.call("POST", right + "/join", outsider, {}, 403)
        for path in (left, left + "/manager", left + "/evidence", left + "/workflow", left + "/document"):
            self.call("GET", path, status=401)
            self.call("GET", path, outsider, status=403)
            self.call("GET", path, seller, status=403)
        self.call("GET", left, buyer)
        self.call("GET", right, seller)
        self.call("POST", right + "/qualification/review", seller, {"version": 1}, 403)
        self.call("POST", left + "/approve", outsider, {"version": 1}, 403)
        self.assertIn(b"auth-gate", self.call("GET", urls["customer_url"])[0])

    def test_password_login_logout_and_expired_session(self):
        self.call("POST", "/api/auth/register", data=self.credentials("demo", "123456789012"), status=400)
        first = self.register("Алия")
        self.call("POST", "/api/auth/register", data=self.credentials("АЛИЯ"), status=409)
        self.call("POST", "/api/auth/logout", first, {})
        self.call("GET", "/api/auth/me", first, status=401)
        self.call("POST", "/api/auth/login", data=self.credentials("алия", "Incorrect"), status=401)
        me, headers = self.call("POST", "/api/auth/login", data=self.credentials("алия"))
        self.assertEqual(me["login"], "Алия")
        token = headers["Set-Cookie"].split(";",1)[0]
        self.assertNotEqual(first, token)
        with psycopg.connect(self.db) as conn:
            conn.execute("UPDATE auth_sessions SET expires=%s", (int(time.time())-1,))
        self.call("GET", "/api/auth/me", token, status=401)

    def test_party_details_are_role_bound_and_invalidate_approvals(self):
        buyer, seller = self.register("sample-client"), self.register("sample-vendor")
        urls, _ = self.call("POST", "/api/rooms", buyer, {}, 201)
        left, right = ["/api" + urls[k] for k in ("customer_url", "contractor_url")]
        self.call("POST", right + "/join", seller, {})
        with psycopg.connect(self.db) as conn:
            conn.execute("UPDATE rooms SET customer_ok=1,contractor_ok=1")
        fields = {"name": "Учебная мастерская", "signer": "Учебный подписант", "authority": "Руководитель", "version": 1}
        self.call("PUT", left + "/party", seller, fields, 403)
        first, _ = self.call("PUT", left + "/party", buyer, fields)
        self.assertEqual(first["version"], 2)
        self.assertFalse(any(first["approvals"].values()))
        self.assertEqual(first["party_details"]["customer"]["name"], fields["name"])
        self.assertEqual(first["party_details"]["contractor"]["name"], "")
        duplicate, _ = self.call("PUT", left + "/party", buyer, fields)
        self.assertEqual(duplicate["version"], 2)
        self.call("PUT", right + "/party", seller, fields, 409)
        state, _ = self.call("GET", right, seller)
        self.assertEqual(state["party_details"], first["party_details"])

    def test_unclaimed_legacy_room_requires_separate_action_and_fresh_approvals(self):
        import server
        with database.connect(self.db) as conn, conn.transaction():
            urls = server.create_room(conn)
            qualified = dict(server.EMPTY_QUALIFICATION, status="approved", specialty="test")
            conn.execute("UPDATE rooms SET customer_ok=1,contractor_ok=1,qualification=%s", (json.dumps(qualified),))
        path = "/api" + urls["customer_url"]
        account = self.register("LegacyUser")
        self.call("GET", path + "/invitation", account)
        self.call("GET", path, account, status=403)
        self.call("POST", path + "/join", account, {})
        state, _ = self.call("GET", path, account)
        self.assertFalse(any(state["approvals"].values()))
        self.assertEqual(state["qualification"]["status"], "submitted")

    def test_auth_throttle(self):
        # Filling recent slots in the test DB avoids hashing 30 passwords.
        with psycopg.connect(self.db) as conn:
            conn.cursor().executemany("INSERT INTO auth_attempts VALUES(%s,%s)", [("127.0.0.1", int(time.time()))]*30)
        self.call("POST", "/api/auth/login", data=self.credentials("synthetic"), status=429)

    def test_professional_profile_files_are_private_and_survive_restart(self):
        owner, outsider = self.register("profile-owner"), self.register("other-account")
        empty, _ = self.call("GET", "/api/profile", owner)
        pdf = b"%PDF-1.4\nSynthetic certificate\n%%EOF"
        digest = hashlib.sha256(pdf).hexdigest()
        doc = {"kind": "Сертификат", "title": "Учебный сертификат", "file": {
            "name": "certificate.pdf", "content_type": "application/pdf", "data": base64.b64encode(pdf).decode()}}
        profile = {**empty["profile"], "name": "Демо", "documents": [doc],
                   "services": [{"category": "ИТ", "title": "Настройка оборудования"}]}
        proposal = {"version": empty["version"], "profile": profile}
        saved, _ = self.call("PUT", "/api/profile", owner, proposal)
        self.assertEqual(self.call("PUT", "/api/profile", owner, proposal)[0], saved)
        self.assertEqual(saved["profile"]["documents"][0]["file"], digest)
        public, _ = self.call("PUT", "/api/profile/publication", owner,
                              {"version": saved["version"], "publish": True})
        public_url = "/api" + public["public_url"]
        file_url = "/api/profile/files/" + digest
        with background_server(self.db) as restarted:
            self.origin = restarted
            self.assertEqual(self.call("GET", file_url, owner)[0], pdf)
            self.call("GET", file_url, outsider, status=404)
            self.assertNotIn("file", self.call("GET", public_url)[0]["documents"][0])
            self.call("PUT", "/api/profile/publication", owner, {"version": public["version"], "publish": False})
            self.call("GET", public_url, status=404)

    def test_explicit_https_proxy_authority_only_and_secure_cookie(self):
        from urllib.parse import urlsplit
        with patch.dict(os.environ, {"AGREEMENT_PUBLIC_ORIGIN": "https://contracts.example.test"}):
            public = "contracts.example.test"
            def through_proxy(host, origin, path="/api/auth/register", data=None, extra=None):
                headers = {"Host": host, "Origin": origin, "Content-Type": "application/json", **(extra or {})}
                request = Request(self.origin + path, headers=headers, data=json.dumps(data or {}).encode(), method="POST")
                try:
                    return urlopen(request, timeout=5)
                except HTTPError as failure:
                    return failure
            creds = self.credentials("proxy-user")
            with through_proxy(public, "http://" + public, data=creds) as denied:
                self.assertEqual(denied.status, 403)
            with through_proxy("other.example.test", "https://" + public, data=creds,
                               extra={"X-Forwarded-Host": public, "X-Forwarded-Proto": "https"}) as denied:
                self.assertEqual(denied.status, 403)
            with through_proxy(public, "https://" + public, data=creds) as accepted:
                self.assertEqual(accepted.status, 201)
                cookie = accepted.headers["Set-Cookie"]
                self.assertIn("; Secure", cookie)
            with through_proxy(public, "https://" + public, path="/api/auth/logout",
                               extra={"Cookie": cookie.split(";")[0]}) as ended:
                self.assertEqual(ended.status, 200)
                self.assertIn("; Secure", ended.headers["Set-Cookie"])
            with through_proxy(urlsplit(self.origin).netloc, self.origin, path="/api/auth/login", data=creds,
                               extra={"X-Forwarded-Proto": "https"}) as local:
                self.assertEqual(local.status, 200)
                self.assertNotIn("; Secure", local.headers["Set-Cookie"])
