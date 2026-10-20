from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import time
import unicodedata
from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import closing
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.services.common import (  # noqa: E402
    CPU_COUNT,
    DEFAULT_PARQUET_DIR,
    configure_terminal,
    connect_database,
    format_elapsed,
    log,
    read_metadata,
    resolve_database,
    snapshot_folder,
    sql_string,
    write_metadata,
)
from app.services.normalization import (  # noqa: E402
    ENTITY_PARTNER,
    establishment_entities,
    partner_key,
)


SQLITE_CACHE_MB = 4096
SQLITE_MMAP_SIZE = 4 * 1024 * 1024 * 1024
INSERT_BATCH_SIZE = 200_000
DUCKDB_MEMORY_FRACTION = 0.6

ESTABLISHMENT_COLUMNS = (
    "cnpj_basico",
    "tipo_logradouro",
    "logradouro",
    "numero",
    "complemento",
    "bairro",
    "municipio",
    "uf",
    "pais",
    "nome_cidade_exterior",
    "ddd_1",
    "telefone_1",
    "ddd_2",
    "telefone_2",
    "ddd_fax",
    "fax",
    "correio_eletronico",
)
PARTNER_COLUMNS = (
    "cnpj_basico",
    "identificador_socio",
    "nome_socio_razao_social",
    "cnpj_cpf_socio",
    "qualificacao_socio",
)

LEGACY_TABLES = (
    "company_entity_links",
    "relationship_entity_stats",
    "relationship_edges",
    "company_relationship_scores",
    "ligacao",
    "link_ete",
    "relationship_target_stats",
)
STEP_ORDER = ("stage-ete", "stage-socio", "entidade", "vinculo", "cleanup")
STEP_LABELS = {
    "stage-ete": "Normalizando endereco, telefone e email",
    "stage-socio": "Normalizando socios",
    "entidade": "Criando entidades intermediarias",
    "vinculo": "Criando vinculos empresa-entidade",
    "cleanup": "Limpando area de preparo",
}
START_AT_ALIASES = {
    "inicio": "stage-ete",
    "comeco": "stage-ete",
    "stage-ete": "stage-ete",
    "ete": "stage-ete",
    "stage-socio": "stage-socio",
    "socio": "stage-socio",
    "socios": "stage-socio",
    "entidade": "entidade",
    "entidades": "entidade",
    "vinculo": "vinculo",
    "vinculos": "vinculo",
    "cleanup": "cleanup",
    "limpeza": "cleanup",
}


def main(argv: list[str] | None = None) -> None:
    configure_terminal()
    args = parse_args(argv)

    if args.cnpj:
        from app.services.cnpj_report import main as report_main

        report_args = [args.cnpj]
        if args.database:
            report_args += ["--database", args.database]
        report_main(report_args)
        return

    generate(
        resolve_database(args.database),
        parquet_dir=DEFAULT_PARQUET_DIR,
        limit_rows=args.limit_rows,
        start_at=args.start_at,
        workers=args.workers,
    )


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Gera as tabelas entidade e vinculo para analise relacional por CNPJ. "
            "A consulta por CNPJ calcula o subgrafo sob demanda."
        )
    )
    parser.add_argument(
        "--database",
        help="Banco SQLite. Padrao: o cnpj-VAAAAMM.db mais recente em app/database.",
    )
    parser.add_argument(
        "--limit-rows",
        type=int,
        default=0,
        help="Processa apenas os primeiros estabelecimentos, util para teste.",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=CPU_COUNT,
        help=f"Processos para normalizacao (padrao: {CPU_COUNT}).",
    )
    parser.add_argument(
        "--cnpj",
        help="Atalho para a consulta (equivale a python -m app query CNPJ).",
    )
    parser.add_argument(
        "--start-at",
        type=parse_start_at,
        default="stage-ete",
        metavar="ETAPA",
        help="Retoma a geracao a partir de uma etapa: " + ", ".join(STEP_ORDER) + ".",
    )
    return parser.parse_args(argv)


