from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ASSETS_DIR = PROJECT_ROOT / "app" / "data" / "assets"
DEFAULT_PARQUET_DIR = PROJECT_ROOT / "app" / "data" / "parquet"

DATASET_COLUMN_COUNTS = {
    "empresas": 7,
    "estabelecimentos": 30,
    "socios": 11,
    "simples": 7,
    "cnaes": 2,
    "motivos": 2,
    "municipios": 2,
    "naturezas": 2,
    "paises": 2,
    "qualificacoes": 2,
}

DATASET_PATTERNS = (
    ("estabelecimentos", ("ESTABELECIMENTOS", "ESTABELE")),
    ("empresas", ("EMPRESAS", "EMPRECSV")),
    ("socios", ("SOCIOS", "SOCIOCSV")),
    ("simples", ("SIMPLES",)),
    ("cnaes", ("CNAES", "CNAECSV")),
    ("motivos", ("MOTIVOS", "MOTICSV")),
    ("municipios", ("MUNICIPIOS", "MUNICCSV")),
    ("naturezas", ("NATUREZAS", "NATJUCSV")),
    ("paises", ("PAISES", "PAISCSV")),
    ("qualificacoes", ("QUALIFICACOES", "QUALSCSV")),
)


def main() -> None:
    groups = find_csv_groups(DEFAULT_ASSETS_DIR)

    if not groups:
        raise RuntimeError("Nenhum CSV da Receita foi encontrado para converter.")

    for dataset, snapshot, files in groups:
        convert_dataset(dataset, snapshot, files)

    print("Conversao finalizada.")


def find_csv_groups(assets_dir: Path) -> list[tuple[str, str, list[Path]]]:
    groups: list[tuple[str, str, list[Path]]] = []

    for dataset in DATASET_COLUMN_COUNTS:
        dataset_dir = assets_dir / dataset
        if not dataset_dir.exists():
            continue

        for snapshot_dir in sorted(dataset_dir.glob("V*")):
            if not snapshot_dir.is_dir():
                continue

            snapshot = snapshot_from_folder(snapshot_dir.name)
            csv_files = sorted(file for file in snapshot_dir.iterdir() if file.is_file())

            if csv_files:
                groups.append((dataset, snapshot, csv_files))

    return groups


def convert_dataset(dataset: str, snapshot: str, files: list[Path]) -> Path:
    import polars as pl

    parquet_dir = DEFAULT_PARQUET_DIR / dataset / snapshot_folder(snapshot)
    parquet_dir.mkdir(parents=True, exist_ok=True)
    parquet_file = parquet_dir / f"{dataset}.parquet"

    print(f"PAR {dataset} {snapshot} ({len(files)} arquivo(s))")

    columns = [f"column_{index}" for index in range(1, DATASET_COLUMN_COUNTS[dataset] + 1)]
    schema = {column: pl.Utf8 for column in columns}

    lazy_frames = [
        pl.scan_csv(
            file,
            has_header=False,
            separator=";",
            encoding="utf8-lossy",
            infer_schema=False,
            new_columns=columns,
            schema_overrides=schema,
            low_memory=True,
        )
        for file in files
    ]

    pl.concat(lazy_frames, how="vertical").sink_parquet(parquet_file, compression="zstd")
    write_manifest(parquet_dir, dataset, snapshot, files, parquet_file)

    return parquet_file


def write_manifest(
    parquet_dir: Path,
    dataset: str,
    snapshot: str,
    files: list[Path],
    parquet_file: Path,
) -> None:
    manifest = {
        "dataset": dataset,
        "snapshot": snapshot,
        "created_at": datetime.now(UTC).isoformat(),
        "source_files": [str(file) for file in files],
        "parquet_file": str(parquet_file),
    }

    with (parquet_dir / "manifest.json").open("w", encoding="utf-8") as output:
        json.dump(manifest, output, ensure_ascii=False, indent=2)


def dataset_from_name(name: str) -> str | None:
    normalized = name.upper()
    for dataset, markers in DATASET_PATTERNS:
        if any(marker in normalized for marker in markers):
            return dataset
    return None


def normalize_snapshot(snapshot: str) -> str:
    digits = re.sub(r"\D", "", snapshot)
    if len(digits) != 6:
        raise ValueError("Snapshot deve estar no formato AAAA-MM ou AAAAMM.")
    return digits


def snapshot_folder(snapshot: str) -> str:
    return f"V{normalize_snapshot(snapshot)}"


def snapshot_from_folder(folder_name: str) -> str:
    return normalize_snapshot(folder_name)


if __name__ == "__main__":
    main()
