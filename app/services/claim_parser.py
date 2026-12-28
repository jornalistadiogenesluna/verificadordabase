"""Parser determinístico de alegações factuais (extração de domínio, indicador, valor numérico, UF e ano)."""

from dataclasses import dataclass
import re
from typing import Optional


ESTADO_PARA_UF = {
    "acre": "AC",
    "alagoas": "AL",
    "amapa": "AP",
    "amapá": "AP",
    "amazonas": "AM",
    "bahia": "BA",
    "ceara": "CE",
    "ceará": "CE",
    "distrito federal": "DF",
    "espirito santo": "ES",
    "espírito santo": "ES",
    "goias": "GO",
    "goiás": "GO",
    "maranhao": "MA",
    "maranhão": "MA",
    "mato grosso do sul": "MS",
    "mato grosso": "MT",
    "minas gerais": "MG",
    "paraiba": "PB",
    "paraíba": "PB",
    "parana": "PR",
    "paraná": "PR",
    "pernambuco": "PE",
    "piaui": "PI",
    "piauí": "PI",
    "rio de janeiro": "RJ",
    "rio grande do norte": "RN",
    "rio grande do sul": "RS",
    "rondonia": "RO",
    "rondônia": "RO",
    "roraima": "RR",
    "santa catarina": "SC",
    "sao paulo": "SP",
    "são paulo": "SP",
    "sergipe": "SE",
    "tocantins": "TO",
    "para": "PA",
    "pará": "PA",
}

SIGLAS_UF = set(ESTADO_PARA_UF.values())

YEAR_PATTERN = re.compile(r"\b(199\d|20[0-3]\d)\b")
PERCENT_PATTERN = re.compile(r"(\d{1,4}(?:[.,]\d{1,4})?)\s*(?:%|por\s*cento)", re.IGNORECASE)
BRL_SCALE_PATTERN = re.compile(
    r"(?:r\$\s*)?(\d{1,3}(?:\.\d{3})+|\d+(?:[.,]\d+)?)\s*(bilh(?:ão|ões|ao|oes)|milh(?:ão|ões|ao|oes)|mil)\b",
    re.IGNORECASE,
)
BRL_DIRECT_PATTERN = re.compile(r"r\$\s*(\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?|\d+(?:[.,]\d{1,4})?)", re.IGNORECASE)
PLAIN_NUMBER_PATTERN = re.compile(r"\b(\d{1,3}(?:\.\d{3})+|\d+(?:[.,]\d{1,4})?)\b")


@dataclass(frozen=True)
class ParsedClaim:
    domain: str
    indicator: Optional[str]
    claimed_value: Optional[float]
    value_unit: Optional[str]  # "pct" | "brl" | "count"
    year: Optional[int]
    uf: Optional[str]
    search_term: str


def _parse_br_number(raw: str) -> float:
    text = raw.strip()
    if "." in text and "," in text:
        text = text.replace(".", "").replace(",", ".")
    elif "," in text:
        text = text.replace(",", ".")
    elif text.count(".") > 1:
        text = text.replace(".", "")
    else:
        # Ex: "300.000" (3 dígitos após ponto -> separador de milhar)
        parts = text.split(".")
        if len(parts) == 2 and len(parts[1]) == 3 and parts[0].isdigit():
            text = parts[0] + parts[1]
    return float(text)


def extract_year(text: str) -> Optional[int]:
    matches = YEAR_PATTERN.findall(text)
    if not matches:
        return None
    return int(matches[-1])


def extract_uf(text: str) -> Optional[str]:
    lower = text.lower()
    for name, uf in sorted(ESTADO_PARA_UF.items(), key=lambda item: -len(item[0])):
        if re.search(rf"\b{re.escape(name)}\b", lower):
            return uf
    for match in re.finditer(r"\b([A-Z]{2})\b", text):
        candidate = match.group(1)
        if candidate in SIGLAS_UF:
            return candidate
    return None


