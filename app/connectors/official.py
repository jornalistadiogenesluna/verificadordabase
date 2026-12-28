"""Conectores reais para APIs oficiais do Estado Brasileiro.

Todas as respostas:
- Usam HTTPS (inclusive Ipeadata).
- Calculam SHA-256 sobre os bytes HTTP brutos recebidos do servidor oficial.
- Retornam `ConnectorResult` uniforme (inclusive em caso de erro).
- Tratam paginação com sinalização explícita de truncamento (`truncado=True`).
"""

from datetime import datetime, timezone
import re
from typing import Any, Dict, List, Optional, Union

import httpx

from app.connectors.base import ConnectorResult, sha256_raw_bytes


IPEA_SERIE_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{2,80}$")
CNPJ_DIGITS_PATTERN = re.compile(r"^\d{14}$")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _get_json_with_hash(
    client: httpx.AsyncClient,
    url: str,
    orgao_emissor: str,
    link_direto_fonte: str,
    params: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
) -> ConnectorResult:
    """Executa GET oficial e gera hash criptográfico sobre os bytes brutos da resposta."""
    agora = _utc_now()
    safe_params = params or {}
    try:
        resp = await client.get(url, params=safe_params, headers=headers)
        raw_bytes = resp.content
        raw_hash = sha256_raw_bytes(raw_bytes)
        if resp.status_code == 200:
            try:
                dados = resp.json()
            except ValueError as exc:
                return ConnectorResult(
                    ok=False,
                    dados=None,
                    endpoint=str(resp.url),
                    params=safe_params,
                    timestamp_utc=agora,
                    sha256_raw=raw_hash,
                    http_status=resp.status_code,
                    orgao_emissor=orgao_emissor,
                    link_direto_fonte=link_direto_fonte,
                    erro=f"Resposta 200 não é JSON válido: {exc}",
                )
            return ConnectorResult(
                ok=True,
                dados=dados,
                endpoint=str(resp.url),
                params=safe_params,
                timestamp_utc=agora,
                sha256_raw=raw_hash,
                http_status=resp.status_code,
                orgao_emissor=orgao_emissor,
                link_direto_fonte=link_direto_fonte,
            )
        return ConnectorResult(
            ok=False,
            dados=None,
            endpoint=str(resp.url),
            params=safe_params,
            timestamp_utc=agora,
            sha256_raw=raw_hash,
            http_status=resp.status_code,
            orgao_emissor=orgao_emissor,
            link_direto_fonte=link_direto_fonte,
            erro=f"Servidor oficial retornou HTTP {resp.status_code}.",
        )
    except httpx.HTTPError as exc:
        return ConnectorResult(
            ok=False,
            dados=None,
            endpoint=url,
            params=safe_params,
            timestamp_utc=agora,
            sha256_raw="",
            http_status=0,
            orgao_emissor=orgao_emissor,
            link_direto_fonte=link_direto_fonte,
            erro=f"Falha de comunicação HTTP com {orgao_emissor}: {exc}",
        )


# ==============================================================================
# 1. BANCO CENTRAL DO BRASIL (BCB - SGS)
# ==============================================================================
class BancoCentralSGSConnector:
    BASE_URL = "https://api.bcb.gov.br/dados/serie/bcdata.sgs.{codigo_serie}/dados"
    LINK_WEB = "https://www3.bcb.gov.br/sgspub/"
    ORGAO = "Banco Central do Brasil (BCB / SGS)"

    SERIES_COMUNS = {
        "ipca_acumulado_12m": 13522,
        "taxa_selic_meta": 432,
        "taxa_selic_acumulada_ano": 1178,
        "dolar_comercial_venda": 1,
        "pib_mensal_valores_correntes": 4380,
        "divida_liquida_setor_publico_pib": 4505,
    }

    async def consultar_ultimos(
        self,
        client: httpx.AsyncClient,
        codigo_serie: int,
        n: int = 1,
    ) -> ConnectorResult:
        qtd = max(1, min(int(n), 24))
        url = f"{self.BASE_URL.format(codigo_serie=int(codigo_serie))}/ultimos/{qtd}"
        return await _get_json_with_hash(
            client=client,
            url=url,
            params={"formato": "json"},
            orgao_emissor=self.ORGAO,
            link_direto_fonte=f"https://api.bcb.gov.br/dados/serie/bcdata.sgs.{int(codigo_serie)}/dados/ultimos/{qtd}?formato=json",
        )

    async def consultar_periodo(
        self,
        client: httpx.AsyncClient,
        codigo_serie: int,
        data_inicio: str,
        data_fim: str,
    ) -> ConnectorResult:
        url = self.BASE_URL.format(codigo_serie=int(codigo_serie))
        params = {"formato": "json", "dataInicial": data_inicio, "dataFinal": data_fim}
        return await _get_json_with_hash(
            client=client,
            url=url,
            params=params,
            orgao_emissor=self.ORGAO,
            link_direto_fonte=self.LINK_WEB,
        )


