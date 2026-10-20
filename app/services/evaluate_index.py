from __future__ import annotations

import argparse
import csv
import io
import random
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from typing import Iterable

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.services.cnpj_report import (  # noqa: E402
    MAX_SHARED_COMPANIES,
    WEIGHTS,
    build_report,
    classify,
    composite_index,
)
from app.services.common import configure_terminal, connect_database, resolve_database  # noqa: E402


RANDOM_WEIGHT_SCENARIOS = 200
WEIGHT_PERTURBATION = 0.5
PRECISION_AT = (50, 100, 500)


def main(argv: list[str] | None = None) -> None:
    configure_terminal()
    args = parse_args(argv)
    database = resolve_database(args.database)

    with closing(connect_database(database)) as connection:
        if args.command == "sensitivity":
            run_sensitivity(connection, args.sample, args.seed, args.max_shared)
        else:
            run_sanctions(connection, args.file, args.sample, args.seed, args.max_shared)


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Avalia o Indice de Confiabilidade.")
    parser.add_argument("--database", help="Banco SQLite. Padrao: o mais recente.")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--max-shared", type=int, default=MAX_SHARED_COMPANIES)
    commands = parser.add_subparsers(dest="command", required=True)

    sensitivity = commands.add_parser(
        "sensitivity",
        help="Mede quanto o ranking do IC muda quando os pesos variam.",
    )
    sensitivity.add_argument("--sample", type=int, default=2000)

    sanctions = commands.add_parser(
        "sanctions",
        help="Compara o IC de empresas sancionadas (CEIS/CNEP) com uma amostra aleatoria.",
    )
    sanctions.add_argument(
        "--file",
        action="append",
        required=True,
        help="CSV do CEIS ou CNEP baixado do Portal da Transparencia (pode repetir).",
    )
    sanctions.add_argument("--sample", type=int, default=2000)
    return parser.parse_args(argv)


def sample_companies(
    connection: sqlite3.Connection,
    size: int,
    seed: int,
    exclude: set[str] | None = None,
) -> list[str]:
    exclude = exclude or set()
    max_rowid = connection.execute("SELECT max(rowid) FROM empresas").fetchone()[0] or 0
    total = connection.execute("SELECT count(*) FROM empresas").fetchone()[0]
    size = min(size, max(0, total - len(exclude)))
    rng = random.Random(seed)
    chosen: dict[str, None] = {}
    attempts = 0

    while len(chosen) < size and attempts < size * 50:
        attempts += 1
        row = connection.execute(
            "SELECT cnpj_basico FROM empresas WHERE rowid >= ? ORDER BY rowid LIMIT 1",
            (rng.randint(1, max_rowid),),
        ).fetchone()
        if row and row[0] not in exclude:
            chosen[row[0]] = None

    return list(chosen)


def component_table(
    connection: sqlite3.Connection,
    companies: Iterable[str],
    max_shared: int,
) -> dict[str, dict[str, float]]:
    lookups: dict[str, dict[str, str]] = {}
    table: dict[str, dict[str, float]] = {}
    for cnpj_basico in companies:
        try:
            report = build_report(
                connection,
                cnpj_basico,
                max_shared_companies=max_shared,
                related_limit=0,
                evidence_limit=0,
                lookups=lookups,
            )
        except RuntimeError:
            continue
        table[cnpj_basico] = report["componentes"]
    return table


def ranks(values: list[float]) -> list[float]:
    order = sorted(range(len(values)), key=values.__getitem__)
    result = [0.0] * len(values)
    position = 0
    while position < len(order):
        end = position
        while end + 1 < len(order) and values[order[end + 1]] == values[order[position]]:
            end += 1
        average = (position + end) / 2 + 1
        for index in order[position : end + 1]:
            result[index] = average
        position = end + 1
    return result


def spearman(left: list[float], right: list[float]) -> float:
    rank_left, rank_right = ranks(left), ranks(right)
    n = len(left)
    mean_left, mean_right = sum(rank_left) / n, sum(rank_right) / n
    covariance = sum((a - mean_left) * (b - mean_right) for a, b in zip(rank_left, rank_right))
    spread_left = sum((a - mean_left) ** 2 for a in rank_left) ** 0.5
    spread_right = sum((b - mean_right) ** 2 for b in rank_right) ** 0.5
    if spread_left == 0 or spread_right == 0:
        return 1.0
    return covariance / (spread_left * spread_right)


def weight_scenarios(seed: int) -> list[tuple[str, dict[str, float]]]:
    scenarios: list[tuple[str, dict[str, float]]] = [
        ("pesos iguais", {key: 1.0 for key in WEIGHTS}),
    ]
    for key in WEIGHTS:
        for factor in (1 - WEIGHT_PERTURBATION, 1 + WEIGHT_PERTURBATION):
            weights = dict(WEIGHTS)
            weights[key] *= factor
            scenarios.append((f"{key} x{factor:g}", weights))
        scenarios.append((f"sem {key}", {k: (0.0 if k == key else v) for k, v in WEIGHTS.items()}))

    rng = random.Random(seed)
    for index in range(RANDOM_WEIGHT_SCENARIOS):
        # Dirichlet(1, ..., 1): pesos aleatorios uniformes no simplex.
        draws = [rng.expovariate(1.0) for _ in WEIGHTS]
        scenarios.append(
            (f"aleatorio {index + 1}", {key: draw for key, draw in zip(WEIGHTS, draws)})
        )
    return scenarios


