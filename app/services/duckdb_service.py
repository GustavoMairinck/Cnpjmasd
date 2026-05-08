import duckdb

con = duckdb.connect("app/data/db_producao/app.duckdb")



con.execute("""
    CREATE TABLE IF NOT EXISTS  empresas  AS
    SELECT
            
        column_1 AS cnpj_basico,
        column_2 AS razao_social,
        column_3 AS capital_social,
        column_4 AS porte_empresa,

    FROM read_parquet('app\data\parquet\empresas\V202601\empresas.parquet')
        """)

resultado = con.execute("""
    SELECT *
    FROM empresas
    WHERE cnpj_basico = '41273590'
    LIMIT 10
    """).fetchall()
 

print(resultado)

con.close()