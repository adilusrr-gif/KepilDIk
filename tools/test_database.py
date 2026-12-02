"""A fresh PostgreSQL schema for each independent test or demo run."""

from contextlib import contextmanager
import os
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo


@contextmanager
def temporary_database():
    base = os.environ.get("KEPILDIK_TEST_DATABASE_URL") or "service=kepildik_test"
    name = "kd_test_" + uuid4().hex
    schema = sql.Identifier(name)
    # Limiting search_path to the generated schema also prevents a missing
    # table in a failure test from resolving to one in public.
    dsn = make_conninfo(base, options="-csearch_path=" + name, connect_timeout=5)
    with psycopg.connect(base, autocommit=True, connect_timeout=5) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
        try:
            with psycopg.connect(dsn) as probe:
                if probe.execute("SELECT current_schema()").fetchone()[0] != name:
                    raise RuntimeError("Не удалось изолировать тестовую схему PostgreSQL.")
            yield dsn
        finally:
            # name is generated here; no caller-supplied identifier is dropped.
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema))
