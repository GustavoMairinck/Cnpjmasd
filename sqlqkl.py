import polars as pl
import psycopg2

# Lê o parquet
df = pl.read_parquet(
    "data/parquet/estabelecimentos/snapshot=2026-01/estabelecimentos.parquet"
)

# Converte para pandas (para copy)
pdf = df.to_pandas()

conn = psycopg2.connect(
    host="localhost",
    dbname="seu_banco",
    user="seu_usuario",
    password="sua_senha",
)

cur = conn.cursor()

from io import StringIO

buffer = StringIO()
pdf.to_csv(buffer, index=False, header=False)
buffer.seek(0)

cur.copy_expert(
    """
    COPY estabelecimentos FROM STDIN
    WITH (FORMAT csv, DELIMITER ',', NULL '')
    """,
    buffer,
)

conn.commit()
cur.close()
conn.close()