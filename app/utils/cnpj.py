from pathlib import Path
from datetime import datetime, UTC
import json
import polars as pl


ESTABELECIMENTOS_SCHEMA = {
    "cnpj_basico": pl.Utf8,
    "cnpj_ordem": pl.Utf8,
    "cnpj_dv": pl.Utf8,
    "identificador_matriz_filial": pl.Utf8,
    "nome_fantasia": pl.Utf8,
    "situacao_cadastral": pl.Utf8,
    "data_situacao_cadastral": pl.Utf8,
    "motivo_situacao_cadastral": pl.Utf8,
    "nome_cidade_exterior": pl.Utf8,
    "pais": pl.Utf8,
    "data_inicio_atividade": pl.Utf8,
    "cnae_fiscal_principal": pl.Utf8,
    "cnae_fiscal_secundaria": pl.Utf8,
    "tipo_logradouro": pl.Utf8,
    "logradouro": pl.Utf8,
    "numero": pl.Utf8,
    "complemento": pl.Utf8,
    "bairro": pl.Utf8,
    "cep": pl.Utf8,
    "uf": pl.Utf8,
    "municipio": pl.Utf8,
    "ddd1": pl.Utf8,
    "telefone1": pl.Utf8,
    "ddd2": pl.Utf8,
    "telefone2": pl.Utf8,
    "ddd_fax": pl.Utf8,
    "fax": pl.Utf8,
    "email": pl.Utf8,
    "situacao_especial": pl.Utf8,
    "data_situacao_especial": pl.Utf8,
}

def normalize_folder_to_parquet(
    csv_folder: Path,
    parquet_base: Path | None = None,
    snapshot: str = "2026-01",
) -> Path:

    csv_folder = Path(csv_folder)

    if not csv_folder.exists():
        raise FileNotFoundError(f"Pasta não encontrada: {csv_folder}")

    csv_files = sorted(p for p in csv_folder.iterdir() if p.is_file())

    if not csv_files:
        raise RuntimeError(f"Nenhum arquivo encontrado em {csv_folder}")

    parquet_base = Path(parquet_base or "data/parquet")

    parquet_dir = parquet_base / "estabelecimentos" / f"snapshot={snapshot}"
    parquet_dir.mkdir(parents=True, exist_ok=True)

    parquet_file = parquet_dir / "estabelecimentos.parquet"

    print(f"📁 Entrada : {csv_folder}")
    print(f"📦 Saída   : {parquet_file}")
    print(f"📄 Arquivos: {len(csv_files)}")

    lazy_frames = []

    for csv_file in csv_files:
        print(f"▶ Processando {csv_file.name}")

        lf = pl.scan_csv(
            csv_file,
            has_header=False,
            separator=";",
            encoding="utf8-lossy",
            infer_schema=False,
            new_columns=list(ESTABELECIMENTOS_SCHEMA.keys()),
            schema_overrides=ESTABELECIMENTOS_SCHEMA,
            low_memory=True,
        )



        lazy_frames.append(lf)

    lf_all = pl.concat(lazy_frames, how="vertical")
    
    lflf = lf_all.drop(["data_situacao_especial"])

    print("💾 Gravando parquet (streaming)...")
    lflf.sink_parquet(
        parquet_file,
        compression="zstd",
    )

    manifest = {
        "dataset": "estabelecimentos",
        "snapshot": snapshot,
        "files": [p.name for p in csv_files],
        "created_at": datetime.now(UTC).isoformat(),
        "parquet_file": str(parquet_file),
    }

    manifest_path = parquet_dir / "manifest.json"
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)

    print("✅ Dataset parquet criado com sucesso")
    return parquet_file


csv_folder = Path(r"E:\Ic\app\data\assets\estabelecimentos")

parquet_base = ".\\data\\parquet"


out = normalize_folder_to_parquet(
    csv_folder=csv_folder,
    parquet_base=parquet_base
)




