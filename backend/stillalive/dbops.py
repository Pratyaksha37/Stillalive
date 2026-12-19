"""Postgres operations used by migrations: stats for verification, dump and restore."""

import hashlib
import shutil
import subprocess
from pathlib import Path
from typing import Protocol

TABLES_SQL = """
select table_schema, table_name from information_schema.tables
where table_type = 'BASE TABLE' and table_schema not in ('pg_catalog', 'information_schema')
order by 1, 2
"""


class DbOps(Protocol):
    def stats(self, dsn: str) -> dict: ...
    def available_extensions(self, dsn: str) -> set[str]: ...
    def dump(self, dsn: str, path: Path) -> str: ...
    def restore(self, dsn: str, path: Path) -> None: ...


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class PgDbOps:
    """Real implementation: psycopg for stats, pg_dump / pg_restore for the copy."""

    def _connect(self, dsn: str):
        import psycopg

        return psycopg.connect(dsn, connect_timeout=15)

    def stats(self, dsn: str) -> dict:
        from psycopg import sql

        with self._connect(dsn) as conn, conn.cursor() as cur:
            cur.execute("select pg_database_size(current_database())")
            size = cur.fetchone()[0]
            cur.execute("select extname from pg_extension where extname <> 'plpgsql' order by 1")
            extensions = [r[0] for r in cur.fetchall()]
            cur.execute(TABLES_SQL)
            tables = {}
            for schema, name in cur.fetchall():
                ident = sql.Identifier(schema, name)
                # Order-independent checksum: md5 of the sorted md5s of every row.
                cur.execute(
                    sql.SQL(
                        "select count(*), md5(coalesce(string_agg(h, '' order by h), '')) "
                        "from (select md5(t::text) as h from {} t) s"
                    ).format(ident)
                )
                rows, checksum = cur.fetchone()
                tables[f"{schema}.{name}"] = {"rows": rows, "checksum": checksum}
        return {"size_bytes": size, "extensions": extensions, "tables": tables}

    def available_extensions(self, dsn: str) -> set[str]:
        with self._connect(dsn) as conn, conn.cursor() as cur:
            cur.execute("select name from pg_available_extensions")
            return {r[0] for r in cur.fetchall()}

    def dump(self, dsn: str, path: Path) -> str:
        self._require("pg_dump")
        path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["pg_dump", "--format=custom", "--no-owner", "--no-acl", "--file", str(path), dsn],
            check=True,
            capture_output=True,
            timeout=1800,
        )
        return sha256_file(path)

    def restore(self, dsn: str, path: Path) -> None:
        self._require("pg_restore")
        subprocess.run(
            ["pg_restore", "--no-owner", "--no-acl", "--exit-on-error", "--dbname", dsn, str(path)],
            check=True,
            capture_output=True,
            timeout=1800,
        )

    @staticmethod
    def _require(tool: str) -> None:
        if shutil.which(tool) is None:
            raise RuntimeError(f"{tool} is not installed on the worker")


def compare(source: dict, target: dict) -> list[str]:
    """Differences that block a switch. Empty means row counts and checksums match."""
    problems = []
    for table, s in source.get("tables", {}).items():
        t = target.get("tables", {}).get(table)
        if t is None:
            problems.append(f"{table} missing on target")
        elif t["rows"] != s["rows"]:
            problems.append(f"{table}: {s['rows']} rows on source, {t['rows']} on target")
        elif t["checksum"] != s["checksum"]:
            problems.append(f"{table}: checksum differs")
    return problems
