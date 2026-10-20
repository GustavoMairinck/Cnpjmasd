"""Gera uma competencia sintetica no formato dos CSVs da Receita (Latin-1, ';', aspas).

Os casos fixos (KNOWN) cobrem os cenarios dos testes; background_companies
acrescenta empresas aleatorias para medir desempenho.
"""

from __future__ import annotations

import random
import time
from pathlib import Path

from app.services.normalization import cnpj_check_digits


KNOWN = {
    "holding": "33333333",
    "acucar": "11111111",
    "pecas": "22222222",
    "vizinha": "55555555",
    "mei": "44444444",
    "alfanumerica": "12ABC345",
    "baixada": "66666666",
}
HUB_EMAIL = "contato@contabilidade.com.br"
SMALL_GROUP_EMAIL = "grupo@pequeno.com.br"
SHARED_PHONE = ("27", "33334444")
MUNICIPIOS = (("5705", "VITORIA"), ("5699", "SERRA"), ("7107", "SAO PAULO"), ("6001", "RIO DE JANEIRO"))
FILE_NAMES = {
    "empresas": "K3241.K03200Y0.D61010.EMPRECSV",
    "socios": "K3241.K03200Y0.D61010.SOCIOCSV",
    "simples": "F.K03200$W.SIMPLES.CSV.D61010",
    "cnaes": "F.K03200$Z.D61010.CNAECSV",
    "motivos": "F.K03200$Z.D61010.MOTICSV",
    "municipios": "F.K03200$Z.D61010.MUNICCSV",
    "naturezas": "F.K03200$Z.D61010.NATJUCSV",
    "paises": "F.K03200$Z.D61010.PAISCSV",
    "qualificacoes": "F.K03200$Z.D61010.QUALSCSV",
}


def cnpj_full(basico: str, ordem: str) -> tuple[str, str, str]:
    return basico, ordem, cnpj_check_digits(basico + ordem)


def days_ago(days: int) -> str:
    return time.strftime("%Y%m%d", time.localtime(time.time() - days * 86400))


def establishment(
    basico: str,
    ordem: str = "0001",
    matriz: bool = True,
    nome_fantasia: str = "",
    situacao: str = "02",
    inicio: str = "20100105",
    tipo_logradouro: str = "RUA",
    logradouro: str = "",
    numero: str = "",
    complemento: str = "",
    bairro: str = "CENTRO",
    cep: str = "29000000",
    uf: str = "ES",
    municipio: str = "5705",
    phone: tuple[str, str] = ("", ""),
    phone_2: tuple[str, str] = ("", ""),
    email: str = "",
    situacao_especial: str = "",
) -> list[str]:
    basico, ordem, dv = cnpj_full(basico, ordem)
    return [
        basico, ordem, dv, "1" if matriz else "2", nome_fantasia, situacao, "20200101",
        "00", "", "105", inicio, "4711302", "", tipo_logradouro, logradouro, numero,
        complemento, bairro, cep, uf, municipio, phone[0], phone[1], phone_2[0],
        phone_2[1], "", "", email, situacao_especial, "",
    ]


def company(basico: str, razao: str, natureza: str = "2062", capital: str = "10000,00", porte: str = "01") -> list[str]:
    return [basico, razao, natureza, "49", capital, porte, ""]


def partner(basico: str, identificador: str, nome: str, documento: str, qualificacao: str = "49") -> list[str]:
    return [basico, identificador, nome, documento, qualificacao, "20150101", "", "***000000**", "", "00", "5"]


