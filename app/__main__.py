from __future__ import annotations

import importlib
import sys


COMMANDS = {
    "download": ("app.services.download_receita_files", "baixa e extrai os ZIPs da Receita"),
    "convert": ("app.services.convert_receita_to_parquet", "converte os CSVs para Parquet"),
    "check": ("app.services.quality_checks", "confere a qualidade dos Parquets da competencia"),
    "load": ("app.services.load_receita_parquet_to_sqlite", "carrega os Parquets no SQLite"),
    "generate": ("app.services.generate_relationship_tables", "gera as tabelas de vinculo"),
    "query": ("app.services.cnpj_report", "consulta um CNPJ e calcula o IC"),
    "evaluate": ("app.services.evaluate_index", "sensibilidade dos pesos e validacao CEIS/CNEP"),
}
PIPELINE = ("download", "convert", "check", "load", "generate")


def usage() -> str:
    lines = ["uso: python -m app <comando> [opcoes]", "", "comandos:"]
    lines += [f"  {name:9s} {description}" for name, (_, description) in COMMANDS.items()]
    lines.append(f"  {'pipeline':9s} executa {' -> '.join(PIPELINE)} com as opcoes padrao")
    lines.append("")
    lines.append("Use python -m app <comando> --help para ver as opcoes de cada comando.")
    return "\n".join(lines)


def run(command: str, argv: list[str]) -> None:
    module_name, _ = COMMANDS[command]
    importlib.import_module(module_name).main(argv)


def main(argv: list[str] | None = None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] in {"-h", "--help", "help"}:
        print(usage())
        return

    command, rest = argv[0], argv[1:]
    if command == "pipeline":
        for step in PIPELINE:
            print(f"\n=== {step} ===")
            run(step, [])
        return
    if command not in COMMANDS:
        print(f"comando desconhecido: {command}\n\n{usage()}", file=sys.stderr)
        raise SystemExit(2)
    run(command, rest)


if __name__ == "__main__":
    main()