# ==============================================================================
# 2. IBGE / SIDRA (CORRIGIDO: D3N = Trimestre/Período, D1N = Território)
# ==============================================================================
class IBGESidraConnector:
    SIDRA_BASE_URL = "https://apisidra.ibge.gov.br/values"
    ORGAO = "Instituto Brasileiro de Geografia e Estatística (IBGE / SIDRA)"

    async def consultar_desemprego_pnad(self, client: httpx.AsyncClient) -> ConnectorResult:
        path = "/t/4099/n1/all/v/4099/p/last%201"
        url = f"{self.SIDRA_BASE_URL}{path}"
        res = await _get_json_with_hash(
            client=client,
            url=url,
            orgao_emissor=self.ORGAO,
            link_direto_fonte="https://sidra.ibge.gov.br/tabela/4099",
        )
        if not res.ok:
            return res

        dados = res.dados if isinstance(res.dados, list) else []
        metrica: Dict[str, Any] = {}
        if len(dados) > 1 and isinstance(dados[1], dict):
            row = dados[1]
            metrica = {
                "territorio": row.get("D1N", "Brasil"),
                "variavel": row.get("D2N", "Taxa de desocupação"),
                "periodo": row.get("D3N", "N/D"),  # CORRIGIDO: D3N contém o trimestre!
                "codigo_periodo": row.get("D3C", ""),
                "taxa_desocupacao_pct": row.get("V"),
                "unidade": row.get("MN", "%"),
            }
        return ConnectorResult(
            ok=True,
            dados=res.dados,
            endpoint=res.endpoint,
            params={"tabela": 4099, "variavel": 4099, "periodo": "last 1"},
            timestamp_utc=res.timestamp_utc,
            sha256_raw=res.sha256_raw,
            http_status=res.http_status,
            orgao_emissor=res.orgao_emissor,
            link_direto_fonte=res.link_direto_fonte,
            meta={"metrica": metrica},
        )


# ==============================================================================
# 3. QUERIDO DIÁRIO (OKBR) — URL OFICIAL ATUALIZADA
# ==============================================================================
class QueridoDiarioConnector:
    BASE_URL = "https://api.queridodiario.ok.org.br/gazettes"
    ORGAO = "Diários Oficiais Municipais / Estaduais (Querido Diário / OKBR)"

    async def buscar_atos_normativos(
        self,
        client: httpx.AsyncClient,
        termo_busca: str,
        territory_id: Optional[str] = None,
        published_since: Optional[str] = None,
        published_until: Optional[str] = None,
        size: int = 5,
    ) -> ConnectorResult:
        # Sanitiza aspas duplas para evitar quebra da sintaxe da query
        termo_limpo = termo_busca.replace('"', " ").strip()
        params: Dict[str, Any] = {
            "querystring": termo_limpo,
            "size": max(1, min(int(size), 20)),
        }
        if territory_id:
            params["territory_ids"] = str(territory_id)
        if published_since:
            params["published_since"] = published_since
        if published_until:
            params["published_until"] = published_until

        return await _get_json_with_hash(
            client=client,
            url=self.BASE_URL,
            params=params,
            orgao_emissor=self.ORGAO,
            link_direto_fonte="https://queridodiario.ok.org.br/",
        )