def extract_numeric_claim(text: str, domain: str) -> tuple[Optional[float], Optional[str]]:
    # 1. Percentual explícito (ex.: "5,2%", "14.75 por cento")
    pct_match = PERCENT_PATTERN.search(text)
    if pct_match:
        return _parse_br_number(pct_match.group(1)), "pct"

    # 2. Valor com escala (bilhões / milhões / mil)
    scale_match = BRL_SCALE_PATTERN.search(text)
    if scale_match:
        base_val = _parse_br_number(scale_match.group(1))
        unit_word = scale_match.group(2).lower()
        multiplier = 1.0
        if unit_word.startswith("bilh"):
            multiplier = 1_000_000_000.0
        elif unit_word.startswith("milh"):
            multiplier = 1_000_000.0
        elif unit_word == "mil":
            multiplier = 1_000.0
        unit = "count" if domain == "educacao_inep" else "brl"
        return base_val * multiplier, unit

    # 3. Moeda direta (R$ 5,80)
    brl_match = BRL_DIRECT_PATTERN.search(text)
    if brl_match:
        return _parse_br_number(brl_match.group(1)), "brl"

    # 4. Número solto que não seja ano (ex.: "dólar está em 5,80" ou "selic em 15")
    text_without_years = YEAR_PATTERN.sub(" ", text)
    plain_match = PLAIN_NUMBER_PATTERN.search(text_without_years)
    if plain_match:
        val = _parse_br_number(plain_match.group(1))
        if domain in ("macro_bcb", "trabalho_ibge"):
            return val, "pct"
        return val, "count"

    return None, None


def parse_claim(claim_text: str) -> ParsedClaim:
    lower = claim_text.lower()
    year = extract_year(claim_text)
    uf = extract_uf(claim_text)

    domain = "sem_lastro_oficial"
    indicator: Optional[str] = None

    if any(k in lower for k in ("selic", "taxa básica de juros", "taxa basica de juros", "juros básicos")):
        domain = "macro_bcb"
        indicator = "taxa_selic_meta"
    elif any(k in lower for k in ("ipca", "inflação", "inflacao")):
        domain = "macro_bcb"
        indicator = "ipca_acumulado_12m"
    elif any(k in lower for k in ("dólar", "dolar", "câmbio", "cambio")):
        domain = "macro_bcb"
        indicator = "dolar_comercial_venda"
    elif any(k in lower for k in ("dívida líquida", "divida liquida", "dívida pública", "divida publica")):
        domain = "macro_bcb"
        indicator = "divida_liquida_setor_publico_pib"
    elif any(k in lower for k in ("desemprego", "desocupação", "desocupacao", "pnad")):
        domain = "trabalho_ibge"
        indicator = "desemprego_pnad"
    elif any(k in lower for k in ("matrícula", "matricula", "censo escolar", "inep", "docente", "ensino médio", "ensino medio", "creche")):
        domain = "educacao_inep"
        if "creche" in lower:
            indicator = "qt_mat_inf_cre"
        elif "ensino médio" in lower or "ensino medio" in lower:
            indicator = "qt_mat_med"
        elif "fundamental" in lower:
            indicator = "qt_mat_fund"
        elif "eja" in lower:
            indicator = "qt_mat_eja"
        elif "docente" in lower or "professor" in lower:
            indicator = "qt_doc_bas"
        else:
            indicator = "qt_mat_bas"
    elif any(k in lower for k in ("decreto", "exoner", "nomeou", "diário oficial", "diario oficial", "portaria", "licitação", "licitacao")):
        domain = "diarios_oficiais"
        indicator = "querido_diario_gazettes"
    elif any(k in lower for k in ("orçamento", "orcamento", "empenhado", "liquidado", "siafi", "transparência", "transparencia", "despesa federal", "gastou", "pagou", "bilh", "milh", "reais")):
        domain = "orcamento_cgu"
        indicator = "despesas_por_orgao"

    claimed_value, value_unit = extract_numeric_claim(claim_text, domain)
    if indicator == "dolar_comercial_venda" and value_unit == "pct":
        value_unit = "brl"

    return ParsedClaim(
        domain=domain,
        indicator=indicator,
        claimed_value=claimed_value,
        value_unit=value_unit,
        year=year,
        uf=uf,
        search_term=claim_text.strip()[:120],
    )
