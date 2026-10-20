from __future__ import annotations

import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.services.convert_receita_to_parquet import convert_all  # noqa: E402
from app.services.generate_relationship_tables import generate  # noqa: E402
from app.services.load_receita_parquet_to_sqlite import load_snapshot  # noqa: E402
from app.services.quality_checks import run_checks  # noqa: E402
from tests.synthetic import write_snapshot  # noqa: E402


@pytest.fixture(scope="session")
def pipeline(tmp_path_factory) -> dict[str, Path]:
    base = tmp_path_factory.mktemp("pipeline")
    write_snapshot(base / "assets", snapshot="202610")
    convert_all(base / "assets", base / "parquet")
    run_checks(base / "parquet")
    database = load_snapshot(base / "parquet", base / "db")
    generate(database, parquet_dir=base / "parquet", workers=2)
    return {"base": base, "database": database}
