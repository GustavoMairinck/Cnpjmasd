from __future__ import annotations

import argparse
import os
import re
import sqlite3
import string
import sys
import time
import unicodedata
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


DATABASE = PROJECT_ROOT / "app" / "database" / "cnpj-base.db"
MAX_SHARED_COMPANIES = 1_000
SQLITE_CACHE_MB = 4096
SQLITE_MMAP_SIZE = 4 * 1024 * 1024 * 1024
CPU_COUNT = max(1, os.cpu_count() or 1)
REPORT_RELATED_LIMIT = 30
REPORT_EVIDENCE_LIMIT = 60

GENERATED_TABLES = (
    "company_entity_links",
    "relationship_entity_stats",
    "relationship_edges",
    "company_relationship_scores",
    "ligacao",
    "link_ete",
    "relationship_target_stats",
)
INTERMEDIATE_TABLES = (
    "tmp_scope_establishments",
    "tmp_scope_companies",
    "tmp_matrizes",
    "tmp_ligacao1",
    "tmp_ete_endereco",
    "tmp_ete_telefone",
    "tmp_ete_email",
    "tmp_ete_shared",
    "tmp_relationship_ete",
    "tmp_shared_ete_entities",
    "ete_endereco",
    "ete_telefone",
    "ete_email",
)
STEP_ORDER = (
    "source-indexes",
    "scope",
    "matrizes",
    "ligacao",
    "link-ete",
    "target-stats",
    "cleanup",
)
STEP_LABELS = {
    "source-indexes": "Garantindo indices de fonte",
    "scope": "Criando escopo de teste",
    "matrizes": "Criando matrizes",
    "ligacao": "Criando ligacao socio/matriz-filial",
    "link-ete": "Criando link_ete compartilhado",
    "target-stats": "Gerando estatisticas por alvo",
    "cleanup": "Limpando intermediarias",
}
STEP_GENERATED_TABLES = {
    "ligacao": ("ligacao",),
    "link-ete": ("link_ete",),
    "target-stats": ("relationship_target_stats",),
}
START_AT_ALIASES = {
    "inicio": "source-indexes",
    "comeco": "source-indexes",
    "indices": "source-indexes",
    "source-indexes": "source-indexes",
    "scope": "scope",
    "escopo": "scope",
    "matrizes": "matrizes",
    "matriz": "matrizes",
    "matrix": "matrizes",
    "ligacao": "ligacao",
    "ligacao-socio-matriz-filial": "ligacao",
    "link-ete": "link-ete",
    "ete": "link-ete",
    "criando-link-ete-compartilhado": "link-ete",
    "target-stats": "target-stats",
    "estatisticas": "target-stats",
    "estatisticas-por-alvo": "target-stats",
    "cleanup": "cleanup",
    "limpeza": "cleanup",
}

ADDRESS_ABBREVIATIONS = {
    key: value
    for key, value in (
        item.strip().split("=", 1)
        for item in """
    A=AREA;AC=ACESSO;AD=ADRO;AE=AREA ESPECIAL;AL=ALAMEDA;AR=AREA
    AV=AVENIDA;AVEN=AVENIDA;BC=BECO;BL=BLOCO;CAL=CALCADA;CAM=CAMINHO
    CH=CHACARA;CJ=CONJUNTO;CND=CONDOMINIO;CON=CONDOMINIO;DT=DISTRITO
    EST=ESTRADA;FAZ=FAZENDA;JD=JARDIM;LAD=LADEIRA;LG=LARGO;LOT=LOTEAMENTO
    PC=PRACA;PCA=PRACA;PQ=PARQUE;PR=PRAIA;Q=QUADRA;QD=QUADRA;R=RUA
    RDV=RODOVIA;ROD=RODOVIA;ST=SETOR;TR=TRAVESSA;TV=TRAVESSA;V=VIA;VL=VILA
    ALM=ALMIRANTE;AND=ANDAR;AP=APARTAMENTO;APART=APARTAMENTO
    APT=APARTAMENTO;APTO=APARTAMENTO;BRIG=BRIGADEIRO;CAP=CAPITAO
    CASA=;CS=;CEL=CORONEL;CMTE=COMANDANTE;CONJ=CONJUNTO;DA=;DAS=;DE=
    DEP=DEPUTADO;DO=;DOS=;DR=DOUTOR;ED=EDIFICIO;EDF=EDIFICIO
    ENG=ENGENHEIRO;ETR=ESTRADA;FDS=FUNDOS;FR=FREI;GAL=GENERAL;GEN=GENERAL
    LJ=LOJA;LT=LOTE;MAL=MARECHAL;MIN=MINISTRO;MJ=MAJOR;MONS=MONSENHOR
    OTRS=;OUTROS=;PE=PADRE;POV=POVOADO;PRAC=PRACA;PRC=PRACA
    PRES=PRESIDENTE;PROF=PROFESSOR;PROFA=PROFESSORA;QDA=QUADRA;QDRA=QUADRA
    SEN=SENADOR;SL=SALA;SN=;STA=SANTA;STO=SANTO;TEN=TENENTE
    """.replace("\n", ";").split(";")
        if item.strip()
    )
}
REPEATED_PHONE_ENDINGS = {str(number) * 7 for number in range(10)}


def main() -> None:
    configure_terminal()
    args = parse_args()
    start = time.time()

    with connect_database(DATABASE) as connection:
        configure_database(connection)
        register_sql_functions(connection)

        if args.cnpj:
            print_cnpj_report(connection, normalize_cnpj_query(args.cnpj))
            return

        limited = args.limit_rows > 0
        log("Iniciando geracao das tabelas de relacionamento no modelo RedeCNPJ.")
        log(f"Banco: {DATABASE}")
        log(f"limit_rows: {args.limit_rows or 'sem limite'}")
        log(f"corte de hub ETE: {MAX_SHARED_COMPANIES} empresa(s)")

        validate_source_tables(connection)
        start_at = args.start_at

        if start_at == "source-indexes":
            run_step(STEP_LABELS["source-indexes"], ensure_source_indexes, connection)
            drop_generated_tables(connection)
            first_step = "scope"
        else:
            log(f"Retomando a partir de: {STEP_LABELS[start_at]}")
            if start_at in ("scope", "matrizes", "ligacao"):
                ensure_source_indexes(connection)
            validate_resume_prerequisites(connection, start_at)
            drop_generated_tables_from(connection, start_at)
            prepare_resume_prerequisites(connection, start_at, args.limit_rows, limited)
            first_step = start_at

        steps = {
            "scope": (create_scope_tables, (connection, args.limit_rows)),
            "matrizes": (create_matrix_table, (connection, limited)),
            "ligacao": (create_ligacao_table, (connection, limited)),
            "link-ete": (create_link_ete_table, (connection, limited)),
            "target-stats": (create_target_stats, (connection,)),
            "cleanup": (drop_intermediate_tables, (connection,)),
        }
        for step in STEP_ORDER[STEP_ORDER.index(first_step) :]:
            if step == "source-indexes":
                continue
            function, function_args = steps[step]
            run_step(STEP_LABELS[step], function, *function_args)

        connection.execute("PRAGMA optimize")
        connection.commit()

    log(f"Geracao finalizada em {format_elapsed(time.time() - start)}.")


