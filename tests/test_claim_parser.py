"""Testes unitários do parser determinístico de declarações."""

from app.services.claim_parser import parse_claim


def test_parse_selic_with_decimal_comma():
    parsed = parse_claim("A taxa Selic hoje está em 14,75% ao ano.")
    assert parsed.domain == "macro_bcb"
    assert parsed.indicator == "taxa_selic_meta"
    assert parsed.claimed_value == 14.75
    assert parsed.value_unit == "pct"


def test_parse_ibge_unemployment_ignores_year_as_metric():
    parsed = parse_claim("Em 2026 a taxa de desemprego no Brasil ficou em 5,2%.")
    assert parsed.domain == "trabalho_ibge"
    assert parsed.indicator == "desemprego_pnad"
    assert parsed.year == 2026
    assert parsed.claimed_value == 5.2


def test_parse_inep_state_and_scale():
    parsed = parse_claim("O estado de São Paulo registrou 300 mil matrículas no ensino médio em 2024.")
    assert parsed.domain == "educacao_inep"
    assert parsed.indicator == "qt_mat_med"
    assert parsed.uf == "SP"
    assert parsed.year == 2024
    assert parsed.claimed_value == 300_000.0


def test_parse_budget_billions():
    parsed = parse_claim("O governo pagou R$ 4,5 bilhões na saúde em 2023.")
    assert parsed.domain == "orcamento_cgu"
    assert parsed.claimed_value == 4_500_000_000.0
    assert parsed.year == 2023


def test_parse_unverifiable_private_claim():
    parsed = parse_claim("O adversário jantou secretamente com banqueiros.")
    assert parsed.domain == "sem_lastro_oficial"
    assert parsed.claimed_value is None