# ==============================================================================
# 4. PORTAL DA TRANSPARÊNCIA (CGU) — COM PAGINAÇÃO SEGURA
# ==============================================================================
class PortalTransparenciaFederalConnector:
    BASE_URL = "https://api.portaldatransparencia.gov.br/api-de-dados"
    ORGAO = "Controladoria-Geral da União (CGU / Portal da Transparência / SIAFI)"

    def __init__(self, api_key: str = ""):
        self.api_key = api_key.strip()

    async def consultar_despesas_por_orgao(
        self,
        client: httpx.AsyncClient,
        codigo_orgao_siafi: str,
        ano: int,
        max_pages: int = 5,
    ) -> ConnectorResult:
        url = f"{self.BASE_URL}/despesas/por-orgao"
        base_params = {"ano": str(ano), "orgao": str(codigo_orgao_siafi)}
        if not self.api_key:
            return ConnectorResult(
                ok=False,
                dados=None,
                endpoint=url,
                params=base_params,
                timestamp_utc=_utc_now(),
                sha256_raw="",
                http_status=401,
                orgao_emissor=self.ORGAO,
                link_direto_fonte="https://portaldatransparencia.gov.br/api-de-dados",
                erro="Chave TRANSPARENCIA_API_KEY não configurada no servidor (.env).",
            )

        headers = {"chave-api-dados": self.api_key, "Accept": "application/json"}
        all_items: List[Any] = []
        raw_chunks = bytearray()
        last_status = 200
        truncado = False

        for pagina in range(1, max(1, max_pages) + 1):
            params = {**base_params, "pagina": str(pagina)}
            try:
                resp = await client.get(url, params=params, headers=headers)
            except httpx.HTTPError as exc:
                return ConnectorResult(
                    ok=False,
                    dados=None,
                    endpoint=url,
                    params=params,
                    timestamp_utc=_utc_now(),
                    sha256_raw="",
                    http_status=0,
                    orgao_emissor=self.ORGAO,
                    link_direto_fonte="https://portaldatransparencia.gov.br/despesas",
                    erro=f"Erro HTTP ao consultar CGU (página {pagina}): {exc}",
                )

            last_status = resp.status_code
            raw_chunks.extend(resp.content)
            if resp.status_code != 200:
                return ConnectorResult(
                    ok=False,
                    dados=None,
                    endpoint=str(resp.url),
                    params=params,
                    timestamp_utc=_utc_now(),
                    sha256_raw=sha256_raw_bytes(bytes(raw_chunks)),
                    http_status=resp.status_code,
                    orgao_emissor=self.ORGAO,
                    link_direto_fonte="https://portaldatransparencia.gov.br/despesas",
                    erro=f"Portal da Transparência retornou HTTP {resp.status_code}.",
                )

            page_data = resp.json()
            if not page_data:
                break
            if isinstance(page_data, list):
                all_items.extend(page_data)
                if pagina == max_pages and len(page_data) > 0:
                    truncado = True
            else:
                all_items.append(page_data)
                break

        return ConnectorResult(
            ok=True,
            dados=all_items,
            endpoint=url,
            params={**base_params, "max_pages": max_pages},
            timestamp_utc=_utc_now(),
            sha256_raw=sha256_raw_bytes(bytes(raw_chunks)),
            http_status=last_status,
            orgao_emissor=self.ORGAO,
            link_direto_fonte="https://portaldatransparencia.gov.br/despesas",
            truncado=truncado,
        )


# ==============================================================================
# 5. TESOURO NACIONAL (SICONFI) — COM ESFERA E PODER PARAMETRIZÁVEIS
# ==============================================================================
class TesouroNacionalSiconfiConnector:
    BASE_URL = "https://apidatalake.tesouro.gov.br/ords/siconfi/tt"
    ORGAO = "Secretaria do Tesouro Nacional (SICONFI / STN)"

    async def consultar_rgf(
        self,
        client: httpx.AsyncClient,
        id_ente: str,
        ano: int,
        periodo: int = 3,
        co_esfera: str = "M",
        co_poder: str = "E",
    ) -> ConnectorResult:
        url = f"{self.BASE_URL}/rgf"
        params = {
            "an_exercicio": str(ano),
            "nr_periodo": str(periodo),
            "co_tipo_demonstrativo": "RGF",
            "co_esfera": co_esfera.upper(),
            "co_poder": co_poder.upper(),
            "id_ente": str(id_ente),
        }
        return await _get_json_with_hash(
            client=client,
            url=url,
            params=params,
            orgao_emissor=self.ORGAO,
            link_direto_fonte="https://siconfi.tesouro.gov.br/",
        )


