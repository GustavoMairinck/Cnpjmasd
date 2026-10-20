from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.services.common import (  # noqa: E402
    CPU_COUNT,
    DEFAULT_ASSETS_DIR,
    DEFAULT_PARQUET_DIR,
    normalize_snapshot,
    partial_path,
    snapshot_folder,
    snapshot_from_folder,
    sql_string,
)


# A Receita publica os CSVs em Latin-1. O DuckDB decodifica Latin-1 em
# streaming; o scan_csv do Polars so aceita utf8/utf8-lossy e trocava
# os acentos por U+FFFD.
CSV_ENCODING = "latin-1"
IGNORED_SUFFIXES = (".part", ".partial", ".zip")
REJECT_SAMPLE_SIZE = 20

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


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    converted = convert_all(
        DEFAULT_ASSETS_DIR,
        DEFAULT_PARQUET_DIR,
        snapshot=args.snapshot,
        force=args.force,
    )
    print(f"Conversao finalizada: {len(converted)} parquet(s).")


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Converte os CSVs extraidos da Receita para Parquet."
    )
    parser.add_argument("--snapshot", help="Converte apenas a competencia AAAA-MM.")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Reconverte mesmo quando o parquet ja esta atualizado.",
    )
    return parser.parse_args(argv)


def convert_all(
    assets_dir: Path,
    parquet_dir: Path,
    snapshot: str | None = None,
    force: bool = False,
) -> list[Path]:
    groups = find_csv_groups(assets_dir)
    if snapshot is not None:
        wanted = normalize_snapshot(snapshot)
        groups = [group for group in groups if group[1] == wanted]

    if not groups:
        raise RuntimeError("Nenhum CSV da Receita foi encontrado para converter.")

    return [
        convert_dataset(dataset, group_snapshot, files, parquet_dir, force=force)
        for dataset, group_snapshot, files in groups
    ]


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
            csv_files = sorted(
                file
                for file in snapshot_dir.iterdir()
                if file.is_file() and not file.name.lower().endswith(IGNORED_SUFFIXES)
            )

            if csv_files:
                groups.append((dataset, snapshot, csv_files))

    return groups


def convert_dataset(
    dataset: str,
    snapshot: str,
    files: list[Path],
    parquet_dir: Path = DEFAULT_PARQUET_DIR,
    force: bool = False,
) -> Path:
    import duckdb

    output_dir = parquet_dir / dataset / snapshot_folder(snapshot)
    output_dir.mkdir(parents=True, exist_ok=True)
    parquet_file = output_dir / f"{dataset}.parquet"

    if not force and is_up_to_date(parquet_file, files):
        print(f"SKIP {dataset} {snapshot}: parquet ja atualizado")
        return parquet_file

    print(f"PAR {dataset} {snapshot} ({len(files)} arquivo(s))")

    columns = ", ".join(
        f"{sql_string(column)}: 'VARCHAR'" for column in DATASET_COLUMNS[dataset]
    )
    sources = ", ".join(sql_string(file) for file in files)
    temp = partial_path(parquet_file)
    temp.unlink(missing_ok=True)

    with duckdb.connect() as connection:
        connection.execute(f"SET threads = {CPU_COUNT}")
        connection.execute("SET preserve_insertion_order = false")
        connection.execute(f"SET temp_directory = {sql_string(parquet_dir / '.duckdb-temp')}")
        connection.execute(
            f"""
            COPY (
                SELECT *
                FROM read_csv(
                    [{sources}],
                    delim = ';',
                    quote = '"',
                    escape = '"',
                    header = false,
                    encoding = {sql_string(CSV_ENCODING)},
                    auto_detect = false,
                    strict_mode = false,
                    store_rejects = true,
                    columns = {{{columns}}}
                )
            ) TO {sql_string(temp)} (FORMAT parquet, COMPRESSION zstd)
            """
        )
        rejects = collect_rejects(connection)

    rejects_file(parquet_file).write_text(json.dumps(rejects, ensure_ascii=False, indent=2))
    if rejects["rejeitadas"]:
        print(f"AVISO {dataset} {snapshot}: {rejects['rejeitadas']} linha(s) rejeitada(s)")
    temp.replace(parquet_file)
    return parquet_file


def rejects_file(parquet_file: Path) -> Path:
    return parquet_file.with_name(parquet_file.stem + ".rejects.json")


def collect_rejects(connection) -> dict:
    # Linhas com colunas faltando vao para reject_errors em vez de abortar a
    # conversao. Com strict_mode = false, colunas a mais sao truncadas pelo
    # DuckDB sem registro; aspas soltas dentro do texto sao aceitas.
    rows = connection.execute(
        """
        SELECT DISTINCT s.file_path, e.line, e.error_type, e.csv_line
        FROM reject_errors AS e
        JOIN reject_scans AS s USING (scan_id, file_id)
        ORDER BY s.file_path, e.line
        """
    ).fetchall()
    by_type: dict[str, int] = {}
    for _, _, error_type, _ in rows:
        by_type[str(error_type)] = by_type.get(str(error_type), 0) + 1
    return {
        "rejeitadas": len(rows),
        "por_tipo": by_type,
        "exemplos": [
            {"arquivo": Path(path).name, "linha": line, "erro": str(error_type), "conteudo": content}
            for path, line, error_type, content in rows[:REJECT_SAMPLE_SIZE]
        ],
    }


def is_up_to_date(parquet_file: Path, sources: list[Path]) -> bool:
    if not parquet_file.exists() or not rejects_file(parquet_file).exists():
        return False
    newest_source = max(source.stat().st_mtime for source in sources)
    return parquet_file.stat().st_mtime >= newest_source


def dataset_from_name(name: str) -> str | None:
    normalized = name.upper()
    for dataset, markers in DATASET_PATTERNS:
        if any(marker in normalized for marker in markers):
            return dataset
    return None


if __name__ == "__main__":
    main()
