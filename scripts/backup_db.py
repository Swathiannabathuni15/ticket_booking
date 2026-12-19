"""Back up the database to a file, and PROVE the backup can be restored.

  python scripts/backup_db.py                 # make a backup in ./backups/ (keeps the newest 14)
  python scripts/backup_db.py --check         # make one, then restore it into a scratch database and compare counts
  python scripts/backup_db.py --restore-check # only test the newest existing backup
  python scripts/backup_db.py --keep 30 --dir /mnt/backups

A backup nobody has ever restored is a hope, not a backup, so --check does the whole round trip:
  1. pg_dump (custom format, compressed) of the live database,
  2. create a scratch database "<name>_restorecheck", pg_restore into it,
  3. compare the row count of every table with the live database, then drop the scratch database.
It only ever READS the live database. Passwords are passed to the tools in the environment (PGPASSWORD), never
on the command line where `ps` could show them. Backup files hold every customer's data: keep them private,
and copy them somewhere else too (another disk, a cloud bucket); a backup on the same machine dies with it.

Real servers: managed PostgreSQL (Azure, AWS, Supabase...) makes backups and point-in-time restore for you; use
this script for your own laptop / VPS, or as an extra copy.
"""

import argparse
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlparse

sys.path.insert(0, ".")
from app.config import settings  # noqa: E402


def parts(url: str) -> dict:
    """Pieces of a postgresql://user:pass@host:port/db URL (the "+psycopg" driver tag is dropped)."""
    u = urlparse(url.replace("postgresql+psycopg://", "postgresql://", 1))
    return {
        "host": u.hostname or "localhost",
        "port": str(u.port or 5432),
        "user": unquote(u.username or "postgres"),
        "password": unquote(u.password or ""),
        "db": (u.path or "/").lstrip("/"),
    }


_BIN_DIR: str | None = None


def _tool(name: str, p: dict) -> str:
    """The tool that matches the SERVER's version. Dumps made by a newer pg_dump than the server (or restored by an
    older pg_restore) can fail on settings the other version does not know, so use one version throughout."""
    global _BIN_DIR
    if _BIN_DIR is None:
        _BIN_DIR = ""
        try:
            env = {**os.environ, "PGPASSWORD": p["password"]}
            q = [
                "psql",
                "-h",
                p["host"],
                "-p",
                p["port"],
                "-U",
                p["user"],
                "-d",
                p["db"],
                "-At",
                "-c",
                "show server_version_num",
            ]
            major = int(subprocess.run(q, env=env, check=True, capture_output=True, text=True).stdout.strip()) // 10000
            candidate = Path(f"/usr/lib/postgresql/{major}/bin")
            if candidate.is_dir():
                _BIN_DIR = str(candidate)
        except (subprocess.CalledProcessError, ValueError, FileNotFoundError):
            pass
    return str(Path(_BIN_DIR) / name) if _BIN_DIR else name


def run(cmd: list[str], p: dict, capture: bool = False) -> subprocess.CompletedProcess:
    env = {**os.environ, "PGPASSWORD": p["password"]}
    base = ["-h", p["host"], "-p", p["port"], "-U", p["user"]]
    return subprocess.run([_tool(cmd[0], p), *base, *cmd[1:]], env=env, check=True, capture_output=capture, text=True)


def counts(p: dict, db: str) -> dict[str, int]:
    q = "select tablename from pg_tables where schemaname='public' order by 1"
    tables = run(["psql", "-d", db, "-At", "-c", q], {**p}, capture=True).stdout.split()
    out = {}
    for t in tables:
        quoted = '"' + t.replace('"', '""') + '"'  # names come from the database itself, quoted anyway
        sql = f"select count(*) from {quoted}"  # noqa: S608
        out[t] = int(run(["psql", "-d", db, "-At", "-c", sql], p, capture=True).stdout)
    return out


def make_backup(p: dict, folder: Path, keep: int) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)  # only you can read your customers' data
    target = folder / f"{p['db']}-{datetime.now():%Y%m%d-%H%M%S}.dump"
    run(["pg_dump", "-Fc", "--no-owner", "-f", str(target), p["db"]], p)
    os.chmod(target, 0o600)
    for old in sorted(folder.glob(f"{p['db']}-*.dump"))[:-keep]:
        old.unlink()
    print(f"Backup written: {target} ({target.stat().st_size / 1024:.0f} KB)")
    return target


def restore_check(p: dict, dump: Path) -> bool:
    scratch = p["db"] + "_restorecheck"
    run(["dropdb", "--if-exists", scratch], p)
    run(["createdb", scratch], p)
    try:
        run(["pg_restore", "--no-owner", "-d", scratch, str(dump)], p)
        live, restored = counts(p, p["db"]), counts(p, scratch)
    finally:
        run(["dropdb", "--if-exists", scratch], p)
    bad = {t: (n, restored.get(t)) for t, n in live.items() if restored.get(t) != n}
    if bad:
        print("RESTORE CHECK FAILED. table: (live rows, restored rows)")
        for t, v in bad.items():
            print(f"  {t}: {v}")
        return False
    print(f"Restore check passed: {len(live)} tables, {sum(live.values()):,} rows, all counts match.")
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", default="backups")
    ap.add_argument("--keep", type=int, default=14, help="how many backups to keep")
    ap.add_argument(
        "--check", action="store_true", help="after backing up, restore into a scratch database and compare"
    )
    ap.add_argument("--restore-check", action="store_true", help="only test the newest existing backup")
    a = ap.parse_args()
    p = parts(settings.database_url)
    folder = Path(a.dir)
    if a.restore_check:
        found = sorted(folder.glob(f"{p['db']}-*.dump"))
        if not found:
            print(f"No backups in {folder}/ yet. Run without --restore-check first.")
            return 2
        return 0 if restore_check(p, found[-1]) else 1
    dump = make_backup(p, folder, a.keep)
    return 0 if not a.check or restore_check(p, dump) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except FileNotFoundError as exc:
        print(f"Could not run {exc.filename}: install the PostgreSQL client tools (pg_dump, pg_restore, psql).")
        sys.exit(2)
    except subprocess.CalledProcessError as exc:
        print(f"{exc.cmd[0]} failed (exit {exc.returncode}): {(exc.stderr or '').strip()[:400]}")
        sys.exit(1)
