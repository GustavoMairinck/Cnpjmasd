from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.services.common import (  # noqa: E402
    CPU_COUNT,
    DEFAULT_PARQUET_DIR,
    normalize_snapshot,
    snapshot_folder,
    snapshot_from_folder,
    sql_string,
)
from app.services.convert_receita_to_parquet import (  # noqa: E402
    DATASET_COLUMNS,
    rejects_file,
)


REQUIRED_DATASETS = ("empresas", "estabelecimentos", "socios")
MAX_REJECTED_SHARE = 0.001
MAX_ROW_COUNT_CHANGE = 0.10
MAX_SHARE_CHANGE = 0.05
MAX_PARTNER_LAYOUT_CHANGE = 0.20
MAX_ORPHAN_SHARE = 0.01
STATUS_OK = "ok"
STATUS_WARNING = "aviso"
STATUS_ERROR = "erro"


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    report = run_checks(DEFAULT_PARQUET_DIR, args.snapshot)
    print_report(report)
    if report["status"] == STATUS_ERROR:
        raise SystemExit(1)


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Confere os Parquets de uma competencia (linhas rejeitadas, chaves "
            "duplicadas, campos vazios) e compara com a competencia anterior."
        )
    )
    parser.add_argument(
        "--snapshot",
        help="Competencia AAAA-MM. Padrao: a mais recente com empresas, estabelecimentos e socios.",
    )
    return parser.parse_args(argv)


def quality_dir(parquet_dir: Path) -> Path:
    return parquet_dir / "_qualidade"


def report_path(parquet_dir: Path, snapshot: str) -> Path:
    return quality_dir(parquet_dir) / f"{snapshot_folder(snapshot)}.json"


def read_report(parquet_dir: Path, snapshot: str) -> dict[str, Any] | None:
    path = report_path(parquet_dir, snapshot)
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def available_parquets(parquet_dir: Path, snapshot: str) -> dict[str, Path]:
    folder = snapshot_folder(snapshot)
    return {
        dataset: path
        for dataset in DATASET_COLUMNS
        if (path := parquet_dir / dataset / folder / f"{dataset}.parquet").exists()
    }


def latest_complete_snapshot(parquet_dir: Path) -> str:
    snapshots = {
        snapshot_from_folder(path.parent.name)
        for path in (parquet_dir / "empresas").glob("V*/empresas.parquet")
    }
    complete = [
        snapshot
        for snapshot in snapshots
        if all(dataset in available_parquets(parquet_dir, snapshot) for dataset in REQUIRED_DATASETS)
    ]
    if not complete:
        raise RuntimeError("Nenhuma competencia com empresas, estabelecimentos e socios em Parquet.")
    return max(complete)


def previous_report(parquet_dir: Path, snapshot: str) -> dict[str, Any] | None:
    earlier = sorted(
        path
        for path in quality_dir(parquet_dir).glob("V*.json")
        if snapshot_from_folder(path.stem) < snapshot
    )
    if not earlier:
        return None
    return json.loads(earlier[-1].read_text(encoding="utf-8"))


def run_checks(parquet_dir: Path, snapshot: str | None = None) -> dict[str, Any]:
    snapshot = normalize_snapshot(snapshot) if snapshot else latest_complete_snapshot(parquet_dir)
    metrics = collect_metrics(parquet_dir, snapshot)
    previous = previous_report(parquet_dir, snapshot)
    issues = evaluate(metrics, previous["metricas"] if previous else None)

    if any(issue["nivel"] == STATUS_ERROR for issue in issues):
        status = STATUS_ERROR
    elif issues:
        status = STATUS_WARNING
    else:
        status = STATUS_OK

    report = {
        "snapshot": snapshot,
        "status": status,
        "gerado_em": time.strftime("%Y-%m-%d %H:%M:%S"),
        "comparado_com": previous["snapshot"] if previous else None,
        "problemas": issues,
        "metricas": metrics,
    }
    path = report_path(parquet_dir, snapshot)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def blank_share(column: str) -> str:
    return f"avg(CASE WHEN trim(coalesce({column}, '')) = '' THEN 1.0 ELSE 0.0 END)"


