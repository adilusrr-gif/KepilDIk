"""Account-owned professional profiles and their explicitly published snapshots."""
import base64
import json
import re
import secrets

from evidence import validate_attachment


class ProfileError(Exception):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


FIELDS = {"name": 100, "profession": 120, "city": 80, "experience": 1600}
CATEGORIES = ("Строительство", "Слесарные работы", "ИТ", "Другое")
KINDS = ("Сертификат", "Удостоверение", "Диплом", "Допуск", "Другой документ")
MAX_DOCUMENTS = 16
MAX_SERVICES = 60
MAX_REQUEST = MAX_DOCUMENTS * 1400000 + 256 * 1024


def read(conn, owner):
    row = conn.execute("""SELECT p.*, (SELECT json_object_agg(f.digest, f.name)
                        FROM professional_files f WHERE f.owner=p.owner) AS files
                        FROM professional_profiles p WHERE p.owner=%s""", (owner,)).fetchone()
    draft = json.loads(row["draft"]) if row else {**dict.fromkeys(FIELDS, ""), "services": [], "documents": []}
    public = row["public_key"] if row else None
    files = (row["files"] or {}) if row else {}
    return {"version": row["version"] if row else 0, "profile": draft, "files": files,
            "public_url": "/professionals/" + public if public else None,
            "publication_current": bool(public and json.loads(row["published"]) == for_public(draft))}


def for_public(draft):
    return {**draft, "documents": [{k: v for k, v in doc.items() if k != "file"} for doc in draft["documents"]]}


def publication(conn, key):
    row = conn.execute("SELECT published FROM professional_profiles WHERE public_key=%s", (key,)).fetchone()
    if not row:
        raise ProfileError(404, "Профиль по этой ссылке недоступен.")
    return json.loads(row["published"])


def text_fields(obj, limits, required=()):
    result = {}
    for field, limit in limits.items():
        value = obj.get(field, "")
        if not isinstance(value, str) or len(value) > limit or any(
                not c.isprintable() and c != "\n" for c in value):
            raise ProfileError(400, "Проверьте длину и символы в текстовых полях.")
        result[field] = value.strip()
        if field in required and not result[field]:
            raise ProfileError(400, "Укажите название каждой добавленной услуги и каждого документа.")
    return result


def rows(obj, key, maximum):
    items = obj.get(key)
    if not isinstance(items, list) or len(items) > maximum or not all(isinstance(i, dict) for i in items):
        raise ProfileError(400, f"Проверьте список записей. Допустимо до {maximum}.")
    return items


def revision(body):
    number = body.get("version")
    if type(number) is not int or number < 0:
        raise ProfileError(400, "Передайте версию профиля.")
    return number


def check_version(actual, expected):
    if actual != expected:
        raise ProfileError(409, "Профиль изменён в другой вкладке. Откройте сохранённую версию перед повторной правкой.")


def save(conn, owner, body):
    version = revision(body)
    raw = body.get("profile")
    if not isinstance(raw, dict) or set(raw) != set(FIELDS) | {"services", "documents"}:
        raise ProfileError(400, "Передайте основные сведения, услуги и документы.")
    draft = text_fields(raw, FIELDS)
    services = []
    for row in rows(raw, "services", MAX_SERVICES):
        if row.get("category") not in CATEGORIES:
            raise ProfileError(400, "Выберите направление услуги.")
        services.append({"category": row["category"], **text_fields(row, {"title": 120, "description": 500, "price": 80}, ("title",))})
    documents, uploads = [], {}
    for row in rows(raw, "documents", MAX_DOCUMENTS):
        if row.get("kind") not in KINDS:
            raise ProfileError(400, "Выберите тип документа.")
        doc = {"kind": row["kind"], **text_fields(row, {"title": 160, "issuer": 140, "year": 4}, ("title",))}
        if doc["year"] and not re.fullmatch(r"[1-9][0-9]{3}", doc["year"]):
            raise ProfileError(400, "Укажите год выдачи четырьмя цифрами.")
        file = row.get("file")
        if isinstance(file, dict):
            try:
                item = validate_attachment(file)
            except ValueError as exc:
                raise ProfileError(400, str(exc)) from exc
            file = item["sha256"]
            uploads[file] = item
        elif file is not None and (not isinstance(file, str) or not re.fullmatch("[a-f0-9]{64}", file)):
            raise ProfileError(400, "Некорректное вложение.")
        documents.append({**doc, "file": file})
    draft.update(services=services, documents=documents)
    with conn.transaction():
        conn.execute("SELECT id FROM accounts WHERE id=%s FOR NO KEY UPDATE", (owner,))
        current = read(conn, owner)
        keep = {doc["file"] for doc in documents if doc["file"]}
        if draft == current["profile"]:
            return current
        check_version(current["version"], version)
        if keep - uploads.keys() - current["files"].keys():
            raise ProfileError(400, "Выберите файл повторно.")
        for digest, item in uploads.items():
            conn.execute("INSERT INTO professional_files VALUES(%s,%s,%s,%s,%s) ON CONFLICT(owner,digest) DO NOTHING", (
                owner, digest, item["name"], item["content_type"], base64.b64decode(item["data"])))
        conn.execute("DELETE FROM professional_files WHERE owner=%s AND NOT (digest = ANY(%s::text[]))",
                     (owner, list(keep)))
        conn.execute("""INSERT INTO professional_profiles(owner,version,draft) VALUES(%s,%s,%s)
                     ON CONFLICT(owner) DO UPDATE SET version=excluded.version,draft=excluded.draft""",
                     (owner, version + 1, json.dumps(draft, ensure_ascii=False)))
        return read(conn, owner)


def set_publication(conn, owner, body):
    version = revision(body)
    enabled = body.get("publish")
    if type(enabled) is not bool:
        raise ProfileError(400, "Выберите действие для публикации.")
    with conn.transaction():
        conn.execute("SELECT id FROM accounts WHERE id=%s FOR NO KEY UPDATE", (owner,))
        current = read(conn, owner)
        if (enabled and current["publication_current"]) or (not enabled and not current["public_url"]):
            return current
        check_version(current["version"], version)
        draft = current["profile"]
        if enabled and (not draft["name"] or not draft["services"]):
            raise ProfileError(400, "Для публикации укажите имя и добавьте хотя бы одну услугу.")
        if enabled:
            key = current["public_url"].split("/")[-1] if current["public_url"] else secrets.token_urlsafe(24)
            snapshot = json.dumps(for_public(draft), ensure_ascii=False)
        else:
            key, snapshot = None, None
        conn.execute("UPDATE professional_profiles SET public_key=%s,published=%s,version=version+1 WHERE owner=%s",
                     (key, snapshot, owner))
        return read(conn, owner)


def download(conn, owner, digest):
    row = conn.execute("SELECT name,mime,content FROM professional_files WHERE owner=%s AND digest=%s",
                       (owner, digest)).fetchone()
    if not row:
        raise ProfileError(404, "Вложение не найдено.")
    return 200, row["content"], row["mime"], row["name"]


def room_link(conn, room_id, role):
    if role == "contractor":
        return '<a href="/profile">Мой профиль исполнителя</a>'
    row = conn.execute("""SELECT p.public_key FROM professional_profiles p JOIN room_members m
                       ON p.owner=m.user_id WHERE m.room_id=%s AND m.role='contractor'""", (room_id,)).fetchone()
    if row and row["public_key"]:
        return f'<a href="/professionals/{row["public_key"]}" target="_blank" rel="noopener">Профиль исполнителя ↗</a>'
    return ""