def parse_start_at(value: str) -> str:
    normalized = "".join(
        character
        for character in unicodedata.normalize("NFKD", value)
        if not unicodedata.combining(character)
    )
    normalized = normalized.strip().lower().replace("_", "-").replace(" ", "-")
    normalized = re.sub(r"-+", "-", normalized)
    if normalized in START_AT_ALIASES:
        return START_AT_ALIASES[normalized]

    raise argparse.ArgumentTypeError(
        f"etapa invalida: {value!r}. Use uma destas: {', '.join(STEP_ORDER)}."
    )


def stage_dir_path(database: Path) -> Path:
    return database.with_name(f"{database.stem}-stage")


def generate(
    database: Path,
    parquet_dir: Path = DEFAULT_PARQUET_DIR,
    limit_rows: int = 0,
    start_at: str = "stage-ete",
    workers: int = CPU_COUNT,
) -> None:
    start = time.time()
    stage_dir = stage_dir_path(database)

    with closing(connect_database(database)) as connection:
        configure_database(connection)
        metadata = read_metadata(connection)
        snapshot = metadata.get("snapshot")
        if not snapshot:
            raise RuntimeError(
                f"{database} nao tem a competencia registrada em pipeline_metadata. "
                "Recarregue os parquets com load_receita_parquet_to_sqlite.py."
            )

        estab_parquet = parquet_file(parquet_dir, "estabelecimentos", snapshot)
        partner_parquet = parquet_file(parquet_dir, "socios", snapshot)
        params = {"snapshot": snapshot, "limit_rows": limit_rows}

        log("Iniciando geracao das tabelas de relacionamento.")
        log(f"Banco: {database} (competencia {snapshot})")
        log(f"limit_rows: {limit_rows or 'sem limite'} | workers: {workers}")

        if start_at == STEP_ORDER[0]:
            shutil.rmtree(stage_dir, ignore_errors=True)
            stage_dir.mkdir(parents=True)
            (stage_dir / "params.json").write_text(json.dumps(params))
            for table in (*LEGACY_TABLES, "vinculo", "entidade"):
                connection.execute(f"DROP TABLE IF EXISTS main.{table}")
            connection.commit()
        else:
            log(f"Retomando a partir de: {STEP_LABELS[start_at]}")
            validate_resume_prerequisites(stage_dir, start_at, params)

        scope = read_scope(estab_parquet, limit_rows) if limit_rows > 0 else None
        steps = {
            "stage-ete": lambda: build_stage("ete", estab_parquet, limit_rows, None, workers, stage_dir),
            "stage-socio": lambda: build_stage("socio", partner_parquet, 0, scope, workers, stage_dir),
            "entidade": lambda: create_entity_table(connection, stage_dir),
            "vinculo": lambda: create_link_table(connection, stage_dir),
            "cleanup": lambda: cleanup(connection, stage_dir),
        }
        pending = STEP_ORDER[STEP_ORDER.index(start_at):]
        for step in pending:
            step_marker(stage_dir, step).unlink(missing_ok=True)
        for step in pending:
            run_step(STEP_LABELS[step], steps[step])
            if step != "cleanup":
                step_marker(stage_dir, step).touch()

        write_metadata(
            connection,
            relationships_generated_at=time.strftime("%Y-%m-%d %H:%M:%S"),
            relationships_limit_rows=str(limit_rows),
        )

    log(f"Geracao finalizada em {format_elapsed(time.time() - start)}.")


def configure_database(connection: sqlite3.Connection) -> None:
    connection.execute("PRAGMA foreign_keys = OFF")
    connection.execute("PRAGMA journal_mode = OFF")
    connection.execute("PRAGMA synchronous = OFF")
    connection.execute("PRAGMA temp_store = FILE")
    connection.execute(f"PRAGMA cache_size = -{SQLITE_CACHE_MB * 1024}")
    connection.execute(f"PRAGMA mmap_size = {SQLITE_MMAP_SIZE}")
    connection.execute(f"PRAGMA threads = {CPU_COUNT}")
    connection.execute("PRAGMA busy_timeout = 60000")


def parquet_file(parquet_dir: Path, dataset: str, snapshot: str) -> Path:
    path = parquet_dir / dataset / snapshot_folder(snapshot) / f"{dataset}.parquet"
    if not path.exists():
        raise FileNotFoundError(
            f"Parquet de {dataset} da competencia {snapshot} nao encontrado: {path}"
        )
    return path