def configure_terminal() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Gera tabelas de ligacao para analise relacional por CNPJ. "
            "A consulta por CNPJ calcula o subgrafo sob demanda."
        )
    )
    parser.add_argument(
        "--limit-rows",
        type=int,
        default=0,
        help="Processa apenas os primeiros estabelecimentos, util para teste.",
    )
    parser.add_argument(
        "--cnpj",
        help="Consulta um CNPJ basico ou completo usando as tabelas ja geradas.",
    )
    parser.add_argument(
        "--start-at",
        type=parse_start_at,
        default="source-indexes",
        metavar="ETAPA",
        help=(
            "Retoma a geracao a partir de uma etapa. Valores comuns: "
            "source-indexes, scope, matrizes, ligacao, link_ete, "
            "target-stats, cleanup."
        ),
    )
    return parser.parse_args()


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

    allowed = ", ".join(STEP_ORDER)
    raise argparse.ArgumentTypeError(
        f"etapa invalida: {value!r}. Use uma destas: {allowed}."
    )


def connect_database(database: Path) -> sqlite3.Connection:
    if not database.exists():
        raise FileNotFoundError(f"Banco SQLite nao encontrado: {database}")

    connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    return connection


def configure_database(connection: sqlite3.Connection) -> None:
    connection.execute("PRAGMA foreign_keys = OFF")
    connection.execute("PRAGMA journal_mode = OFF")
    connection.execute("PRAGMA synchronous = OFF")
    connection.execute("PRAGMA temp_store = FILE")
    connection.execute(f"PRAGMA cache_size = -{SQLITE_CACHE_MB * 1024}")
    connection.execute(f"PRAGMA mmap_size = {SQLITE_MMAP_SIZE}")
    connection.execute(f"PRAGMA threads = {CPU_COUNT}")
    connection.execute("PRAGMA locking_mode = EXCLUSIVE")
    connection.execute("PRAGMA busy_timeout = 60000")


def validate_source_tables(connection: sqlite3.Connection) -> None:
    required = {
        "empresas",
        "estabelecimentos",
        "socios",
        "municipios",
        "paises",
        "qualificacoes",
    }
    existing = {
        row["name"]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }
    missing = sorted(required - existing)

    if missing:
        raise RuntimeError(
            "Tabelas base ausentes: "
            f"{', '.join(missing)}. Execute a carga dos parquets antes."
        )


def table_exists(connection: sqlite3.Connection, table: str) -> bool:
    row = connection.execute(
        """
        SELECT 1
        FROM sqlite_master
        WHERE type = 'table'
          AND name = ?
        LIMIT 1
        """,
        (table,),
    ).fetchone()
    return row is not None


def index_exists(connection: sqlite3.Connection, index_name: str) -> bool:
    row = connection.execute(
        """
        SELECT 1
        FROM sqlite_master
        WHERE type = 'index'
          AND name = ?
        LIMIT 1
        """,
        (index_name,),
    ).fetchone()
    return row is not None


def ensure_source_indexes(connection: sqlite3.Connection) -> None:
    if index_exists(connection, "idx_socios_cnpj_basico"):
        log("Indice idx_socios_cnpj_basico ja existe.")
        return

    log("Criando indice persistente idx_socios_cnpj_basico em socios(cnpj_basico).")
    connection.execute(
        """
        CREATE INDEX idx_socios_cnpj_basico
        ON socios(cnpj_basico)
        """
    )
    connection.commit()


def drop_generated_tables(connection: sqlite3.Connection) -> None:
    for table in GENERATED_TABLES:
        connection.execute(f"DROP TABLE IF EXISTS {table}")
    drop_intermediate_tables(connection)
    connection.commit()
    log("Tabelas relacionais antigas removidas.")


def drop_generated_tables_from(connection: sqlite3.Connection, start_at: str) -> None:
    if start_at == "cleanup":
        return

    if start_at in ("source-indexes", "scope"):
        tables = list(GENERATED_TABLES)
    else:
        start_index = STEP_ORDER.index(start_at)
        tables = [
            table
            for step in STEP_ORDER[start_index:]
            for table in STEP_GENERATED_TABLES.get(step, ())
        ]

    for table in dict.fromkeys(tables):
        connection.execute(f"DROP TABLE IF EXISTS {table}")
    drop_intermediate_tables(connection)
    connection.commit()

    if tables:
        log("Tabelas removidas para retomada: " + ", ".join(dict.fromkeys(tables)))
    else:
        log("Nenhuma tabela relacional precisou ser removida para retomada.")


def validate_resume_prerequisites(connection: sqlite3.Connection, start_at: str) -> None:
    required: list[str] = []
    if start_at in ("link-ete", "target-stats"):
        required.append("ligacao")
    if start_at == "target-stats":
        required.append("link_ete")

    missing = [table for table in required if not table_exists(connection, table)]
    if missing:
        raise RuntimeError(
            "Nao da para retomar em "
            f"{STEP_LABELS[start_at]!r}: faltam as tabela(s) "
            f"{', '.join(missing)}. Escolha uma etapa anterior com --start-at."
        )


def prepare_resume_prerequisites(
    connection: sqlite3.Connection,
    start_at: str,
    limit_rows: int,
    limited: bool,
) -> None:
    if limited and start_at in ("matrizes", "ligacao", "link-ete"):
        run_step(
            "Preparando escopo temporario da retomada",
            create_scope_tables,
            connection,
            limit_rows,
        )

    if start_at == "ligacao":
        run_step(
            "Preparando matrizes temporarias da retomada",
            create_matrix_table,
            connection,
            limited,
        )


def drop_intermediate_tables(connection: sqlite3.Connection) -> None:
    for table in INTERMEDIATE_TABLES:
        connection.execute(f"DROP TABLE IF EXISTS {table}")
        connection.execute(f"DROP TABLE IF EXISTS temp.{table}")
    connection.commit()


