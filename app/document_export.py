"""Issue frozen PDFs and store participants' externally verifiable NCA CMS files."""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
from datetime import datetime, timezone
from urllib.parse import urlsplit

from asn1crypto import cms

from agreement import draft
from auth import party_details
from documents_pdf import build_pdf
import documents_trust


class DocumentError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def init_documents(conn):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS document_exports (
            id TEXT PRIMARY KEY, room_id INTEGER NOT NULL REFERENCES rooms(id), version INTEGER NOT NULL,
            issued TEXT NOT NULL, pdf BLOB NOT NULL, digest TEXT NOT NULL,
            UNIQUE(room_id, version)
        );
        CREATE TABLE IF NOT EXISTS document_signatures (
            export_id TEXT NOT NULL REFERENCES document_exports(id), role TEXT NOT NULL,
            signer_ref BLOB NOT NULL, container BLOB NOT NULL, container_digest TEXT, checked TEXT, verdict TEXT,
            PRIMARY KEY (export_id,role), UNIQUE (export_id,signer_ref)
        );
    """)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(document_signatures)")}
    for name in ("checked", "verdict", "container_digest"):
        if name not in columns:
            conn.execute(f"ALTER TABLE document_signatures ADD COLUMN {name} TEXT")
    for row_id, container in conn.execute("SELECT rowid,container FROM document_signatures WHERE container_digest IS NULL"):
        conn.execute("UPDATE document_signatures SET container_digest=? WHERE rowid=?",
                     (hashlib.sha256(container).hexdigest(), row_id))


def _record(conn, room_id, version):
    row = conn.execute("SELECT * FROM document_exports WHERE room_id=? AND version=?", (room_id, version)).fetchone()
    if row is None:
        raise DocumentError(404, "PDF этой редакции ещё не выпущен.")
    return row


def _public_origin(request_origin):
    value = os.environ.get("AGREEMENT_PUBLIC_ORIGIN", "").strip() or request_origin
    parts = urlsplit(value)
    if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password
            or parts.path not in ("", "/") or parts.query or parts.fragment or len(value) > 240):
        raise DocumentError(503, "Проверьте адрес сервера для QR-кода.")
    return value.rstrip("/")


def _metadata(conn, room):
    docs = []
    for record in conn.execute("SELECT id,version,digest,issued FROM document_exports WHERE room_id=? ORDER BY version DESC",
                               (room["id"],)):
        signatures = {s["role"]: {"verdict": s["verdict"], "checked": s["checked"],
                                  "digest": s["container_digest"]}
                      for s in conn.execute("SELECT role,container_digest,verdict,checked FROM document_signatures WHERE export_id=?",
                                           (record["id"],))}
        docs.append({"version": record["version"], "sha256": record["digest"], "issued": record["issued"],
                     "verify": "/verify/" + record["id"], "signatures": signatures})
    return {"version": room["version"], "approved": bool(room["customer_ok"] and room["contractor_ok"]),
            "validator": documents_trust.configured(), "documents": docs}


def _new_export(conn, room, origin):
    if not (room["customer_ok"] and room["contractor_ok"]) or json.loads(room["qualification"])["status"] != "approved":
        raise DocumentError(409, "Для выпуска PDF нужны допуск и подтверждения двух сторон.")
    if conn.execute("SELECT 1 FROM document_exports WHERE room_id=? AND version=?", (room["id"], room["version"])).fetchone():
        return
    parties = dict(conn.execute("""SELECT m.role,a.login FROM room_members m JOIN accounts a ON a.id=m.user_id
                                  WHERE m.room_id=?""", (room["id"],)))
    if not parties.get("customer") or not parties.get("contractor"):
        raise DocumentError(409, "Оба участника должны присоединиться под своими аккаунтами.")
    terms = draft(json.loads(room["customer"]), json.loads(room["contractor"]))
    if terms["issues"]:
        raise DocumentError(409, "Уточните разногласия в договоре.")
    public_id = secrets.token_urlsafe(24)
    created = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
    try:
        data = build_pdf(terms, parties, room["version"], created, _public_origin(origin) + "/verify/" + public_id,
                         details=party_details(conn, room["id"]))
    except RuntimeError as exc:
        raise DocumentError(503, str(exc)) from None
    conn.execute("INSERT INTO document_exports(id,room_id,version,issued,pdf,digest) VALUES(?,?,?,?,?,?)",
                 (public_id, room["id"], room["version"], created, data, hashlib.sha256(data).hexdigest()))


def _validate_cms(text, pdf):
    if not isinstance(text, str) or not 0 < len(text) <= 1_398_104:
        raise DocumentError(400, "Передайте один присоединённый CMS до 1 МиБ.")
    try:
        raw = base64.b64decode(text, validate=True)
        if not 0 < len(raw) <= 1024*1024:
            raise ValueError()
        info = cms.ContentInfo.load(raw, strict=True)
        if info["content_type"].native != "signed_data":
            raise ValueError()
        signed = info["content"]
        signers = signed["signer_infos"]
        data = signed["encap_content_info"]
        if len(signers) != 1 or not signers[0]["signature"].native or data["content_type"].native != "data":
            raise ValueError()
        attached = data["content"].native
        if not isinstance(attached, bytes) or not hmac.compare_digest(attached, pdf):
            raise DocumentError(422, "В CMS должен содержаться именно этот PDF без изменений.")
        sid = signers[0]["sid"]
        for choice in signed["certificates"]:
            if choice.name != "certificate":
                continue
            cert = choice.chosen
            if sid.name == "issuer_and_serial_number":
                same = (cert.serial_number == sid.chosen["serial_number"].native
                        and cert.issuer.dump() == sid.chosen["issuer"].dump())
            else:
                same = sid.name == "subject_key_identifier" and sid.chosen.native == cert.key_identifier
            if same:
                usages = cert.extended_key_usage_value
                if not usages or "email_protection" not in usages.native:
                    raise DocumentError(422, "Требуется сертификат НУЦ РК для подписания с EKU 1.3.6.1.5.5.7.3.4.")
                return raw, hashlib.sha256(cert.public_key.dump()).digest()
        raise ValueError()
    except (TypeError, ValueError, KeyError, IndexError, OverflowError, RecursionError):
        raise DocumentError(400, "Файл должен содержать CMS SignedData, один сертификат подписанта и вложенный PDF.") from None


def _store_signature(conn, room, role, text, replace):
    record = _record(conn, room["id"], room["version"])
    raw, signer = _validate_cms(text, record["pdf"])
    digest = hashlib.sha256(raw).hexdigest()
    existing = conn.execute("SELECT role,container_digest,verdict FROM document_signatures WHERE export_id=? AND (role=? OR signer_ref=?)",
                            (record["id"], role, signer)).fetchall()
    if existing:
        if len(existing) == 1 and existing[0]["role"] == role and existing[0]["container_digest"] == digest:
            return
        if (len(existing) != 1 or existing[0]["role"] != role or existing[0]["verdict"] == "valid"
                or existing[0]["container_digest"] != replace):
            raise DocumentError(409, "Контейнер уже принят, изменился или этот подписант указан второй стороной.")
        conn.execute("DELETE FROM document_signatures WHERE export_id=? AND role=?", (record["id"], role))
    conn.execute("INSERT INTO document_signatures(export_id,role,signer_ref,container,container_digest) VALUES(?,?,?,?,?)",
                 (record["id"], role, signer, raw, digest))


def document_room(conn, row, role, operation_path, method, body, *, origin):
    if method == "GET" and operation_path == "/document":
        return 200, _metadata(conn, row)
    if method == "POST" and operation_path in ("/document", "/document/signature"):
        with conn:
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
            room = conn.execute("SELECT * FROM rooms WHERE id=?", (row["id"],)).fetchone()
            if type(body.get("version")) is not int or body["version"] != room["version"]:
                raise DocumentError(409, "Редакция изменилась. Откройте актуальные условия.")
            if operation_path == "/document":
                _new_export(conn, room, origin)
            else:
                if not room["customer_ok"] or not room["contractor_ok"]:
                    raise DocumentError(409, "Эта редакция ещё не подтверждена.")
                _store_signature(conn, room, role, body.get("data"), body.get("replace_sha256"))
            return 200, _metadata(conn, room)
    check = re.fullmatch(r"/document/([1-9][0-9]{0,9})/check/(customer|contractor)", operation_path)
    if check and method == "POST":
        doc = _record(conn, row["id"], int(check[1]))
        sig = conn.execute("SELECT container FROM document_signatures WHERE export_id=? AND role=?", (doc["id"], check[2])).fetchone()
        if sig is None:
            raise DocumentError(404, "У этой стороны ещё нет контейнера.")
        try:
            verdict = documents_trust.verify(sig["container"])
        except documents_trust.ValidatorUnavailable as exc:
            raise DocumentError(503, str(exc)) from None
        with conn:
            changed = conn.execute("UPDATE document_signatures SET verdict=?,checked=? WHERE export_id=? AND role=? AND container=?",
                                   (verdict, datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
                                    doc["id"], check[2], sig["container"])).rowcount
            if not changed:
                raise DocumentError(409, "За время проверки контейнер изменился.")
            return 200, _metadata(conn, conn.execute("SELECT * FROM rooms WHERE id=?", (row["id"],)).fetchone())
    match = re.fullmatch(r"/document/([1-9][0-9]{0,9})/(pdf|signature/(customer|contractor))", operation_path)
    if match and method == "GET":
        version = int(match[1])
        doc = _record(conn, row["id"], version)
        if match[2] == "pdf":
            return 200, doc["pdf"], "application/pdf", f"agreement-v{version}.pdf"
        sig = conn.execute("SELECT container FROM document_signatures WHERE export_id=? AND role=?",
                           (doc["id"], match[3])).fetchone()
        if sig:
            return 200, sig[0], "application/pkcs7-mime", f"agreement-v{version}-{match[3]}.cms"
    raise DocumentError(404, "Документ не найден.")


def public_verify(conn, path, method):
    match = re.fullmatch(r"/verify/([A-Za-z0-9_-]{32})", path)
    if not match or method != "GET":
        raise DocumentError(404, "Запись не найдена.")
    record = conn.execute("""SELECT d.version,d.digest,d.issued,r.version AS current,r.customer_ok,r.contractor_ok
        FROM document_exports d JOIN rooms r ON r.id=d.room_id WHERE d.id=?""", (match[1],)).fetchone()
    if record is None:
        raise DocumentError(404, "Запись не найдена.")
    status = ("Актуальная редакция" if record["version"] == record["current"] and record["customer_ok"] and record["contractor_ok"]
              else "Архивная редакция")
    checks = {r["role"]: r for r in conn.execute("SELECT role,verdict,checked FROM document_signatures WHERE export_id=?", (match[1],))}
    verification = []
    for role, label in (("customer","Заказчик"), ("contractor","Исполнитель")):
        result = checks.get(role)
        if result is None:
            text = "контейнер ещё не получен"
        elif result["verdict"] is None:
            text = "контейнер получен, криптопроверка ещё не выполнена"
        else:
            text = {"valid":"криптопроверка NCANode пройдена", "invalid":"ЭЦП отклонена валидатором",
                    "indeterminate":"валидатор не подтвердил ЭЦП"}[result["verdict"]] + " · " + result["checked"]
        verification.append(f"<li>{label} — {text}</li>")
    page = """<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Проверка документа · KepilDik.kz</title><style>body{font:17px/1.5 Arial,sans-serif;color:#18342c;background:#f4f6f0;max-width:680px;margin:8vh auto;padding:24px}main{background:white;padding:28px;border:1px solid #c5d2c8;border-radius:16px}code{overflow-wrap:anywhere}output{display:block;font-weight:bold}label,input{display:block;margin:.6em 0}</style>
<main><h1>Проверка редакции</h1><p><strong>STATUS</strong> · № VERSION<br>Выпуск ISSUED UTC</p><p>Контрольная сумма исходного PDF (SHA-256)<br><code id="digest">DIGEST</code></p>
<label>Сравнить свой PDF с выпущенным <input id="file" type="file" accept=".pdf,application/pdf"></label><output id="result" aria-live="polite"></output>
<h2>Проверка ЭЦП</h2><ul>SIGNATURES</ul><p>Полномочия владельца сертификата представлять сторону сделки требуют отдельного подтверждения.</p></main>
<script>
const file=document.querySelector('#file'), result=document.querySelector('#result');
if(!window.crypto?.subtle){file.disabled=true;result.textContent='Для локальной проверки вычислите SHA-256 командой PowerShell Get-FileHash и сравните с показанным значением.'}
file.onchange=async()=>{const selected=file.files[0];if(!selected)return;result.textContent='Проверяем…';try{
const bytes=new Uint8Array(await crypto.subtle.digest('SHA-256',await selected.arrayBuffer()));if(selected!==file.files[0])return;
const hash=Array.from(bytes,x=>x.toString(16).padStart(2,'0')).join('');
result.textContent=hash===document.querySelector('#digest').textContent?'Файл совпадает с выпущенной редакцией.':'Файл отличается от выпущенной редакции.';
}catch{result.textContent='Не удалось прочитать файл.'}};</script></html>"""
    page = page.replace("STATUS", status).replace("VERSION", str(record["version"])).replace("ISSUED", record["issued"]).replace("DIGEST", record["digest"]).replace("SIGNATURES", "".join(verification))
    return 200, page.encode("utf-8"), "text/html; charset=utf-8"
