# CNPJ Receita Federal

Projeto para baixar os arquivos publicos de CNPJ da Receita Federal,
converter os CSVs para Parquet, carregar os dados em SQLite e gerar uma base
local de vinculos empresariais consultavel por CNPJ.

## O que o projeto faz

- Baixa os arquivos ZIP da competencia mais recente disponivel no WebDAV
  publico da Receita Federal.
- Extrai os arquivos para `app/data/assets/{dataset}/VYYYYMM`.
- Converte os CSVs (Latin-1) para Parquet com DuckDB em
  `app/data/parquet/{dataset}/VYYYYMM`.
- Carrega os Parquets em um banco por competencia:
  `app/database/cnpj-VYYYYMM.db`.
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

Instale as dependencias com as versoes travadas (testadas):

```bash
pip install -r requirements.lock
```

Para rodar os testes, use o lock de desenvolvimento:

```bash
pip install -r requirements-dev.lock
```

### Dependencias

- `requirements.txt` e `requirements-dev.txt`: o que o projeto precisa, com
  teto na versao maior das bibliotecas de execucao (uma versao maior nova pode
  quebrar a API, como o Polars 2.0 fez com o codigo antigo).
- `requirements.lock` e `requirements-dev.lock`: versoes exatas com hashes,
  validas para Python 3.11+ em Linux, macOS e Windows.

Para atualizar as versoes travadas:

```bash
uv pip compile requirements.txt --universal --python-version 3.11 --generate-hashes -o requirements.lock
uv pip compile requirements-dev.txt --universal --python-version 3.11 --generate-hashes -o requirements-dev.lock
```

Depois de atualizar, rode `python -m pytest` antes de commitar.

## Como usar

Todos os passos ficam em uma CLI unica:

```bash
python -m app --help
```

Executar o pipeline inteiro (download, conversao, checagem, carga e vinculos):

```bash
python -m app pipeline
```

Ou cada passo separado:

```bash
python -m app download
python -m app convert
python -m app check
python -m app load
python -m app generate
```

Para validar rapidamente em poucos registros:

```bash
python -m app generate --limit-rows 10000
```

Consultar um CNPJ basico ou completo, numerico ou alfanumerico:

```bash
python -m app query 41273590
python -m app query 12.ABC.345/01DE-35
```

Saida em JSON e subgrafo em HTML:

```bash
python -m app query 41273590 --json
python -m app query 41273590 --html grafo.html
```

Os scripts em `app/services/` continuam executaveis diretamente, por exemplo
`python app/services/generate_relationship_tables.py --cnpj 41273590`.

### Retomada e reprocessamento

- `download`: grava `app/data/assets/zip/VYYYYMM/manifest.json` com tamanho,
  ETag (informados pelo WebDAV da Receita) e SHA-256 de cada ZIP, alem dos
  arquivos extraidos. Um ZIP so e reaproveitado se tamanho e ETag ainda
  conferem; se a Receita republicar o arquivo, ele e baixado de novo. Erros de
  rede e downloads incompletos sao repetidos ate 5 vezes. Downloads e
  extracoes sao gravados em `.part` e renomeados no fim.
- `convert`: pula Parquets mais novos que os CSVs. Use `--force` para refazer.
  Linhas com colunas faltando sao rejeitadas e registradas em
  `{dataset}.rejects.json`, ao lado do Parquet, em vez de abortar a conversao.
- `check`: confere a competencia e grava `app/data/parquet/_qualidade/VYYYYMM.json`
  (ver "Checagens de qualidade"). Termina com erro se algo bloquear a carga.
- `load`: cada competencia gera um banco proprio. O banco e montado em
  `cnpj-VYYYYMM.db.partial` e so ganha o nome final quando a carga termina.
  Se a competencia ja foi carregada, o passo e pulado (use `--force`).
  A carga e recusada se a checagem de qualidade tiver erros
  (use `--ignore-quality` para carregar mesmo assim).
  A tabela bruta `socios` nao e carregada: a geracao de vinculos le socios
  direto do Parquet e a consulta usa so `entidade`/`vinculo`. Para consultas
  SQL avulsas, use `--with-socios`.
- `generate`: usa o banco mais recente (ou `--database`). A geracao pode ser
  retomada com `--start-at` (`stage-ete`, `stage-socio`, `entidade`,
  `vinculo`, `cleanup`), desde que a area de preparo seja da mesma
  competencia e do mesmo `--limit-rows`.

## Estrutura dos dados

```text
app/data/assets/{dataset}/VYYYYMM/            CSVs extraidos
app/data/parquet/{dataset}/VYYYYMM/           Parquets convertidos
app/database/cnpj-VYYYYMM.db                  banco SQLite da competencia
app/database/cnpj-VYYYYMM-stage/              preparo da geracao (temporario)
```

## Checagens de qualidade

`python -m app check` le os Parquets da competencia com DuckDB e classifica o
resultado em `ok`, `aviso` ou `erro`.

Erros (bloqueiam a carga):

- `empresas`, `estabelecimentos` ou `socios` ausente ou vazio.
- Mais de 0,1% de linhas rejeitadas na conversao.
- CNPJ duplicado em `empresas` ou `estabelecimentos`.
- Linhas sem CNPJ basico.

Avisos (comparando com a competencia anterior, quando existe):

- Numero de linhas mudou mais de 10%.
- Percentual de campos vazios mudou mais de 5 pontos.
- Distribuicao da situacao cadastral mudou mais de 5 pontos.
- Formato do documento do socio PJ (14 ou 8 posicoes) mudou mais de 20
  pontos, sinal de mudanca de layout como a de agosto/2026.
