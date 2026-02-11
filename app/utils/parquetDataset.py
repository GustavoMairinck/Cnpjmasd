from parquetConverter import normalize_folder_to_parquet
from pathlib import Path

parquet_base = "app\data\parquet"

out_empresas = normalize_folder_to_parquet(
    dataset = "empresas",
    csv_folder = Path(r"E:\Ic\app\data\assets\empresas"),
    parquet_base = parquet_base,         
    snapshot="202601" 
)

out_estabeleciemntos = normalize_folder_to_parquet(
    dataset = "estabelecimentos",
    csv_folder = Path(r"E:\Ic\app\data\assets\estabelecimentos"),
    parquet_base = parquet_base,         
    snapshot="202601" 
)

out_socios = normalize_folder_to_parquet(
    dataset = "socios",
    csv_folder = Path(r"E:\Ic\app\data\assets\socios"),
    parquet_base = parquet_base,         
    snapshot="202601" 
)








