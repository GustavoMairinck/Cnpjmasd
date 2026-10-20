from __future__ import annotations

import re
import string
import unicodedata


ADDRESS_ABBREVIATIONS = {
    key: value
    for key, value in (
        item.strip().split("=", 1)
        for item in """
    A=AREA;AC=ACESSO;AD=ADRO;AE=AREA ESPECIAL;AL=ALAMEDA;AR=AREA
    AV=AVENIDA;AVEN=AVENIDA;BC=BECO;BL=BLOCO;CAL=CALCADA;CAM=CAMINHO
    CH=CHACARA;CJ=CONJUNTO;CND=CONDOMINIO;CON=CONDOMINIO;DT=DISTRITO
    EST=ESTRADA;FAZ=FAZENDA;JD=JARDIM;LAD=LADEIRA;LG=LARGO;LOT=LOTEAMENTO
    PC=PRACA;PCA=PRACA;PQ=PARQUE;PR=PRAIA;Q=QUADRA;QD=QUADRA;R=RUA
    RDV=RODOVIA;ROD=RODOVIA;ST=SETOR;TR=TRAVESSA;TV=TRAVESSA;V=VIA;VL=VILA
    ALM=ALMIRANTE;AND=ANDAR;AP=APARTAMENTO;APART=APARTAMENTO
    APT=APARTAMENTO;APTO=APARTAMENTO;BRIG=BRIGADEIRO;CAP=CAPITAO
    CASA=;CS=;CEL=CORONEL;CMTE=COMANDANTE;CONJ=CONJUNTO;DA=;DAS=;DE=
    DEP=DEPUTADO;DO=;DOS=;DR=DOUTOR;ED=EDIFICIO;EDF=EDIFICIO
    ENG=ENGENHEIRO;ETR=ESTRADA;FDS=FUNDOS;FR=FREI;GAL=GENERAL;GEN=GENERAL
    LJ=LOJA;LT=LOTE;MAL=MARECHAL;MIN=MINISTRO;MJ=MAJOR;MONS=MONSENHOR
    OTRS=;OUTROS=;PE=PADRE;POV=POVOADO;PRAC=PRACA;PRC=PRACA
    PRES=PRESIDENTE;PROF=PROFESSOR;PROFA=PROFESSORA;QDA=QUADRA;QDRA=QUADRA
    SEN=SENADOR;SL=SALA;SN=;STA=SANTA;STO=SANTO;TEN=TENENTE
    """.replace("\n", ";").split(";")
        if item.strip()
    )
}
REPEATED_PHONE_ENDINGS = {str(number) * 7 for number in range(10)}
GENERIC_EMAILS = {
    "nao@nao.com",
    "naotem@naotem.com",
    "sememail@sememail.com",
    "sem@email.com",
}

# IN RFB 2.229/2024: a partir de jul/2026 as 12 primeiras posicoes do CNPJ
# podem ter letras maiusculas; os 2 digitos verificadores seguem numericos.
CNPJ_BASICO_PATTERN = re.compile(r"[0-9A-Z]{8}")
CNPJ_PATTERN = re.compile(r"[0-9A-Z]{12}[0-9]{2}")
CNPJ_DV_WEIGHTS = (6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2)

ENTITY_ADDRESS = "ENDERECO"
ENTITY_PHONE = "TELEFONE"
ENTITY_EMAIL = "EMAIL"
ENTITY_PARTNER = "SOCIO"


def normalize_text(value: str | None) -> str:
    if value is None:
        return ""
    normalized = "".join(
        char
        for char in unicodedata.normalize("NFKD", str(value))
        if char in string.printable
    )
    normalized = re.sub(r"\W", " ", normalized)
    return " ".join(normalized.upper().split())


def normalize_city_or_state(value: str | None) -> str:
    return normalize_text(value).replace("-", " ")


def normalize_address(
    value: str | None,
    ignore_only_numbers: bool = True,
    ignore_without_numbers: bool = True,
) -> str:
    if not value:
        return ""

    text = re.sub(r"([0-9]+)[.]([0-9]+)", r"\1\2", str(value).upper())
    text = re.sub(r"([A-Z])(\d)", r"\1 \2", text)
    text = re.sub(r"(\d)([A-Z])", r"\1 \2", text)
    text = f" {normalize_text(text)} ".replace(" S N ", " ")
    parts = text.split()

    if not parts:
        return ""

    if parts[0] == "LOC":
        parts[0] = ""

    words: set[str] = set()
    numbers: list[str] = []

    for index, part in enumerate(parts):
        adjusted = part
        if part in ADDRESS_ABBREVIATIONS and (len(part) > 1 or index <= 1):
            adjusted = ADDRESS_ABBREVIATIONS[part]
        if not adjusted:
            continue
        if adjusted.isdigit():
            number = adjusted.lstrip("0")
            if number:
                numbers.append(number)
        else:
            words.add(adjusted)

    ordered_words = sorted(words)
    if ignore_without_numbers and not numbers:
        return ""
    if ignore_only_numbers and not ordered_words:
        return ""

    ordered_words.extend(numbers)
    return " ".join(ordered_words)


