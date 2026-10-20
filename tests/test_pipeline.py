from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from app.services.cnpj_report import build_report, score_components
from app.services.common import connect_database, latest_database, read_metadata
from app.services.convert_receita_to_parquet import convert_all
from app.services import generate_relationship_tables
from app.services.generate_relationship_tables import generate, stage_dir_path
from app.services.load_receita_parquet_to_sqlite import load_snapshot
from app.services.subgraph_html import write_subgraph_html
from tests.synthetic import HUB_EMAIL, KNOWN, SMALL_GROUP_EMAIL, write_snapshot


def report(pipeline, cnpj, **kwargs):
    with closing(connect_database(pipeline["database"])) as connection:
        return build_report(connection, cnpj, **kwargs)


def related_by_cnpj(result):
    return {item["cnpj_basico"]: item for item in result["empresas_relacionadas"]}


def test_latin1_accents_survive_conversion_and_load(pipeline):
    with closing(sqlite3.connect(pipeline["database"])) as connection:
        name = connection.execute(
            "SELECT razao_social FROM empresas WHERE cnpj_basico = ?", (KNOWN["acucar"],)
        ).fetchone()[0]
    assert name == "AÇÚCAR SÃO JOÃO LTDA"


def test_database_is_per_snapshot_and_stage_is_removed(pipeline):
    database = pipeline["database"]
    assert database.name == "cnpj-V202610.db"
    assert not stage_dir_path(database).exists()
    with closing(connect_database(database)) as connection:
        metadata = read_metadata(connection)
    assert metadata["snapshot"] == "202610"
    assert metadata["relationships_limit_rows"] == "0"


def test_raw_partner_table_is_optional(pipeline, tmp_path):
    with closing(sqlite3.connect(pipeline["database"])) as connection:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert "socios" not in tables

    database = load_snapshot(pipeline["base"] / "parquet", tmp_path / "db", with_socios=True)
    with closing(sqlite3.connect(database)) as connection:
        rows = connection.execute("SELECT count(*) FROM socios").fetchone()[0]
        metadata = dict(connection.execute("SELECT chave, valor FROM pipeline_metadata"))
    assert rows > 0
    assert metadata["socios_carregado"] == "sim"


def test_partner_company_links_old_and_new_layouts(pipeline):
    holding = report(pipeline, KNOWN["holding"])
    owned = {item["cnpj_basico"] for item in holding["participacoes"]}
    assert owned == {KNOWN["acucar"], KNOWN["pecas"]}
    assert all("PARTICIPACAO" in item["tipos"] for item in holding["empresas_relacionadas"])

    acucar = report(pipeline, KNOWN["acucar"])
    related = related_by_cnpj(acucar)
    assert "CONTROLADORA" in related[KNOWN["holding"]]["tipos"]
    assert set(related[KNOWN["pecas"]]["tipos"]) == {"SOCIO", "TELEFONE"}
    assert acucar["vinculos"]["controller_count"] == 1


def test_address_shared_only_inside_one_company_is_not_an_entity(pipeline):
    acucar = report(pipeline, KNOWN["acucar"])
    assert acucar["vinculos"]["shared_address_count"] == 0


def test_address_variants_link_different_companies(pipeline):
    vizinha = report(pipeline, KNOWN["vizinha"])
    related = related_by_cnpj(vizinha)
    assert related[KNOWN["pecas"]]["tipos"] == ["ENDERECO"]
    assert related[KNOWN["pecas"]]["peso"] == pytest.approx(0.5)


def test_ranking_prefers_rare_shared_targets(pipeline):
    acucar = report(pipeline, KNOWN["acucar"])
    ranked = [item["cnpj_basico"] for item in acucar["empresas_relacionadas"]]
    assert ranked[0] == KNOWN["pecas"]  # socio + telefone: 1/2 + 1/2 + 1/2


def test_generic_targets_are_penalized_not_hidden(pipeline):
    hub = report(pipeline, "90000000", max_shared_companies=5)
    small = report(pipeline, "80000000", max_shared_companies=5)

    hub_email = next(item for item in hub["entidades"] if item["descricao"] == HUB_EMAIL)
    assert hub_email["generico"] is True
    assert hub["empresas_relacionadas"] == []
    assert hub["vinculos"]["generic_target_count"] == 1

    small_email = next(item for item in small["entidades"] if item["descricao"] == SMALL_GROUP_EMAIL)
    assert small_email["generico"] is False
    assert len(small["empresas_relacionadas"]) == 3

    assert hub["componentes"]["compartilhamento"] < small["componentes"]["compartilhamento"]


