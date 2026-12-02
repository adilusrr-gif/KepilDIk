"""Preview, apply or verify an offline KepilDik SQLite snapshot in PostgreSQL."""

import argparse
import base64
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

import psycopg
from psycopg import sql

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import database
from server import EMPTY_QUALIFICATION


# Parent tables precede all their references. Missing feature tables in older releases are empty.
TABLES = (
    "accounts", "rooms", "auth_sessions", "account_terms_acceptances", "auth_attempts",
    "room_members", "account_room_links", "room_creation_receipts", "room_party_details",
    "manager_messages", "agreement_previews", "document_exports", "document_signatures",
    "professional_profiles", "professional_files",
)
LEGACY_COLUMNS = {
    "rooms": {"qualification"}, "room_members": {"due_date"}, "manager_messages": {"provider"},
    "document_signatures": {"container_digest", "checked", "verdict"},
}
IDENTITIES = ("accounts", "rooms", "manager_messages")
FIELD_TYPES = {"bytea": bytes, "text": str, "bigint": int, "integer": int, "smallint": int}


class MigrationError(Exception):
    """Safe to display without revealing user data or credentials."""


def missing_links(source, tables):
    if "room_members" not in tables:
        return
    # Old releases used only invitation URLs. Add stable account links for the
    # history view; both original invitation hashes and all existing links are preserved.
    query = """SELECT m.room_id, m.role, CASE m.role WHEN 'customer' THEN r.customer_key
        ELSE r.contractor_key END FROM room_members m JOIN rooms r ON r.id=m.room_id"""
    if "account_room_links" in tables:
        query += """ WHERE NOT EXISTS (SELECT 1 FROM account_room_links l
            WHERE l.room_id=m.room_id AND l.role=m.role)"""
    for room_id, role, invitation_hash in source.execute(query):
        seed = f"kepildik/migration/account-link/v1/{room_id}/{role}/{invitation_hash}"
        token = base64.urlsafe_b64encode(hashlib.sha256(seed.encode()).digest()).rstrip(b"=").decode()
        yield {"room_id": room_id, "role": role, "token": token}


def source_rows(source, tables, table, columns):
    if table in tables:
        present = {info["name"] for info in source.execute(f'PRAGMA table_info("{table}")')}
        missing = set(columns) - present
        if present - set(columns) or missing - LEGACY_COLUMNS.get(table, set()):
            raise MigrationError(f"Неизвестная структура SQLite в таблице {table}.")
        for record in source.execute(f'SELECT * FROM "{table}"'):
            row = dict(record)
            if any(value is not None and type(value) is not FIELD_TYPES[columns[name]]
                   for name, value in row.items()):
                raise MigrationError(f"Тип значения SQLite не соответствует столбцу PostgreSQL в {table}.")
            if table == "rooms" and "qualification" in missing:
                row.update(qualification=json.dumps(EMPTY_QUALIFICATION), version=row["version"] + 1,
                           customer_ok=0, contractor_ok=0)
            if table == "document_signatures" and row.get("container_digest") is None:
                row["container_digest"] = hashlib.sha256(row["container"]).hexdigest()
            yield tuple(row.get(column) for column in columns)
    if table == "account_room_links":
        for row in missing_links(source, tables):
            yield tuple(row[column] for column in columns)


def check_sequences(conn, schema, source, verify):
    saved_ids = {}
    if source.execute("SELECT 1 FROM sqlite_master WHERE name='sqlite_sequence'").fetchone():
        saved_ids = dict(source.execute("SELECT name, seq FROM sqlite_sequence"))
    for table in IDENTITIES:
        dest = sql.Identifier(schema, table)
        maximum = conn.execute(sql.SQL("SELECT max(id) AS max_id FROM {}").format(dest)).fetchone()["max_id"]
        floor = max(maximum or 0, saved_ids.get(table) or 0)
        sequence = conn.execute("""SELECT n.nspname, c.relname FROM pg_class c
            JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE c.oid=pg_get_serial_sequence(%s,'id')::regclass""", (dest.as_string(conn),)).fetchone()
        if not sequence:
            raise MigrationError(f"В PostgreSQL отсутствует последовательность {table}.id.")
        seq = sql.Identifier(sequence["nspname"], sequence["relname"])
        current = conn.execute(sql.SQL("SELECT last_value, is_called FROM {}").format(seq)).fetchone()
        if current["last_value"] + int(current["is_called"]) <= floor:
            if verify:
                raise MigrationError(f"Последовательность {table}.id требует синхронизации.")
            # Unlike setval(), RESTART is transactional, including during a preview.
            conn.execute(sql.SQL("ALTER TABLE {} ALTER COLUMN id RESTART WITH {}").format(dest, sql.Literal(floor + 1)))


