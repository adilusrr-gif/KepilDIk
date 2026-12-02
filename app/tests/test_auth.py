"""Account and role boundaries exercised using public HTTP endpoints."""
from contextlib import closing
import json
import secrets
import sqlite3
import time
from pathlib import Path
import os
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_manager_api import background_server


class RoomRoles(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(tempfile.TemporaryDirectory())) / "rooms.sqlite3"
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
        _, headers = self.call("POST", "/api/auth/register", data={"login": login, "password": self.password}, status=201)
        cookie = headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        return cookie.split(";", 1)[0]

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
        self.call("POST", "/api/auth/register", data={"login": "demo", "password": "123456789012"}, status=400)
        first = self.register("Алия")
        self.call("POST", "/api/auth/register", data={"login": "АЛИЯ", "password": self.password}, status=409)
        self.call("POST", "/api/auth/logout", first, {})
        self.call("GET", "/api/auth/me", first, status=401)
        self.call("POST", "/api/auth/login", data={"login":"алия", "password":"Incorrect"}, status=401)
        me, headers = self.call("POST", "/api/auth/login", data={"login":"алия", "password":self.password})
        self.assertEqual(me["login"], "Алия")
        token = headers["Set-Cookie"].split(";",1)[0]
        self.assertNotEqual(first, token)
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("UPDATE auth_sessions SET expires=?", (int(time.time())-1,))
        self.call("GET", "/api/auth/me", token, status=401)

    def test_party_details_are_role_bound_and_invalidate_approvals(self):
        buyer, seller = self.register("sample-client"), self.register("sample-vendor")
        urls, _ = self.call("POST", "/api/rooms", buyer, {}, 201)
        left, right = ["/api" + urls[k] for k in ("customer_url", "contractor_url")]
        self.call("POST", right + "/join", seller, {})
        with closing(sqlite3.connect(self.db)) as conn, conn:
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
        with closing(sqlite3.connect(self.db)) as conn, conn:
            urls = server.create_room(conn)
            qualified = dict(server.EMPTY_QUALIFICATION, status="approved", specialty="test")
            conn.execute("UPDATE rooms SET customer_ok=1,contractor_ok=1,qualification=?", (json.dumps(qualified),))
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
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.executemany("INSERT INTO auth_attempts VALUES(?,?)", [("127.0.0.1", int(time.time()))]*30)
        self.call("POST", "/api/auth/login", data={"login": "synthetic", "password": self.password}, status=429)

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
            creds = {"login": "proxy-user", "password": self.password}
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
