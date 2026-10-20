from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.services.common import (  # noqa: E402
    configure_terminal,
    connect_database,
    read_metadata,
    resolve_database,
    table_exists,
)
from app.services.normalization import (  # noqa: E402
    ENTITY_ADDRESS,
    ENTITY_EMAIL,
    ENTITY_PARTNER,
    ENTITY_PHONE,
    format_cnpj,
    normalize_cnpj_query,
)


MAX_SHARED_COMPANIES = 1_000
REPORT_RELATED_LIMIT = 30
REPORT_EVIDENCE_LIMIT = 60
DIRECT_LINK_WEIGHT = 1.0
RECENT_ACTIVITY_DAYS = 180
SQL_CHUNK_SIZE = 500

WEIGHTS = {
    "situacao": 0.25,
    "consistencia": 0.20,
    "societario": 0.25,
    "compartilhamento": 0.20,
    "grafo": 0.10,
}
STATUS_SCORES = {"2": 100, "3": 40, "4": 20, "8": 10, "1": 0}
STATUS_LABELS = {"1": "NULA", "2": "ATIVA", "3": "SUSPENSA", "4": "INAPTA", "8": "BAIXADA"}
# Naturezas cujo cadastro nao tem quadro societario: empresario individual
# (inclui MEI) e administracao publica (grupo 1xxx).
NO_PARTNER_NATUREZAS = ("2135",)
NO_PARTNER_NATUREZA_PREFIXES = ("1",)
RELATION_CONTROLLER = "CONTROLADORA"
RELATION_PARTICIPATION = "PARTICIPACAO"


def main(argv: list[str] | None = None) -> None:
    configure_terminal()
    args = parse_args(argv)
    database = resolve_database(args.database)

    with closing(connect_database(database)) as connection:
        report = build_report(
            connection,
            args.cnpj,
            max_shared_companies=args.max_shared,
        )

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print_report(report)

    if args.html:
        from app.services.subgraph_html import write_subgraph_html

        write_subgraph_html(report, Path(args.html))
        print(f"\nSubgrafo salvo em {args.html}")


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Consulta um CNPJ e calcula o Indice de Confiabilidade sob demanda."
    )
    parser.add_argument("cnpj", help="CNPJ basico (8) ou completo (14), numerico ou alfanumerico.")
    parser.add_argument("--database", help="Banco SQLite. Padrao: o mais recente.")
    parser.add_argument("--json", action="store_true", help="Imprime o relatorio em JSON.")
    parser.add_argument("--html", help="Salva o subgrafo da empresa em um arquivo HTML.")
    parser.add_argument(
        "--max-shared",
        type=int,
        default=MAX_SHARED_COMPANIES,
        help=(
            "Alvos com mais empresas que isso sao tratados como genericos e nao "
            f"sao expandidos (padrao: {MAX_SHARED_COMPANIES})."
        ),
    )
    return parser.parse_args(argv)


def require_relationship_tables(connection: sqlite3.Connection) -> None:
    missing = [
        table for table in ("entidade", "vinculo") if not table_exists(connection, table)
    ]
    if missing:
        raise RuntimeError(
            f"Tabelas relacionais ausentes: {', '.join(missing)}. "
            "Rode generate_relationship_tables.py primeiro."
        )