def collect_metrics(parquet_dir: Path, snapshot: str) -> dict[str, Any]:
    import duckdb

    parquets = available_parquets(parquet_dir, snapshot)
    metrics: dict[str, Any] = {"linhas": {}, "rejeitadas": {}, "ausentes": []}

    with duckdb.connect() as connection:
        connection.execute(f"SET threads = {CPU_COUNT}")
        sources = {dataset: f"read_parquet({sql_string(path)})" for dataset, path in parquets.items()}

        for dataset in DATASET_COLUMNS:
            if dataset not in parquets:
                metrics["ausentes"].append(dataset)
                continue
            metrics["linhas"][dataset] = connection.execute(
                f"SELECT count(*) FROM {sources[dataset]}"
            ).fetchone()[0]
            rejects = rejects_file(parquets[dataset])
            metrics["rejeitadas"][dataset] = (
                json.loads(rejects.read_text(encoding="utf-8"))["rejeitadas"]
                if rejects.exists()
                else None
            )

        if "empresas" in sources:
            row = connection.execute(
                f"""
                SELECT
                    count(*) - count(DISTINCT cnpj_basico),
                    {blank_share("cnpj_basico")},
                    {blank_share("razao_social")}
                FROM {sources["empresas"]}
                """
            ).fetchone()
            metrics["empresas"] = {
                "duplicadas": row[0],
                "sem_cnpj": row[1] or 0.0,
                "sem_razao_social": row[2] or 0.0,
            }

        if "estabelecimentos" in sources:
            row = connection.execute(
                f"""
                SELECT
                    count(*) - count(DISTINCT cnpj_basico || cnpj_ordem || cnpj_dv),
                    {blank_share("cnpj_basico")},
                    avg(CASE WHEN regexp_matches(cnpj_basico || cnpj_ordem, '[A-Z]') THEN 1.0 ELSE 0.0 END),
                    {blank_share("uf")},
                    {blank_share("municipio")},
                    {blank_share("telefone_1")},
                    {blank_share("correio_eletronico")}
                FROM {sources["estabelecimentos"]}
                """
            ).fetchone()
            situations = connection.execute(
                f"""
                SELECT
                    coalesce(nullif(ltrim(trim(situacao_cadastral), '0'), ''), '?') AS codigo,
                    count(*) / sum(count(*)) OVER () AS parcela
                FROM {sources["estabelecimentos"]}
                GROUP BY codigo
                ORDER BY codigo
                """
            ).fetchall()
            metrics["estabelecimentos"] = {
                "duplicadas": row[0],
                "sem_cnpj": row[1] or 0.0,
                "alfanumericos": row[2] or 0.0,
                "sem_uf": row[3] or 0.0,
                "sem_municipio": row[4] or 0.0,
                "sem_telefone": row[5] or 0.0,
                "sem_email": row[6] or 0.0,
                "situacao": {code: share for code, share in situations},
            }

        if "socios" in sources:
            row = connection.execute(
                f"""
                SELECT
                    {blank_share("cnpj_basico")},
                    {blank_share("nome_socio_razao_social")}
                FROM {sources["socios"]}
                """
            ).fetchone()
            # Distribuicao do tamanho do documento do socio PJ: detecta mudancas
            # de layout como a de ago/2026 (CNPJ completo -> radical).
            layout = connection.execute(
                f"""
                SELECT
                    CASE length(trim(coalesce(cnpj_cpf_socio, '')))
                        WHEN 14 THEN 'completo'
                        WHEN 8 THEN 'radical'
                        ELSE 'outro'
                    END AS formato,
                    count(*) / sum(count(*)) OVER () AS parcela
                FROM {sources["socios"]}
                WHERE trim(identificador_socio) = '1'
                GROUP BY formato
                ORDER BY formato
                """
            ).fetchall()
            metrics["socios"] = {
                "sem_cnpj": row[0] or 0.0,
                "sem_nome": row[1] or 0.0,
                "documento_socio_pj": {name: share for name, share in layout},
            }

        if "empresas" in sources:
            for dataset in ("estabelecimentos", "socios"):
                if dataset not in sources:
                    continue
                orphan = connection.execute(
                    f"""
                    SELECT avg(CASE WHEN e.cnpj_basico IS NULL THEN 1.0 ELSE 0.0 END)
                    FROM {sources[dataset]} AS d
                    LEFT JOIN (SELECT DISTINCT cnpj_basico FROM {sources["empresas"]}) AS e
                        USING (cnpj_basico)
                    """
                ).fetchone()[0]
                metrics[dataset]["sem_empresa"] = orphan or 0.0

    return metrics


