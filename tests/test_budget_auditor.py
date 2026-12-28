"""Testes unitários do auditor contábil (Lei nº 4.320/1964)."""

import pytest

from app.models.schemas import VereditoOficial
from app.services.budget_auditor import TradutorOrcamentario


def test_verdade_dentro_margem_5_por_cento():
    res = TradutorOrcamentario.auditar_declaracao_financeira(
        alegado_valor=2_900_000_000.0,
        dotacao=8_200_000_000.0,
        empenhado=7_950_000_000.0,
        liquidado=3_100_000_000.0,
        pago=2_850_000_000.0,
    )
    assert res.classificacao == VereditoOficial.VERDADE
    assert res.desvio_relativo_pago_pct is not None and res.desvio_relativo_pago_pct <= 5.0


def test_impreciso_confundiu_empenhado_com_pago():
    res = TradutorOrcamentario.auditar_declaracao_financeira(
        alegado_valor=8_000_000_000.0,
        dotacao=8_200_000_000.0,
        empenhado=7_950_000_000.0,
        liquidado=3_100_000_000.0,
        pago=2_850_000_000.0,
    )
    assert res.classificacao == VereditoOficial.IMPRECISO
    assert "EMPENHO" in res.analise_tecnica


def test_impreciso_confundiu_liquidado_com_pago():
    res = TradutorOrcamentario.auditar_declaracao_financeira(
        alegado_valor=3_100_000_000.0,
        dotacao=8_200_000_000.0,
        empenhado=7_950_000_000.0,
        liquidado=3_100_000_000.0,
        pago=2_000_000_000.0,
    )
    assert res.classificacao == VereditoOficial.IMPRECISO
    assert "LIQUIDAÇÃO" in res.analise_tecnica


def test_falso_acima_da_dotacao():
    res = TradutorOrcamentario.auditar_declaracao_financeira(
        alegado_valor=12_000_000_000.0,
        dotacao=8_200_000_000.0,
        empenhado=7_950_000_000.0,
        liquidado=3_100_000_000.0,
        pago=2_850_000_000.0,
    )
    assert res.classificacao == VereditoOficial.FALSO


def test_falso_desvio_maior_que_30_por_cento_abaixo_do_pago():
    # Bug antigo: caía em 'Impreciso' quando o desvio era > 30% abaixo do pago
    res = TradutorOrcamentario.auditar_declaracao_financeira(
        alegado_valor=100_000_000.0,
        dotacao=8_200_000_000.0,
        empenhado=7_950_000_000.0,
        liquidado=3_100_000_000.0,
        pago=2_850_000_000.0,
    )
    assert res.classificacao == VereditoOficial.FALSO
    assert res.desvio_relativo_pago_pct is not None and res.desvio_relativo_pago_pct > 30.0


def test_rejeita_valores_negativos():
    with pytest.raises(ValueError):
        TradutorOrcamentario.auditar_declaracao_financeira(
            alegado_valor=-10.0,
            dotacao=100.0,
            empenhado=50.0,
            liquidado=20.0,
            pago=10.0,
        )