def build_report(
    connection: sqlite3.Connection,
    cnpj: str,
    max_shared_companies: int = MAX_SHARED_COMPANIES,
    related_limit: int = REPORT_RELATED_LIMIT,
    evidence_limit: int = REPORT_EVIDENCE_LIMIT,
    today: float | None = None,
    lookups: dict[str, dict[str, str]] | None = None,
) -> dict[str, Any]:
    require_relationship_tables(connection)
    lookups = {} if lookups is None else lookups
    query = normalize_cnpj_query(cnpj)
    cnpj_basico = str(query["cnpj_basico"])

    company = fetch_company(connection, cnpj_basico, lookups)
    if company is None:
        raise RuntimeError(f"CNPJ basico nao encontrado: {cnpj_basico}")

    establishments = fetch_establishments(connection, cnpj_basico)
    register = register_metrics(establishments, today=today)
    entities = fetch_company_entities(connection, cnpj_basico)
    participations = fetch_participations(connection, cnpj_basico)
    expandable = [
        entity for entity in entities if entity["company_count"] <= max_shared_companies
    ]
    neighbors = fetch_neighbors(connection, cnpj_basico, [entity["id"] for entity in expandable])
    related = rank_related(cnpj_basico, entities, expandable, neighbors, participations)
    links = link_metrics(entities, expandable, neighbors, participations, max_shared_companies)
    components = score_components(company, register, links)
    index = composite_index(components)

    qualifications = lookup_table(connection, "qualificacoes", lookups)
    top_related = related[:related_limit]
    names = fetch_company_names(connection, [item["cnpj_basico"] for item in top_related])
    for item in top_related:
        item["razao_social"] = names.get(item["cnpj_basico"])

    participation_names = fetch_company_names(
        connection, [item["cnpj_basico"] for item in participations]
    )
    described = [
        describe_entity(connection, entity, lookups, max_shared_companies)
        for entity in entities
    ]
    described.sort(key=lambda item: (-item["company_count"], item["tipo"], item["descricao"]))

    metadata = read_metadata(connection)
    consulted = None
    if query["cnpj"]:
        cnpj_full = str(query["cnpj"])
        consulted = {
            "cnpj": format_cnpj(cnpj_full),
            "dv_valido": query["dv_valido"],
            "estabelecimento_encontrado": any(
                row["cnpj_basico"] + row["cnpj_ordem"] + row["cnpj_dv"] == cnpj_full
                for row in establishments
            ),
        }

    return {
        "cnpj_basico": cnpj_basico,
        "consulta": consulted,
        "competencia": metadata.get("snapshot"),
        "escopo_limit_rows": int(metadata.get("relationships_limit_rows") or 0),
        "empresa": {
            "razao_social": company["razao_social"],
            "natureza_juridica": company["natureza_juridica"],
            "natureza_descricao": company["natureza_descricao"],
            "porte": company["porte"],
            "capital_social": company["capital_social"],
            "opcao_simples": company["opcao_simples"],
            "opcao_mei": company["opcao_mei"],
        },
        "cadastro": register,
        "vinculos": links,
        "componentes": components,
        "indice_confianca": index,
        "classificacao": classify(index),
        "max_shared_companies": max_shared_companies,
        "empresas_relacionadas": top_related,
        "total_empresas_relacionadas": len(related),
        "participacoes": [
            {
                "cnpj_basico": item["cnpj_basico"],
                "razao_social": participation_names.get(item["cnpj_basico"]),
                "qualificacao": qualifications.get(item["detalhe"] or "", item["detalhe"]),
            }
            for item in participations
        ],
        "entidades": described,
        "evidencias": described[:evidence_limit],
    }