def create_scope_tables(connection: sqlite3.Connection, limit_rows: int) -> None:
    if limit_rows <= 0:
        log("Escopo completo: nenhuma tabela temporaria de limite foi criada.")
        return

    connection.execute(
        """
        CREATE TEMP TABLE tmp_scope_establishments AS
        SELECT
            rowid AS source_rowid,
            cnpj_basico,
            cnpj_ordem,
            cnpj_dv,
            cnpj_basico || cnpj_ordem || cnpj_dv AS cnpj
        FROM estabelecimentos
        ORDER BY rowid
        LIMIT ?
        """,
        (limit_rows,),
    )
    connection.execute(
        """
        CREATE INDEX idx_tmp_scope_establishments_rowid
        ON tmp_scope_establishments(source_rowid)
        """
    )
    connection.execute(
        """
        CREATE INDEX idx_tmp_scope_establishments_cnpj_basico
        ON tmp_scope_establishments(cnpj_basico)
        """
    )
    connection.execute(
        """
        CREATE TEMP TABLE tmp_scope_companies AS
        SELECT DISTINCT cnpj_basico
        FROM tmp_scope_establishments
        """
    )
    connection.execute(
        """
        CREATE UNIQUE INDEX idx_tmp_scope_companies_cnpj_basico
        ON tmp_scope_companies(cnpj_basico)
        """
    )
    connection.commit()
    print_count(connection, "tmp_scope_establishments")
    print_count(connection, "tmp_scope_companies")


def create_matrix_table(connection: sqlite3.Connection, limited: bool) -> None:
    if limited:
        connection.execute(
            """
            CREATE TEMP TABLE tmp_matrizes AS
            SELECT
                cnpj_basico,
                cnpj
            FROM (
                SELECT
                    scope.cnpj_basico AS cnpj_basico,
                    (
                        SELECT e.cnpj_basico || e.cnpj_ordem || e.cnpj_dv
                        FROM estabelecimentos AS e
                        WHERE e.cnpj_basico = scope.cnpj_basico
                          AND e.identificador_matriz_filial = '1'
                        LIMIT 1
                    ) AS cnpj
                FROM tmp_scope_companies AS scope
            )
            WHERE cnpj IS NOT NULL
            """
        )
    else:
        connection.execute(
            """
            CREATE TEMP TABLE tmp_matrizes AS
            SELECT
                e.cnpj_basico,
                e.cnpj_basico || e.cnpj_ordem || e.cnpj_dv AS cnpj
            FROM estabelecimentos AS e
            WHERE e.identificador_matriz_filial = '1'
            """
        )

    connection.execute(
        """
        CREATE UNIQUE INDEX idx_tmp_matrizes_cnpj_basico
        ON tmp_matrizes(cnpj_basico)
        """
    )
    connection.commit()
    print_count(connection, "tmp_matrizes")


def create_ligacao_table(connection: sqlite3.Connection, limited: bool) -> None:
    connection.execute(
        """
        CREATE TEMP TABLE tmp_ligacao1 (
            id1 TEXT NOT NULL,
            id2 TEXT NOT NULL,
            descricao TEXT,
            comentario TEXT NOT NULL
        )
        """
    )
    connection.commit()

    insert_partner_links(connection, limited)
    insert_branch_links(connection, limited)

    connection.execute(
        """
        CREATE TABLE ligacao AS
        SELECT
            id1,
            id2,
            coalesce(descricao, '') AS descricao,
            comentario
        FROM tmp_ligacao1
        WHERE id1 <> ''
          AND id2 <> ''
          AND id1 <> id2
        GROUP BY id1, id2, descricao, comentario
        """
    )
    connection.execute("CREATE INDEX idx_ligacao_origem ON ligacao(id1)")
    connection.execute("CREATE INDEX idx_ligacao_destino ON ligacao(id2)")
    connection.execute("CREATE INDEX idx_ligacao_comentario ON ligacao(comentario)")
    connection.commit()
    print_count(connection, "ligacao")


def insert_partner_links(connection: sqlite3.Connection, limited: bool) -> None:
    if limited:
        source = """
            tmp_matrizes AS m
            CROSS JOIN socios AS s INDEXED BY idx_socios_cnpj_basico
        """
        limited_join_condition = "AND s.cnpj_basico = m.cnpj_basico"
    else:
        source = """
            socios AS s NOT INDEXED
            JOIN tmp_matrizes AS m
                ON m.cnpj_basico = s.cnpj_basico
        """
        limited_join_condition = ""

    connection.execute(
        f"""
        INSERT INTO tmp_ligacao1 (id1, id2, descricao, comentario)
        SELECT
            partner_id(
                s.identificador_socio,
                s.cnpj_cpf_socio,
                s.nome_socio_razao_social
            ) AS id1,
            'PJ_' || m.cnpj AS id2,
            coalesce(q.descricao, s.qualificacao_socio, 'socio') AS descricao,
            'socios' AS comentario
        FROM {source}
        LEFT JOIN qualificacoes AS q
            ON q.codigo = s.qualificacao_socio
        WHERE trim(coalesce(s.cnpj_basico, '')) <> ''
          {limited_join_condition}
          AND (
              trim(coalesce(s.nome_socio_razao_social, '')) <> ''
              OR length(clean_document(s.cnpj_cpf_socio)) = 14
          )
          AND partner_id(
              s.identificador_socio,
              s.cnpj_cpf_socio,
              s.nome_socio_razao_social
          ) <> ''
        """
    )
    connection.commit()
    print_count(connection, "tmp_ligacao1")


def insert_branch_links(connection: sqlite3.Connection, limited: bool) -> None:
    if limited:
        source = """
            tmp_scope_establishments AS scope
            JOIN estabelecimentos AS f
                ON f.rowid = scope.source_rowid
        """
    else:
        source = "estabelecimentos AS f"

    connection.execute(
        f"""
        INSERT INTO tmp_ligacao1 (id1, id2, descricao, comentario)
        SELECT
            'PJ_' || f.cnpj_basico || f.cnpj_ordem || f.cnpj_dv AS id1,
            'PJ_' || m.cnpj AS id2,
            'filial' AS descricao,
            'estabelecimentos' AS comentario
        FROM {source}
        JOIN tmp_matrizes AS m
            ON m.cnpj_basico = f.cnpj_basico
        WHERE f.identificador_matriz_filial <> '1'
          AND f.cnpj_basico || f.cnpj_ordem || f.cnpj_dv <> m.cnpj
        """
    )
    connection.commit()
    print_count(connection, "tmp_ligacao1")


