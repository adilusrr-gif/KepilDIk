"""PostgreSQL connection and transactional initialization for the agreement service."""
import os
from pathlib import Path
import secrets

import psycopg
from psycopg.rows import dict_row


def configured_dsn():
    return os.environ.get("DATABASE_URL") or "service=kepildik"


def connect(dsn=None):
    return psycopg.connect(dsn or configured_dsn(), autocommit=True, row_factory=dict_row, connect_timeout=5)


def initialize_schema(conn):
    # Two workers starting against the same new schema must not race catalog creation.
    conn.execute("SELECT pg_advisory_xact_lock(471634, hashtext(current_schema()::text))")
    conn.execute(Path(__file__).with_name("schema.sql").read_text(encoding="utf-8"))


def initialize(dsn=None):
    with connect(dsn) as conn, conn.transaction():
        initialize_schema(conn)
        members = conn.execute("""SELECT m.room_id, m.role FROM room_members m
            LEFT JOIN account_room_links l USING (room_id, role) WHERE l.room_id IS NULL""").fetchall()
        for member in members:
            conn.execute("""INSERT INTO account_room_links(room_id,role,token) VALUES(%s,%s,%s)
                ON CONFLICT(room_id,role) DO NOTHING""", (member["room_id"], member["role"], secrets.token_urlsafe(32)))