def step_marker(stage_dir: Path, step: str) -> Path:
    return stage_dir / f"{step}.ok"


def validate_resume_prerequisites(stage_dir: Path, start_at: str, params: dict) -> None:
    params_file = stage_dir / "params.json"
    if not params_file.exists():
        raise RuntimeError(
            f"Nao da para retomar em {STEP_LABELS[start_at]!r}: area de preparo "
            f"{stage_dir} nao existe. Rode a geracao desde o inicio."
        )

    previous = json.loads(params_file.read_text())
    if previous != params:
        raise RuntimeError(
            f"Nao da para retomar em {STEP_LABELS[start_at]!r}: a area de preparo foi "
            f"criada com {previous}, e a execucao atual usa {params}."
        )

    missing = [
        step
        for step in STEP_ORDER[: STEP_ORDER.index(start_at)]
        if not step_marker(stage_dir, step).exists()
    ]
    if missing:
        raise RuntimeError(
            f"Nao da para retomar em {STEP_LABELS[start_at]!r}: etapas incompletas "
            f"{', '.join(missing)}. Escolha uma etapa anterior com --start-at."
        )


def read_scope(estab_parquet: Path, limit_rows: int) -> frozenset[str]:
    import pyarrow.parquet as pq

    parquet = pq.ParquetFile(estab_parquet)
    companies: set[str] = set()
    remaining = limit_rows

    for row_group in range(parquet.num_row_groups):
        if remaining <= 0:
            break
        column = parquet.read_row_group(row_group, columns=["cnpj_basico"]).column(0)
        values = column.slice(0, remaining).to_pylist()
        companies.update(value for value in values if value)
        remaining -= len(values)

    return frozenset(companies)


def plan_tasks(parquet_path: Path, limit_rows: int) -> list[tuple[int, int | None]]:
    import pyarrow.parquet as pq

    metadata = pq.ParquetFile(parquet_path).metadata
    tasks: list[tuple[int, int | None]] = []
    remaining = limit_rows

    for row_group in range(metadata.num_row_groups):
        if limit_rows <= 0:
            tasks.append((row_group, None))
            continue
        if remaining <= 0:
            break
        rows = metadata.row_group(row_group).num_rows
        tasks.append((row_group, min(rows, remaining)))
        remaining -= rows

    return tasks


def build_stage(
    kind: str,
    parquet_path: Path,
    limit_rows: int,
    scope: frozenset[str] | None,
    workers: int,
    stage_dir: Path,
) -> None:
    output_dir = stage_dir / kind
    shutil.rmtree(output_dir, ignore_errors=True)
    output_dir.mkdir(parents=True)

    tasks = plan_tasks(parquet_path, limit_rows)
    total_rows = 0

    with ProcessPoolExecutor(max_workers=max(1, min(workers, len(tasks)))) as executor:
        futures = [
            executor.submit(
                derive_chunk,
                kind,
                str(parquet_path),
                row_group,
                max_rows,
                scope,
                str(output_dir / f"{row_group:06d}.parquet"),
            )
            for row_group, max_rows in tasks
        ]
        for done, future in enumerate(as_completed(futures), start=1):
            total_rows += future.result()
            if done % 50 == 0 or done == len(futures):
                log(f"{kind}: {done}/{len(futures)} bloco(s), {total_rows} linha(s)")