def normalize_phone(ddd: str | None, phone: str | None) -> str:
    ddd_digits = re.sub(r"\D", "", ddd or "")
    phone_digits = re.sub(r"\D", "", phone or "")
    raw = f"{ddd_digits} {phone_digits}".strip()

    if not raw or raw == "0 0":
        return ""
    if len(raw) >= 7 and raw[-7:] in REPEATED_PHONE_ENDINGS:
        return ""

    if " " in raw:
        position = raw.find(" ")
        ddd_part = raw[:position]
        phone_part = re.sub(r"\s+", "", raw[position:])
        if len(ddd_part) > 2:
            ddd_part = ddd_part[-2:]
        if len(phone_part) < 4:
            return ""
        return f"{ddd_part} {phone_part}"

    if len(raw) < 9:
        return ""
    return raw


def normalize_email(value: str | None) -> str:
    if value is None:
        return ""

    email = value.strip().lower()
    if email.startswith("'"):
        email = email[1:]
    if email.endswith("'"):
        email = email[:-1]
    if "@" not in email or "." not in email:
        return ""
    if email in GENERIC_EMAILS:
        return ""
    return email


def clean_document(value: str | None) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", "", str(value).strip()).upper()


def partner_key(
    identificador_socio: str | None,
    document: str | None,
    name: str | None,
) -> str:
    document_clean = clean_document(document)
    name_clean = normalize_text(name)
    identifier = str(identificador_socio or "").strip()

    # Socio empresa vira o radical (8 posicoes). Ate jul/2026 a Receita
    # publicava o CNPJ completo (14); a partir de ago/2026, so o radical.
    if len(document_clean) == 14 or (identifier == "1" and len(document_clean) == 8):
        return f"PJ_{document_clean[:8]}"
    if identifier == "1" and document_clean:
        return f"PJ_{document_clean}"
    if identifier == "3" or not document_clean:
        return f"PE_{name_clean}" if name_clean else ""
    if name_clean:
        return f"PF_{document_clean}-{name_clean}"
    return f"PF_{document_clean}"


def cnpj_check_digits(base: str) -> str:
    values = [ord(char) - 48 for char in base.upper()]
    digits = ""
    for weights in (CNPJ_DV_WEIGHTS[1:], CNPJ_DV_WEIGHTS):
        remainder = sum(value * weight for value, weight in zip(values, weights)) % 11
        digit = 0 if remainder < 2 else 11 - remainder
        digits += str(digit)
        values.append(digit)
    return digits


def normalize_cnpj_query(value: str) -> dict[str, str | bool | None]:
    chars = re.sub(r"[^0-9A-Za-z]", "", value).upper()

    if len(chars) == 14 and CNPJ_PATTERN.fullmatch(chars):
        return {
            "cnpj_basico": chars[:8],
            "cnpj": chars,
            "dv_valido": cnpj_check_digits(chars[:12]) == chars[12:],
        }
    if len(chars) == 8 and CNPJ_BASICO_PATTERN.fullmatch(chars):
        return {"cnpj_basico": chars, "cnpj": None, "dv_valido": None}

    raise ValueError(
        "Informe um CNPJ basico (8 posicoes) ou completo (14 posicoes), "
        "numerico ou alfanumerico."
    )


def format_cnpj(value: str) -> str:
    if len(value) != 14:
        return value
    return f"{value[:2]}.{value[2:5]}.{value[5:8]}/{value[8:12]}-{value[12:]}"


def address_place(
    municipio: str | None,
    uf: str | None,
    pais: str | None,
    nome_cidade_exterior: str | None,
) -> str:
    state = str(uf or "").strip().upper()
    if state == "EX":
        return f"{normalize_city_or_state(nome_cidade_exterior)}|EX{str(pais or '').strip()}"
    return f"{str(municipio or '').strip()}|{state}"


def readable_address(*parts: str | None) -> str:
    tipo, logradouro, numero, complemento, bairro = (str(part or "").strip() for part in parts)
    street = " ".join(item for item in (tipo, logradouro) if item)
    text = ", ".join(item for item in (street, numero) if item)
    if complemento:
        text = f"{text} {complemento}"
    if bairro:
        text = f"{text} - {bairro}"
    return " ".join(text.split())


def establishment_entities(
    tipo_logradouro: str | None,
    logradouro: str | None,
    numero: str | None,
    complemento: str | None,
    bairro: str | None,
    municipio: str | None,
    uf: str | None,
    pais: str | None,
    nome_cidade_exterior: str | None,
    ddd_1: str | None,
    telefone_1: str | None,
    ddd_2: str | None,
    telefone_2: str | None,
    ddd_fax: str | None,
    fax: str | None,
    correio_eletronico: str | None,
) -> list[tuple[str, str, str | None]]:
    entities: list[tuple[str, str, str | None]] = []

    # O tipo entra na chave porque parte dos cadastros grava "R SAO JOAO" no
    # logradouro com o tipo vazio; as abreviacoes do inicio viram RUA/AVENIDA
    # e o conjunto de palavras elimina a repeticao "RUA RUA".
    address = normalize_address(
        f"{tipo_logradouro or ''} {logradouro or ''} {numero or ''} {complemento or ''}"
    )
    if address:
        entities.append(
            (
                ENTITY_ADDRESS,
                f"{address}|{address_place(municipio, uf, pais, nome_cidade_exterior)}",
                readable_address(tipo_logradouro, logradouro, numero, complemento, bairro),
            )
        )

    phones = dict.fromkeys(
        phone
        for phone in (
            normalize_phone(ddd_1, telefone_1),
            normalize_phone(ddd_2, telefone_2),
            normalize_phone(ddd_fax, fax),
        )
        if phone
    )
    entities.extend((ENTITY_PHONE, phone, None) for phone in phones)

    email = normalize_email(correio_eletronico)
    if email:
        entities.append((ENTITY_EMAIL, email, None))

    return entities
