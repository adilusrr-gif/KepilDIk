"""Local two-party work agreement demo. Run with: python app/server.py"""

import argparse
import base64
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import time
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import cast
from urllib.parse import quote, urlsplit

import auth
import database
from database import initialize
import psycopg
import professional_profile
from agreement import draft
from evidence import validate_attachment
from manager_guidance import ai_context, answer_local, guide
from manager_provider import ProviderUnavailable, provider_info, provider_session


WEB = Path(__file__).resolve().parent / "web" / "index.html"
AUTH_VIDEOS = {"/media/auth-background.mp4": "video/mp4", "/media/auth-background.webm": "video/webm"}
STATIC_MEDIA = {
    **AUTH_VIDEOS,
    "/media/kepildik-bot.webm": "video/webm",
    "/media/kepildik-bot-poster.webp": "image/webp",
    **{f"/media/welcome/{step}.webp": "image/webp"
       for step in ("qualification", "scope", "manager", "scan", "approval")},
}
BOT_ASSETS = b'<link rel="stylesheet" href="/bot.css"><script defer src="/bot.js"></script>'
ROOM_ASSISTANT_ASSETS = (
    b'<link rel="stylesheet" href="/assistant-actions.css"><link rel="stylesheet" href="/assistant-scan.css">'
    b'<script defer src="/assistant-actions.js"></script><script defer src="/assistant-scan.js"></script>'
    b'<script defer src="/assistant-plan.js"></script>'
)


