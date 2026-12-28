"""Auditor contábil conforme os 4 estágios da despesa pública (Lei Federal nº 4.320/1964).

Regras matemáticas alinhadas ao manual editorial:
- Desvio relativo <= 5% em relação ao valor PAGO -> Verdade
- Correspondência (<= 5%) com EMPENHADO ou LIQUIDADO quando PAGO é inferior -> Impreciso
- Valor alegado > Dotação Autorizada (+5%) -> Falso
- Desvio relativo em relação ao PAGO entre > 5% e <= 30% -> Impreciso
- Desvio relativo em relação ao PAGO > 30% -> Falso
"""

from typing import Optional

from app.models.schemas import BudgetAuditResponse, BudgetStages, VereditoOficial


TOLERANCIA_VERDADE = 0.05
LIMITE_IMPRECISO = 0.30


def _fmt_brl(valor: float) -> str:
    return f"R$ {valor:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _relative_diff(alegado: float, referencia: float) -> Optional[float]:
    if referencia == 0:
        return 0.0 if alegado == 0 else None
    return abs(alegado - referencia) / abs(referencia)


class TradutorOrcamentario:
    """Confronta valores financeiros alegados contra Dotação, Empenho, Liquidação e Pagamento."""

    @staticmethod
    def auditar_declaracao_financeira(
        alegado_valor: float,
        dotacao: float,
        empenhado: float,
        liquidado: float,
        pago: float,
    ) -> BudgetAuditResponse:
        if alegado_valor < 0:
            raise ValueError("O valor financeiro alegado não pode ser negativo.")
        if min(dotacao, empenhado, liquidado, pago) < 0:
            raise ValueError("Os estágios orçamentários não podem ser negativos.")

        estagios = BudgetStages(
            dotacao_atualizada=dotacao,
            empenhado=empenhado,
            liquidado=liquidado,
            pago=pago,
        )

        diff_pago = _relative_diff(alegado_valor, pago)
        diff_liquidado = _relative_diff(alegado_valor, liquidado)
        diff_empenhado = _relative_diff(alegado_valor, empenhado)
        desvio_pct = round(diff_pago * 100, 2) if diff_pago is not None else None

        # 1. Bate com o valor efetivamente PAGO (<= 5%)
        if diff_pago is not None and diff_pago <= TOLERANCIA_VERDADE:
            return BudgetAuditResponse(
                classificacao=VereditoOficial.VERDADE,
                desvio_relativo_pago_pct=desvio_pct,
                detalhamento_estagios=estagios,
                analise_tecnica=(
                    f"O valor declarado ({_fmt_brl(alegado_valor)}) corresponde ao montante efetivamente "
                    f"PAGO ({_fmt_brl(pago)}), dentro da tolerância de arredondamento oral de 5% "
                    f"(desvio relativo: {desvio_pct:.2f}%)."
                ),
            )

        # 2. Acima da dotação autorizada (+5%) -> Falso
        if dotacao > 0 and alegado_valor > dotacao * (1.0 + TOLERANCIA_VERDADE):
            return BudgetAuditResponse(
                classificacao=VereditoOficial.FALSO,
                desvio_relativo_pago_pct=desvio_pct,
                detalhamento_estagios=estagios,
                analise_tecnica=(
                    f"O valor declarado ({_fmt_brl(alegado_valor)}) excede a própria Dotação Orçamentária "
                    f"Autorizada ({_fmt_brl(dotacao)}). O desembolso efetivamente PAGO foi de {_fmt_brl(pago)}."
                ),
            )

        # 3. Confundiu LIQUIDADO com PAGO
        if (
            liquidado > 0
            and pago < liquidado
            and diff_liquidado is not None
            and diff_liquidado <= TOLERANCIA_VERDADE
        ):
            return BudgetAuditResponse(
                classificacao=VereditoOficial.IMPRECISO,
                desvio_relativo_pago_pct=desvio_pct,
                detalhamento_estagios=estagios,
                analise_tecnica=(
                    f"O valor declarado ({_fmt_brl(alegado_valor)}) corresponde ao estágio de LIQUIDAÇÃO "
                    f"({_fmt_brl(liquidado)} — serviço/bem atestado), mas o valor efetivamente PAGO "
                    f"(desembolsado pelo Tesouro) foi de {_fmt_brl(pago)}."
                ),
            )

        # 4. Confundiu EMPENHADO (reserva) com PAGO
        if (
            empenhado > 0
            and pago < empenhado
            and diff_empenhado is not None
            and diff_empenhado <= TOLERANCIA_VERDADE
        ):
            return BudgetAuditResponse(
                classificacao=VereditoOficial.IMPRECISO,
                desvio_relativo_pago_pct=desvio_pct,
                detalhamento_estagios=estagios,
                analise_tecnica=(
                    f"O valor declarado ({_fmt_brl(alegado_valor)}) corresponde ao estágio de EMPENHO "
                    f"({_fmt_brl(empenhado)} — reserva de crédito orçamentário), mas o valor efetivamente "
                    f"PAGO foi de {_fmt_brl(pago)}. Na contabilidade pública, empenho não equivale a pagamento."
                ),
            )

        # 5. Desvio entre > 5% e <= 30% em relação ao PAGO -> Impreciso
        if diff_pago is not None and diff_pago <= LIMITE_IMPRECISO:
            return BudgetAuditResponse(
                classificacao=VereditoOficial.IMPRECISO,
                desvio_relativo_pago_pct=desvio_pct,
                detalhamento_estagios=estagios,
                analise_tecnica=(
                    f"O valor declarado ({_fmt_brl(alegado_valor)}) apresenta desvio relativo de "
                    f"{desvio_pct:.2f}% frente ao valor efetivamente PAGO ({_fmt_brl(pago)}), "
                    f"enquadrando-se na faixa de imprecisão (entre 5% e 30%)."
                ),
            )

        # 6. Desvio > 30% ou pago == 0 com alegado > 0 -> Falso
        detalhe_desvio = (
            f"desvio relativo de {desvio_pct:.2f}% (> 30%)"
            if desvio_pct is not None
            else "nenhum desembolso efetivo registrado (Pago = R$ 0,00)"
        )
        return BudgetAuditResponse(
            classificacao=VereditoOficial.FALSO,
            desvio_relativo_pago_pct=desvio_pct,
            detalhamento_estagios=estagios,
            analise_tecnica=(
                f"Contradição direta com a execução orçamentária oficial: declarou-se {_fmt_brl(alegado_valor)}, "
                f"mas o valor efetivamente PAGO foi {_fmt_brl(pago)} ({detalhe_desvio}). "
                f"Dotação: {_fmt_brl(dotacao)} | Empenhado: {_fmt_brl(empenhado)} | Liquidado: {_fmt_brl(liquidado)}."
            ),
        )
