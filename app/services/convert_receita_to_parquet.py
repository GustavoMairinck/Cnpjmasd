from __future__ import annotations

import os
import re
from pathlib import Path

import polars as pl


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ASSETS_DIR = PROJECT_ROOT / "app" / "data" / "assets"
DEFAULT_PARQUET_DIR = PROJECT_ROOT / "app" / "data" / "parquet"
CPU_COUNT = os.cpu_count() or 1
CSV_BATCH_SIZE = 262_144

DATASET_COLUMNS = {
    "empresas": (
        "cnpj_basico",
        "razao_social",
        "natureza_juridica",
        "qualificacao_responsavel",
        "capital_social",
        "porte",
        "ente_federativo_responsavel",
    ),
    "estabelecimentos": (
        "cnpj_basico",
        "cnpj_ordem",
        "cnpj_dv",
        "identificador_matriz_filial",
        "nome_fantasia",
        "situacao_cadastral",
        "data_situacao_cadastral",
        "motivo_situacao_cadastral",
        "nome_cidade_exterior",
        "pais",
        "data_inicio_atividade",
        "cnae_fiscal_principal",
        "cnae_fiscal_secundaria",
        "tipo_logradouro",
        "logradouro",
        "numero",
        "complemento",
        "bairro",
        "cep",
        "uf",
        "municipio",
        "ddd_1",
        "telefone_1",
        "ddd_2",
        "telefone_2",
        "ddd_fax",
        "fax",
        "correio_eletronico",
        "situacao_especial",
        "data_situacao_especial",
    ),
    "socios": (
        "cnpj_basico",
        "identificador_socio",
        "nome_socio_razao_social",
        "cnpj_cpf_socio",
        "qualificacao_socio",
        "data_entrada_sociedade",
        "pais",
        "representante_legal",
        "nome_representante",
        "qualificacao_representante_legal",
        "faixa_etaria",
    ),
    "simples": (
        "cnpj_basico",
        "opcao_simples",
        "data_opcao_simples",
        "data_exclusao_simples",
        "opcao_mei",
        "data_opcao_mei",
        "data_exclusao_mei",
    ),
    "cnaes": ("codigo", "descricao"),
    "motivos": ("codigo", "descricao"),
    "municipios": ("codigo", "descricao"),
    "naturezas": ("codigo", "descricao"),
    "paises": ("codigo", "descricao"),
    "qualificacoes": ("codigo", "descricao"),
}

DATASET_COLUMN_COUNTS = {
    dataset: len(columns) for dataset, columns in DATASET_COLUMNS.items()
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
    parquet_dir = DEFAULT_PARQUET_DIR / dataset / snapshot_folder(snapshot)
    parquet_dir.mkdir(parents=True, exist_ok=True)
    parquet_file = parquet_dir / f"{dataset}.parquet"

    print(f"PAR {dataset} {snapshot} ({len(files)} arquivo(s))")

    columns = list(DATASET_COLUMNS[dataset])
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
            n_threads=CPU_COUNT,
            batch_size=CSV_BATCH_SIZE,
            low_memory=False,
        )
        for file in files
    ]

    pl.concat(lazy_frames, how="vertical").sink_parquet(
        parquet_file,
        compression="zstd",
    )

    return parquet_file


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