def test_individual_entrepreneur_without_partners_is_not_penalized(pipeline):
    mei = report(pipeline, KNOWN["mei"])
    assert mei["vinculos"]["socio_count"] == 0
    assert mei["componentes"]["societario"] == 100
    assert mei["empresa"]["opcao_mei"] == "S"


def test_missing_partners_penalized_for_limited_company():
    company = {"natureza_juridica": "2062", "capital_social": "1,00", "porte": "01"}
    register = {
        "establishment_count": 1,
        "best_status": "2",
        "active_establishment_count": 1,
        "recent_activity": False,
        "special_situation": False,
        "has_email": True,
        "has_phone": True,
        "has_address": True,
        "has_cnae": True,
    }
    links = {
        "socio_count": 0,
        "max_socio_company_count": 0,
        "max_address_company_count": 0,
        "max_phone_company_count": 0,
        "max_email_company_count": 0,
        "relationship_degree": 0,
    }
    assert score_components(company, register, links)["societario"] == 65
    company["natureza_juridica"] = "1031"
    assert score_components(company, register, links)["societario"] == 100


def test_status_scores_by_situation(pipeline):
    assert report(pipeline, KNOWN["baixada"])["componentes"]["situacao"] == 10
    assert report(pipeline, KNOWN["holding"])["componentes"]["situacao"] == 100


def test_alphanumeric_cnpj_query(pipeline):
    result = report(pipeline, "12.ABC.345/01DE-35")
    assert result["cnpj_basico"] == KNOWN["alfanumerica"]
    assert result["consulta"]["dv_valido"] is True
    assert result["consulta"]["estabelecimento_encontrado"] is True
    assert result["cadastro"]["recent_activity"] is True
    assert result["componentes"]["situacao"] == 90


def test_unknown_company_raises(pipeline):
    with pytest.raises(RuntimeError):
        report(pipeline, "99999999")


def test_subgraph_html(pipeline, tmp_path):
    output = tmp_path / "grafo.html"
    write_subgraph_html(report(pipeline, KNOWN["acucar"]), output)
    content = output.read_text(encoding="utf-8")
    assert "vis.Network" in content
    assert "COMÉRCIO DE PEÇAS LTDA" in content


def test_new_snapshot_gets_its_own_database(tmp_path):
    write_snapshot(tmp_path / "assets", snapshot="202610")
    write_snapshot(tmp_path / "assets", snapshot="202611")
    convert_all(tmp_path / "assets", tmp_path / "parquet")

    october = load_snapshot(tmp_path / "parquet", tmp_path / "db", snapshot="2026-10")
    november = load_snapshot(tmp_path / "parquet", tmp_path / "db")

    assert october.name == "cnpj-V202610.db"
    assert november.name == "cnpj-V202611.db"
    assert latest_database(tmp_path / "db") == november
    assert load_snapshot(tmp_path / "parquet", tmp_path / "db") == november


def test_conversion_skips_up_to_date_parquet(tmp_path, capsys):
    write_snapshot(tmp_path / "assets")
    convert_all(tmp_path / "assets", tmp_path / "parquet")
    capsys.readouterr()
    convert_all(tmp_path / "assets", tmp_path / "parquet")
    assert "SKIP empresas" in capsys.readouterr().out


def test_limited_generation_and_resume(tmp_path, monkeypatch):
    write_snapshot(tmp_path / "assets")
    convert_all(tmp_path / "assets", tmp_path / "parquet")
    database = load_snapshot(tmp_path / "parquet", tmp_path / "db")
    parquet_dir = tmp_path / "parquet"

    generate(database, parquet_dir=parquet_dir, limit_rows=5, workers=1)
    with closing(connect_database(database)) as connection:
        assert read_metadata(connection)["relationships_limit_rows"] == "5"
        companies = connection.execute("SELECT count(DISTINCT cnpj_basico) FROM vinculo").fetchone()[0]
    assert 0 < companies <= 5

    # Area de preparo removida no fim: nao ha o que retomar.
    with pytest.raises(RuntimeError, match="Nao da para retomar"):
        generate(database, parquet_dir=parquet_dir, start_at="vinculo", workers=1)

    def interrupted(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(generate_relationship_tables, "create_link_table", interrupted)
    with pytest.raises(KeyboardInterrupt):
        generate(database, parquet_dir=parquet_dir, workers=1)
    monkeypatch.undo()

    # Retomada com parametros diferentes e recusada.
    with pytest.raises(RuntimeError, match="criada com"):
        generate(database, parquet_dir=parquet_dir, start_at="vinculo", limit_rows=5, workers=1)

    generate(database, parquet_dir=parquet_dir, start_at="vinculo", workers=1)
    assert not stage_dir_path(database).exists()
    assert report({"database": database}, KNOWN["acucar"])["empresas_relacionadas"]
