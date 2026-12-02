"""Accounts, expiring local sessions and per-room role assignments."""
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import time
import unicodedata
from http.cookies import CookieError, SimpleCookie

SESSION_TTL = 12 * 60 * 60
ITERATIONS = 600_000
TERMS_VERSION = "2026-12-02"


class AuthError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def initialize(conn):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS accounts(
            id INTEGER PRIMARY KEY, login TEXT NOT NULL, canonical_login TEXT UNIQUE NOT NULL,
            salt BLOB NOT NULL, verifier BLOB NOT NULL, iterations INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS auth_sessions(
            token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES accounts(id), expires INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS account_terms_acceptances(
            account_id INTEGER NOT NULL REFERENCES accounts(id), version TEXT NOT NULL,
            accepted_at_utc INTEGER NOT NULL, PRIMARY KEY(account_id,version));
        CREATE TABLE IF NOT EXISTS room_members(
            room_id INTEGER NOT NULL REFERENCES rooms(id), role TEXT NOT NULL CHECK(role IN ('customer','contractor')),
            user_id INTEGER NOT NULL REFERENCES accounts(id), PRIMARY KEY(room_id,role), UNIQUE(room_id,user_id));
        CREATE TABLE IF NOT EXISTS account_room_links(
            room_id INTEGER NOT NULL REFERENCES rooms(id), role TEXT NOT NULL,
            token TEXT UNIQUE NOT NULL, PRIMARY KEY(room_id,role));
        CREATE TABLE IF NOT EXISTS room_party_details(
            room_id INTEGER NOT NULL REFERENCES rooms(id), role TEXT NOT NULL CHECK(role IN ('customer','contractor')),
            name TEXT NOT NULL, signer TEXT NOT NULL, authority TEXT NOT NULL, PRIMARY KEY(room_id,role));
        CREATE TABLE IF NOT EXISTS auth_attempts(ip TEXT NOT NULL, stamp INTEGER NOT NULL);
        CREATE INDEX IF NOT EXISTS attempts_at ON auth_attempts(stamp);
    """)

    for member in conn.execute("SELECT room_id, role FROM room_members").fetchall():
        ensure_room_link(conn, member[0], member[1])


def ensure_room_link(conn, room_id, role):
    # Account navigation links never replace invitations and still require membership.
    conn.execute("INSERT OR IGNORE INTO account_room_links(room_id,role,token) VALUES(?,?,?)",
                 (room_id, role, secrets.token_urlsafe(32)))


def throttle(conn, ip):
    now = int(time.time())
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM auth_attempts WHERE stamp<=?", (now - 300,))
        if conn.execute("SELECT COUNT(*) FROM auth_attempts WHERE ip=?", (ip,)).fetchone()[0] >= 30:
            raise AuthError(429, "Слишком много попыток. Повторите через пять минут.")
        conn.execute("INSERT INTO auth_attempts VALUES(?,?)", (ip, now))


def _hash(value):
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def session_hash(cookie):
    try:
        jar = SimpleCookie()
        jar.load(cookie or "")
        token = jar["agreement_session"].value
    except (CookieError, KeyError):
        return None
    return _hash(token) if re.fullmatch(r"[a-zA-Z0-9_-]{43}", token) else None


def current_user(conn, cookie):
    key = session_hash(cookie)
    if key:
        return conn.execute("""SELECT a.id, a.login FROM accounts AS a JOIN auth_sessions AS s
            ON a.id=s.user_id WHERE s.token_hash=? AND s.expires>?""", (key, int(time.time()))).fetchone()


def credentials(conn, action, body, old_cookie):
    if body.get("accepted_terms_version") != TERMS_VERSION:
        raise AuthError(400, "Откройте актуальные условия платформы и подтвердите согласие с ними.")
    login, password = body.get("login"), body.get("password")
    if not isinstance(login, str) or not isinstance(password, str):
        raise AuthError(400, "Укажите логин и пароль.")
    login = unicodedata.normalize("NFKC", login.strip())
    if not re.fullmatch(r"[\w.-]{3,64}", login) or not password or len(password) > 256:
        raise AuthError(400, "Логин — от 3 до 64 букв, цифр или знаков ._-; пароль — до 256 символов.")
    try:
        password_bytes = password.encode("utf-8")
    except UnicodeEncodeError:
        raise AuthError(400, "Пароль содержит недопустимый символ.") from None
    canonical = login.casefold()
    if action == "register":
        folded = password.casefold().strip()
        predictable = folded.isdecimal() or folded in ("password12345", "password123456", "qwerty123456", "пароль123456")
        if len(folded) < 12 or len(set(folded)) < 5 or canonical == folded or predictable:
            raise AuthError(400, "Используйте пароль от 12 символов с разными буквами, цифрами или знаками.")
        salt = secrets.token_bytes(16)
        verifier = hashlib.pbkdf2_hmac("sha256", password_bytes, salt, ITERATIONS)
        try:
            uid = conn.execute("INSERT INTO accounts(login,canonical_login,salt,verifier,iterations) VALUES(?,?,?,?,?)",
                               (login, canonical, salt, verifier, ITERATIONS)).lastrowid
        except sqlite3.IntegrityError:
            raise AuthError(409, "Этот логин уже занят.") from None
    else:
        row = conn.execute("SELECT * FROM accounts WHERE canonical_login=?", (canonical,)).fetchone()
        value = hashlib.pbkdf2_hmac("sha256", password_bytes, row["salt"] if row else bytes(16),
                                    row["iterations"] if row else ITERATIONS)
        if row is None or not hmac.compare_digest(row["verifier"], value):
            raise AuthError(401, "Неверный логин или пароль.")
        uid, login = row["id"], row["login"]
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    conn.execute("""INSERT INTO account_terms_acceptances(account_id, version, accepted_at_utc)
                    VALUES(?,?,?) ON CONFLICT(account_id,version) DO NOTHING""", (uid, TERMS_VERSION, now))
    conn.execute("DELETE FROM auth_sessions WHERE expires<=? OR token_hash=?", (now, session_hash(old_cookie)))
    conn.execute("INSERT INTO auth_sessions VALUES(?,?,?)", (_hash(token), uid, now + SESSION_TTL))
    return {"id": uid, "login": login}, token


def cookie_value(token, secure=False):
    ttl = SESSION_TTL if token else 0
    return f"agreement_session={token or ''}; Path=/; HttpOnly; SameSite=Strict; Max-Age={ttl}" + ("; Secure" if secure else "")


def membership(conn, row, role, uid):
    """Classify an invitation without acquiring it."""
    members = dict(conn.execute("SELECT role,user_id FROM room_members WHERE room_id=?", (row["id"],)))
    if role in members:
        return "member" if members[role] == uid else "denied"
    return "denied" if uid in members.values() else "invited"


def join(conn, row, role, uid):
    status = membership(conn, row, role, uid)
    if status == "denied":
        raise AuthError(403, "Эта роль недоступна вашему аккаунту.")
    if status == "member":
        ensure_room_link(conn, row["id"], role)
        return
    if not conn.execute("SELECT 1 FROM room_members WHERE room_id=?", (row["id"],)).fetchone():
        # A legacy link-only room has no accountable approver. Keep the content for review.
        qualification = json.loads(row["qualification"])
        if qualification["status"] in ("approved", "changes_requested") or row["customer_ok"] or row["contractor_ok"]:
            if qualification["status"] in ("approved", "changes_requested"):
                qualification.update(status="submitted", comment="")
            conn.execute("""UPDATE rooms SET qualification=?,version=version+1,customer_ok=0,contractor_ok=0
                            WHERE id=?""", (json.dumps(qualification, ensure_ascii=False), row["id"]))
    conn.execute("INSERT INTO room_members(room_id,role,user_id) VALUES(?,?,?)", (row["id"], role, uid))
    ensure_room_link(conn, row["id"], role)


def party_details(conn, room_id):
    parties = {role: {"name": "", "signer": "", "authority": ""} for role in ("customer", "contractor")}
    for role, name, signer, authority in conn.execute(
        "SELECT role,name,signer,authority FROM room_party_details WHERE room_id=?", (room_id,)
    ):
        parties[role] = {"name": name, "signer": signer, "authority": authority}
    return parties


def update_party(conn, row, role, body):
    fields = ("name", "signer", "authority")
    if set(body) != {"version", *fields} or type(body["version"]) is not int:
        raise AuthError(400, "Передайте редакцию и три поля своей стороны.")
    details = {}
    for field in fields:
        value = body[field]
        if not isinstance(value, str) or len(value) > 240 or any(not ch.isprintable() for ch in value):
            raise AuthError(400, "Каждое поле должно содержать до 240 печатных символов.")
        details[field] = value.strip()
    if details == party_details(conn, row["id"])[role]:
        return
    if body["version"] != row["version"]:
        raise AuthError(409, "Редакция изменилась. Проверьте данные новой редакции перед сохранением.")
    conn.execute("""INSERT INTO room_party_details(room_id,role,name,signer,authority) VALUES(?,?,?,?,?)
                    ON CONFLICT(room_id,role) DO UPDATE SET
                    name=excluded.name,signer=excluded.signer,authority=excluded.authority""",
                 (row["id"], role, *(details[field] for field in fields)))
    conn.execute("UPDATE rooms SET version=version+1,customer_ok=0,contractor_ok=0 WHERE id=?", (row["id"],))