def create_link_ete_table(connection: sqlite3.Connection, limited: bool) -> None:
    connection.execute(
        """
        CREATE TABLE link_ete (
            id1 TEXT NOT NULL,
            id2 TEXT NOT NULL,
            descricao TEXT NOT NULL,
            valor INTEGER NOT NULL
        )
        """
    )
    connection.commit()

    create_address_links(connection, limited)
    create_phone_links(connection, limited)
    create_email_links(connection, limited)

    connection.execute("CREATE INDEX ix_link_ete_id1 ON link_ete(id1)")
    connection.execute("CREATE INDEX ix_link_ete_id2 ON link_ete(id2)")
    connection.execute("CREATE INDEX ix_link_ete_descricao_id2 ON link_ete(descricao, id2)")
    connection.commit()
    print_count(connection, "link_ete")


def establishment_source_sql(limited: bool) -> str:
    if not limited:
        return "estabelecimentos AS e"

    return """
        tmp_scope_establishments AS scope
        JOIN estabelecimentos AS e
            ON e.rowid = scope.source_rowid
    """


def create_address_links(connection: sqlite3.Connection, limited: bool) -> None:
    source = establishment_source_sql(limited)
    connection.execute("DROP TABLE IF EXISTS tmp_ete_endereco")
    connection.execute("DROP TABLE IF EXISTS temp.tmp_ete_endereco")
    connection.execute(
        f"""
        CREATE TABLE tmp_ete_endereco AS
        SELECT DISTINCT
            id1,
            cnpj_basico,
            'EN_' || endereco_aux || '-' ||
                normalize_city_or_state(municipio) || '-' ||
                normalize_city_or_state(uf) AS id2,
            'end' AS descricao
        FROM (
            SELECT
                e.cnpj_basico,
                'PJ_' || e.cnpj_basico || e.cnpj_ordem || e.cnpj_dv AS id1,
                normalize_address(
                    coalesce(e.logradouro, '') || ' ' ||
                    coalesce(e.numero, '') || ' ' ||
                    coalesce(e.complemento, '')
                ) AS endereco_aux,
                coalesce(m.descricao, e.nome_cidade_exterior, '') AS municipio,
                CASE
                    WHEN coalesce(e.uf, '') <> 'EX' THEN coalesce(e.uf, '')
                    ELSE coalesce(p.descricao, 'EX')
                END AS uf
            FROM {source}
            LEFT JOIN municipios AS m
                ON m.codigo = e.municipio
            LEFT JOIN paises AS p
                ON p.codigo = e.pais
        )
        WHERE endereco_aux <> ''
        """
    )
    insert_shared_ete(connection, "tmp_ete_endereco", "end")


def create_phone_links(connection: sqlite3.Connection, limited: bool) -> None:
    source = establishment_source_sql(limited)
    connection.execute("DROP TABLE IF EXISTS tmp_ete_telefone")
    connection.execute("DROP TABLE IF EXISTS temp.tmp_ete_telefone")
    connection.execute(
        f"""
        CREATE TABLE tmp_ete_telefone AS
        SELECT DISTINCT id1, cnpj_basico, 'TE_' || telefone AS id2, 'tel' AS descricao
        FROM (
            SELECT
                e.cnpj_basico,
                'PJ_' || e.cnpj_basico || e.cnpj_ordem || e.cnpj_dv AS id1,
                normalize_phone(e.ddd_1, e.telefone_1) AS telefone
            FROM {source}
            UNION ALL
            SELECT
                e.cnpj_basico,
                'PJ_' || e.cnpj_basico || e.cnpj_ordem || e.cnpj_dv AS id1,
                normalize_phone(e.ddd_2, e.telefone_2) AS telefone
            FROM {source}
            UNION ALL
            SELECT
                e.cnpj_basico,
                'PJ_' || e.cnpj_basico || e.cnpj_ordem || e.cnpj_dv AS id1,
                normalize_phone(e.ddd_fax, e.fax) AS telefone
            FROM {source}
        )
        WHERE telefone <> ''
        """
    )
    insert_shared_ete(connection, "tmp_ete_telefone", "tel")


def create_email_links(connection: sqlite3.Connection, limited: bool) -> None:
    source = establishment_source_sql(limited)
    connection.execute("DROP TABLE IF EXISTS tmp_ete_email")
    connection.execute("DROP TABLE IF EXISTS temp.tmp_ete_email")
    connection.execute(
        f"""
        CREATE TABLE tmp_ete_email AS
        SELECT DISTINCT id1, cnpj_basico, 'EM_' || email AS id2, 'email' AS descricao
        FROM (
            SELECT
                e.cnpj_basico,
                'PJ_' || e.cnpj_basico || e.cnpj_ordem || e.cnpj_dv AS id1,
                normalize_email(e.correio_eletronico) AS email
            FROM {source}
        )
        WHERE email <> ''
        """
    )
    insert_shared_ete(connection, "tmp_ete_email", "email")


def insert_shared_ete(
    connection: sqlite3.Connection,
    temp_table: str,
    descricao: str,
) -> None:
    connection.execute(
        f"CREATE INDEX idx_{temp_table}_id2 ON {temp_table}(id2, id1)"
    )
    connection.execute(
        f"CREATE INDEX idx_{temp_table}_id2_cnpj ON {temp_table}(id2, cnpj_basico)"
    )
    connection.execute("DROP TABLE IF EXISTS tmp_ete_shared")
    connection.execute("DROP TABLE IF EXISTS temp.tmp_ete_shared")
    connection.execute(
        f"""
        CREATE TABLE tmp_ete_shared AS
        SELECT
            id2,
            count(*) AS establishment_count,
            count(DISTINCT cnpj_basico) AS company_count
        FROM {temp_table}
        GROUP BY id2
        HAVING count(*) > 1
           AND count(DISTINCT cnpj_basico) <= {MAX_SHARED_COMPANIES}
        """
    )
    connection.execute(
        """
        CREATE UNIQUE INDEX idx_tmp_ete_shared_id2
        ON tmp_ete_shared(id2)
        """
    )
    connection.execute(
        f"""
        INSERT INTO link_ete (id1, id2, descricao, valor)
        SELECT
            ete.id1,
            ete.id2,
            ? AS descricao,
            shared.establishment_count AS valor
        FROM {temp_table} AS ete
        JOIN tmp_ete_shared AS shared
            ON shared.id2 = ete.id2
        GROUP BY ete.id1, ete.id2, shared.establishment_count
        """,
        (descricao,),
    )
    connection.commit()
    print_count(connection, temp_table)
    print_count(connection, "tmp_ete_shared")
    connection.execute(f"DROP TABLE IF EXISTS {temp_table}")
    connection.execute("DROP TABLE IF EXISTS tmp_ete_shared")
    connection.execute("DROP TABLE IF EXISTS temp.tmp_ete_shared")
    connection.commit()