def fetch_company(
    connection: sqlite3.Connection,
    cnpj_basico: str,
    lookups: dict[str, dict[str, str]],
) -> dict[str, Any] | None:
    row = connection.execute(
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
    if row is None:
        return None

    company = dict(row)
    company["natureza_descricao"] = lookup_table(connection, "naturezas", lookups).get(
        company["natureza_juridica"] or ""
    )
    company["opcao_simples"] = None
    company["opcao_mei"] = None
    if table_exists(connection, "simples"):
        simples = connection.execute(
            "SELECT opcao_simples, opcao_mei FROM simples WHERE cnpj_basico = ?",
            (cnpj_basico,),
        ).fetchone()
        if simples is not None:
            company["opcao_simples"] = simples["opcao_simples"]
            company["opcao_mei"] = simples["opcao_mei"]
    return company


def fetch_establishments(connection: sqlite3.Connection, cnpj_basico: str) -> list[sqlite3.Row]:
    return connection.execute(
        """
        SELECT
            cnpj_basico,
            cnpj_ordem,
            cnpj_dv,
            identificador_matriz_filial,
            situacao_cadastral,
            data_inicio_atividade,
            situacao_especial,
            correio_eletronico,
            ddd_1,
            telefone_1,
            ddd_2,
            telefone_2,
            logradouro,
            numero,
            bairro,
            cep,
            uf,
            municipio,
            cnae_fiscal_principal
        FROM estabelecimentos
        WHERE cnpj_basico = ?
        """,
        (cnpj_basico,),
    ).fetchall()


def status_code(value: str | None) -> str:
    text = str(value or "").strip()
    return str(int(text)) if text.isdigit() else text


def filled(*values: str | None) -> bool:
    return all(str(value or "").strip() for value in values)


def register_metrics(
    establishments: list[sqlite3.Row],
    today: float | None = None,
) -> dict[str, Any]:
    codes = [status_code(row["situacao_cadastral"]) for row in establishments]
    best_status = max(codes, key=lambda code: STATUS_SCORES.get(code, -1), default="")
    dates = [
        str(row["data_inicio_atividade"])
        for row in establishments
        if str(row["data_inicio_atividade"] or "").isdigit()
        and len(str(row["data_inicio_atividade"])) == 8
    ]
    earliest = min(dates) if dates else None

    return {
        "establishment_count": len(establishments),
        "branch_count": sum(
            1 for row in establishments if str(row["identificador_matriz_filial"]).strip() == "2"
        ),
        "active_establishment_count": codes.count("2"),
        "best_status": best_status,
        "best_status_label": STATUS_LABELS.get(best_status, best_status or "sem estabelecimento"),
        "earliest_activity_date": earliest,
        "recent_activity": is_recent_activity_date(earliest, today),
        "special_situation": any(
            str(row["situacao_especial"] or "").strip() for row in establishments
        ),
        "has_email": any(
            "@" in str(row["correio_eletronico"] or "")
            and "." in str(row["correio_eletronico"] or "")
            for row in establishments
        ),
        "has_phone": any(
            (
                len(str(row["ddd_1"] or "").strip()) == 2
                and len(str(row["telefone_1"] or "").strip()) >= 8
            )
            or (
                len(str(row["ddd_2"] or "").strip()) == 2
                and len(str(row["telefone_2"] or "").strip()) >= 8
            )
            for row in establishments
        ),
        "has_address": any(
            filled(row["logradouro"], row["numero"], row["bairro"], row["cep"], row["uf"], row["municipio"])
            for row in establishments
        ),
        "has_cnae": any(filled(row["cnae_fiscal_principal"]) for row in establishments),
    }


def fetch_company_entities(connection: sqlite3.Connection, cnpj_basico: str) -> list[dict[str, Any]]:
    rows = connection.execute(
        """
        SELECT
            e.id,
            e.tipo,
            e.chave,
            e.rotulo,
            e.company_count,
            v.ocorrencias,
            v.detalhe
        FROM vinculo AS v
        JOIN entidade AS e
            ON e.id = v.entidade_id
        WHERE v.cnpj_basico = ?
        """,
        (cnpj_basico,),
    ).fetchall()
    return [dict(row) for row in rows]


def fetch_participations(connection: sqlite3.Connection, cnpj_basico: str) -> list[dict[str, Any]]:
    rows = connection.execute(
        """
        SELECT v.cnpj_basico, v.detalhe
        FROM entidade AS e
        JOIN vinculo AS v
            ON v.entidade_id = e.id
        WHERE e.tipo = ?
          AND e.chave = ?
          AND v.cnpj_basico <> ?
        ORDER BY v.cnpj_basico
        """,
        (ENTITY_PARTNER, f"PJ_{cnpj_basico}", cnpj_basico),
    ).fetchall()
    return [dict(row) for row in rows]


def fetch_neighbors(
    connection: sqlite3.Connection,
    cnpj_basico: str,
    entity_ids: list[int],
) -> list[tuple[int, str]]:
    neighbors: list[tuple[int, str]] = []
    for start in range(0, len(entity_ids), SQL_CHUNK_SIZE):
        chunk = entity_ids[start : start + SQL_CHUNK_SIZE]
        placeholders = ", ".join("?" for _ in chunk)
        neighbors.extend(
            (row[0], row[1])
            for row in connection.execute(
                f"""
                SELECT entidade_id, cnpj_basico
                FROM vinculo
                WHERE entidade_id IN ({placeholders})
                  AND cnpj_basico <> ?
                """,
                (*chunk, cnpj_basico),
            )
        )
    return neighbors


def controller_companies(cnpj_basico: str, entities: list[dict[str, Any]]) -> list[str]:
    return sorted(
        {
            entity["chave"][3:]
            for entity in entities
            if entity["tipo"] == ENTITY_PARTNER
            and entity["chave"].startswith("PJ_")
            and entity["chave"][3:] != cnpj_basico
        }
    )


def rank_related(
    cnpj_basico: str,
    entities: list[dict[str, Any]],
    expandable: list[dict[str, Any]],
    neighbors: list[tuple[int, str]],
    participations: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    # Resource Allocation (Zhou, Lu e Zhang, 2009): cada alvo compartilhado
    # contribui 1/k, onde k e o numero de empresas do alvo. Alvo raro pesa mais
    # que alvo generico. Vinculo societario direto entre as duas empresas
    # (controladora/participacao) soma DIRECT_LINK_WEIGHT.
    by_id = {entity["id"]: entity for entity in expandable}
    related: dict[str, dict[str, Any]] = {}

    def entry(other: str) -> dict[str, Any]:
        return related.setdefault(
            other,
            {
                "cnpj_basico": other,
                "peso": 0.0,
                "entidades": [],
                "tipos": set(),
                "maior_grupo": 0,
            },
        )

    for entity_id, other in neighbors:
        entity = by_id[entity_id]
        item = entry(other)
        item["peso"] += 1.0 / entity["company_count"]
        item["entidades"].append(entity_id)
        item["tipos"].add(entity["tipo"])
        item["maior_grupo"] = max(item["maior_grupo"], entity["company_count"])

    for other in controller_companies(cnpj_basico, entities):
        item = entry(other)
        item["peso"] += DIRECT_LINK_WEIGHT
        item["tipos"].add(RELATION_CONTROLLER)

    for participation in participations:
        item = entry(participation["cnpj_basico"])
        item["peso"] += DIRECT_LINK_WEIGHT
        item["tipos"].add(RELATION_PARTICIPATION)

    ranked = []
    for item in related.values():
        direct = len(item["tipos"] & {RELATION_CONTROLLER, RELATION_PARTICIPATION})
        item["evidencias"] = len(item["entidades"]) + direct
        item["tipos"] = sorted(item["tipos"])
        item["peso"] = round(item["peso"], 4)
        ranked.append(item)

    ranked.sort(key=lambda item: (-item["peso"], -item["evidencias"], item["cnpj_basico"]))
    return ranked


def link_metrics(
    entities: list[dict[str, Any]],
    expandable: list[dict[str, Any]],
    neighbors: list[tuple[int, str]],
    participations: list[dict[str, Any]],
    max_shared_companies: int,
) -> dict[str, int]:
    def of_type(tipo: str) -> list[dict[str, Any]]:
        return [entity for entity in entities if entity["tipo"] == tipo]

    def max_count(tipo: str) -> int:
        return max((entity["company_count"] for entity in of_type(tipo)), default=0)

    contact_ids = {entity["id"] for entity in expandable if entity["tipo"] != ENTITY_PARTNER}
    partners = of_type(ENTITY_PARTNER)

    return {
        "socio_count": len(partners),
        "shared_socio_count": sum(1 for entity in partners if entity["company_count"] > 1),
        "controller_count": sum(1 for entity in partners if entity["chave"].startswith("PJ_")),
        "participation_count": len(participations),
        "shared_address_count": len(of_type(ENTITY_ADDRESS)),
        "shared_phone_count": len(of_type(ENTITY_PHONE)),
        "shared_email_count": len(of_type(ENTITY_EMAIL)),
        "generic_target_count": sum(
            1 for entity in entities if entity["company_count"] > max_shared_companies
        ),
        "max_socio_company_count": max_count(ENTITY_PARTNER),
        "max_address_company_count": max_count(ENTITY_ADDRESS),
        "max_phone_company_count": max_count(ENTITY_PHONE),
        "max_email_company_count": max_count(ENTITY_EMAIL),
        "relationship_degree": len(
            {other for entity_id, other in neighbors if entity_id in contact_ids}
        ),
    }


def has_partner_structure(natureza_juridica: str | None) -> bool:
    natureza = str(natureza_juridica or "").strip()
    return not (
        natureza in NO_PARTNER_NATUREZAS
        or natureza.startswith(NO_PARTNER_NATUREZA_PREFIXES)
    )


def score_components(
    company: dict[str, Any],
    register: dict[str, Any],
    links: dict[str, int],
) -> dict[str, float]:
    natureza_juridica = company["natureza_juridica"]
    if register["establishment_count"] == 0:
        status_score = 0
    else:
        status_score = STATUS_SCORES.get(register["best_status"], 0)
        if register["active_establishment_count"] > 0 and register["recent_activity"]:
            status_score -= 10
        if register["special_situation"]:
            status_score -= 10
    status_score = clamp(status_score)

    consistency_items = (
        register["has_email"],
        register["has_phone"],
        register["has_address"],
        register["has_cnae"],
        has_capital(company["capital_social"]),
        bool(str(company["porte"] or "").strip()),
        bool(str(natureza_juridica or "").strip()),
    )
    consistency_score = round(100.0 * sum(map(bool, consistency_items)) / 7.0, 2)

    if links["socio_count"] == 0:
        societary_score = 65 if has_partner_structure(natureza_juridica) else 100
    else:
        societary_score = 100
    societary_score -= penalty_by_count(links["max_socio_company_count"], low=5, medium=10, high=20)
    societary_score = clamp(societary_score)

    shared_data_score = 100
    for key in (
        "max_address_company_count",
        "max_phone_company_count",
        "max_email_company_count",
    ):
        shared_data_score -= penalty_by_count(links[key], low=5, medium=20, high=50)
    shared_data_score = clamp(shared_data_score)

    degree = links["relationship_degree"]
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

    return {
        "situacao": float(status_score),
        "consistencia": float(consistency_score),
        "societario": float(societary_score),
        "compartilhamento": float(shared_data_score),
        "grafo": float(graph_score),
    }


def composite_index(components: dict[str, float], weights: dict[str, float] = WEIGHTS) -> float:
    total = sum(weights.values())
    return round(sum(weights[key] * components[key] for key in weights) / total, 2)


def classify(index: float) -> str:
    if index < 40:
        return "baixa confiabilidade"
    if index < 70:
        return "confiabilidade moderada"
    return "alta confiabilidade"


def has_capital(value: str | None) -> bool:
    return str(value or "").strip() not in {"", "0", "0,00", "0.00"}


def is_recent_activity_date(value: str | None, today: float | None = None) -> bool:
    if not value:
        return False
    try:
        activity_seconds = time.mktime(time.strptime(str(value), "%Y%m%d"))
    except (OverflowError, ValueError):
        return False
    now = time.time() if today is None else today
    return 0 <= now - activity_seconds <= RECENT_ACTIVITY_DAYS * 24 * 60 * 60


def penalty_by_count(value: int, low: int, medium: int, high: int) -> int:
    if value >= high:
        return 30
    if value >= medium:
        return 20
    if value >= low:
        return 10
    return 0


def clamp(value: float, minimum: float = 0, maximum: float = 100) -> float:
    return max(minimum, min(maximum, value))


def lookup_table(
    connection: sqlite3.Connection,
    table: str,
    lookups: dict[str, dict[str, str]],
) -> dict[str, str]:
    if table not in lookups:
        lookups[table] = (
            {row[0]: row[1] for row in connection.execute(f"SELECT codigo, descricao FROM {table}")}
            if table_exists(connection, table)
            else {}
        )
    return lookups[table]


def fetch_company_names(connection: sqlite3.Connection, cnpjs: list[str]) -> dict[str, str]:
    names: dict[str, str] = {}
    for start in range(0, len(cnpjs), SQL_CHUNK_SIZE):
        chunk = cnpjs[start : start + SQL_CHUNK_SIZE]
        placeholders = ", ".join("?" for _ in chunk)
        names.update(
            {
                row[0]: row[1]
                for row in connection.execute(
                    f"SELECT cnpj_basico, razao_social FROM empresas WHERE cnpj_basico IN ({placeholders})",
                    chunk,
                )
            }
        )
    return names


def describe_entity(
    connection: sqlite3.Connection,
    entity: dict[str, Any],
    lookups: dict[str, dict[str, str]],
    max_shared_companies: int,
) -> dict[str, Any]:
    tipo = entity["tipo"]
    chave = entity["chave"]

    if tipo == ENTITY_ADDRESS:
        _, municipio, uf = (chave.split("|") + ["", "", ""])[:3]
        city = lookup_table(connection, "municipios", lookups).get(municipio, municipio)
        description = f"{entity['rotulo'] or chave.split('|')[0]} - {city}/{uf}"
    elif tipo == ENTITY_PARTNER:
        name = entity["rotulo"] or chave[3:]
        if chave.startswith("PJ_"):
            description = f"{name} (PJ, CNPJ basico {chave[3:]})"
        elif chave.startswith("PF_"):
            description = f"{name} (PF, CPF {chave[3:].split('-', 1)[0]})"
        else:
            description = f"{name} (estrangeiro)"
        qualification = entity["detalhe"] or ""
        if qualification:
            qualifications = lookup_table(connection, "qualificacoes", lookups)
            description += f" - {qualifications.get(qualification, qualification)}"
    else:
        description = chave

    return {
        "id": entity["id"],
        "tipo": tipo,
        "descricao": description,
        "company_count": entity["company_count"],
        "generico": entity["company_count"] > max_shared_companies,
    }


def print_report(report: dict[str, Any]) -> None:
    company = report["empresa"]
    register = report["cadastro"]
    links = report["vinculos"]
    components = report["componentes"]

    print()
    print(f"CNPJ basico: {report['cnpj_basico']}")
    consulted = report["consulta"]
    if consulted:
        notes = []
        if consulted["dv_valido"] is False:
            notes.append("digito verificador invalido")
        if not consulted["estabelecimento_encontrado"]:
            notes.append("estabelecimento nao encontrado na base")
        suffix = f" ({'; '.join(notes)})" if notes else ""
        print(f"CNPJ consultado: {consulted['cnpj']}{suffix}")
    print(f"Razao social: {company['razao_social'] or 'sem razao social'}")
    natureza = company["natureza_juridica"] or "-"
    if company["natureza_descricao"]:
        natureza += f" - {company['natureza_descricao']}"
    print(f"Natureza juridica: {natureza}")
    print(
        f"Situacao: {register['best_status_label']} | "
        f"Simples: {company['opcao_simples'] or '-'} | MEI: {company['opcao_mei'] or '-'}"
    )
    if register["earliest_activity_date"]:
        date = register["earliest_activity_date"]
        print(f"Inicio de atividade: {date[:4]}-{date[4:6]}-{date[6:]}")
    print(f"Indice de confianca: {report['indice_confianca']:.2f}/100")
    print(f"Classificacao: {report['classificacao']}")
    print(
        "Componentes: "
        + " | ".join(f"{key}={value:g}" for key, value in components.items())
    )
    scope = report["escopo_limit_rows"]
    print(
        f"Base: competencia {report['competencia'] or '?'}"
        + (f" | AVISO: vinculos gerados com --limit-rows {scope}" if scope else "")
    )
    print()
    print("Resumo")
    print(f"- estabelecimentos: {register['establishment_count']} (filiais: {register['branch_count']})")
    print(f"- estabelecimentos ativos: {register['active_establishment_count']}")
    print(f"- socios: {links['socio_count']} (empresas socias: {links['controller_count']})")
    print(f"- socios compartilhados: {links['shared_socio_count']}")
    print(f"- participacoes em outras empresas: {links['participation_count']}")
    print(f"- enderecos compartilhados: {links['shared_address_count']}")
    print(f"- telefones compartilhados: {links['shared_phone_count']}")
    print(f"- emails compartilhados: {links['shared_email_count']}")
    print(
        f"- alvos genericos (> {report['max_shared_companies']} empresas): "
        f"{links['generic_target_count']}"
    )
    print(f"- grau relacional (empresas via contato): {links['relationship_degree']}")
    print()

    related = report["empresas_relacionadas"]
    print(
        f"Empresas relacionadas top {len(related)} "
        f"de {report['total_empresas_relacionadas']}"
    )
    if related:
        for item in related:
            print(
                "- "
                f"{item['cnpj_basico']} | "
                f"{item['razao_social'] or 'sem razao social'} | "
                f"peso={item['peso']:.3f} | "
                f"evidencias={item['evidencias']} | "
                f"tipos={','.join(item['tipos'])} | "
                f"maior_grupo={item['maior_grupo']}"
            )
    else:
        print("- nenhuma empresa relacionada encontrada")

    if report["participacoes"]:
        print()
        print(f"Participacoes societarias ({len(report['participacoes'])})")
        for item in report["participacoes"]:
            print(
                f"- {item['cnpj_basico']} | {item['razao_social'] or 'sem razao social'}"
                f" | {item['qualificacao'] or '-'}"
            )

    print()
    print(f"Evidencias top {len(report['evidencias'])}")
    if report["evidencias"]:
        for item in report["evidencias"]:
            flag = " | GENERICO" if item["generico"] else ""
            print(
                f"- {item['tipo']} | {item['descricao']} | "
                f"empresas={item['company_count']}{flag}"
            )
    else:
        print("- nenhuma evidencia encontrada")


if __name__ == "__main__":
    main()