def known_rows(partner_layout: str = "misto") -> dict[str, list[list[str]]]:
    k = KNOWN
    holding_doc_old = "".join(cnpj_full(k["holding"], "0001"))
    holding_doc_new = k["holding"]
    if partner_layout == "completo":
        holding_doc_new = holding_doc_old
    elif partner_layout == "radical":
        holding_doc_old = holding_doc_new
    companies = [
        company(k["holding"], "HOLDING PARTICIPAÇÕES S.A.", natureza="2054", porte="05"),
        company(k["acucar"], "AÇÚCAR SÃO JOÃO LTDA"),
        company(k["pecas"], "COMÉRCIO DE PEÇAS LTDA"),
        company(k["vizinha"], "VIZINHA SERVIÇOS LTDA"),
        company(k["mei"], "JOSÉ DA SILVA 12345678900", natureza="2135", capital="1000,00"),
        company(k["alfanumerica"], "NOVA EMPRESA ALFANUMÉRICA LTDA"),
        company(k["baixada"], "ANTIGA BAIXADA LTDA"),
    ]
    establishments = [
        establishment(k["holding"], logradouro="DAS PALMEIRAS", numero="10", municipio="5699", email="holding@holding.com.br"),
        establishment(k["acucar"], logradouro="R. São João", numero="0123", complemento="apto 12", tipo_logradouro="", phone=("27", "99990000")),
        establishment(k["acucar"], ordem="0002", matriz=False, logradouro="RUA SAO JOAO", numero="123", complemento="APARTAMENTO 12", phone=SHARED_PHONE),
        establishment(k["pecas"], logradouro="SETE DE SETEMBRO", numero="0100", phone=SHARED_PHONE, email="pecas@pecas.com.br"),
        establishment(k["vizinha"], tipo_logradouro="", logradouro="R. Sete de Setembro", numero="100", email="vizinha@vizinha.com.br"),
        establishment(k["mei"], logradouro="DAS FLORES", numero="7", municipio="5699", phone=("27", "98887777"), email="jose@silva.com.br"),
        establishment(k["alfanumerica"], ordem="01DE", logradouro="NOVA", numero="1", municipio="7107", uf="SP", inicio=days_ago(30), email="nova@alfa.com.br"),
        establishment(k["baixada"], situacao="08", logradouro="VELHA", numero="99", municipio="6001", uf="RJ"),
    ]
    partners = [
        # Layout novo (ago/2026): socio PJ so com o radical.
        partner(k["acucar"], "1", "HOLDING PARTICIPAÇÕES S.A.", holding_doc_new, "22"),
        # Layout antigo: CNPJ completo do socio PJ.
        partner(k["pecas"], "1", "HOLDING PARTICIPAÇÕES S.A.", holding_doc_old, "22"),
        partner(k["acucar"], "2", "MARIA JOSÉ DE SOUZA", "***111111**"),
        partner(k["pecas"], "2", "MARIA JOSÉ DE SOUZA", "***111111**"),
        partner(k["vizinha"], "2", "JOÃO PEREIRA", "***222222**"),
        partner(k["holding"], "3", "FOREIGN INVESTOR LLC", ""),
        partner(k["alfanumerica"], "2", "ANA LIMA", "***333333**"),
        partner(k["baixada"], "2", "PEDRO ROCHA", "***444444**"),
    ]
    return {"empresas": companies, "estabelecimentos": establishments, "socios": partners}


def group_rows(prefix: str, size: int, email: str, name: str) -> dict[str, list[list[str]]]:
    companies, establishments, partners = [], [], []
    for index in range(size):
        basico = f"{prefix}{index:06d}"
        companies.append(company(basico, f"{name} {index} LTDA"))
        establishments.append(
            establishment(basico, logradouro=f"{name} {index}", numero=str(index + 1), municipio="7107", uf="SP", email=email)
        )
        partners.append(partner(basico, "2", f"SOCIO {name} {index}", f"***{index:06d}**"))
    return {"empresas": companies, "estabelecimentos": establishments, "socios": partners}


