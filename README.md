# CNPJ Receita Federal

Projeto para baixar os arquivos publicos de CNPJ da Receita Federal,
converter os CSVs para Parquet, carregar os dados em SQLite e gerar uma base
local de vinculos empresariais consultavel por CNPJ.

## O que o projeto faz

- Baixa os arquivos ZIP da competencia mais recente disponivel no WebDAV
  publico da Receita Federal.
- Extrai os arquivos para `app/data/assets/{dataset}/VYYYYMM`.
- Converte os CSVs extraidos para Parquet em
  `app/data/parquet/{dataset}/VYYYYMM`.
- Carrega os Parquets em `app/database/cnpj-base.db`.
- Gera vinculos entre empresas, socios, enderecos, telefones e e-mails.
- Consulta um CNPJ pelo terminal, calculando o relatorio e o IC sob demanda.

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

Carregue os Parquets no SQLite:

```bash
python app/services/load_receita_parquet_to_sqlite.py
```

Gere a base relacional de vinculos:

```bash
python app/services/generate_relationship_tables.py
```

Para validar rapidamente em poucos registros:

```bash
python app/services/generate_relationship_tables.py --limit-rows 10000
```

Consulte um CNPJ basico ou completo:

```bash
python app/services/generate_relationship_tables.py --cnpj 41273590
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

Depois da carga, o SQLite fica em:

```text
app/database/cnpj-base.db
```

## Relacionamentos gerados

A geracao relacional agora segue o modelo de consulta por subgrafo: o script
nao calcula o resultado final para todas as empresas. Ele cria uma base de
vinculos indexada e deixa o relatorio completo para o momento da pesquisa.

Tabelas principais:

- `ligacao`: vinculos estruturais de socios e matriz/filial.
- `link_ete`: vinculos compartilhados de endereco, telefone e email.
- `relationship_target_stats`: contagem de empresas e estabelecimentos por
  entidade intermediaria.

Tipos de entidade:

- `SOCIO`
- `ENDERECO`
- `TELEFONE`
- `EMAIL`

Enderecos, telefones e e-mails so entram quando sao compartilhados por mais de
uma empresa e por ate 1000 empresas. Esse corte remove dados genericos demais
e reduz o volume gravado. Socios entram integralmente, pois tambem compoem a
estrutura societaria da empresa consultada.

Uma empresa A e considerada relacionada a uma empresa B quando ambas apontam
para a mesma entidade intermediaria, por exemplo o mesmo socio, telefone,
endereco ou e-mail.

## Consulta por CNPJ

A consulta local faz quatro coisas:

1. Busca os dados cadastrais da empresa em `empresas` e `estabelecimentos`.
2. Busca os vinculos diretos em `ligacao` e `link_ete`.
3. Encontra outras empresas que compartilham os mesmos vinculos.
4. Calcula o IC e imprime o resumo no terminal.

Esse modelo evita materializar `company_relationship_scores` para dezenas de
milhoes de empresas antes de saber qual CNPJ sera pesquisado.

## Criterios e pesos do IC

O Indice de Confiabilidade Empresarial e uma medida heuristica e explicavel.
Ele nao deve ser interpretado como prova de fraude, mas como um indicador
cadastral-relacional para priorizar analises.

Pesos iniciais:

- Situacao cadastral: 25%.
- Consistencia cadastral: 20%.
- Relacionamentos societarios: 25%.
- Dados compartilhados: 20%.
- Metrica simples de grafo: 10%.

A formula inicial e:

```text
IC =
0,25 * Score Situacao Cadastral +
0,20 * Score Consistencia Cadastral +
0,25 * Score Societario +
0,20 * Score Dados Compartilhados +
0,10 * Score Grafo
```

Escala:

```text
0 a 39   = baixa confiabilidade
40 a 69  = confiabilidade moderada
70 a 100 = alta confiabilidade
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
