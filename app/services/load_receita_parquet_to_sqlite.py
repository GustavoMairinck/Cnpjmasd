from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.services.common import (  # noqa: E402
    CPU_COUNT,
    DEFAULT_DATABASE_DIR,
    DEFAULT_PARQUET_DIR,
    database_path,
    normalize_snapshot,
    partial_path,
    read_metadata,
    snapshot_from_folder,
    write_metadata,
)
from app.services.convert_receita_to_parquet import DATASET_COLUMNS  # noqa: E402
from app.services.quality_checks import STATUS_ERROR, read_report  # noqa: E402


LOAD_BATCH_SIZE = 500_000
SQLITE_CACHE_MB = 4096
SQLITE_MMAP_SIZE = 1_073_741_824
REQUIRED_DATASETS = ("empresas", "estabelecimentos", "socios")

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
)
# A geracao de vinculos le socios direto do Parquet e a consulta usa so
# entidade/vinculo; a tabela bruta (dezenas de milhoes de linhas) e opcional.
OPTIONAL_DATASETS = ("socios",)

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


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    database = load_snapshot(
        DEFAULT_PARQUET_DIR,
        DEFAULT_DATABASE_DIR,
        snapshot=args.snapshot,
        force=args.force,
        ignore_quality=args.ignore_quality,
        with_socios=args.with_socios,
    )
    print(f"Carga dos parquets da Receita finalizada: {database}")


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Carrega os parquets de uma competencia em app/database/cnpj-VAAAAMM.db. "
            "Cada competencia gera um banco proprio."
        )
    )
    parser.add_argument(
        "--snapshot",
        help="Competencia AAAA-MM. Padrao: a mais recente com empresas, estabelecimentos e socios.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Recria o banco da competencia mesmo que ele ja exista.",
    )
    parser.add_argument(
        "--ignore-quality",
        action="store_true",
        help="Carrega mesmo que a checagem de qualidade tenha encontrado erros.",
    )
    parser.add_argument(
        "--with-socios",
        action="store_true",
        help="Carrega tambem a tabela bruta socios (so para consultas SQL avulsas).",
    )
    return parser.parse_args(argv)


def load_snapshot(
    parquet_dir: Path,
    database_dir: Path,
    snapshot: str | None = None,
    force: bool = False,
    ignore_quality: bool = False,
    with_socios: bool = False,
) -> Path:
    snapshot, parquets = discover_snapshot_parquets(parquet_dir, snapshot)
    final_database = database_path(snapshot, database_dir)
    quality = read_report(parquet_dir, snapshot)
    quality_status = quality["status"] if quality else "nao verificada"

    if final_database.exists() and not force:
        print(f"SKIP {final_database.name}: competencia {snapshot} ja carregada (use --force)")
        return final_database

    database = partial_path(final_database)
    if force:
        final_database.unlink(missing_ok=True)
        database.unlink(missing_ok=True)

    if quality is None:
        print(f"AVISO competencia {snapshot} sem checagem de qualidade (python -m app check)")
    elif quality["status"] == STATUS_ERROR and not ignore_quality:
        raise RuntimeError(
            f"A checagem de qualidade da competencia {snapshot} encontrou erros. "
            "Veja python -m app check ou use --ignore-quality."
        )

    print(f"Competencia: {snapshot} (qualidade: {quality_status})")
    print(f"Banco: {final_database}")

    with closing(connect_database(database)) as connection:
        configure_bulk_load(connection)
        loaded_snapshot = read_metadata(connection).get("snapshot")
        if loaded_snapshot and loaded_snapshot != snapshot:
            raise RuntimeError(
                f"{database} pertence a competencia {loaded_snapshot}, nao a {snapshot}. "
                "Apague o arquivo .partial ou use --force."
            )
        write_metadata(
            connection,
            snapshot=snapshot,
            quality_status=quality_status,
            socios_carregado="sim" if with_socios else "nao",
        )

        for dataset in (*LOAD_ORDER, *(OPTIONAL_DATASETS if with_socios else ())):
            parquet_file = parquets.get(dataset)
            if parquet_file is None:
                print(f"AVISO {dataset}: parquet da competencia {snapshot} nao encontrado")
                continue

            create_table(connection, dataset)
            load_dataset(connection, dataset, snapshot, parquet_file)

        if with_socios:
            create_source_indexes(connection)
        else:
            print("SKIP socios: a geracao le direto do Parquet (use --with-socios para carregar)")
        write_metadata(connection, loaded_at=time.strftime("%Y-%m-%d %H:%M:%S"))
        connection.execute("PRAGMA optimize")

    database.replace(final_database)
    return final_database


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


def discover_snapshot_parquets(
    parquet_dir: Path,
    snapshot: str | None = None,
) -> tuple[str, dict[str, Path]]:
    by_snapshot: dict[str, dict[str, Path]] = {}

    for dataset in DATASET_COLUMNS:
        for parquet_file in (parquet_dir / dataset).glob(f"V*/{dataset}.parquet"):
            if parquet_file.is_file():
                found = snapshot_from_folder(parquet_file.parent.name)
                by_snapshot.setdefault(found, {})[dataset] = parquet_file

    if snapshot is not None:
        snapshot = normalize_snapshot(snapshot)
        if snapshot not in by_snapshot:
            raise RuntimeError(f"Nenhum parquet encontrado para a competencia {snapshot}.")
    else:
        complete = [
            found
            for found, datasets in by_snapshot.items()
            if all(dataset in datasets for dataset in REQUIRED_DATASETS)
        ]
        if not complete:
            raise RuntimeError(
                "Nenhuma competencia com parquets de "
                f"{', '.join(REQUIRED_DATASETS)} foi encontrada."
            )
        snapshot = max(complete)

    parquets = by_snapshot[snapshot]
    missing = [dataset for dataset in REQUIRED_DATASETS if dataset not in parquets]
    if missing:
        raise RuntimeError(
            f"Competencia {snapshot} sem parquets obrigatorios: {', '.join(missing)}."
        )
    return snapshot, parquets


def create_source_indexes(connection: sqlite3.Connection) -> None:
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_socios_cnpj_basico ON socios(cnpj_basico)"
    )
    connection.commit()
    print("IDX socios(cnpj_basico)")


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
        print(f"SKIP {dataset}: ja carregada nesta competencia (retomada)")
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
