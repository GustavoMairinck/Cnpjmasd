from pathlib import Path
from datetime import datetime, UTC
import json
import polars as pl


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
            infer_schema=False,              # 🔴 DESLIGA inferência
            schema_overrides={              # 🔴 força tudo String
                f"column_{i}": pl.Utf8 for i in range(1, 31)
            },
            low_memory=True,
        )

        lf = lf.with_columns([
            pl.lit(snapshot).alias("snapshot"),
            pl.lit(csv_file.name).alias("source_file"),
        ])

        lazy_frames.append(lf)

    lf_all = pl.concat(lazy_frames, how="vertical")

    print("💾 Gravando parquet (streaming)...")
    lf_all.sink_parquet(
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


csv_folder = Path(r"E:\Ic\assets\estabelecimentos\202601")
out = normalize_folder_to_parquet(
    csv_folder=csv_folder,
    parquet_base=None,           # usa ./data/parquet por padrão
    snapshot="2026-01",
      # ou None
   # true tenta criar um .parquet único (não recomendado)
)




