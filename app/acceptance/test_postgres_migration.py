"""Real SQLite-to-PostgreSQL cutover using a disposable schema and synthetic files."""

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from urllib.request import Request, urlopen

import psycopg

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from test_database import temporary_database


class PostgresMigration(unittest.TestCase):
    def setUp(self):
        self.dsn = self.enterContext(temporary_database())
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.old = self.work / "демо.sqlite3"
        self.pdf = b"%PDF-1.4\x00\xfe\xff"
        self.cms = b"\x00\xc0\x01\x02signed"
        with closing(sqlite3.connect(self.old)) as conn, conn:
            conn.executescript("""
                CREATE TABLE accounts(id INTEGER PRIMARY KEY AUTOINCREMENT, login, canonical_login, salt, verifier, iterations);
                CREATE TABLE rooms(id INTEGER PRIMARY KEY, version, customer_key, contractor_key, customer,
                    contractor, customer_ok, contractor_ok, qualification);
                CREATE TABLE room_members(room_id, role, user_id, due_date);
                CREATE TABLE account_room_links(room_id, role, token);
                CREATE TABLE document_exports(id, room_id, version, issued, pdf, digest);
                CREATE TABLE document_signatures(export_id, role, signer_ref, container, container_digest, checked, verdict);
                CREATE TABLE professional_profiles(owner, version, draft, public_key, published);
                CREATE TABLE professional_files(owner, digest, name, mime, content);
                CREATE TABLE room_creation_receipts(user_id, request_hash, nonce, room_id);
                CREATE TABLE manager_messages(id INTEGER PRIMARY KEY, room_id, role, request_id, version, mode,
                    question, answer, provider, claim, reserved_at);
                CREATE TABLE agreement_previews(room_id, role, request_id, input_hash, created_at, result);
                CREATE TABLE auth_attempts(ip, stamp);
                CREATE TABLE auth_sessions(token_hash, user_id, expires);
                CREATE TABLE account_terms_acceptances(account_id, version, accepted_at_utc);
                CREATE TABLE room_party_details(room_id, role, name, signer, authority);
                INSERT INTO accounts VALUES(7,'Тест','тест',x'00ff',x'feaa',600000);
                INSERT INTO accounts VALUES(12,'Тест2','тест2',x'01aa',x'10ff',600000);
                UPDATE sqlite_sequence SET seq=27 WHERE name='accounts';
                INSERT INTO rooms VALUES(93,3,'hash-a','hash-b','{"subject":"Стол"}','{}',1,1,'{"status":"approved"}');
                INSERT INTO room_members VALUES(93,'customer',7,'2027-11-01'),(93,'contractor',12,NULL);
                INSERT INTO account_room_links VALUES(93,'customer','synthetic-stable-link');
                INSERT INTO manager_messages VALUES(45,93,'customer','req1',3,'rules','Сумма?','10 ₸',NULL,NULL,567);
                INSERT INTO agreement_previews VALUES(93,'customer','req2','hash',200,'{"action":"scan"}');
                INSERT INTO room_creation_receipts VALUES(7,'req3',x'00ff75',93);
                INSERT INTO auth_attempts VALUES('127.0.0.1',99),('127.0.0.1',99);
                INSERT INTO auth_sessions VALUES('synthetic-session',7,1900000000);
                INSERT INTO account_terms_acceptances VALUES(7,'1',123);
                INSERT INTO room_party_details VALUES(93,'customer','Демо','Демо','Учебный пример');
                INSERT INTO professional_profiles VALUES(12,2,'{}','synthetic-public-profile','{}');
            """)
            digest = hashlib.sha256(self.pdf).hexdigest()
            conn.execute("INSERT INTO document_exports VALUES('sample',93,3,'UTC',?,?)", (self.pdf, digest))
            conn.execute("INSERT INTO document_signatures VALUES('sample','customer',?,?,?,NULL,NULL)",
                         (b"\x00\xfa", self.cms, hashlib.sha256(self.cms).hexdigest()))
            conn.execute("INSERT INTO professional_files VALUES(12,?,'файл.pdf','application/pdf',?)", (digest,self.pdf))

    def cli(self, *options, success=True):
        result = subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "tools/migrate_sqlite.py"),
                                 str(self.old), *options], cwd=self.work, env={**os.environ, "DATABASE_URL": self.dsn},
                                capture_output=True, encoding="utf-8", timeout=40)
        self.assertEqual(result.returncode, 0 if success else 1, result.stderr)
        self.assertNotIn("synthetic-session", result.stdout + result.stderr)
        self.assertNotIn("synthetic-stable-link", result.stdout + result.stderr)
        return result

    def test_cli_preview_rollback_binary_copy_replay_and_sequence(self):
        original = self.old.read_bytes()
        self.cli()  # default is a full rehearsal
        with psycopg.connect(self.dsn) as conn:
            self.assertIsNone(conn.execute("SELECT to_regclass('rooms')").fetchone()[0])
        self.cli("--apply")
        self.cli("--apply")
        self.cli("--verify")
        self.assertEqual(self.old.read_bytes(), original)
        with psycopg.connect(self.dsn) as conn:
            self.assertEqual(conn.execute("SELECT pdf FROM document_exports").fetchone()[0], self.pdf)
            self.assertEqual(conn.execute("SELECT container FROM document_signatures").fetchone()[0], self.cms)
            self.assertEqual(conn.execute("SELECT content FROM professional_files").fetchone()[0], self.pdf)
            self.assertEqual(conn.execute("SELECT nonce FROM room_creation_receipts").fetchone()[0], b"\x00\xffu")
            self.assertEqual(conn.execute("SELECT count(*) FROM auth_attempts").fetchone()[0], 2)
            next_id = conn.execute("""INSERT INTO accounts(login,canonical_login,salt,verifier,iterations)
                VALUES('another','another','a','b',600000) RETURNING id""").fetchone()[0]
            self.assertGreater(next_id, 27)
        self.cli("--apply", success=False)
        with psycopg.connect(self.dsn) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM accounts").fetchone()[0], 3)

    def test_invalid_source_rolls_back_then_retries_and_changed_bytes_are_rejected(self):
        with closing(sqlite3.connect(self.old)) as conn, conn:
            conn.execute("UPDATE professional_files SET owner=9000")
        self.cli("--apply", success=False)
        with psycopg.connect(self.dsn) as conn:
            self.assertIsNone(conn.execute("SELECT to_regclass('rooms')").fetchone()[0])
        with closing(sqlite3.connect(self.old)) as conn, conn:
            conn.execute("UPDATE professional_files SET owner=12")
        self.cli("--apply")
        with psycopg.connect(self.dsn) as conn:
            conn.execute("UPDATE document_signatures SET container=%s", (b"changed",))
        self.cli("--verify", success=False)
        self.cli("--apply", success=False)
        with psycopg.connect(self.dsn) as conn:
            self.assertEqual(conn.execute("SELECT container FROM document_signatures").fetchone()[0], b"changed")

    def test_existing_session_room_links_pdf_and_cms_through_http(self):
        sys.path.insert(0, str(ROOT / "app/tests"))
        from test_manager_api import background_server

        # These values exist only in this disposable local fixture.
        session, invite, account_link = "t" * 43, "i" * 43, "r" * 43
        def digest(value):
            return hashlib.sha256(value.encode()).hexdigest()

        with closing(sqlite3.connect(self.old)) as conn, conn:
            conn.execute("UPDATE auth_sessions SET token_hash=?", (digest(session),))
            conn.execute("UPDATE rooms SET customer_key=?", (digest(invite),))
            conn.execute("UPDATE account_room_links SET token=?", (account_link,))
        self.cli("--apply")
        origin = self.enterContext(background_server(self.dsn))
        def get(path):
            req = Request(origin + path, headers={"Cookie": "agreement_session=" + session})
            with urlopen(req, timeout=10) as resp:
                self.assertEqual(resp.status, 200)
                return resp.read()

        self.assertEqual(json.loads(get("/api/auth/me"))["login"], "Тест")
        for token in (invite, account_link):
            room = json.loads(get("/api/room/" + token))
            self.assertEqual((room["role"], room["version"], room["customer"]["subject"]), ("customer", 3, "Стол"))
        doc = "/api/room/" + invite + "/document/3/"
        self.assertEqual(get(doc + "pdf"), self.pdf)
        self.assertEqual(get(doc + "signature/customer"), self.cms)

    def test_older_layout_keeps_original_urls_and_safely_reopens_room(self):
        with closing(sqlite3.connect(self.old)) as conn, conn:
            for table, field in [("rooms", "qualification"), ("manager_messages", "provider"),
                                 ("document_signatures", "container_digest"), ("room_members", "due_date")]:
                conn.execute(f"ALTER TABLE {table} DROP COLUMN {field}")
        self.cli("--apply")
        self.cli("--verify")
        with psycopg.connect(self.dsn) as conn:
            room = conn.execute("SELECT version,customer_ok,contractor_ok,qualification,customer_key FROM rooms").fetchone()
            self.assertEqual(room[:3], (4,0,0))
            self.assertEqual(json.loads(room[3])["status"], "empty")
            self.assertEqual(room[4], "hash-a")
            links = dict(conn.execute("SELECT role,token FROM account_room_links"))
            self.assertEqual(links["customer"], "synthetic-stable-link")
            self.assertEqual(len(links["contractor"]), 43)
            self.assertEqual(conn.execute("SELECT container_digest FROM document_signatures").fetchone()[0],
                             hashlib.sha256(self.cms).hexdigest())
