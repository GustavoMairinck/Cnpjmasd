import pytest

from app.services.normalization import (
    ENTITY_ADDRESS,
    ENTITY_EMAIL,
    ENTITY_PHONE,
    cnpj_check_digits,
    establishment_entities,
    normalize_address,
    normalize_cnpj_query,
    normalize_email,
    normalize_phone,
    normalize_text,
    partner_key,
)


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("R. São João, 0123 apto 12", "RUA SAO JOAO 123 APARTAMENTO 12"),
        ("AV. BRIG. FARIA LIMA, 1.500", "AVENIDA BRIGADEIRO FARIA LIMA 1500"),
        ("RUA RUA SAO JOAO 10", "R SAO JOAO 10"),
        ("R CEL PEDRO 7 SL 3", "RUA CORONEL PEDRO 7 SALA 3"),
    ],
)
def test_address_variants_share_the_same_key(left, right):
    assert normalize_address(left) == normalize_address(right) != ""


def test_address_without_number_or_words_is_ignored():
    assert normalize_address("RUA SEM NUMERO") == ""
    assert normalize_address("123") == ""
    assert normalize_address("R. SAO JOAO S/N") == ""


def test_accents_are_folded():
    assert normalize_text("Açúcar São João") == "ACUCAR SAO JOAO"


def test_phone_normalization():
    assert normalize_phone("27", "3333-4444") == "27 33334444"
    assert normalize_phone("027", "33334444") == "27 33334444"
    assert normalize_phone("27", "9999999") == ""
    assert normalize_phone("", "") == ""
    assert normalize_phone("27", "12") == ""


def test_email_normalization():
    assert normalize_email(" Contato@Empresa.COM.br ") == "contato@empresa.com.br"
    assert normalize_email("'x@y.com'") == "x@y.com"
    assert normalize_email("nao@nao.com") == ""
    assert normalize_email("sem-arroba") == ""


@pytest.mark.parametrize(
    ("identificador", "documento", "esperado"),
    [
        ("1", "33333333000181", "PJ_33333333"),  # layout ate jul/2026
        ("1", "33333333", "PJ_33333333"),  # layout desde ago/2026
        ("1", "12ABC34501DE35", "PJ_12ABC345"),  # CNPJ alfanumerico
        ("2", "***111111**", "PF_***111111**-MARIA SOUZA"),
        ("3", "", "PE_MARIA SOUZA"),
    ],
)
def test_partner_key(identificador, documento, esperado):
    assert partner_key(identificador, documento, "Maria Souza") == esperado


def test_partner_key_needs_document_or_name():
    assert partner_key("2", "", "") == ""


def test_check_digits_numeric_and_alphanumeric():
    assert cnpj_check_digits("112223330001") == "81"
    # Exemplo publicado pela Receita para o CNPJ alfanumerico.
    assert cnpj_check_digits("12ABC34501DE") == "35"


def test_cnpj_query_accepts_alphanumeric_and_masks():
    assert normalize_cnpj_query("12.ABC.345/01DE-35") == {
        "cnpj_basico": "12ABC345",
        "cnpj": "12ABC34501DE35",
        "dv_valido": True,
    }
    assert normalize_cnpj_query("11.222.333/0001-80")["dv_valido"] is False
    assert normalize_cnpj_query("12abc345")["cnpj_basico"] == "12ABC345"


@pytest.mark.parametrize("value", ["1234", "12.ABC.345/01DE-3X", "123456789"])
def test_cnpj_query_rejects_invalid_input(value):
    with pytest.raises(ValueError):
        normalize_cnpj_query(value)


def test_establishment_entities_deduplicates_phones_and_uses_street_type():
    entities = establishment_entities(
        "RUA", "SAO JOAO", "10", "", "CENTRO", "5705", "ES", "", "",
        "27", "33334444", "27", "3333-4444", "", "", "x@y.com",
    )
    kinds = [kind for kind, _, _ in entities]
    assert kinds == [ENTITY_ADDRESS, ENTITY_PHONE, ENTITY_EMAIL]
    address_key = entities[0][1]
    assert address_key == "JOAO RUA SAO 10|5705|ES"
    assert entities[0][2] == "RUA SAO JOAO, 10 - CENTRO"


def test_foreign_address_uses_city_and_country():
    entities = establishment_entities(
        "", "MAIN STREET", "5", "", "", "", "EX", "249", "Miami",
        "", "", "", "", "", "", "",
    )
    assert entities[0][1].endswith("|MIAMI|EX249")