- Mais de 1% de estabelecimentos ou socios sem empresa correspondente.

Limitacao: com o modo tolerante do DuckDB, linhas com colunas a mais sao
truncadas sem registro; so as com colunas faltando sao rejeitadas.

## Arquitetura da geracao de vinculos

A geracao e hibrida: o DuckDB transforma, o SQLite serve as consultas.

1. Normalizacao em paralelo (um processo por nucleo): endereco, telefone,
   e-mail e socio de cada linha viram chaves canonicas, gravadas em Parquet
   na area de preparo.
2. Agregacao no DuckDB: contagem de empresas por entidade, numeracao das
   entidades e juncao com as empresas. O DuckDB roda em paralelo e grava em
   disco o que nao cabe na memoria (limite de 60% da RAM).
3. Publicacao no SQLite: o resultado entra ordenado pela chave primaria, e os
   indices secundarios so sao criados no fim.
4. A area de preparo e apagada.

O SQLite responde cada consulta por CNPJ em menos de 1 ms.

## Tabelas geradas

- `entidade`: cada socio, endereco, telefone ou e-mail, com id inteiro,
  rotulo legivel e a quantidade de empresas que apontam para ele.
- `vinculo`: liga uma empresa (CNPJ basico) a uma entidade.
- `pipeline_metadata`: competencia carregada e datas de carga e geracao.

Tipos de entidade: `SOCIO`, `ENDERECO`, `TELEFONE`, `EMAIL`.

Enderecos, telefones e e-mails so viram entidade quando aparecem em mais de
uma empresa. Endereco repetido apenas entre matriz e filial da mesma empresa
nao conta como compartilhado. Socios entram integralmente e sao ligados a
empresa, nao apenas a matriz.

Socio pessoa juridica vira `PJ_` + CNPJ basico. Isso cobre o layout antigo da
Receita (CNPJ completo do socio) e o layout de agosto/2026, que publica so o
radical de 8 posicoes.

Uma empresa A e considerada relacionada a uma empresa B quando ambas apontam
para a mesma entidade, ou quando uma e socia da outra.

### Alvos genericos

Entidades com mais de 1000 empresas (escritorios contabeis, centrais de
atendimento, coworkings) ficam na base com a contagem real, mas nao sao
expandidas na consulta. O corte pode ser ajustado com `--max-shared`. Como a
contagem e mantida, estar em um alvo generico continua penalizando o IC.

## Consulta por CNPJ

A consulta:

1. Busca os dados cadastrais em `empresas`, `estabelecimentos` e `simples`.
2. Busca as entidades da empresa em `vinculo`.
3. Encontra outras empresas ligadas as mesmas entidades, alem de
   controladoras e participacoes societarias.
4. Ordena as relacionadas por peso (Resource Allocation): cada entidade
   compartilhada soma `1/k`, onde `k` e o numero de empresas dela; vinculo
   societario direto soma 1.
5. Calcula o IC e imprime o resumo.

O CNPJ alfanumerico (IN RFB 2.229/2024) e aceito, e o digito verificador e
conferido.

## Criterios e pesos do IC

O Indice de Confiabilidade Empresarial e uma medida heuristica e explicavel.
Ele nao deve ser interpretado como prova de fraude, mas como um indicador
cadastral-relacional para priorizar analises.

```text
IC =
0,25 * Situacao Cadastral +
0,20 * Consistencia Cadastral +
0,25 * Societario +
0,20 * Dados Compartilhados +
0,10 * Grafo
```

- Situacao cadastral: melhor situacao entre os estabelecimentos (ativa 100,
  suspensa 40, inapta 20, baixada 10, nula 0); -10 se aberta ha menos de 180
  dias; -10 se houver situacao especial.
- Consistencia cadastral: proporcao de 7 campos preenchidos (e-mail,
  telefone, endereco completo, CNAE, capital social, porte, natureza).
- Societario: 65 sem socios, exceto empresario individual (2135) e
  administracao publica (1xxx), que nao tem quadro societario; penalidade
  quando um socio aparece em muitas empresas.
- Dados compartilhados: penalidade pelo maior grupo de empresas que
  compartilha o mesmo endereco, telefone ou e-mail.
- Grafo: numero de empresas alcancadas por endereco, telefone ou e-mail.

Escala:

```text
0 a 39   = baixa confiabilidade
40 a 69  = confiabilidade moderada
70 a 100 = alta confiabilidade
```

## Avaliacao do IC

Sensibilidade aos pesos (correlacao de Spearman do ranking e quantas empresas
mudam de faixa quando os pesos variam):

```bash
python -m app evaluate sensitivity --sample 2000
```

Comparacao com empresas sancionadas. Baixe o CSV do CEIS ou do CNEP em
https://portaldatransparencia.gov.br/download-de-dados/ceis e rode:

```bash
python -m app evaluate sanctions --file CEIS.csv --sample 2000
```

O resultado mostra o AUC do IC e de cada componente. Situacao cadastral pode
refletir a propria sancao, entao leia o AUC por componente antes de concluir.

## Testes

```bash
python -m pytest
```

Os testes geram uma competencia sintetica no formato real da Receita
(Latin-1, `;`, aspas) e rodam conversao, carga, geracao e consulta.

O GitHub Actions (`.github/workflows/tests.yml`) roda os testes a cada push e
pull request, em Linux e Windows, com Python 3.11 e 3.14.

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
