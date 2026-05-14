# CNPJ Receita Federal

Projeto simples para baixar os arquivos publicos de CNPJ da Receita Federal, extrair os CSVs e converter os dados para Parquet.

## O que o projeto faz

- Baixa os arquivos ZIP da competencia mais recente disponivel no WebDAV publico da Receita Federal.
- Faz os downloads em paralelo com 3 workers.
- Extrai os arquivos para `app/data/assets/{dataset}/VYYYYMM`.
- Converte os CSVs extraidos para Parquet em `app/data/parquet/{dataset}/VYYYYMM`.
- Permite consultar os Parquets com DuckDB.

## Requisitos

- Python 3.11 ou superior
- Dependencias listadas em `requirements.txt`

## Instalacao

Crie e ative um ambiente virtual:

```bash
python -m venv .venv
```

No Windows:

```bash
.venv\Scripts\activate
```

No Linux/macOS:

```bash
source .venv/bin/activate
```

Instale as dependencias:

```bash
pip install -r requirements.txt
```

## Como usar

Baixe e extraia os arquivos da Receita:

```bash
python app/services/download_receita_files.py
```

Converta os CSVs extraidos para Parquet:

```bash
python app/services/convert_receita_to_parquet.py
```

Execute a consulta de exemplo com DuckDB:

```bash
python app/services/duckdb_service.py
```

## Estrutura dos dados

Depois do download, os CSVs ficam em:

```text
app/data/assets/{dataset}/VYYYYMM
```

Depois da conversao, os Parquets ficam em:

```text
app/data/parquet/{dataset}/VYYYYMM/{dataset}.parquet
```

Exemplo:

```text
app/data/parquet/empresas/V202601/empresas.parquet
```

## Datasets reconhecidos

- `empresas`
- `estabelecimentos`
- `socios`
- `simples`
- `cnaes`
- `motivos`
- `municipios`
- `naturezas`
- `paises`
- `qualificacoes`

## Observacoes

Os arquivos da Receita Federal podem ser grandes. O diretorio `app/data/` esta no `.gitignore`, entao os dados baixados, extraidos, bancos locais e Parquets gerados nao entram no repositorio.
