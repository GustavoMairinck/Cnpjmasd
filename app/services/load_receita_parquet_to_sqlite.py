from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.services.convert_receita_to_parquet import (  # noqa: E402
    DATASET_COLUMNS,
    DEFAULT_PARQUET_DIR,
    snapshot_from_folder,
)


DEFAULT_DATABASE = PROJECT_ROOT / "app" / "database" / "cnpj-base.db"
LOAD_BATCH_SIZE = 500_000
SQLITE_CACHE_MB = 4096
SQLITE_MMAP_SIZE = 1_073_741_824
CPU_COUNT = max(1, os.cpu_count() or 1)

LOAD_ORDER = (
    "cnaes",
    "motivos",
    "municipios",
    "naturezas",
    "paises",
    "qualificacoes",
    "empresas",
    "simples",
    "estabelecimentos",
    "socios",
)

CREATE_TABLE_SQL = {
    "empresas": """
        CREATE TABLE IF NOT EXISTS empresas (
            cnpj_basico TEXT NOT NULL PRIMARY KEY,
            razao_social TEXT,
            natureza_juridica TEXT,
            qualificacao_responsavel TEXT,
            capital_social TEXT,
            porte TEXT,
            ente_federativo_responsavel TEXT
        )
    """,
    "estabelecimentos": """
        CREATE TABLE IF NOT EXISTS estabelecimentos (
            cnpj_basico TEXT NOT NULL,
            cnpj_ordem TEXT NOT NULL,
            cnpj_dv TEXT NOT NULL,
            identificador_matriz_filial TEXT,
            nome_fantasia TEXT,
            situacao_cadastral TEXT,
            data_situacao_cadastral TEXT,
            motivo_situacao_cadastral TEXT,
            nome_cidade_exterior TEXT,
            pais TEXT,
            data_inicio_atividade TEXT,
            cnae_fiscal_principal TEXT,
            cnae_fiscal_secundaria TEXT,
            tipo_logradouro TEXT,
            logradouro TEXT,
            numero TEXT,
            complemento TEXT,
            bairro TEXT,
            cep TEXT,
            uf TEXT,
            municipio TEXT,
            ddd_1 TEXT,
            telefone_1 TEXT,
            ddd_2 TEXT,
            telefone_2 TEXT,
            ddd_fax TEXT,
            fax TEXT,
            correio_eletronico TEXT,
            situacao_especial TEXT,
            data_situacao_especial TEXT,
            PRIMARY KEY (cnpj_basico, cnpj_ordem, cnpj_dv)
        )
    """,
    "socios": """
        CREATE TABLE IF NOT EXISTS socios (
            cnpj_basico TEXT NOT NULL,
            identificador_socio TEXT,
            nome_socio_razao_social TEXT,
            cnpj_cpf_socio TEXT,
            qualificacao_socio TEXT,
            data_entrada_sociedade TEXT,
            pais TEXT,
            representante_legal TEXT,
            nome_representante TEXT,
            qualificacao_representante_legal TEXT,
            faixa_etaria TEXT
        )
    """,
    "simples": """
        CREATE TABLE IF NOT EXISTS simples (
            cnpj_basico TEXT NOT NULL PRIMARY KEY,
            opcao_simples TEXT,
            data_opcao_simples TEXT,
            data_exclusao_simples TEXT,
            opcao_mei TEXT,
            data_opcao_mei TEXT,
            data_exclusao_mei TEXT
        )
    """,
    "cnaes": """
        CREATE TABLE IF NOT EXISTS cnaes (
            codigo TEXT NOT NULL PRIMARY KEY,
            descricao TEXT
        )
    """,
    "motivos": """
        CREATE TABLE IF NOT EXISTS motivos (
            codigo TEXT NOT NULL PRIMARY KEY,
            descricao TEXT
        )
    """,
    "municipios": """
        CREATE TABLE IF NOT EXISTS municipios (
            codigo TEXT NOT NULL PRIMARY KEY,
            descricao TEXT
        )
    """,
    "naturezas": """
        CREATE TABLE IF NOT EXISTS naturezas (
            codigo TEXT NOT NULL PRIMARY KEY,
            descricao TEXT
        )
    """,
    "paises": """
        CREATE TABLE IF NOT EXISTS paises (
            codigo TEXT NOT NULL PRIMARY KEY,
            descricao TEXT
        )
    """,
    "qualificacoes": """
        CREATE TABLE IF NOT EXISTS qualificacoes (
            codigo TEXT NOT NULL PRIMARY KEY,
            descricao TEXT
        )
    """,
}


def main() -> None:
    parquets = discover_latest_parquets(DEFAULT_PARQUET_DIR)

    if not parquets:
        raise RuntimeError("Nenhum parquet conhecido foi encontrado para importar.")

    with connect_database(DEFAULT_DATABASE) as connection:
        configure_bulk_load(connection)

        for dataset in LOAD_ORDER:
            parquet_info = parquets.get(dataset)
            if parquet_info is None:
                continue

            parquet_file, snapshot = parquet_info
            create_table(connection, dataset)
            load_dataset(connection, dataset, snapshot, parquet_file)

        connection.execute("PRAGMA optimize")

    print("Carga dos parquets da Receita finalizada.")