def migrate(source_path, dsn=None, mode="preview"):
    if mode not in ("preview", "apply", "verify"):
        raise ValueError("Неизвестный режим переноса.")
    uri = Path(source_path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as source:
        source.row_factory = sqlite3.Row
        source.execute("PRAGMA query_only=ON")
        source.execute("PRAGMA trusted_schema=OFF")
        source.execute("BEGIN")
        tables = {r[0] for r in source.execute("SELECT name FROM sqlite_master WHERE type='table'")
                  if not r[0].startswith("sqlite_")}
        if "rooms" not in tables or tables - set(TABLES):
            raise MigrationError("Файл не соответствует поддерживаемой структуре базы KepilDik.")
        with database.connect(dsn) as conn, conn.transaction(force_rollback=mode != "apply"):
            conn.execute("SET LOCAL lock_timeout TO '10s'")
            schema = conn.execute("SELECT current_schema() AS name").fetchone()["name"]
            if not schema:
                raise MigrationError("Схема PostgreSQL недоступна.")
            if mode != "verify":
                database.initialize_schema(conn)
            inventory = conn.execute("""SELECT table_name, column_name, data_type FROM information_schema.columns
                WHERE table_schema=%s ORDER BY ordinal_position""", (schema,))
            columns = {}
            for row in inventory:
                columns.setdefault(row["table_name"], {})[row["column_name"]] = row["data_type"]
            if set(TABLES) - columns.keys():
                raise MigrationError("В PostgreSQL отсутствуют таблицы приложения.")
            if columns.keys() - set(TABLES):
                raise MigrationError("Целевая схема содержит посторонние таблицы. Укажите отдельную схему KepilDik.")
            if any(kind not in FIELD_TYPES for fields in columns.values() for kind in fields.values()):
                raise MigrationError("Схема PostgreSQL содержит неподдерживаемые типы данных.")
            targets = {t: sql.Identifier(schema, t) for t in TABLES}
            conn.execute(sql.SQL("LOCK TABLE {} IN SHARE ROW EXCLUSIVE MODE").format(sql.SQL(",").join(targets.values())))
            nonempty = any(conn.execute(sql.SQL("SELECT 1 FROM {} LIMIT 1").format(t)).fetchone() for t in targets.values())
            counts = {}
            for table, dest in targets.items():
                staged = sql.Identifier("pg_temp", "incoming_" + table)
                fields = sql.SQL(",").join(map(sql.Identifier, columns[table]))
                conn.execute(sql.SQL("CREATE TEMP TABLE {} (LIKE {}) ON COMMIT DROP")
                             .format(sql.Identifier("incoming_" + table), dest))
                count = 0
                with conn.cursor() as cur, cur.copy(sql.SQL("COPY {} ({}) FROM STDIN").format(staged, fields)) as copy:
                    for record in source_rows(source, tables, table, columns[table]):
                        copy.write_row(record)
                        count += 1
                counts[table] = count
                if not nonempty and mode != "verify":
                    conn.execute(sql.SQL("INSERT INTO {} ({}) SELECT {} FROM {}").format(dest, fields, fields, staged))
                # Compare every column, including binary data, NULLs and multiplicity
                # in tables without a primary key. Neither values nor hashes are logged.
                difference = conn.execute(sql.SQL("""SELECT EXISTS (
                    (TABLE {target} EXCEPT ALL TABLE {incoming}) UNION ALL
                    (TABLE {incoming} EXCEPT ALL TABLE {target})
                ) AS differs""").format(target=dest, incoming=staged)).fetchone()["differs"]
                if difference:
                    raise MigrationError(f"Содержимое {table} отличается. Перенос остановлен без замены данных.")
            check_sequences(conn, schema, source, mode == "verify")
            return counts, nonempty


def main(argv=None):
    parser = argparse.ArgumentParser(description="Перенос SQLite → PostgreSQL с полной сверкой полей.")
    parser.add_argument("source", type=Path, help="Путь к исходному файлу SQLite")
    parser.add_argument("--dsn", help="Параметры libpq, например service=kepildik. По умолчанию конфигурация сервера.")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--apply", action="store_true", help="Зафиксировать проверенный перенос")
    modes.add_argument("--verify", action="store_true", help="Сравнить данные с уже заполненной PostgreSQL")
    args = parser.parse_args(argv)
    mode = "apply" if args.apply else "verify" if args.verify else "preview"
    try:
        counts, existed = migrate(args.source, args.dsn, mode)
    except MigrationError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (sqlite3.Error, psycopg.Error, OSError, ValueError, TypeError, OverflowError) as exc:
        # DB errors may echo the whole failing row or the connection string.
        code = getattr(exc, "sqlstate", None) or type(exc).__name__
        print(f"Перенос не завершён ({code}). Проверьте подключение, схему и формат источника.", file=sys.stderr)
        return 1
    for name, count in counts.items():
        print(f"{name}: {count}")
    if mode == "preview":
        print("Предварительная проверка пройдена. Транзакция отменена.")
    elif mode == "verify" or existed:
        print("Содержимое PostgreSQL совпадает с исходным снимком.")
    else:
        print("Перенос в PostgreSQL зафиксирован. Все таблицы сверены.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
