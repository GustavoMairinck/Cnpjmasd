from __future__ import annotations

import os
import re
import sqlite3
import sys
import time
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_ROOT / "app" / "data"
DEFAULT_ASSETS_DIR = DATA_DIR / "assets"
DEFAULT_PARQUET_DIR = DATA_DIR / "parquet"
DEFAULT_DATABASE_DIR = PROJECT_ROOT / "app" / "database"
DATABASE_PREFIX = "cnpj-"
PARTIAL_SUFFIX = ".partial"
CPU_COUNT = max(1, os.cpu_count() or 1)


def normalize_snapshot(snapshot: str) -> str:
    digits = re.sub(r"\D", "", snapshot)
    if len(digits) != 6:
        raise ValueError("Snapshot deve estar no formato AAAA-MM ou AAAAMM.")
    return digits


def snapshot_folder(snapshot: str) -> str:
    return f"V{normalize_snapshot(snapshot)}"


def snapshot_from_folder(folder_name: str) -> str:
    return normalize_snapshot(folder_name)


def database_path(snapshot: str, database_dir: Path = DEFAULT_DATABASE_DIR) -> Path:
    return database_dir / f"{DATABASE_PREFIX}{snapshot_folder(snapshot)}.db"


def partial_path(path: Path) -> Path:
    return path.with_name(path.name + PARTIAL_SUFFIX)


def latest_database(database_dir: Path = DEFAULT_DATABASE_DIR) -> Path:
    candidates = sorted(
        path
        for path in database_dir.glob(f"{DATABASE_PREFIX}V[0-9]*.db")
        if path.is_file()
    )
    if not candidates:
        raise FileNotFoundError(
            f"Nenhum banco {DATABASE_PREFIX}VAAAAMM.db encontrado em {database_dir}. "
            "Execute a carga dos parquets antes."
        )
    return candidates[-1]


def resolve_database(database: str | Path | None, database_dir: Path = DEFAULT_DATABASE_DIR) -> Path:
    if database is None:
        return latest_database(database_dir)

    path = Path(database)
    if not path.exists():
        raise FileNotFoundError(f"Banco SQLite nao encontrado: {path}")
    return path


def connect_database(database: Path) -> sqlite3.Connection:
    if not database.exists():
        raise FileNotFoundError(f"Banco SQLite nao encontrado: {database}")

    connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    return connection


def table_exists(connection: sqlite3.Connection, table: str, schema: str = "main") -> bool:
    row = connection.execute(
        f"SELECT 1 FROM {schema}.sqlite_master WHERE type = 'table' AND name = ? LIMIT 1",
        (table,),
    ).fetchone()
    return row is not None


def write_metadata(connection: sqlite3.Connection, **values: str) -> None:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS pipeline_metadata (
            chave TEXT NOT NULL PRIMARY KEY,
            valor TEXT
        )
        """
    )
    connection.executemany(
        "INSERT OR REPLACE INTO pipeline_metadata (chave, valor) VALUES (?, ?)",
        [(key, str(value)) for key, value in values.items()],
    )
    connection.commit()


def read_metadata(connection: sqlite3.Connection) -> dict[str, str]:
    if not table_exists(connection, "pipeline_metadata"):
        return {}
    return {
        row[0]: row[1]
        for row in connection.execute("SELECT chave, valor FROM pipeline_metadata")
    }


def configure_terminal() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass


def log(message: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


def format_elapsed(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes, remaining_seconds = divmod(int(seconds), 60)
    hours, remaining_minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h{remaining_minutes:02d}m{remaining_seconds:02d}s"
    return f"{remaining_minutes}m{remaining_seconds:02d}s"


def sql_string(value: str | Path) -> str:
    return "'" + str(value).replace("'", "''") + "'"
