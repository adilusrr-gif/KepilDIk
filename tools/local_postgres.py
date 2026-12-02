"""Prepare or start the private KepilDik development cluster on Windows."""

import argparse
import configparser
import csv
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys

import psycopg
from psycopg import sql


HOST = "127.0.0.1"
PORT = 55432
ADMIN = "kepildik_cluster"
DATABASES = {"kepildik": "kepildik_app", "kepildik_test": "kepildik_test"}


def postgres_bin(override, data):
    if override:
        return override
    installed = Path(os.environ["ProgramFiles"]) / "PostgreSQL"
    if (data / "PG_VERSION").is_file():
        major = (data / "PG_VERSION").read_text("ascii").strip()
        matching = installed / major / "bin"
        if (matching / "pg_ctl.exe").exists():
            return matching
    found = shutil.which("initdb")
    if found:
        return Path(found).parent
    versions = [p for p in installed.glob("*/bin") if p.parent.name.isdecimal() and (p / "initdb.exe").exists()]
    if not versions:
        raise ValueError("Установите PostgreSQL 18 или укажите каталог bin через --bin.")
    return max(versions, key=lambda p: int(p.parent.name))


def private_folder(path):
    path.mkdir(parents=True, exist_ok=True)
    user_info = subprocess.check_output(["whoami", "/user", "/fo", "csv", "/nh"]).decode("oem")
    sid = next(csv.reader([user_info.strip()]))[-1]
    if not sid.startswith("S-1-"):
        raise ValueError("Не удалось определить учётную запись Windows.")
    subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", f"*{sid}:(OI)(CI)F",
                    "*S-1-5-18:(OI)(CI)F", "*S-1-5-32-544:(OI)(CI)F"], check=True,
                   stdout=subprocess.DEVNULL)


def secret(path):
    try:
        with path.open("x", encoding="ascii") as out:
            out.write(secrets.token_urlsafe(36) + "\n")
    except FileExistsError:
        pass
    value = path.read_text("ascii").strip()
    if len(value) < 32:
        raise ValueError("Повреждён локальный файл доступа к PostgreSQL.")
    return value


def provision(conn, name, role, password):
    if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (role,)).fetchone():
        verifier = conn.pgconn.encrypt_password(password.encode(), role.encode(), b"scram-sha-256").decode()
        conn.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(role), sql.Literal(verifier)))
    owner = conn.execute("SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname=%s", (name,)).fetchone()
    if owner is None:
        conn.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(sql.Identifier(name), sql.Identifier(role)))
    elif owner[0] != role:
        raise ValueError("У базы с таким именем уже есть другой владелец.")
    conn.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(name)))


def service_profile(name, role, folder, password):
    passfile = folder / (name + ".pgpass")
    value = f"{HOST}:{PORT}:{name}:{role}:{password}\n"
    if not passfile.exists() or passfile.read_text("ascii") != value:
        replacement = passfile.with_suffix(".pgpass.new")
        replacement.write_text(value, encoding="ascii")
        replacement.replace(passfile)
    profile = Path(os.environ["APPDATA"]) / "postgresql" / ".pg_service.conf"
    profile.parent.mkdir(parents=True, exist_ok=True)
    settings = {"host": HOST, "port": str(PORT), "dbname": name, "user": role,
                "passfile": passfile.as_posix(), "connect_timeout": "5"}
    existing = configparser.ConfigParser(interpolation=None)
    existing.read(profile, encoding="utf-8-sig")
    if name in existing:
        if any(existing[name].get(k) != v for k, v in settings.items()):
            raise ValueError(f"Имя профиля {name} уже используется для другого подключения.")
    else:
        with profile.open("a", encoding="utf-8") as dest:
            dest.write("\n[" + name + "]\n")
            for key, value in settings.items():
                dest.write(f"{key}={value}\n")
    with psycopg.connect(service=name) as db:
        if db.execute("SELECT current_database(), current_user").fetchone() != (name, role):
            raise ValueError("Профиль указывает на другую базу или роль.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bin", type=Path, help="Каталог PostgreSQL с initdb и pg_ctl")
    args = parser.parse_args()
    if os.name != "nt":
        parser.exit(2, "Для внешнего экземпляра PostgreSQL задайте DATABASE_URL и KEPILDIK_TEST_DATABASE_URL.\n")
    base = Path(os.environ["LOCALAPPDATA"]) / "HackathonAgreement" / "postgresql"
    private_folder(base)
    import msvcrt
    with (base / "setup.lock").open("a+b") as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        start(base, args.bin)


def start(base, override):
    data = base / "data"
    binary = postgres_bin(override, data)
    admin_file = base / "cluster.key"
    password = secret(admin_file)
    if not (data / "PG_VERSION").exists():
        subprocess.run([str(binary / "initdb.exe"), "-D", str(data), "-U", ADMIN, "-A", "scram-sha-256",
                        "--pwfile", str(admin_file), "--no-locale", "--encoding=UTF8", "-c", f"port={PORT}",
                        "-c", f"listen_addresses={HOST}"], check=True, stdout=subprocess.DEVNULL)
    ctl = [str(binary / "pg_ctl.exe"), "-D", str(data)]
    if subprocess.run([*ctl, "status"], stdout=subprocess.DEVNULL).returncode:
        subprocess.run([*ctl, "-l", str(base / "postgres.log"), "-w", "start"], check=True,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    with psycopg.connect(host=HOST, port=PORT, user=ADMIN, password=password, dbname="postgres",
                         connect_timeout=5, autocommit=True) as admin:
        for name, role in DATABASES.items():
            role_password = secret(base / (role + ".key"))
            provision(admin, name, role, role_password)
            service_profile(name, role, base, role_password)
    print(f"PostgreSQL доступен на {HOST}:{PORT}. Профили kepildik и kepildik_test готовы.")


if __name__ == "__main__":
    try:
        main()
    except psycopg.Error as error:
        sys.exit(f"Ошибка настройки соединения PostgreSQL ({error.sqlstate or type(error).__name__}).")
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        sys.exit(str(error))