def create_target_stats(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE relationship_target_stats (
            target_type TEXT NOT NULL,
            target_id TEXT NOT NULL,
            descricao TEXT,
            source_table TEXT NOT NULL,
            establishment_count INTEGER NOT NULL,
            company_count INTEGER NOT NULL,
            link_count INTEGER NOT NULL
        )
        """
    )
    connection.execute(
        """
        INSERT INTO relationship_target_stats
        SELECT
            'SOCIO' AS target_type,
            id1 AS target_id,
            min(descricao) AS descricao,
            'ligacao' AS source_table,
            count(DISTINCT id2) AS establishment_count,
            count(DISTINCT substr(id2, 4, 8)) AS company_count,
            count(*) AS link_count
        FROM ligacao
        WHERE comentario = 'socios'
        GROUP BY id1
        """
    )
    connection.execute(
        """
        INSERT INTO relationship_target_stats
        SELECT
            'FILIAL_MATRIZ' AS target_type,
            id2 AS target_id,
            'filial' AS descricao,
            'ligacao' AS source_table,
            count(DISTINCT id1) AS establishment_count,
            count(DISTINCT substr(id1, 4, 8)) AS company_count,
            count(*) AS link_count
        FROM ligacao
        WHERE comentario = 'estabelecimentos'
        GROUP BY id2
        """
    )
    connection.execute(
        """
        INSERT INTO relationship_target_stats
        SELECT
            CASE descricao
                WHEN 'end' THEN 'ENDERECO'
                WHEN 'tel' THEN 'TELEFONE'
                WHEN 'email' THEN 'EMAIL'
                ELSE upper(descricao)
            END AS target_type,
            id2 AS target_id,
            min(descricao) AS descricao,
            'link_ete' AS source_table,
            count(DISTINCT id1) AS establishment_count,
            count(DISTINCT substr(id1, 4, 8)) AS company_count,
            count(*) AS link_count
        FROM link_ete
        GROUP BY descricao, id2
        """
    )
    connection.execute(
        """
        CREATE UNIQUE INDEX idx_relationship_target_stats_target
        ON relationship_target_stats(target_type, target_id)
        """
    )
    connection.execute(
        """
        CREATE INDEX idx_relationship_target_stats_id
        ON relationship_target_stats(target_id)
        """
    )
    connection.commit()
    print_count(connection, "relationship_target_stats")


def require_relationship_tables(connection: sqlite3.Connection) -> None:
    missing = [
        table
        for table in ("ligacao", "link_ete", "relationship_target_stats")
        if not table_exists(connection, table)
    ]
    if missing:
        raise RuntimeError(
            "Tabelas relacionais ausentes: "
            f"{', '.join(missing)}. Rode o script sem --cnpj primeiro."
        )


def print_cnpj_report(
    connection: sqlite3.Connection,
    query: dict[str, str | None],
) -> None:
    require_relationship_tables(connection)
    cnpj_basico = query["cnpj_basico"]
    company = fetch_company(connection, cnpj_basico)

    if company is None:
        raise RuntimeError(f"CNPJ basico nao encontrado: {cnpj_basico}")

    register_metrics = fetch_register_metrics(connection, cnpj_basico)
    link_metrics = fetch_link_metrics(connection, cnpj_basico)
    score = calculate_score(company, register_metrics, link_metrics)
    related_companies = fetch_related_companies(connection, cnpj_basico)
    evidences = fetch_evidences(connection, cnpj_basico)

    print()
    print(f"CNPJ basico: {cnpj_basico}")
    if query.get("cnpj"):
        print(f"CNPJ consultado: {query['cnpj']}")
    print(f"Razao social: {safe_text(company['razao_social'] or 'sem razao social')}")
    print(f"Indice de confianca: {score['confidence_index']:.2f}/100")
    print(f"Classificacao: {score['confidence_label']}")
    print()
    print("Resumo")
    print(f"- estabelecimentos: {register_metrics['establishment_count']}")
    print(f"- estabelecimentos ativos: {register_metrics['active_establishment_count']}")
    print(f"- socios: {link_metrics['socio_count']}")
    print(f"- socios compartilhados: {link_metrics['shared_socio_count']}")
    print(f"- enderecos compartilhados: {link_metrics['shared_address_count']}")
    print(f"- telefones compartilhados: {link_metrics['shared_phone_count']}")
    print(f"- emails compartilhados: {link_metrics['shared_email_count']}")
    print(f"- ligacoes matriz/filial: {link_metrics['branch_link_count']}")
    print(f"- grau relacional: {link_metrics['relationship_degree']}")
    print()

    print(f"Empresas relacionadas top {REPORT_RELATED_LIMIT}")
    if related_companies:
        for row in related_companies:
            print(
                "- "
                f"{row['cnpj_basico']} | "
                f"{safe_text(row['razao_social'] or 'sem razao social')} | "
                f"evidencias={row['evidence_count']} | "
                f"tipos={row['relationship_types']} | "
                f"grupo_max={row['max_company_count']}"
            )
    else:
        print("- nenhuma empresa relacionada encontrada")

    print()
    print(f"Evidencias top {REPORT_EVIDENCE_LIMIT}")
    if evidences:
        for row in evidences:
            print(
                "- "
                f"{row['entity_type']} | "
                f"{safe_text(describe_identifier(row['entity_key']))} | "
                f"empresas={row['company_count']} | "
                f"{safe_text(row['metadata_1'] or '')}"
            )
    else:
        print("- nenhuma evidencia encontrada")


def fetch_company(
    connection: sqlite3.Connection,
    cnpj_basico: str,
) -> sqlite3.Row | None:
    return connection.execute(
        """
        SELECT
            cnpj_basico,
            razao_social,
            natureza_juridica,
            capital_social,
            porte
        FROM empresas
        WHERE cnpj_basico = ?
        """,
        (cnpj_basico,),
    ).fetchone()


def fetch_register_metrics(
    connection: sqlite3.Connection,
    cnpj_basico: str,
) -> dict[str, int | str | None]:
    row = connection.execute(
        """
        SELECT
            count(*) AS establishment_count,
            sum(CASE WHEN situacao_cadastral = '02' THEN 1 ELSE 0 END)
                AS active_establishment_count,
            min(
                CASE
                    WHEN data_inicio_atividade GLOB
                        '[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]'
                    THEN data_inicio_atividade
                    ELSE NULL
                END
            ) AS earliest_activity_date,
            max(CASE
                WHEN lower(trim(coalesce(correio_eletronico, ''))) LIKE '%@%.%'
                THEN 1 ELSE 0
            END) AS has_email,
            max(CASE
                WHEN length(trim(coalesce(ddd_1, ''))) = 2
                 AND length(trim(coalesce(telefone_1, ''))) >= 8
                THEN 1
                WHEN length(trim(coalesce(ddd_2, ''))) = 2
                 AND length(trim(coalesce(telefone_2, ''))) >= 8
                THEN 1
                ELSE 0
            END) AS has_phone,
            max(CASE
                WHEN trim(coalesce(logradouro, '')) <> ''
                 AND trim(coalesce(numero, '')) <> ''
                 AND trim(coalesce(bairro, '')) <> ''
                 AND trim(coalesce(cep, '')) <> ''
                 AND trim(coalesce(uf, '')) <> ''
                 AND trim(coalesce(municipio, '')) <> ''
                THEN 1 ELSE 0
            END) AS has_address,
            max(CASE
                WHEN trim(coalesce(cnae_fiscal_principal, '')) <> ''
                THEN 1 ELSE 0
            END) AS has_cnae
        FROM estabelecimentos
        WHERE cnpj_basico = ?
        """,
        (cnpj_basico,),
    ).fetchone()
    return dict(row)


def fetch_link_metrics(connection: sqlite3.Connection, cnpj_basico: str) -> dict[str, int]:
    row = connection.execute(
        """
        WITH company_pjs AS (
            SELECT 'PJ_' || cnpj_basico || cnpj_ordem || cnpj_dv AS pj_id
            FROM estabelecimentos
            WHERE cnpj_basico = ?
        ),
        direct_socios AS (
            SELECT DISTINCT l.id1 AS target_id
            FROM company_pjs AS p
            JOIN ligacao AS l ON l.id2 = p.pj_id
            WHERE l.comentario = 'socios'
        ),
        direct_ete AS (
            SELECT DISTINCT
                CASE e.descricao
                    WHEN 'end' THEN 'ENDERECO'
                    WHEN 'tel' THEN 'TELEFONE'
                    WHEN 'email' THEN 'EMAIL'
                    ELSE upper(e.descricao)
                END AS target_type,
                e.id2 AS target_id
            FROM company_pjs AS p
            JOIN link_ete AS e ON e.id1 = p.pj_id
        ),
        direct_targets AS (
            SELECT 'SOCIO' AS target_type, target_id FROM direct_socios
            UNION ALL
            SELECT target_type, target_id FROM direct_ete
        )
        SELECT
            (SELECT count(DISTINCT target_id) FROM direct_socios)
                AS socio_count,
            (
                SELECT count(DISTINCT s.target_id)
                FROM direct_socios AS s
                JOIN relationship_target_stats AS stats
                    ON stats.target_type = 'SOCIO'
                   AND stats.target_id = s.target_id
                WHERE stats.company_count > 1
            ) AS shared_socio_count,
            (
                SELECT count(DISTINCT target_id)
                FROM direct_ete
                WHERE target_type = 'ENDERECO'
            ) AS shared_address_count,
            (
                SELECT count(DISTINCT target_id)
                FROM direct_ete
                WHERE target_type = 'TELEFONE'
            ) AS shared_phone_count,
            (
                SELECT count(DISTINCT target_id)
                FROM direct_ete
                WHERE target_type = 'EMAIL'
            ) AS shared_email_count,
            (
                SELECT coalesce(max(stats.company_count), 0)
                FROM direct_socios AS s
                JOIN relationship_target_stats AS stats
                    ON stats.target_type = 'SOCIO'
                   AND stats.target_id = s.target_id
            ) AS max_socio_company_count,
            (
                SELECT coalesce(max(stats.company_count), 0)
                FROM direct_ete AS e
                JOIN relationship_target_stats AS stats
                    ON stats.target_type = e.target_type
                   AND stats.target_id = e.target_id
                WHERE e.target_type = 'ENDERECO'
            ) AS max_address_company_count,
            (
                SELECT coalesce(max(stats.company_count), 0)
                FROM direct_ete AS e
                JOIN relationship_target_stats AS stats
                    ON stats.target_type = e.target_type
                   AND stats.target_id = e.target_id
                WHERE e.target_type = 'TELEFONE'
            ) AS max_phone_company_count,
            (
                SELECT coalesce(max(stats.company_count), 0)
                FROM direct_ete AS e
                JOIN relationship_target_stats AS stats
                    ON stats.target_type = e.target_type
                   AND stats.target_id = e.target_id
                WHERE e.target_type = 'EMAIL'
            ) AS max_email_company_count,
            (
                SELECT coalesce(sum(
                    CASE
                        WHEN stats.company_count > 1 THEN stats.company_count - 1
                        ELSE 0
                    END
                ), 0)
                FROM direct_targets AS targets
                JOIN relationship_target_stats AS stats
                    ON stats.target_type = targets.target_type
                   AND stats.target_id = targets.target_id
            ) AS relationship_degree,
            (
                SELECT count(*)
                FROM company_pjs AS p
                JOIN ligacao AS l ON (l.id1 = p.pj_id OR l.id2 = p.pj_id)
                WHERE l.comentario = 'estabelecimentos'
            ) AS branch_link_count
        """,
        (cnpj_basico,),
    ).fetchone()

    return {
        key: int(row[key] or 0)
        for key in (
            "socio_count",
            "shared_socio_count",
            "shared_address_count",
            "shared_phone_count",
            "shared_email_count",
            "max_socio_company_count",
            "max_address_company_count",
            "max_phone_company_count",
            "max_email_company_count",
            "relationship_degree",
            "branch_link_count",
        )
    }


def fetch_related_companies(
    connection: sqlite3.Connection,
    cnpj_basico: str,
) -> list[sqlite3.Row]:
    return connection.execute(
        """
        WITH company_pjs AS (
            SELECT 'PJ_' || cnpj_basico || cnpj_ordem || cnpj_dv AS pj_id
            FROM estabelecimentos
            WHERE cnpj_basico = ?
        ),
        origin_targets AS (
            SELECT DISTINCT 'SOCIO' AS target_type, l.id1 AS target_id
            FROM company_pjs AS p
            JOIN ligacao AS l ON l.id2 = p.pj_id
            WHERE l.comentario = 'socios'
            UNION
            SELECT DISTINCT
                CASE e.descricao
                    WHEN 'end' THEN 'ENDERECO'
                    WHEN 'tel' THEN 'TELEFONE'
                    WHEN 'email' THEN 'EMAIL'
                    ELSE upper(e.descricao)
                END AS target_type,
                e.id2 AS target_id
            FROM company_pjs AS p
            JOIN link_ete AS e ON e.id1 = p.pj_id
        ),
        related AS (
            SELECT
                substr(l.id2, 4, 8) AS cnpj_basico,
                targets.target_type,
                targets.target_id
            FROM origin_targets AS targets
            JOIN ligacao AS l ON l.id1 = targets.target_id
            WHERE targets.target_type = 'SOCIO'
              AND l.comentario = 'socios'
              AND substr(l.id2, 4, 8) <> ?
            UNION ALL
            SELECT
                substr(e.id1, 4, 8) AS cnpj_basico,
                targets.target_type,
                targets.target_id
            FROM origin_targets AS targets
            JOIN link_ete AS e ON e.id2 = targets.target_id
            WHERE targets.target_type IN ('ENDERECO', 'TELEFONE', 'EMAIL')
              AND substr(e.id1, 4, 8) <> ?
        )
        SELECT
            related.cnpj_basico,
            empresas.razao_social,
            count(DISTINCT related.target_type || '|' || related.target_id)
                AS evidence_count,
            group_concat(DISTINCT related.target_type) AS relationship_types,
            max(stats.company_count) AS max_company_count
        FROM related
        LEFT JOIN relationship_target_stats AS stats
            ON stats.target_type = related.target_type
           AND stats.target_id = related.target_id
        LEFT JOIN empresas
            ON empresas.cnpj_basico = related.cnpj_basico
        GROUP BY related.cnpj_basico
        ORDER BY evidence_count DESC, max_company_count DESC
        LIMIT ?
        """,
        (cnpj_basico, cnpj_basico, cnpj_basico, REPORT_RELATED_LIMIT),
    ).fetchall()


def fetch_evidences(
    connection: sqlite3.Connection,
    cnpj_basico: str,
) -> list[dict[str, Any]]:
    rows = connection.execute(
        """
        WITH company_pjs AS (
            SELECT 'PJ_' || cnpj_basico || cnpj_ordem || cnpj_dv AS pj_id
            FROM estabelecimentos
            WHERE cnpj_basico = ?
        ),
        evidences AS (
            SELECT DISTINCT
                'SOCIO' AS entity_type,
                l.id1 AS entity_key,
                l.descricao AS metadata_1,
                stats.company_count AS company_count
            FROM company_pjs AS p
            JOIN ligacao AS l ON l.id2 = p.pj_id
            LEFT JOIN relationship_target_stats AS stats
                ON stats.target_type = 'SOCIO'
               AND stats.target_id = l.id1
            WHERE l.comentario = 'socios'
            UNION ALL
            SELECT DISTINCT
                CASE e.descricao
                    WHEN 'end' THEN 'ENDERECO'
                    WHEN 'tel' THEN 'TELEFONE'
                    WHEN 'email' THEN 'EMAIL'
                    ELSE upper(e.descricao)
                END AS entity_type,
                e.id2 AS entity_key,
                e.descricao AS metadata_1,
                stats.company_count AS company_count
            FROM company_pjs AS p
            JOIN link_ete AS e ON e.id1 = p.pj_id
            LEFT JOIN relationship_target_stats AS stats
                ON stats.target_type = CASE e.descricao
                    WHEN 'end' THEN 'ENDERECO'
                    WHEN 'tel' THEN 'TELEFONE'
                    WHEN 'email' THEN 'EMAIL'
                    ELSE upper(e.descricao)
                END
               AND stats.target_id = e.id2
            UNION ALL
            SELECT DISTINCT
                'FILIAL_MATRIZ' AS entity_type,
                CASE
                    WHEN l.id1 = p.pj_id THEN l.id2
                    ELSE l.id1
                END AS entity_key,
                l.descricao AS metadata_1,
                1 AS company_count
            FROM company_pjs AS p
            JOIN ligacao AS l ON l.id1 = p.pj_id OR l.id2 = p.pj_id
            WHERE l.comentario = 'estabelecimentos'
        )
        SELECT
            entity_type,
            entity_key,
            metadata_1,
            coalesce(company_count, 1) AS company_count
        FROM evidences
        ORDER BY company_count DESC, entity_type, entity_key
        LIMIT ?
        """,
        (cnpj_basico, REPORT_EVIDENCE_LIMIT),
    ).fetchall()
    return [dict(row) for row in rows]


def calculate_score(
    company: sqlite3.Row,
    register_metrics: dict[str, int | str | None],
    link_metrics: dict[str, int],
) -> dict[str, float | str]:
    establishment_count = int(register_metrics["establishment_count"] or 0)
    active_count = int(register_metrics["active_establishment_count"] or 0)
    earliest_activity_date = register_metrics["earliest_activity_date"]

    status_score = 0 if establishment_count == 0 else 100 if active_count > 0 else 30
    if active_count > 0 and is_recent_activity_date(earliest_activity_date):
        status_score -= 10
    status_score = clamp(status_score)

    consistency_items = (
        int(register_metrics["has_email"] or 0),
        int(register_metrics["has_phone"] or 0),
        int(register_metrics["has_address"] or 0),
        int(register_metrics["has_cnae"] or 0),
        1 if has_capital(company["capital_social"]) else 0,
        1 if str(company["porte"] or "").strip() else 0,
        1 if str(company["natureza_juridica"] or "").strip() else 0,
    )
    consistency_score = round(100.0 * sum(consistency_items) / 7.0, 2)

    societary_score = 65 if link_metrics["socio_count"] == 0 else 100
    societary_score -= penalty_by_count(
        link_metrics["max_socio_company_count"],
        low=5,
        medium=10,
        high=20,
    )
    societary_score = clamp(societary_score)

    shared_data_score = 100
    for key in (
        "max_address_company_count",
        "max_phone_company_count",
        "max_email_company_count",
    ):
        shared_data_score -= penalty_by_count(
            link_metrics[key],
            low=5,
            medium=20,
            high=50,
        )
    shared_data_score = clamp(shared_data_score)

    degree = link_metrics["relationship_degree"]
    if degree == 0:
        graph_score = 100
    elif degree <= 3:
        graph_score = 90
    elif degree <= 10:
        graph_score = 75
    elif degree <= 50:
        graph_score = 55
    else:
        graph_score = 35

    confidence_index = round(
        0.25 * status_score
        + 0.20 * consistency_score
        + 0.25 * societary_score
        + 0.20 * shared_data_score
        + 0.10 * graph_score,
        2,
    )

    if confidence_index < 40:
        confidence_label = "baixa confiabilidade"
    elif confidence_index < 70:
        confidence_label = "confiabilidade moderada"
    else:
        confidence_label = "alta confiabilidade"

    return {
        "status_score": status_score,
        "consistency_score": consistency_score,
        "societary_score": societary_score,
        "shared_data_score": shared_data_score,
        "graph_score": graph_score,
        "confidence_index": confidence_index,
        "confidence_label": confidence_label,
    }


def normalize_cnpj_query(value: str) -> dict[str, str | None]:
    digits = re.sub(r"\D", "", value)
    if len(digits) == 14:
        return {"cnpj_basico": digits[:8], "cnpj": digits}
    if len(digits) == 8:
        return {"cnpj_basico": digits, "cnpj": None}
    raise ValueError("Informe um CNPJ basico com 8 digitos ou completo com 14.")


def normalize_text(value: str | None) -> str:
    if value is None:
        return ""
    normalized = "".join(
        char
        for char in unicodedata.normalize("NFKD", str(value))
        if char in string.printable
    )
    normalized = re.sub(r"\W", " ", normalized)
    return " ".join(normalized.upper().split())


def normalize_city_or_state(value: str | None) -> str:
    return normalize_text(value).replace("-", " ")


def normalize_address(
    value: str | None,
    ignore_only_numbers: bool = True,
    ignore_without_numbers: bool = True,
) -> str:
    if not value:
        return ""

    text = re.sub(r"([0-9]+)[.]([0-9]+)", r"\1\2", str(value).upper())
    text = re.sub(r"([A-Z])(\d)", r"\1 \2", text)
    text = re.sub(r"(\d)([A-Z])", r"\1 \2", text)
    text = f" {normalize_text(text)} ".replace(" S N ", " ")
    parts = text.split()

    if not parts:
        return ""

    if parts[0] == "LOC":
        parts[0] = ""

    words: set[str] = set()
    numbers: list[str] = []

    for index, part in enumerate(parts):
        adjusted = part
        if part in ADDRESS_ABBREVIATIONS and (len(part) > 1 or index <= 1):
            adjusted = ADDRESS_ABBREVIATIONS[part]
        if not adjusted:
            continue
        if adjusted.isdigit():
            number = adjusted.lstrip("0")
            if number:
                numbers.append(number)
        else:
            words.add(adjusted)

    ordered_words = sorted(words)
    if ignore_without_numbers and not numbers:
        return ""
    if ignore_only_numbers and not ordered_words:
        return ""

    ordered_words.extend(numbers)
    return " ".join(ordered_words)


def normalize_phone(ddd: str | None, phone: str | None) -> str:
    raw = f"{ddd or ''} {phone or ''}"
    raw = " ".join(raw.split()).strip()

    if not raw or raw == "0 0":
        return ""
    if len(raw) >= 7 and raw[-7:] in REPEATED_PHONE_ENDINGS:
        return ""

    if " " in raw:
        position = raw.find(" ")
        ddd_part = raw[:position]
        phone_part = re.sub(r"\s+", "", raw[position:])
        if len(ddd_part) > 2:
            ddd_part = ddd_part[-2:]
        if len(phone_part) < 4:
            return ""
        return f"{ddd_part} {phone_part}"

    if len(raw) < 9:
        return ""
    return raw


def normalize_email(value: str | None) -> str:
    if value is None:
        return ""

    email = value.strip().lower()
    if email.startswith("'"):
        email = email[1:]
    if email.endswith("'"):
        email = email[:-1]
    if "@" not in email or "." not in email:
        return ""
    if email in {
        "nao@nao.com",
        "naotem@naotem.com",
        "sememail@sememail.com",
        "sem@email.com",
    }:
        return ""
    return email


def clean_document(value: str | None) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", "", str(value).strip())


def partner_id(
    identificador_socio: str | None,
    document: str | None,
    name: str | None,
) -> str:
    document_clean = clean_document(document)
    name_clean = normalize_text(name)
    identifier = str(identificador_socio or "").strip()

    if len(document_clean) == 14:
        return f"PJ_{document_clean}"
    if identifier == "3" or not document_clean:
        return f"PE_{name_clean}" if name_clean else ""
    if name_clean:
        return f"PF_{document_clean}-{name_clean}"
    return f"PF_{document_clean}" if document_clean else ""


def describe_identifier(identifier: str | None) -> str:
    if not identifier:
        return ""
    value = str(identifier)
    if value.startswith(("PF_", "PJ_", "PE_", "EN_", "TE_", "EM_")):
        return value[3:]
    return value


def safe_text(value: Any) -> str:
    text = str(value)
    return text.encode("utf-8", errors="replace").decode("utf-8", errors="replace")


def register_sql_functions(connection: sqlite3.Connection) -> None:
    connection.create_function("normalize_text", 1, normalize_text, deterministic=True)
    connection.create_function(
        "normalize_city_or_state",
        1,
        normalize_city_or_state,
        deterministic=True,
    )
    connection.create_function("normalize_address", 1, normalize_address, deterministic=True)
    connection.create_function("normalize_phone", 2, normalize_phone, deterministic=True)
    connection.create_function("normalize_email", 1, normalize_email, deterministic=True)
    connection.create_function("clean_document", 1, clean_document, deterministic=True)
    connection.create_function("partner_id", 3, partner_id, deterministic=True)


def has_capital(value: str | None) -> bool:
    return str(value or "").strip() not in {"", "0", "0,00", "0.00"}


def is_recent_activity_date(value: int | str | None) -> bool:
    if not value:
        return False
    try:
        activity_time = time.strptime(str(value), "%Y%m%d")
        activity_seconds = time.mktime(activity_time)
    except (OverflowError, ValueError):
        return False
    return time.time() - activity_seconds <= 180 * 24 * 60 * 60


def penalty_by_count(value: int, low: int, medium: int, high: int) -> int:
    if value >= high:
        return 30
    if value >= medium:
        return 20
    if value >= low:
        return 10
    return 0


def run_step(label: str, function, *args) -> None:
    start = time.time()
    log(f"INICIO - {label}")
    function(*args)
    log(f"FIM - {label} ({format_elapsed(time.time() - start)})")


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


def print_count(connection: sqlite3.Connection, table: str) -> None:
    count = connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
    log(f"{table}: {count} linha(s).")


def clamp(value: float, minimum: float = 0, maximum: float = 100) -> float:
    return max(minimum, min(maximum, value))


if __name__ == "__main__":
    main()
