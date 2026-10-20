from __future__ import annotations

import pytest

from app.services.convert_receita_to_parquet import convert_all
from app.services.load_receita_parquet_to_sqlite import load_snapshot
from app.services.quality_checks import STATUS_ERROR, STATUS_OK, STATUS_WARNING, run_checks
from tests.synthetic import write_snapshot


ESTAB_FILE = "estabelecimentos/V202610/K3241.K03200Y0.D61010.ESTABELE"


def append_line(path, line: str) -> None:
    with path.open("ab") as output:
        output.write((line + "\n").encode("latin-1"))


def messages(report) -> str:
    return "\n".join(item["mensagem"] for item in report["problemas"])


def test_clean_snapshot_passes(tmp_path):
    write_snapshot(tmp_path / "assets")
    convert_all(tmp_path / "assets", tmp_path / "parquet")

    report = run_checks(tmp_path / "parquet")

    assert report["status"] == STATUS_OK, messages(report)
    assert report["metricas"]["rejeitadas"]["estabelecimentos"] == 0
    assert report["metricas"]["estabelecimentos"]["alfanumericos"] > 0
    assert (tmp_path / "parquet" / "_qualidade" / "V202610.json").exists()


def test_malformed_line_is_rejected_and_blocks_load(tmp_path):
    write_snapshot(tmp_path / "assets")
    append_line(tmp_path / "assets" / ESTAB_FILE, '"77777777";"0001";"00"')
    convert_all(tmp_path / "assets", tmp_path / "parquet")

    report = run_checks(tmp_path / "parquet")

    assert report["status"] == STATUS_ERROR
    assert "1 linha(s) rejeitada(s)" in messages(report)
    with pytest.raises(RuntimeError, match="qualidade"):
        load_snapshot(tmp_path / "parquet", tmp_path / "db")
    database = load_snapshot(tmp_path / "parquet", tmp_path / "db", ignore_quality=True)
    assert database.exists()


def test_duplicated_establishment_is_an_error(tmp_path):
    write_snapshot(tmp_path / "assets")
    estab = tmp_path / "assets" / ESTAB_FILE
    append_line(estab, estab.read_bytes().decode("latin-1").splitlines()[0])
    convert_all(tmp_path / "assets", tmp_path / "parquet")

    report = run_checks(tmp_path / "parquet")

    assert report["status"] == STATUS_ERROR
    assert "estabelecimentos: 1 chave(s) duplicada(s)" in messages(report)


def test_partner_layout_change_is_flagged(tmp_path):
    write_snapshot(tmp_path / "assets", snapshot="202610", partner_layout="completo")
    write_snapshot(tmp_path / "assets", snapshot="202611", partner_layout="radical")
    convert_all(tmp_path / "assets", tmp_path / "parquet")

    run_checks(tmp_path / "parquet", "2026-10")
    report = run_checks(tmp_path / "parquet", "2026-11")

    assert report["status"] == STATUS_WARNING
    assert report["comparado_com"] == "202610"
    assert "mudanca de layout em cnpj_cpf_socio" in messages(report)