def issue(level: str, message: str) -> dict[str, str]:
    return {"nivel": level, "mensagem": message}


def evaluate(metrics: dict[str, Any], previous: dict[str, Any] | None) -> list[dict[str, str]]:
    issues: list[dict[str, str]] = []

    for dataset in REQUIRED_DATASETS:
        if not metrics["linhas"].get(dataset):
            issues.append(issue(STATUS_ERROR, f"{dataset}: parquet ausente ou vazio"))

    for dataset, rejected in metrics["rejeitadas"].items():
        rows = metrics["linhas"].get(dataset) or 0
        if rejected is None:
            issues.append(issue(STATUS_WARNING, f"{dataset}: sem registro de linhas rejeitadas (reconverta)"))
        elif rejected and rejected / (rows + rejected) > MAX_REJECTED_SHARE:
            issues.append(
                issue(STATUS_ERROR, f"{dataset}: {rejected} linha(s) rejeitada(s) na conversao")
            )
        elif rejected:
            issues.append(
                issue(STATUS_WARNING, f"{dataset}: {rejected} linha(s) rejeitada(s) na conversao")
            )

    for dataset in ("empresas", "estabelecimentos"):
        values = metrics.get(dataset)
        if not values:
            continue
        if values["duplicadas"]:
            issues.append(
                issue(STATUS_ERROR, f"{dataset}: {values['duplicadas']} chave(s) duplicada(s)")
            )
        if values["sem_cnpj"]:
            issues.append(issue(STATUS_ERROR, f"{dataset}: {values['sem_cnpj']:.2%} sem CNPJ basico"))

    for dataset in ("estabelecimentos", "socios"):
        orphan = (metrics.get(dataset) or {}).get("sem_empresa", 0.0)
        if orphan > MAX_ORPHAN_SHARE:
            issues.append(
                issue(STATUS_WARNING, f"{dataset}: {orphan:.2%} das linhas sem empresa correspondente")
            )

    if previous is None:
        return issues

    for dataset, rows in metrics["linhas"].items():
        before = previous.get("linhas", {}).get(dataset)
        if before and abs(rows - before) / before > MAX_ROW_COUNT_CHANGE:
            issues.append(
                issue(STATUS_WARNING, f"{dataset}: {before} -> {rows} linhas ({(rows - before) / before:+.1%})")
            )

    for dataset in ("empresas", "estabelecimentos", "socios"):
        current, before = metrics.get(dataset) or {}, previous.get(dataset) or {}
        for name, value in current.items():
            if isinstance(value, float) and isinstance(before.get(name), float):
                if abs(value - before[name]) > MAX_SHARE_CHANGE:
                    issues.append(
                        issue(STATUS_WARNING, f"{dataset}.{name}: {before[name]:.1%} -> {value:.1%}")
                    )

    for name, limit, label in (
        ("situacao", MAX_SHARE_CHANGE, "estabelecimentos.situacao"),
        ("documento_socio_pj", MAX_PARTNER_LAYOUT_CHANGE, "socios.documento_socio_pj"),
    ):
        dataset = "socios" if name == "documento_socio_pj" else "estabelecimentos"
        current = (metrics.get(dataset) or {}).get(name) or {}
        before = (previous.get(dataset) or {}).get(name) or {}
        for key in sorted(set(current) | set(before)):
            delta = current.get(key, 0.0) - before.get(key, 0.0)
            if abs(delta) > limit:
                message = f"{label}[{key}]: {before.get(key, 0.0):.1%} -> {current.get(key, 0.0):.1%}"
                if name == "documento_socio_pj":
                    message += " (possivel mudanca de layout em cnpj_cpf_socio)"
                issues.append(issue(STATUS_WARNING, message))

    return issues


def print_report(report: dict[str, Any]) -> None:
    metrics = report["metricas"]
    compared = f" (comparado com {report['comparado_com']})" if report["comparado_com"] else ""
    print(f"Competencia {report['snapshot']}: {report['status'].upper()}{compared}")
    for dataset, rows in metrics["linhas"].items():
        rejected = metrics["rejeitadas"].get(dataset)
        print(f"- {dataset}: {rows} linha(s), {rejected if rejected is not None else '?'} rejeitada(s)")
    if report["problemas"]:
        print()
        for item in report["problemas"]:
            print(f"[{item['nivel']}] {item['mensagem']}")


if __name__ == "__main__":
    main()