def run_sensitivity(
    connection: sqlite3.Connection,
    sample: int,
    seed: int,
    max_shared: int,
) -> None:
    companies = sample_companies(connection, sample, seed)
    table = component_table(connection, companies, max_shared)
    if len(table) < 3:
        raise RuntimeError("Amostra pequena demais para a analise de sensibilidade.")

    baseline = [composite_index(components) for components in table.values()]
    baseline_classes = [classify(value) for value in baseline]
    print(f"Amostra: {len(table)} empresa(s) | seed={seed}")
    print("cenario                      spearman  mudou_classe")

    random_rhos: list[float] = []
    random_changes: list[float] = []
    for name, weights in weight_scenarios(seed):
        values = [composite_index(components, weights) for components in table.values()]
        rho = spearman(baseline, values)
        changed = sum(
            1 for value, before in zip(values, baseline_classes) if classify(value) != before
        ) / len(values)
        if name.startswith("aleatorio"):
            random_rhos.append(rho)
            random_changes.append(changed)
            continue
        print(f"{name:28s} {rho:8.3f}  {changed:11.1%}")

    random_rhos.sort()
    random_changes.sort()
    middle = len(random_rhos) // 2
    print(
        f"{RANDOM_WEIGHT_SCENARIOS} pesos aleatorios: spearman min={random_rhos[0]:.3f} "
        f"mediana={random_rhos[middle]:.3f} | mudou_classe mediana={random_changes[middle]:.1%} "
        f"max={random_changes[-1]:.1%}"
    )


def read_sanctioned_companies(paths: list[str]) -> set[str]:
    companies: set[str] = set()
    for path in paths:
        raw = Path(path).read_bytes()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("latin-1")

        sample = text[:4096]
        delimiter = ";" if sample.count(";") >= sample.count(",") else ","
        reader = csv.reader(io.StringIO(text), delimiter=delimiter)
        header = [column.strip().upper() for column in next(reader, [])]
        document_columns = [index for index, name in enumerate(header) if "CNPJ" in name]
        person_columns = [index for index, name in enumerate(header) if "TIPO" in name and "PESSOA" in name]
        if not document_columns:
            raise RuntimeError(f"{path}: nenhuma coluna com 'CNPJ' no cabecalho.")

        for row in reader:
            if person_columns and len(row) > person_columns[0]:
                kind = row[person_columns[0]].strip().upper()
                if kind and not kind.startswith("J"):
                    continue
            for index in document_columns:
                if index >= len(row):
                    continue
                document = re.sub(r"[^0-9A-Za-z]", "", row[index]).upper()
                if len(document) == 14:
                    companies.add(document[:8])
    return companies


def auc(positives: list[float], negatives: list[float]) -> float:
    # Probabilidade de uma sancionada ter risco maior que uma aleatoria
    # (Mann-Whitney, empates contam meio).
    values = positives + negatives
    rank_values = ranks(values)
    rank_sum = sum(rank_values[: len(positives)])
    n_pos, n_neg = len(positives), len(negatives)
    return (rank_sum - n_pos * (n_pos + 1) / 2) / (n_pos * n_neg)


def run_sanctions(
    connection: sqlite3.Connection,
    files: list[str],
    sample: int,
    seed: int,
    max_shared: int,
) -> None:
    sanctioned = read_sanctioned_companies(files)
    present = [
        cnpj
        for cnpj in sorted(sanctioned)
        if connection.execute("SELECT 1 FROM empresas WHERE cnpj_basico = ?", (cnpj,)).fetchone()
    ]
    if len(present) > sample:
        present = random.Random(seed).sample(present, sample)

    positives = component_table(connection, present, max_shared)
    negatives = component_table(
        connection,
        sample_companies(connection, sample, seed, exclude=sanctioned),
        max_shared,
    )
    if not positives or not negatives:
        raise RuntimeError("Sem empresas suficientes para comparar.")

    print(f"Sancionadas no CSV: {len(sanctioned)} | na base: {len(positives)}")
    print(f"Amostra aleatoria (nao sancionadas): {len(negatives)}")
    print()
    print("risco (100 - score)      AUC")

    def risk(table: dict[str, dict[str, float]], key: str | None) -> list[float]:
        if key is None:
            return [100 - composite_index(components) for components in table.values()]
        return [100 - components[key] for components in table.values()]

    for key in (None, *WEIGHTS):
        value = auc(risk(positives, key), risk(negatives, key))
        print(f"{'IC' if key is None else key:22s} {value:6.3f}")

    scored = sorted(
        [(score, 1) for score in risk(positives, None)]
        + [(score, 0) for score in risk(negatives, None)],
        key=lambda item: -item[0],
    )
    base_rate = len(positives) / len(scored)
    print()
    print(f"Taxa base no conjunto avaliado: {base_rate:.1%}")
    for k in PRECISION_AT:
        if k <= len(scored):
            hits = sum(label for _, label in scored[:k])
            print(f"Precisao nos {k} de maior risco: {hits / k:.1%}")
    print()
    print(
        "Obs.: o conjunto de sancionadas nao e uma amostra aleatoria de fraudes, e a "
        "situacao cadastral pode refletir a propria sancao. Leia o AUC por componente "
        "antes de tirar conclusoes do IC."
    )


if __name__ == "__main__":
    main()