def background_rows(count: int, seed: int) -> dict[str, list[list[str]]]:
    rng = random.Random(seed)
    streets = ["SAO JOAO", "SETE DE SETEMBRO", "DAS FLORES", "CEL PEDRO", "BRIG FARIA LIMA", "DOM PEDRO II", "XV DE NOVEMBRO", "GETULIO VARGAS"]
    address_pool = max(10, int(count * 0.8))
    phone_pool = max(10, int(count * 0.9))
    partner_pool = max(10, int(count * 1.2))
    companies, establishments, partners = [], [], []

    for index in range(count):
        basico = f"{7_000_000 + index:08d}"
        companies.append(company(basico, f"EMPRESA SINTÉTICA {index} LTDA", natureza=rng.choice(["2062", "2062", "2135", "2054"])))
        for branch in range(rng.choice([1, 1, 1, 2, 3])):
            address = rng.randrange(address_pool)
            municipio, _ = MUNICIPIOS[address % len(MUNICIPIOS)]
            establishments.append(
                establishment(
                    basico,
                    ordem=f"{branch + 1:04d}",
                    matriz=branch == 0,
                    situacao=rng.choice(["02", "02", "02", "08", "04"]),
                    logradouro=f"{streets[address % len(streets)]} {address // len(streets)}",
                    numero=str(address % 500 + 1),
                    complemento=rng.choice(["", "", "SALA 1", "LOJA 2"]),
                    municipio=municipio,
                    phone=("27", f"3{rng.randrange(phone_pool):07d}"),
                    email=rng.choice(["", f"contato{rng.randrange(phone_pool)}@exemplo.com.br"]),
                )
            )
        for _ in range(rng.choice([0, 1, 1, 2, 3])):
            if rng.random() < 0.05 and index:
                other = f"{7_000_000 + rng.randrange(index):08d}"
                partners.append(partner(basico, "1", f"EMPRESA SINTÉTICA {other}", other, "22"))
            else:
                person = rng.randrange(partner_pool)
                partners.append(partner(basico, "2", f"PESSOA {person}", f"***{person:06d}**"))

    return {"empresas": companies, "estabelecimentos": establishments, "socios": partners}


def domain_rows() -> dict[str, list[list[str]]]:
    return {
        "simples": [[KNOWN["mei"], "S", "20200101", "", "S", "20200101", ""]],
        "cnaes": [["4711302", "Comércio varejista de mercadorias em geral"]],
        "motivos": [["00", "SEM MOTIVO"], ["01", "EXTINÇÃO POR ENCERRAMENTO LIQUIDAÇÃO VOLUNTÁRIA"]],
        "municipios": [list(item) for item in MUNICIPIOS],
        "naturezas": [
            ["2062", "Sociedade Empresária Limitada"],
            ["2135", "Empresário (Individual)"],
            ["2054", "Sociedade Anônima Fechada"],
        ],
        "paises": [["105", "BRASIL"]],
        "qualificacoes": [["49", "Sócio-Administrador"], ["22", "Sócio"]],
    }


def write_csv(path: Path, rows: list[list[str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as output:
        for row in rows:
            output.write((";".join(f'"{value}"' for value in row) + "\n").encode("latin-1"))


def write_snapshot(
    assets_dir: Path,
    snapshot: str = "202610",
    background_companies: int = 0,
    hub_size: int = 8,
    small_group_size: int = 4,
    seed: int = 7,
    partner_layout: str = "misto",
) -> None:
    parts = [
        known_rows(partner_layout),
        group_rows("90", hub_size, HUB_EMAIL, "HUB"),
        group_rows("80", small_group_size, SMALL_GROUP_EMAIL, "GRUPO"),
    ]
    if background_companies:
        parts.append(background_rows(background_companies, seed))

    merged: dict[str, list[list[str]]] = {"empresas": [], "estabelecimentos": [], "socios": []}
    for part in parts:
        for dataset, rows in part.items():
            merged[dataset].extend(rows)

    folder = f"V{snapshot}"
    for dataset, rows in merged.items():
        if dataset == "estabelecimentos":
            middle = len(rows) // 2
            write_csv(assets_dir / dataset / folder / "K3241.K03200Y0.D61010.ESTABELE", rows[:middle])
            write_csv(assets_dir / dataset / folder / "K3241.K03200Y1.D61010.ESTABELE", rows[middle:])
        else:
            write_csv(assets_dir / dataset / folder / FILE_NAMES[dataset], rows)

    for dataset, rows in domain_rows().items():
        write_csv(assets_dir / dataset / folder / FILE_NAMES[dataset], rows)