TOKEN = r"[A-Za-z0-9_-]{43}"
ROLES = ("customer", "contractor")
MAX_BODY = 256 * 1024
PRIVATE_NETWORKS = tuple(ipaddress.ip_network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
EMPTY_FORM = {"subject": "", "currency": "KZT", "items": []}
EMPTY_QUALIFICATION = {
    "specialty": "", "evidence_title": "", "evidence": "", "status": "empty", "comment": "", "attachment": None
}


class RequestError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def digest(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def account_page(page, user, *, room=False):
    """Mount the assistant in HTML served to an authenticated account."""
    if user is None:
        return page
    assets = (ROOM_ASSISTANT_ASSETS if room else b"") + BOT_ASSETS
    return page.replace(b"<title>", assets + b"<title>", 1)


def auth_page():
    page = WEB.with_name("auth.html").read_bytes().replace(b"__TERMS_VERSION__", auth.TERMS_VERSION.encode("ascii"))
    for url in AUTH_VIDEOS:
        if (WEB.parent / url[1:]).is_file():
            return page.replace(b"data-optional-background", f'data-src="{url}"'.encode("ascii"), 1)
    return page


def bind_host(value):
    message = "Укажите 127.0.0.1 или адрес интерфейса из диапазонов 10/8, 172.16/12, 192.168/16."
    try:
        address = ipaddress.IPv4Address(value)
    except ipaddress.AddressValueError:
        raise argparse.ArgumentTypeError(message) from None
    if str(address) != "127.0.0.1" and not any(address in network for network in PRIVATE_NETWORKS):
        raise argparse.ArgumentTypeError(message)
    return str(address)


def request_origin(host, address, port):
    """Allow only the listening authority or the configured TLS reverse proxy host."""
    host = host.lower()
    public = os.environ.get("AGREEMENT_PUBLIC_ORIGIN", "").strip()
    if public:
        try:
            parts = urlsplit(public)
            public_port = parts.port or 443
            public_host = (parts.hostname or "").encode("idna").decode("ascii").lower()
        except (ValueError, UnicodeError):
            pass
        else:
            if (parts.scheme == "https" and public_host and parts.username is None and parts.password is None
                    and parts.path in ("", "/") and not parts.query and not parts.fragment):
                authority = public_host if public_port == 443 else f"{public_host}:{public_port}"
                if host in {authority, f"{public_host}:{public_port}"}:
                    return "https://" + authority
    names = {address, "localhost"} if address == "127.0.0.1" else {address}
    authorities = {f"{name}:{port}" for name in names}
    if port == 80:
        authorities.update(names)
    if host in authorities:
        return "http://" + (host.removesuffix(":80") if port == 80 else host)
    raise RequestError(403, "Используйте адрес, указанный при запуске сервиса.")


def short_text(value, maximum):
    if not isinstance(value, str) or len(value) > maximum:
        raise RequestError(400, f"Текстовое поле должно содержать до {maximum} символов.")
    if "\x00" in value:
        raise RequestError(400, "Поле содержит недопустимый нулевой символ.")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise RequestError(400, "Поле содержит некорректные символы.") from None
    return value.strip()


def reminder_date(body):
    if set(body) != {"due_date"}:
        raise RequestError(400, "Передайте дату напоминания или null для удаления.")
    value = body["due_date"]
    if value is None:
        return None
    try:
        if date.fromisoformat(value).isoformat() == value:
            return value
    except (TypeError, ValueError):
        pass
    raise RequestError(400, "Укажите существующую календарную дату в формате ГГГГ-ММ-ДД.")


def account_reminders(conn, user_id):
    rows = conn.execute("""
        SELECT m.room_id, m.due_date, m.role, l.token, r.customer, r.contractor
        FROM room_members m
        JOIN rooms r ON r.id=m.room_id
        JOIN account_room_links l ON l.room_id=m.room_id AND l.role=m.role
        WHERE m.user_id=%s AND m.due_date IS NOT NULL
        ORDER BY m.due_date, m.room_id
        """, (user_id,))
    reminders = []
    for row in rows:
        own = json.loads(row[row["role"]]).get("subject")
        peer = "contractor" if row["role"] == "customer" else "customer"
        title = own or json.loads(row[peer]).get("subject") or "Новый договор"
        reminders.append({"room_id": row["room_id"], "title": title, "url": "/room/" + row["token"],
                          "due_date": row["due_date"]})
    return {"reminders": reminders}


def check_form(form):
    if not isinstance(form, dict) or set(form) != {"subject", "currency", "items"}:
        raise RequestError(400, "Нужны предмет работ, валюта и перечень позиций.")
    if form["currency"] != "KZT":
        raise RequestError(400, "Для этой версии поддерживаются тенге (KZT).")

    items = form["items"]
    if not isinstance(items, list) or len(items) > 100:
        raise RequestError(400, "Можно добавить до 100 позиций.")
    normalized = {"subject": short_text(form["subject"], 2000), "currency": "KZT", "items": []}
    for item in items:
        if not isinstance(item, dict) or set(item) != {"name", "unit", "acceptance", "quantity", "rate"}:
            raise RequestError(400, "Проверьте поля позиции работ.")
        row: dict[str, str | int | None] = {
            k: short_text(item[k], limit) for k, limit in (("name", 300), ("unit", 80), ("acceptance", 2000))
        }
        for key, maximum in (("quantity", 1_000_000), ("rate", 1_000_000_000)):
            value = item[key]
            if value is not None and (type(value) is not int or not 0 <= value <= maximum):
                raise RequestError(400, f"Поле {key} должно содержать целое число от 0 до {maximum}.")
            row[key] = value
        normalized["items"].append(row)
    return normalized


def state(row, role):
    forms = {r: json.loads(row[r]) for r in ROLES}
    approvals = {r: bool(row[r + "_ok"]) for r in ROLES}
    qualification = json.loads(row["qualification"])
    attachment = qualification.get("attachment")
    qualification["attachment"] = {k: v for k, v in attachment.items() if k != "data"} if attachment else None
    return {
        "role": role, "version": row["version"], **forms,
        "draft": draft(forms["customer"], forms["contractor"]),
        "qualification": qualification,
        "approvals": approvals, "status": "agreed" if all(approvals.values()) else "draft",
    }


def create_room(conn, user_id=None, request_id=None):
    nonce = request_hash = None
    if request_id is None:
        tokens = {role: secrets.token_urlsafe(32) for role in ROLES}
    else:
        # Serialize retries by this account, including its first receipt.
        conn.execute("SELECT id FROM accounts WHERE id=%s FOR NO KEY UPDATE", (user_id,))
        request_hash = digest(request_id)
        receipt = conn.execute("SELECT nonce FROM room_creation_receipts WHERE user_id=%s AND request_hash=%s",
                               (user_id, request_hash)).fetchone()
        nonce = receipt["nonce"] if receipt else secrets.token_bytes(32)
        tokens = {}
        for role in ROLES:
            raw = hmac.digest(bytes.fromhex(request_id), nonce + role.encode("ascii"), "sha256")
            tokens[role] = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
        if receipt:
            return {role + "_url": "/room/" + token for role, token in tokens.items()}
    blank = json.dumps(EMPTY_FORM)
    room = conn.execute(
        """INSERT INTO rooms(version,customer_key,contractor_key,customer,contractor,qualification)
           VALUES(1,%s,%s,%s,%s,%s) RETURNING id""",
        (digest(tokens["customer"]), digest(tokens["contractor"]), blank, blank, json.dumps(EMPTY_QUALIFICATION)),
    )
    if nonce is not None:
        conn.execute("INSERT INTO room_creation_receipts(user_id,request_hash,nonce,room_id) VALUES(%s,%s,%s,%s)",
                     (user_id, request_hash, nonce, room.fetchone()["id"]))
    return {role + "_url": "/room/" + token for role, token in tokens.items()}


def qualification_update(previous, body, operation):
    if operation == "qualify":
        fields: dict[str, str | dict | None] = {
            key: short_text(body.get(key), limit) for key, limit in
            (("specialty", 300), ("evidence_title", 500), ("evidence", 4000))
        }
        attachment = previous.get("attachment")
        if "attachment" in body:
            try:
                attachment = validate_attachment(body["attachment"])
            except ValueError as exc:
                raise RequestError(400, str(exc)) from None
        fields["attachment"] = attachment
        if not fields["specialty"] or not fields["evidence_title"] or not (fields["evidence"] or attachment):
            raise RequestError(400, "Укажите специализацию, название подтверждения и приложите файл или описание.")
        if all(previous.get(key) == value for key, value in fields.items()):
            return previous
        return {**fields, "status": "submitted", "comment": ""}

    decision = body.get("decision")
    comment = short_text(body.get("comment", ""), 2000)
    if decision not in ("approved", "changes_requested"):
        raise RequestError(400, "Выберите допуск или запрос уточнения.")
    if decision == "changes_requested" and not comment:
        raise RequestError(400, "Опишите, что исполнителю нужно уточнить.")
    if previous["status"] == decision and previous["comment"] == comment:
        return previous
    if previous["status"] != "submitted":
        raise RequestError(409, "Дождитесь заявки исполнителя на рассмотрение.")
    return {**previous, "status": decision, "comment": comment}


def room_for_token(conn, token, *, write=False, shared=False):
    key = digest(token)
    lock = " FOR UPDATE" if write else " FOR SHARE" if shared else ""
    row = conn.execute("SELECT * FROM rooms WHERE customer_key=%s OR contractor_key=%s" + lock, (key, key)).fetchone()
    if row is None:
        link = conn.execute("SELECT room_id,role FROM account_room_links WHERE token=%s", (token,)).fetchone()
        if link:
            return conn.execute("SELECT * FROM rooms WHERE id=%s" + lock, (link["room_id"],)).fetchone(), link["role"]
        raise RequestError(404, "Комната не найдена. Проверьте ссылку для входа.")
    role = "customer" if row["customer_key"] == key else "contractor"
    return row, role


def access_room(conn, row, role, operation, body):
    current = state(row, role)
    if operation == "read":
        return current
    required_role = {"qualify": "contractor", "review": "customer"}.get(operation)
    if required_role and required_role != role:
        raise RequestError(403, "Это действие доступно другой стороне.")

    version = body.get("version")
    if type(version) is not int:
        raise RequestError(400, "Передайте номер редакции условий.")
    if version != row["version"]:
        raise RequestError(409, "Условия уже изменились. Обновите страницу и сравните редакции.")
    if operation == "approve":
        if current["qualification"]["status"] != "approved":
            raise RequestError(409, "Сначала заказчик должен одобрить заявку исполнителя.")
        if current["draft"]["issues"]:
            raise RequestError(409, "Устраните расхождения и заполните обязательные условия.")
        if current["approvals"][role]:
            return current
        conn.execute(f"UPDATE rooms SET {role}_ok=1 WHERE id=%s", (row["id"],))
    elif operation in ("qualify", "review"):
        previous = json.loads(row["qualification"])
        qualification = qualification_update(previous, body, operation)
        if qualification == previous:
            return current
        conn.execute("UPDATE rooms SET qualification=%s,version=version+1,customer_ok=0,contractor_ok=0 WHERE id=%s",
                     (json.dumps(qualification, ensure_ascii=False), row["id"]))
    else:
        form = check_form(body.get("form"))
        if form == current[role]:
            return current
        conn.execute(f"UPDATE rooms SET {role}=%s, version=version+1, customer_ok=0, contractor_ok=0 WHERE id=%s",
                     (json.dumps(form, ensure_ascii=False), row["id"]))
    updated = conn.execute("SELECT * FROM rooms WHERE id=%s", (row["id"],)).fetchone()
    return state(updated, role)


def manager_view(conn, room_id, current):
    messages = conn.execute("""
        SELECT id, role, question, answer, version, mode,
               CASE WHEN mode='ai' THEN COALESCE(provider, 'legacy-local') END AS provider
        FROM manager_messages
        WHERE room_id=%s AND answer IS NOT NULL ORDER BY id
    """, (room_id,))
    return {"version": current["version"], "role": current["role"], "guide": guide(current),
            "messages": [dict(message) for message in messages]}


def manager_question(body):
    fields = {"version", "request_id", "question", "use_ai"}
    if set(body) not in (fields, fields | {"provider"}):
        raise RequestError(400, "Передайте вопрос, редакцию, режим ответа и идентификатор запроса.")
    if type(body["version"]) is not int or type(body["use_ai"]) is not bool:
        raise RequestError(400, "Проверьте редакцию и режим ответа.")
    request_id = body["request_id"]
    if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", request_id):
        raise RequestError(400, "Некорректный идентификатор вопроса.")
    question = short_text(body["question"], 1200)
    if not question:
        raise RequestError(400, "Введите вопрос менеджеру.")
    if body["use_ai"] and body.get("provider") not in ("ollama", "openai", "anthropic", "gemini"):
        raise RequestError(409, "Обновите чат и проверьте, какая модель ответит на вопрос.")
    if not body["use_ai"] and body.get("provider") is not None:
        raise RequestError(400, "Для ответа по правилам выбор API не требуется.")
    return question, ("ai" if body["use_ai"] else "rules")


def reserve_question(conn, room_id, current, body, mode, question):
    key = (room_id, current["role"], body["request_id"])
    existing = conn.execute("""
        SELECT * FROM manager_messages WHERE room_id=%s AND role=%s AND request_id=%s
    """, key).fetchone()
    now = int(time.time())
    if existing:
        if (existing["question"], existing["version"], existing["mode"], existing["provider"]) != (
            question, body["version"], mode, body.get("provider")
        ):
            raise RequestError(409, "Этот идентификатор уже относится к другому вопросу.")
        if existing["answer"] is not None:
            return None
        # An interrupted process leaves a reservation behind. Only its current owner can finish it.
        if now - existing["reserved_at"] < 300:
            raise RequestError(409, "Менеджер уже готовит ответ на этот вопрос. Обновите переписку.")
    if body["version"] != current["version"]:
        raise RequestError(409, "Условия изменились. Сверьте новую редакцию перед отправкой вопроса.")
    claim = secrets.token_hex(16)
    conn.execute("""
        INSERT INTO manager_messages(room_id,role,request_id,version,mode,question,claim,reserved_at,provider)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT(room_id,role,request_id) DO UPDATE SET claim=excluded.claim,reserved_at=excluded.reserved_at
    """, (*key, current["version"], mode, question, claim, now, body.get("provider")))
    return claim


def talk_to_manager(conn, token, method, body):
    # A read gets a consistent snapshot. A submission briefly reserves its ID, releases the
    # write lock while the provider runs, then checks that the advice still matches the room.
    with conn.transaction():
        row, role = room_for_token(conn, token, write=method == "POST", shared=method == "GET")
        room_id = row["id"]
        current = state(row, role)
        if method == "GET":
            return manager_view(conn, room_id, current)
        question, mode = manager_question(body)
        claim = reserve_question(conn, room_id, current, body, mode, question)
        if claim is None:
            return manager_view(conn, room_id, current)
    try:
        if mode == "ai":
            try:
                provider, generate = provider_session()
                if provider != body["provider"]:
                    raise RequestError(409, "API изменился. Обновите страницу и проверьте, кому отправляется вопрос.")
                recent = conn.execute("""
                    SELECT role, question, answer FROM manager_messages
                    WHERE room_id=%s AND version=%s AND provider=%s AND mode='ai' AND answer IS NOT NULL
                    ORDER BY id DESC LIMIT 4
                """, (room_id, current["version"], provider))
                history = [dict(message) for message in recent][::-1]
                answer = generate(ai_context(current), history, question)
            except ProviderUnavailable as exc:
                raise RequestError(503, str(exc) or "AI временно недоступен. Можно выбрать локальный ответ.") from None
        else:
            answer = answer_local(current, question)
        with conn.transaction():
            latest_row, _ = room_for_token(conn, token, write=True)
            latest = state(latest_row, role)
            if latest["version"] != current["version"] or latest["approvals"] != current["approvals"]:
                raise RequestError(409, "За время ответа условия или подтверждения изменились. Задайте вопрос по текущей редакции.")
            changed = conn.execute("""
                UPDATE manager_messages SET answer=%s, claim=NULL WHERE claim=%s AND room_id=%s
            """, (answer, claim, room_id)).rowcount
            if not changed:
                raise RequestError(409, "Вопрос уже обрабатывается повторно. Обновите переписку.")
            return manager_view(conn, room_id, latest)
    except Exception:
        # Failed/stale answers are invisible, and their request IDs can be retried right away.
        with conn.transaction():
            conn.execute("DELETE FROM manager_messages WHERE room_id=%s AND claim=%s AND answer IS NULL",
                         (room_id, claim))
        raise


RouteReply = tuple[int, dict] | tuple[int, bytes, str] | tuple[int, bytes, str, str]


class AgreementHTTPServer(ThreadingHTTPServer):
    database: str


class Handler(BaseHTTPRequestHandler):
    server_version = "KepilDik.kz"

    def log_message(self, format, *args):
        # The default access log includes secret room URLs.
        pass

    def reply(self, response: RouteReply):
        status, payload = response[0], response[1]
        content_type = "application/json; charset=utf-8" if len(response) == 2 else response[2]
        filename = response[3] if len(response) == 4 else None
        data = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.begin_reply(status, content_type, len(data))
        if filename is not None:
            safe_ext = re.sub("[^a-zA-Z0-9]", "", Path(filename).suffix)[:10]
            fallback = "document" + ("." + safe_ext if safe_ext else "")
            self.send_header("Content-Disposition", f"attachment; filename={fallback}; filename*=UTF-8''{quote(filename, safe='')}")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def begin_reply(self, status, content_type, length):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        cookie = getattr(self, "response_cookie", None)
        if cookie is not None:
            self.send_header("Set-Cookie", cookie)

    def stream_media(self, url):
        try:
            source = (WEB.parent / url[1:]).open("rb")
        except (FileNotFoundError, IsADirectoryError, PermissionError):
            raise RequestError(404, "Медиафайл недоступен.") from None
        with source:
            size = os.fstat(source.fileno()).st_size
            start, end, status = 0, size - 1, 200
            requested = self.headers.get("Range", "")
            if self.command == "GET" and requested.startswith("bytes=") and "If-Range" not in self.headers:
                match = re.fullmatch(r"bytes=([0-9]{0,19})-([0-9]{0,19})", requested)
                if match and any(match.groups()):
                    first, last = match.groups()
                    start = int(first) if first else max(0, size - int(last))
                    end = min(int(last), size - 1) if first and last else size - 1
                if not match or not any(match.groups()) or start > end:
                    self.begin_reply(416, STATIC_MEDIA[url], 0)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
                status = 206
            length = end - start + 1
            self.begin_reply(status, STATIC_MEDIA[url], length)
            self.send_header("Accept-Ranges", "bytes")
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            if self.command == "HEAD":
                return
            source.seek(start)
            try:
                while length > 0:
                    chunk = source.read(min(length, 64 * 1024))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    length -= len(chunk)
            except ConnectionError:
                # Browsers cancel a stream when seeking or leaving the page.
                pass

    def parse_body(self, maximum):
        if self.headers.get_content_type() != "application/json":
            raise RequestError(415, "Используйте формат JSON.")
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            raise RequestError(400, "Некорректная длина запроса.") from None
        if not 0 < length <= maximum:
            raise RequestError(413, "Превышен допустимый размер запроса либо отсутствует тело.")
        try:
            data = self.rfile.read(length)
            self.body_read = True
            body = json.loads(data.decode("utf-8"))
        except (ValueError, RecursionError):
            raise RequestError(400, "Не удалось прочитать JSON.") from None
        if not isinstance(body, dict):
            raise RequestError(400, "Запрос должен содержать объект JSON.")
        return body

    def drain_rejected_body(self):
        # Closing a socket with unread request bytes can reset it on Windows
        # before the peer receives our 4xx. Never wait on a large upload here.
        if self.command not in ("POST", "PUT") or self.body_read:
            return
        try:
            remaining = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return
        if not 0 < remaining <= 8192:
            return
        deadline = time.monotonic() + 0.3
        previous = self.connection.gettimeout()
        try:
            while remaining:
                budget = deadline - time.monotonic()
                if budget <= 0:
                    break
                self.connection.settimeout(budget)
                chunk = self.rfile.read1(remaining)
                if not chunk:
                    break
                remaining -= len(chunk)
        except OSError:
            pass
        finally:
            self.connection.settimeout(previous)

    def route(self) -> RouteReply | None:
        self.response_cookie = None
        server = cast(AgreementHTTPServer, self.server)
        address, port = server.server_address[:2]
        host = self.headers.get("Host", "")
        expected_origin = request_origin(host, address, port)
        self.secure_cookie = expected_origin.startswith("https://")
        origin = self.headers.get("Origin")
        if origin and origin != expected_origin:
            raise RequestError(403, "Откройте комнату по ссылке этого сервера.")
        path = urlsplit(self.path).path
        method = self.command
        if method in ("GET", "HEAD") and path in STATIC_MEDIA:
            self.stream_media(path)
            return
        if method == "HEAD" and not path.startswith("/terms/"):
            raise RequestError(404, "Адрес не найден.")
        if method == "GET" and path in ("/brief-builder.js", "/manager.js", "/auth.js", "/workflow.js", "/document.js",
                                        "/contracts.js", "/bot.js", "/assistant-actions.js", "/assistant-scan.js", "/assistant-plan.js", "/profile.js"):
            return 200, WEB.with_name(path[1:]).read_bytes(), "text/javascript; charset=utf-8"
        if method == "GET" and path in {f"/audio/intro-{i}.mp3" for i in range(1, 6)}:
            audio = WEB.parent / "audio" / path.rsplit("/", 1)[1]
            if not audio.is_file():
                raise RequestError(404, "Озвучка недоступна.")
            return 200, audio.read_bytes(), "audio/mpeg"
        if method == "GET" and path in ("/contracts.css", "/bot.css", "/assistant-actions.css", "/assistant-scan.css", "/profile.css"):
            return 200, WEB.with_name(path[1:]).read_bytes(), "text/css; charset=utf-8"
        if method == "GET" and path == "/auth.css":
            return 200, WEB.with_name("auth.css").read_bytes(), "text/css; charset=utf-8"
        if method == "GET" and path in ("/logo-mark.png", "/favicon.ico"):
            return 200, WEB.with_name("logo-mark.png").read_bytes(), "image/png"
        is_create = path == "/api/rooms" and method == "POST"
        match = re.fullmatch(rf"/api/room/({TOKEN})(/[a-zA-Z0-9_./-]+)?", path)
        operations = {("GET", None): "read", ("PUT", None): "edit", ("POST", "/approve"): "approve",
                      ("PUT", "/qualification"): "qualify", ("POST", "/qualification/review"): "review",
                      ("GET", "/evidence"): "download", ("GET", "/manager"): "manager",
                      ("POST", "/manager"): "manager"}
        operation = operations.get((method, match[2])) if match else None
        cookie = self.headers.get("Cookie")
        with database.connect(server.database) as conn:
            user = auth.current_user(conn, cookie)
            if method == "GET" and path == "/welcome":
                page = auth_page()
                if user is not None:
                    page = page.replace(b"<body>", b"<body data-account-landing>", 1)
                return 200, account_page(page, user), "text/html; charset=utf-8"
            if method in ("GET", "HEAD") and path.startswith("/terms/"):
                edition = re.fullmatch(r"/terms/([0-9]{4}-[0-9]{2}-[0-9]{2})", path)
                if edition:
                    try:
                        page = WEB.with_name(f"terms-{edition[1]}.html").read_bytes()
                    except FileNotFoundError:
                        pass
                    else:
                        return 200, account_page(page, user), "text/html; charset=utf-8"
                raise RequestError(404, "Редакция условий платформы не найдена.")
            if method == "GET" and path.startswith("/verify/"):
                from document_export import public_verify
                with conn.transaction():
                    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                    status, page, mime = public_verify(conn, path, method)
                return status, account_page(page, user), mime
            if path.startswith("/api/auth/"):
                return self.auth_route(conn, path, method, cookie, user)
            public_profile = re.fullmatch(r"(/api)?/professionals/([A-Za-z0-9_-]{32})", path)
            if public_profile and method == "GET":
                if public_profile[1]:
                    return 200, professional_profile.publication(conn, public_profile[2])
                page = WEB.with_name("profile.html").read_bytes()
                exists = conn.execute("SELECT 1 FROM professional_profiles WHERE public_key=%s",
                                      (public_profile[2],)).fetchone()
                return (200 if exists else 404), page, "text/html; charset=utf-8"
            if path == "/profile" and method == "GET":
                if user is None:
                    return 200, auth_page(), "text/html; charset=utf-8"
                page = WEB.with_name("profile.html").read_bytes().replace(
                    b"<!-- account-script -->", b'<script defer src="/auth.js"></script>')
                return 200, account_page(page, user), "text/html; charset=utf-8"
            if path == "/api/profile" or path.startswith("/api/profile/"):
                if user is None:
                    raise RequestError(401, "Войдите в свой кабинет исполнителя.")
                if path == "/api/profile" and method == "GET":
                    with conn.transaction():
                        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                        return 200, professional_profile.read(conn, user["id"])
                if path == "/api/profile" and method == "PUT":
                    return 200, professional_profile.save(conn, user["id"], self.parse_body(professional_profile.MAX_REQUEST))
                if path == "/api/profile/publication" and method == "PUT":
                    return 200, professional_profile.set_publication(conn, user["id"], self.parse_body(1024))
                file = re.fullmatch(r"/api/profile/files/([0-9a-f]{64})", path)
                if file and method == "GET":
                    return professional_profile.download(conn, user["id"], file[1])
                raise RequestError(404, "Адрес не найден.")
            if method == "GET" and path == "/api/reminders":
                if user is None:
                    raise RequestError(401, "Войдите в аккаунт для просмотра напоминаний.")
                return 200, account_reminders(conn, user["id"])
            if path == "/api/contracts" and method == "GET":
                if user is None:
                    raise RequestError(401, "Войдите в аккаунт для просмотра истории.")
                rows = conn.execute("""SELECT r.*, m.role, l.token FROM rooms r
                    JOIN room_members m ON m.room_id=r.id
                    JOIN account_room_links l ON l.room_id=r.id AND l.role=m.role
                    WHERE m.user_id=%s ORDER BY r.id DESC""", (user["id"],)).fetchall()
                contracts = []
                for row in rows:
                    view = state(row, row["role"])
                    own = view[row["role"]]
                    peer = view["contractor" if row["role"] == "customer" else "customer"]
                    contracts.append({"id": row["id"], "subject": own["subject"] or peer["subject"] or "Новый договор",
                        "role": row["role"], "version": view["version"], "status": view["status"],
                        "total": view["draft"].get("amount"), "url": "/room/" + row["token"]})
                return 200, {"contracts": contracts}
            room_page = re.fullmatch(rf"/room/({TOKEN})", path)
            if method == "GET" and (room_page or path == "/"):
                allowed = user is not None
                if user is not None and room_page:
                    row, role = room_for_token(conn, room_page[1])
                    allowed = auth.membership(conn, row, role, user["id"]) == "member"
                page = WEB.read_bytes() if allowed else auth_page()
                if allowed and room_page:
                    link = professional_profile.room_link(conn, row["id"], role)
                    page = page.replace(b"<!-- professional-profile -->", link.encode("utf-8"))
                return 200, account_page(page, user, room=allowed and room_page is not None), "text/html; charset=utf-8"
            if not match and not is_create:
                raise RequestError(404, "Адрес не найден.")
            if user is None:
                raise RequestError(401, "Войдите в аккаунт для доступа к заказу.")
            if match is None:
                body = self.parse_body(4096)
                key = body.get("request_id")
                if body and (set(body) != {"request_id"} or not isinstance(key, str)
                             or not re.fullmatch(r"[a-f0-9]{64}", key)):
                    raise RequestError(400, "Некорректный идентификатор создания комнаты.")
                with conn.transaction():
                    urls = create_room(conn, user["id"], key)
                    row, role = room_for_token(conn, urls["customer_url"].rsplit("/", 1)[1], write=True)
                    auth.join(conn, row, role, user["id"])
                    return 201, urls
            suffix = match[2] or ""
            row, role = room_for_token(conn, match[1])
            if suffix == "/join" and method == "POST":
                if self.parse_body(4096):
                    raise RequestError(400, "Для принятия приглашения передайте пустой объект.")
                with conn.transaction():
                    row, role = room_for_token(conn, match[1], write=True)
                    auth.join(conn, row, role, user["id"])
                return 200, {"role": role}
            joined = auth.membership(conn, row, role, user["id"])
            if suffix == "/invitation" and method == "GET" and joined != "denied":
                return 200, {"role": role, "membership": joined}
            if joined != "member":
                raise RequestError(403, "Доступ к этой роли требует принятого приглашения вашим аккаунтом.")
            if suffix == "/reminder" and method in ("GET", "PUT"):
                member = (row["id"], role, user["id"])
                if method == "PUT":
                    due = reminder_date(self.parse_body(1024))
                    conn.execute("UPDATE room_members SET due_date=%s WHERE room_id=%s AND role=%s AND user_id=%s",
                                 (due, *member))
                    return 200, {"due_date": due}
                due = conn.execute("SELECT due_date FROM room_members WHERE room_id=%s AND role=%s AND user_id=%s",
                                   member).fetchone()["due_date"]
                return 200, {"due_date": due}
            if suffix == "/party" and method == "PUT":
                body = self.parse_body(8192)
                with conn.transaction():
                    row, role = room_for_token(conn, match[1], write=True)
                    auth.update_party(conn, row, role, body)
                    row, role = room_for_token(conn, match[1])
                    return 200, {**state(row, role), "party_details": auth.party_details(conn, row["id"])}
            if suffix == "/workflow" or suffix.startswith("/workflow/"):
                from agreement_workflow import workflow_room
                body = self.parse_body(7424 * 1024 if suffix == "/workflow/scan" else MAX_BODY) if method != "GET" else {}
                return workflow_room(conn, row, role, suffix, method, body, error=RequestError)
            if suffix == "/document" or suffix.startswith("/document/"):
                from document_export import document_room
                body = self.parse_body(1536 * 1024 if suffix == "/document/signature" else MAX_BODY) if method != "GET" else {}
                return document_room(conn, row, role, suffix, method, body, origin=expected_origin)
            if operation is None:
                raise RequestError(404, "Адрес не найден.")
            limit = 1536 * 1024 if operation == "qualify" else MAX_BODY
            body = self.parse_body(limit) if method != "GET" else {}
            if operation == "manager":
                view = talk_to_manager(conn, match[1], method, body)
                view["provider"] = provider_info()
                return 200, view
            with conn.transaction():
                row, role = room_for_token(conn, match[1], write=method != "GET", shared=method == "GET")
                if operation == "download":
                    attachment = json.loads(row["qualification"]).get("attachment")
                    if not attachment:
                        raise RequestError(404, "В этой заявке нет вложения.")
                    return (200, base64.b64decode(attachment["data"]), attachment["content_type"], attachment["name"])
                return 200, {**access_room(conn, row, role, operation, body), "party_details": auth.party_details(conn, row["id"])}

    def auth_route(self, conn, path, method, cookie, user):
        if path == "/api/auth/me" and method == "GET":
            if user is None:
                raise RequestError(401, "Войдите в аккаунт.")
            return 200, dict(user)
        if method != "POST" or path not in ("/api/auth/register", "/api/auth/login", "/api/auth/logout"):
            raise RequestError(404, "Адрес не найден.")
        body = self.parse_body(4096)
        if path == "/api/auth/logout":
            conn.execute("DELETE FROM auth_sessions WHERE token_hash=%s", (auth.session_hash(cookie),))
            self.response_cookie = auth.cookie_value(None, self.secure_cookie)
            return 200, {"ok": True}
        auth.throttle(conn, self.client_address[0])
        action = path.rsplit("/", 1)[1]
        with conn.transaction():
            result, token = auth.credentials(conn, action, body, cookie)
        self.response_cookie = auth.cookie_value(token, self.secure_cookie)
        return (201 if action == "register" else 200), result

    def handle_request(self):
        from document_export import DocumentError
        self.body_read = False
        try:
            result = self.route()
        except (RequestError, auth.AuthError, DocumentError, professional_profile.ProfileError) as exc:
            self.drain_rejected_body()
            result = exc.status, {"error": str(exc)}
        except (psycopg.OperationalError, psycopg.errors.UndefinedTable):
            result = 503, {"error": "Хранилище временно недоступно. Повторите запрос."}
        if result is not None:
            try:
                self.reply(result)
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                # A cancelled browser request still leaves the completed transaction intact.
                self.close_connection = True

    do_GET = do_HEAD = do_POST = do_PUT = handle_request


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", type=bind_host, default="127.0.0.1", help="IPv4 локального интерфейса")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--database-url", default=database.configured_dsn(),
                        help="Параметры PostgreSQL (по умолчанию DATABASE_URL или service=kepildik)")
    args = parser.parse_args()
    try:
        initialize(args.database_url)
    except psycopg.Error:
        parser.exit(1, "Не удалось инициализировать PostgreSQL. Проверьте доступ, параметры подключения и права на схему.\n")
    with AgreementHTTPServer((args.host, args.port), Handler) as server:
        server.database = args.database_url
        print(f"http://{server.server_address[0]}:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