# ==============================================================================
# 6. PNCP — CONTRATAÇÕES PÚBLICAS (COM PAGINAÇÃO)
# ==============================================================================
class PNCPContratacoesConnector:
    BASE_URL = "https://pncp.gov.br/api/pncp/v1"
    ORGAO = "Portal Nacional de Contratações Públicas (PNCP)"

    async def buscar_contratacoes_por_orgao(
        self,
        client: httpx.AsyncClient,
        cnpj_orgao: str,
        ano: int,
        pagina: int = 1,
        tamanho_pagina: int = 20,
    ) -> ConnectorResult:
        cnpj_limpo = re.sub(r"\D", "", cnpj_orgao)
        if not CNPJ_DIGITS_PATTERN.match(cnpj_limpo):
            raise ValueError("CNPJ inválido: informe 14 dígitos.")
        url = f"{self.BASE_URL}/orgaos/{cnpj_limpo}/compras/{int(ano)}"
        params = {"pagina": str(max(1, pagina)), "tamanhoPagina": str(max(1, min(tamanho_pagina, 50)))}
        return await _get_json_with_hash(
            client=client,
            url=url,
            params=params,
            orgao_emissor=self.ORGAO,
            link_direto_fonte="https://pncp.gov.br/app/editais",
        )


# ==============================================================================
# 7. CÂMARA DOS DEPUTADOS (CEAP) — COM PAGINAÇÃO
# ==============================================================================
class LegislativoFederalConnector:
    CAMARA_URL = "https://dadosabertos.camara.leg.br/api/v2"
    ORGAO = "Câmara dos Deputados (Dados Abertos / CEAP)"

    async def consultar_gastos_cota_parlamentar(
        self,
        client: httpx.AsyncClient,
        id_deputado: int,
        ano: int,
        pagina: int = 1,
        itens: int = 100,
    ) -> ConnectorResult:
        url = f"{self.CAMARA_URL}/deputados/{int(id_deputado)}/despesas"
        params = {
            "ano": str(int(ano)),
            "ordem": "DESC",
            "ordenarPor": "dataDocumento",
            "pagina": str(max(1, pagina)),
            "itens": str(max(1, min(itens, 100))),
        }
        return await _get_json_with_hash(
            client=client,
            url=url,
            params=params,
            orgao_emissor=self.ORGAO,
            link_direto_fonte=f"https://www.camara.leg.br/deputados/{int(id_deputado)}",
        )


# ==============================================================================
# 8. IPEADATA — HTTPS + PROTEÇÃO CONTRA ODATA INJECTION
# ==============================================================================
class IpeadataConnector:
    BASE_URL = "https://www.ipeadata.gov.br/api/odata4"
    ORGAO = "Instituto de Pesquisa Econômica Aplicada (Ipeadata)"

    async def consultar_valores_serie(
        self,
        client: httpx.AsyncClient,
        codigo_serie: str,
    ) -> ConnectorResult:
        if not IPEA_SERIE_PATTERN.match(codigo_serie):
            raise ValueError("Código de série Ipeadata inválido.")
        url = f"{self.BASE_URL}/Metadados('{codigo_serie}')/Valores"
        return await _get_json_with_hash(
            client=client,
            url=url,
            params={"$top": "20"},
            orgao_emissor=self.ORGAO,
            link_direto_fonte="https://www.ipeadata.gov.br/",
        )


# ==============================================================================
# 9. TSE — DIVULGACANDCONTAS (SEM ID DE ELEIÇÃO CHUMBADO)
# ==============================================================================
class TSEOficialConnector:
    BASE_URL = "https://divulgacandcontas.tse.jus.br/divulga/rest/v1"
    ORGAO = "Tribunal Superior Eleitoral (TSE / DivulgaCandContas)"

    async def consultar_candidatura(
        self,
        client: httpx.AsyncClient,
        ano_eleicao: int,
        unidade_eleitoral: str,
        id_eleicao: str,
        id_candidato: str,
    ) -> ConnectorResult:
        if not re.fullmatch(r"[A-Za-z0-9]{2,10}", unidade_eleitoral):
            raise ValueError("Unidade eleitoral (UF ou código TSE) inválida.")
        if not re.fullmatch(r"\d{4,15}", str(id_eleicao)):
            raise ValueError("ID da eleição inválido.")
        if not re.fullmatch(r"\d{1,20}", str(id_candidato)):
            raise ValueError("ID do candidato inválido.")

        url = (
            f"{self.BASE_URL}/candidatura/buscar/"
            f"{int(ano_eleicao)}/{unidade_eleitoral.upper()}/{id_eleicao}/candidato/{id_candidato}"
        )
        return await _get_json_with_hash(
            client=client,
            url=url,
            orgao_emissor=self.ORGAO,
            link_direto_fonte="https://divulgacandcontas.tse.jus.br/",
        )