def derive_chunk(
    kind: str,
    parquet_path: str,
    row_group: int,
    max_rows: int | None,
    scope: frozenset[str] | None,
    output_path: str,
) -> int:
    import pyarrow as pa
    import pyarrow.parquet as pq

    columns = ESTABLISHMENT_COLUMNS if kind == "ete" else PARTNER_COLUMNS
    table = pq.ParquetFile(parquet_path).read_row_group(row_group, columns=list(columns))
    if max_rows is not None:
        table = table.slice(0, max_rows)
    values = [table.column(name).to_pylist() for name in columns]
    output: tuple[list, list, list, list] = ([], [], [], [])

    if kind == "ete":
        for row in zip(*values):
            cnpj_basico = row[0]
            if not cnpj_basico:
                continue
            for tipo, chave, rotulo in establishment_entities(*row[1:]):
                output[0].append(cnpj_basico)
                output[1].append(tipo)
                output[2].append(chave)
                output[3].append(rotulo)
        names = ("cnpj_basico", "tipo", "chave", "rotulo")
    else:
        for cnpj_basico, identifier, name, document, qualification in zip(*values):
            if not cnpj_basico or (scope is not None and cnpj_basico not in scope):
                continue
            key = partner_key(identifier, document, name)
            if not key:
                continue
            output[0].append(cnpj_basico)
            output[1].append(key)
            output[2].append(" ".join(str(name or "").split()) or None)
            output[3].append(qualification)
        names = ("cnpj_basico", "chave", "rotulo", "detalhe")

    pq.write_table(
        pa.table({name: pa.array(column, pa.string()) for name, column in zip(names, output)}),
        output_path,
        compression="zstd",
    )
    return len(output[0])


def duckdb_memory_limit() -> str | None:
    try:
        total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (AttributeError, OSError, ValueError):
        return None
    return f"{max(1, int(total * DUCKDB_MEMORY_FRACTION / 1024**3))}GB"


def duckdb_connection(stage_dir: Path):
    import duckdb

    # O DuckDB faz as agregacoes em paralelo e grava em disco o que nao cabe
    # na memoria; o SQLite so recebe o resultado ja ordenado.
    connection = duckdb.connect()
    connection.execute(f"SET threads = {CPU_COUNT}")
    connection.execute("SET preserve_insertion_order = false")
    connection.execute(f"SET temp_directory = {sql_string(stage_dir / 'duckdb-temp')}")
    memory_limit = duckdb_memory_limit()
    if memory_limit:
        connection.execute(f"SET memory_limit = {sql_string(memory_limit)}")
    return connection


def stage_files(stage_dir: Path) -> dict[str, str]:
    return {
        "ete": sql_string(stage_dir / "ete" / "*.parquet"),
        "socio": sql_string(stage_dir / "socio" / "*.parquet"),
        "ete_por_empresa": sql_string(stage_dir / "ete_por_empresa.parquet"),
        "socio_por_empresa": sql_string(stage_dir / "socio_por_empresa.parquet"),
        "entidade": sql_string(stage_dir / "entidade.parquet"),
    }


def copy_query_to_sqlite(duck, connection: sqlite3.Connection, table: str, query: str) -> None:
    result = duck.execute(query)
    to_reader = getattr(result, "to_arrow_reader", None) or result.fetch_record_batch
    for batch in to_reader(INSERT_BATCH_SIZE):
        columns = [column.to_pylist() for column in batch.columns]
        placeholders = ", ".join("?" for _ in columns)
        connection.executemany(f"INSERT INTO main.{table} VALUES ({placeholders})", zip(*columns))