def connect_database(database: Path) -> sqlite3.Connection:
    database.parent.mkdir(parents=True, exist_ok=True)
    return sqlite3.connect(database)


def configure_bulk_load(connection: sqlite3.Connection) -> None:
    connection.execute("PRAGMA page_size = 65536")
    connection.execute("PRAGMA foreign_keys = OFF")
    connection.execute("PRAGMA synchronous = OFF")
    connection.execute("PRAGMA journal_mode = OFF")
    connection.execute("PRAGMA temp_store = MEMORY")
    connection.execute(f"PRAGMA cache_size = -{SQLITE_CACHE_MB * 1024}")
    connection.execute(f"PRAGMA mmap_size = {SQLITE_MMAP_SIZE}")
    connection.execute(f"PRAGMA threads = {CPU_COUNT}")
    connection.execute("PRAGMA locking_mode = EXCLUSIVE")
    print("SQLite otimizado para carga.")


def discover_latest_parquets(parquet_dir: Path) -> dict[str, tuple[Path, str]]:
    parquets: dict[str, tuple[Path, str]] = {}

    for dataset in DATASET_COLUMNS:
        dataset_dir = parquet_dir / dataset
        candidates: list[tuple[str, Path]] = []

        for parquet_file in dataset_dir.glob(f"V*/{dataset}.parquet"):
            if parquet_file.is_file():
                snapshot = snapshot_from_folder(parquet_file.parent.name)
                candidates.append((snapshot, parquet_file))

        if candidates:
            snapshot, parquet_file = sorted(candidates)[-1]
            parquets[dataset] = (parquet_file, snapshot)

    return parquets


def create_table(connection: sqlite3.Connection, dataset: str) -> None:
    connection.execute(CREATE_TABLE_SQL[dataset])
    connection.commit()
    print(f"DDL {dataset}")


def load_dataset(
    connection: sqlite3.Connection,
    dataset: str,
    snapshot: str,
    parquet_file: Path,
) -> None:
    if table_has_data(connection, dataset):
        print(f"SKIP {dataset}: tabela ja possui dados")
        return

    row_count = insert_parquet_rows(connection, dataset, parquet_file)
    print(f"DONE {dataset} {snapshot}: {row_count} linha(s)")


def table_has_data(connection: sqlite3.Connection, dataset: str) -> bool:
    row = connection.execute(f'SELECT 1 FROM "{dataset}" LIMIT 1').fetchone()
    return row is not None


def insert_parquet_rows(
    connection: sqlite3.Connection,
    dataset: str,
    parquet_file: Path,
) -> int:
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError as exc:
        raise RuntimeError(
            "A carga dos parquets precisa do pacote pyarrow. "
            "Instale com: pip install pyarrow"
        ) from exc

    pa.set_cpu_count(CPU_COUNT)
    pa.set_io_thread_count(CPU_COUNT)

    parquet = pq.ParquetFile(parquet_file)
    columns = list(DATASET_COLUMNS[dataset])
    validate_parquet_columns(dataset, parquet.schema_arrow.names)
    insert_sql = build_insert_sql(dataset, columns)

    total = 0
    print(f"LOAD {dataset}: {parquet_file}")
    cursor = connection.cursor()

    try:
        cursor.execute("BEGIN")
        for batch in parquet.iter_batches(
            batch_size=LOAD_BATCH_SIZE,
            columns=columns,
        ):
            values = [
                batch.column(index).to_pylist()
                for index in range(batch.num_columns)
            ]

            cursor.executemany(insert_sql, zip(*values))
            total += batch.num_rows
            print(f"LOAD {dataset}: {total} linha(s)")

        connection.commit()
    except Exception:
        connection.rollback()
        raise

    return total


def validate_parquet_columns(dataset: str, parquet_columns: list[str]) -> None:
    missing = [
        column
        for column in DATASET_COLUMNS[dataset]
        if column not in parquet_columns
    ]

    if not missing:
        return

    raise RuntimeError(
        f"Parquet de {dataset} sem as colunas oficiais esperadas. "
        f"Colunas ausentes: {missing}. "
        "Execute novamente a conversao dos CSVs para parquet."
    )


def build_insert_sql(dataset: str, columns: list[str]) -> str:
    quoted_columns = ", ".join(quote_identifier(column) for column in columns)
    placeholders = ", ".join("?" for _ in columns)
    return (
        f'INSERT INTO "{dataset}" ({quoted_columns}) '
        f"VALUES ({placeholders})"
    )


def quote_identifier(identifier: str) -> str:
    return f'"{identifier.replace(chr(34), chr(34) + chr(34))}"'


if __name__ == "__main__":
    main()