def create_entity_table(connection: sqlite3.Connection, stage_dir: Path) -> None:
    files = stage_files(stage_dir)

    with closing(duckdb_connection(stage_dir)) as duck:
        duck.execute(
            f"""
            COPY (
                SELECT tipo, chave, cnpj_basico, count(*) AS ocorrencias, min(rotulo) AS rotulo
                FROM read_parquet({files["ete"]})
                GROUP BY tipo, chave, cnpj_basico
            ) TO {files["ete_por_empresa"]} (FORMAT parquet, COMPRESSION zstd)
            """
        )
        duck.execute(
            f"""
            COPY (
                SELECT
                    chave,
                    cnpj_basico,
                    count(*) AS ocorrencias,
                    min(rotulo) AS rotulo,
                    min(detalhe) AS detalhe
                FROM read_parquet({files["socio"]})
                GROUP BY chave, cnpj_basico
            ) TO {files["socio_por_empresa"]} (FORMAT parquet, COMPRESSION zstd)
            """
        )
        # Endereco/telefone/email so viram entidade quando aparecem em mais de
        # uma empresa (CNPJ basico). Hubs acima do corte ficam na tabela, com a
        # contagem real; o corte e aplicado so na expansao da consulta.
        duck.execute(
            f"""
            COPY (
                SELECT
                    row_number() OVER (ORDER BY tipo, chave) AS id,
                    tipo,
                    chave,
                    rotulo,
                    ocorrencias,
                    company_count
                FROM (
                    SELECT
                        tipo,
                        chave,
                        min(rotulo) AS rotulo,
                        sum(ocorrencias)::BIGINT AS ocorrencias,
                        count(*) AS company_count
                    FROM read_parquet({files["ete_por_empresa"]})
                    GROUP BY tipo, chave
                    HAVING count(*) > 1
                    UNION ALL
                    SELECT
                        '{ENTITY_PARTNER}' AS tipo,
                        chave,
                        min(rotulo),
                        sum(ocorrencias)::BIGINT,
                        count(*)
                    FROM read_parquet({files["socio_por_empresa"]})
                    GROUP BY chave
                )
            ) TO {files["entidade"]} (FORMAT parquet, COMPRESSION zstd)
            """
        )

        connection.execute("DROP TABLE IF EXISTS main.vinculo")
        connection.execute("DROP TABLE IF EXISTS main.entidade")
        connection.execute(
            """
            CREATE TABLE main.entidade (
                id INTEGER PRIMARY KEY,
                tipo TEXT NOT NULL,
                chave TEXT NOT NULL,
                rotulo TEXT,
                ocorrencias INTEGER NOT NULL,
                company_count INTEGER NOT NULL
            )
            """
        )
        copy_query_to_sqlite(
            duck,
            connection,
            "entidade",
            f"""
            SELECT id, tipo, chave, rotulo, ocorrencias, company_count
            FROM read_parquet({files["entidade"]})
            ORDER BY id
            """,
        )

    connection.execute(
        "CREATE UNIQUE INDEX main.ix_entidade_tipo_chave ON entidade(tipo, chave)"
    )
    connection.commit()
    print_count(connection, "entidade")


def create_link_table(connection: sqlite3.Connection, stage_dir: Path) -> None:
    files = stage_files(stage_dir)
    connection.execute("DROP TABLE IF EXISTS main.vinculo")
    connection.execute(
        """
        CREATE TABLE main.vinculo (
            entidade_id INTEGER NOT NULL,
            cnpj_basico TEXT NOT NULL,
            ocorrencias INTEGER NOT NULL,
            detalhe TEXT,
            PRIMARY KEY (entidade_id, cnpj_basico)
        ) WITHOUT ROWID
        """
    )

    # Inserir na ordem da chave primaria evita reorganizar a arvore B do SQLite;
    # o indice secundario so e criado depois da carga.
    with closing(duckdb_connection(stage_dir)) as duck:
        copy_query_to_sqlite(
            duck,
            connection,
            "vinculo",
            f"""
            SELECT e.id AS entidade_id, p.cnpj_basico, p.ocorrencias, NULL::VARCHAR AS detalhe
            FROM read_parquet({files["ete_por_empresa"]}) AS p
            JOIN read_parquet({files["entidade"]}) AS e
                ON e.tipo = p.tipo
               AND e.chave = p.chave
            UNION ALL
            SELECT e.id, p.cnpj_basico, p.ocorrencias, p.detalhe
            FROM read_parquet({files["socio_por_empresa"]}) AS p
            JOIN read_parquet({files["entidade"]}) AS e
                ON e.tipo = '{ENTITY_PARTNER}'
               AND e.chave = p.chave
            ORDER BY entidade_id, cnpj_basico
            """,
        )

    connection.execute(
        "CREATE INDEX main.ix_vinculo_cnpj ON vinculo(cnpj_basico, entidade_id)"
    )
    connection.commit()
    print_count(connection, "vinculo")


def cleanup(connection: sqlite3.Connection, stage_dir: Path) -> None:
    shutil.rmtree(stage_dir, ignore_errors=True)
    connection.execute("ANALYZE main")
    connection.execute("PRAGMA optimize")
    connection.commit()


def run_step(label: str, function) -> None:
    start = time.time()
    log(f"INICIO - {label}")
    function()
    log(f"FIM - {label} ({format_elapsed(time.time() - start)})")


def print_count(connection: sqlite3.Connection, table: str) -> None:
    count = connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
    log(f"{table}: {count} linha(s).")


if __name__ == "__main__":
    main()
