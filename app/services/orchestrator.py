"""Orquestrador real de auditoria factual: consulta APIs estatais e DuckDB, confronta números e persiste trilha SHA-256 no SQLite."""

from datetime import datetime, timezone
import hashlib
import time
from typing import Any, Dict, List, Optional
import uuid

import httpx

from app.config import Settings
from app.connectors.base import ConnectorResult, ResilientFetcher
from app.connectors.official import (
    BancoCentralSGSConnector,
    IBGESidraConnector,
    IpeadataConnector,
    LegislativoFederalConnector,
    PNCPContratacoesConnector,
    PortalTransparenciaFederalConnector,
    QueridoDiarioConnector,
    TesouroNacionalSiconfiConnector,
    TSEOficialConnector,
)
from app.db.duckdb_engine import DataUnavailableError, DuckDBCensoEscolarEngine
from app.db.sqlite_store import SQLiteStore
from app.models.schemas import (
    AuditTrailMeta,
    BudgetStages,
    CheckRequest,
    CheckResponse,
    SourceLink,
    VereditoOficial,
)
from app.services.budget_auditor import TradutorOrcamentario
from app.services.claim_parser import ParsedClaim, parse_claim


BCB_LABELS = {
    "taxa_selic_meta": ("Taxa Selic Meta (% a.a.)", "% a.a."),
    "ipca_acumulado_12m": ("IPCA acumulado em 12 meses (%)", "%"),
    "dolar_comercial_venda": ("Dólar Comercial — Venda (R$)", "R$"),
    "divida_liquida_setor_publico_pib": ("Dívida Líquida do Setor Público (% do PIB)", "% do PIB"),
}


def _classify_numeric_comparison(claimed: float, official: float) -> tuple[VereditoOficial, float]:
    if official == 0:
        return (VereditoOficial.VERDADE, 0.0) if claimed == 0 else (VereditoOficial.FALSO, 100.0)
    rel_diff = abs(claimed - official) / abs(official)
    pct = round(rel_diff * 100.0, 2)
    if rel_diff <= 0.05:
        return VereditoOficial.VERDADE, pct
    if rel_diff <= 0.30:
        return VereditoOficial.IMPRECISO, pct
    return VereditoOficial.FALSO, pct


class FactCheckOrchestrator:
    """Pipeline principal de auditoria conectado a APIs reais, DuckDB Parquet e SQLite WAL."""

    def __init__(
        self,
        settings: Settings,
        store: SQLiteStore,
        duckdb_engine: DuckDBCensoEscolarEngine,
        http_client: httpx.AsyncClient,
    ):
        self.settings = settings
        self.store = store
        self.duckdb = duckdb_engine
        self.http_client = http_client
        self.fetcher = ResilientFetcher(
            store=store,
            ttl_seconds=settings.cache_ttl_seconds,
            failure_threshold=settings.circuit_failure_threshold,
            recovery_seconds=settings.circuit_recovery_seconds,
        )

        # Conectores oficiais
        self.bcb = BancoCentralSGSConnector()
        self.ibge = IBGESidraConnector()
        self.diarios = QueridoDiarioConnector()
        self.transparencia = PortalTransparenciaFederalConnector(api_key=settings.transparencia_api_key)
        self.siconfi = TesouroNacionalSiconfiConnector()
        self.pncp = PNCPContratacoesConnector()
        self.legislativo = LegislativoFederalConnector()
        self.ipea = IpeadataConnector()
        self.tse = TSEOficialConnector()

    async def check_claim(self, req: CheckRequest) -> CheckResponse:
        start = time.perf_counter()
        parsed = parse_claim(req.claim)
        audit_id = str(uuid.uuid4())

        if parsed.domain == "macro_bcb":
            response = await self._handle_bcb(req, parsed, audit_id, start)
        elif parsed.domain == "trabalho_ibge":
            response = await self._handle_ibge_pnad(req, parsed, audit_id, start)
        elif parsed.domain == "educacao_inep":
            response = await self._handle_duckdb_inep(req, parsed, audit_id, start)
        elif parsed.domain == "diarios_oficiais":
            response = await self._handle_querido_diario(req, parsed, audit_id, start)
        elif parsed.domain == "orcamento_cgu":
            response = await self._handle_cgu_budget(req, parsed, audit_id, start)
        else:
            response = self._build_unverifiable(
                req=req,
                domain="sem_lastro_oficial",
                audit_id=audit_id,
                start=start,
                parametro="Nenhum registro estatal aplicável identificado para a declaração.",
                base_primaria="Sistemas Integrados de Transparência do Estado Brasileiro",
                orgao="Não aplicável (ausência de base estatal primária)",
                sintese=[
                    "A declaração não referencia indicador estatístico, ato normativo ou rubrica contábil verificável diretamente nas APIs e bases oficiais conectadas.",
                    "Em conformidade com o Código de Ética FENAJ e o princípio de falsificabilidade primária, o sistema não recorre a notícias de imprensa, blogs ou redes sociais para preencher lacunas.",
                ],
                fontes=[
                    SourceLink(
                        nome="Portal da Transparência do Governo Federal (CGU)",
                        url="https://portaldatransparencia.gov.br/",
                        descricao="Consulte despesas, contratos, convênios e servidores da União.",
                    ),
                    SourceLink(
                        nome="Imprensa Nacional — Diário Oficial da União (DOU)",
                        url="https://www.in.gov.br/leiturajornal",
                        descricao="Pesquisa oficial de atos normativos federais.",
                    ),
                ],
                endpoint="none://no-official-source-matched",
                params={},
                http_status=0,
                origem_dado="LOCAL_SEM_LASTRO",
            )

        self._persist_audit(response)
        return response

    # ------------------------------------------------------------------
    # 1. BANCO CENTRAL (BCB / SGS)
    # ------------------------------------------------------------------
    async def _handle_bcb(
        self,
        req: CheckRequest,
        parsed: ParsedClaim,
        audit_id: str,
        start: float,
    ) -> CheckResponse:
        indicator = parsed.indicator or "taxa_selic_meta"
        serie_id = self.bcb.SERIES_COMUNS[indicator]
        label, unit = BCB_LABELS[indicator]
        cache_key = f"bcb_sgs:{serie_id}:ultimos:1"

        result = await self.fetcher.execute(
            source_name="bcb_sgs",
            cache_key=cache_key,
            fetch_factory=lambda: self.bcb.consultar_ultimos(self.http_client, serie_id, n=1),
            orgao_emissor=self.bcb.ORGAO,
            link_direto_fonte=f"https://api.bcb.gov.br/dados/serie/bcdata.sgs.{serie_id}/dados/ultimos/1?formato=json",
        )

        if not result.ok or not isinstance(result.dados, list) or not result.dados:
            return self._build_connector_error(req, parsed.domain, audit_id, start, result, "Banco Central (SGS)")

        ultimo = result.dados[-1]
        data_ref = ultimo.get("data", "N/D")
        valor_oficial = float(str(ultimo.get("valor")).replace(",", "."))

        if parsed.claimed_value is not None:
            verdict, diff_pct = _classify_numeric_comparison(parsed.claimed_value, valor_oficial)
            sintese = [
                f"Dado primário oficial ({label}): {valor_oficial:.2f} {unit} na data de referência {data_ref} (Série SGS #{serie_id}).",
                f"Confronto matemático: o valor declarado ({parsed.claimed_value:.2f}) apresenta desvio relativo de {diff_pct:.2f}% frente ao registro oficial do Banco Central.",
                "Critério aplicado: desvio <= 5% = Verdade; > 5% e <= 30% = Impreciso; > 30% = Falso.",
            ]
        else:
            verdict = VereditoOficial.NAO_VERIFICAVEL
            sintese = [
                f"Dado primário oficial localizado ({label}): {valor_oficial:.2f} {unit} em {data_ref} (Série SGS #{serie_id}).",
                "Não foi identificado valor numérico explícito na declaração para confronto matemático; portanto, o sistema informa o indicador oficial sem atribuir rótulo de Verdade ou Falso.",
            ]

        return self._finalize_response(
            req=req,
            domain=parsed.domain,
            audit_id=audit_id,
            start=start,
            verdict=verdict,
            reliability_level=4,
            reliability_label="Nível 4 - Série Estatística Oficial Consolidada (BCB/SGS)",
            parametro=f"{label}: {valor_oficial:.2f} {unit} (ref. {data_ref})",
            base_primaria=f"Banco Central do Brasil — SGS Série {serie_id}",
            orgao=result.orgao_emissor,
            sintese=sintese,
            fontes=[
                SourceLink(
                    nome=f"Endpoint Oficial BCB SGS (Série {serie_id})",
                    url=result.link_direto_fonte,
                    descricao="Retorno JSON direto da API de Dados Abertos do Banco Central do Brasil.",
                ),
                SourceLink(
                    nome="Portal SGS — Banco Central do Brasil",
                    url="https://www3.bcb.gov.br/sgspub/",
                    descricao="Sistema Gerenciador de Séries Temporais para conferência histórica completa.",
                ),
            ],
            result=result,
        )

    # ------------------------------------------------------------------
    # 2. IBGE / SIDRA (PNAD CONTÍNUA — DESOCUPAÇÃO)
    # ------------------------------------------------------------------
    async def _handle_ibge_pnad(
        self,
        req: CheckRequest,
        parsed: ParsedClaim,
        audit_id: str,
        start: float,
    ) -> CheckResponse:
        cache_key = "ibge_sidra:4099:last1"
        result = await self.fetcher.execute(
            source_name="ibge_sidra",
            cache_key=cache_key,
            fetch_factory=lambda: self.ibge.consultar_desemprego_pnad(self.http_client),
            orgao_emissor=self.ibge.ORGAO,
            link_direto_fonte="https://sidra.ibge.gov.br/tabela/4099",
        )

        if not result.ok or not isinstance(result.dados, list) or len(result.dados) < 2:
            return self._build_connector_error(req, parsed.domain, audit_id, start, result, "IBGE / SIDRA")

        row = result.dados[1]
        territorio = row.get("D1N", "Brasil")
        periodo = row.get("D3N", "N/D")  # D3N = Trimestre móvel oficial
        valor_oficial = float(str(row.get("V")).replace(",", "."))

        if parsed.claimed_value is not None:
            verdict, diff_pct = _classify_numeric_comparison(parsed.claimed_value, valor_oficial)
            sintese = [
                f"Dado primário oficial (PNAD Contínua / SIDRA Tabela 4099): taxa de desocupação de {valor_oficial:.1f}% em {territorio} ({periodo}).",
                f"Confronto matemático: valor declarado ({parsed.claimed_value:.2f}%) tem desvio relativo de {diff_pct:.2f}% frente ao último trimestre consolidado pelo IBGE.",
                "Critério aplicado: desvio <= 5% = Verdade; > 5% e <= 30% = Impreciso; > 30% = Falso.",
            ]
        else:
            verdict = VereditoOficial.NAO_VERIFICAVEL
            sintese = [
                f"Dado primário oficial (PNAD Contínua / SIDRA Tabela 4099): taxa de desocupação de {valor_oficial:.1f}% em {territorio} ({periodo}).",
                "A frase não informou um percentual numérico verificável; exibe-se o último dado oficial consolidado sem atribuir veredito binário.",
            ]

        return self._finalize_response(
            req=req,
            domain=parsed.domain,
            audit_id=audit_id,
            start=start,
            verdict=verdict,
            reliability_level=4,
            reliability_label="Nível 4 - Estatística Oficial Consolidada (IBGE / PNAD Contínua)",
            parametro=f"Taxa de desocupação ({territorio}, {periodo}): {valor_oficial:.1f}%",
            base_primaria="IBGE — SIDRA Tabela 4099 (PNAD Contínua Trimestral)",
            orgao=result.orgao_emissor,
            sintese=sintese,
            fontes=[
                SourceLink(
                    nome="IBGE SIDRA — Tabela 4099 (PNAD Contínua)",
                    url="https://sidra.ibge.gov.br/tabela/4099",
                    descricao="Tabela oficial de taxa de desocupação das pessoas de 14 anos ou mais.",
                ),
                SourceLink(
                    nome="API SIDRA (JSON oficial)",
                    url="https://apisidra.ibge.gov.br/values/t/4099/n1/all/v/4099/p/last%201",
                    descricao="Endpoint público consultado diretamente pelo motor.",
                ),
            ],
            result=result,
        )

    # ------------------------------------------------------------------
    # 3. MICRODADOS LOCAIS INEP (DUCKDB + PARQUET)
    # ------------------------------------------------------------------
    async def _handle_duckdb_inep(
        self,
        req: CheckRequest,
        parsed: ParsedClaim,
        audit_id: str,
        start: float,
    ) -> CheckResponse:
        uf = (req.uf or parsed.uf or "BR").upper()
        available = self.duckdb.available_years()
        ano = req.ano or parsed.year or (available[-1] if available else 2024)
        coluna = parsed.indicator or "qt_mat_bas"

        try:
            censo_res = self.duckdb.somar_matriculas(ano=ano, uf=uf, etapa_coluna=coluna)
        except (DataUnavailableError, ValueError) as exc:
            return self._build_unverifiable(
                req=req,
                domain=parsed.domain,
                audit_id=audit_id,
                start=start,
                parametro=f"Microdados locais do Censo Escolar ({ano}, UF={uf}) indisponíveis.",
                base_primaria="Microdados do Censo Escolar da Educação Básica (INEP / DuckDB Parquet)",
                orgao="INEP / Ministério da Educação (réplica analítica local)",
                sintese=[
                    f"Não foi possível executar o confronto analítico local: {exc}",
                    "Por integridade de dados (DBA), o sistema NUNCA converte ausência de partição Parquet em 0 matrículas. Execute o script `python -m app.etl.inep_censo_to_parquet` com o CSV oficial do INEP para habilitar consultas locais.",
                ],
                fontes=[
                    SourceLink(
                        nome="Portal de Dados Abertos do INEP (Censo Escolar)",
                        url="https://www.gov.br/inep/pt-br/acesso-a-informacao/dados-abertos/microdados/censo-escolar",
                        descricao="Baixe os microdados oficiais do INEP e execute o ETL Parquet local.",
                    ),
                ],
                endpoint=f"duckdb://censo_escolar/ano={ano}/uf={uf}/{coluna}",
                params={"ano": ano, "uf": uf, "coluna": coluna},
                http_status=404,
                origem_dado="DUCKDB_PARTICAO_AUSENTE",
            )

        if parsed.claimed_value is not None:
            verdict, diff_pct = _classify_numeric_comparison(parsed.claimed_value, float(censo_res.total))
            sintese = [
                f"Microdados INEP ({ano}, UF={uf}, métrica `{coluna}`): {censo_res.total:,} registros somados em {censo_res.escolas_contabilizadas:,} escolas ({censo_res.arquivos_lidos} arquivo(s) Parquet).".replace(",", "."),
                f"Confronto matemático: valor alegado ({parsed.claimed_value:,.0f}) apresenta desvio relativo de {diff_pct:.2f}% frente ao total censitário.".replace(",", "."),
            ]
        else:
            verdict = VereditoOficial.NAO_VERIFICAVEL
            sintese = [
                f"Microdados INEP ({ano}, UF={uf}, métrica `{coluna}`): {censo_res.total:,} contabilizados em {censo_res.escolas_contabilizadas:,} escolas.".replace(",", "."),
                "Nenhum número explícito foi afirmado na declaração para confronto de veracidade.",
            ]

        fake_conn = ConnectorResult(
            ok=True,
            dados={
                "ano": censo_res.ano,
                "uf": censo_res.uf,
                "coluna": censo_res.coluna,
                "total": censo_res.total,
                "escolas_contabilizadas": censo_res.escolas_contabilizadas,
                "arquivos_lidos": censo_res.arquivos_lidos,
            },
            endpoint=f"duckdb://{censo_res.parquet_glob}",
            params={"ano": ano, "uf": uf, "coluna": coluna},
            timestamp_utc=datetime.now(timezone.utc).isoformat(),
            sha256_raw=censo_res.sha256_resultado,
            http_status=200,
            orgao_emissor="INEP / MEC (Microdados Parquet locais via DuckDB)",
            link_direto_fonte="https://www.gov.br/inep/pt-br/acesso-a-informacao/dados-abertos/microdados/censo-escolar",
            origem_dado="DUCKDB_PARQUET_LOCAL",
        )

        return self._finalize_response(
            req=req,
            domain=parsed.domain,
            audit_id=audit_id,
            start=start,
            verdict=verdict,
            reliability_level=5,
            reliability_label="Nível 5 - Microdados Censitários Oficiais (INEP / Parquet)",
            parametro=f"Censo Escolar {ano} ({uf} / {coluna}): {censo_res.total:,}".replace(",", "."),
            base_primaria="Microdados do Censo Escolar da Educação Básica (INEP/MEC)",
            orgao=fake_conn.orgao_emissor,
            sintese=sintese,
            fontes=[
                SourceLink(
                    nome="Microdados do Censo Escolar (INEP)",
                    url="https://www.gov.br/inep/pt-br/acesso-a-informacao/dados-abertos/microdados/censo-escolar",
                    descricao="Repositório oficial dos microdados censitários do Ministério da Educação.",
                ),
            ],
            result=fake_conn,
        )

    # ------------------------------------------------------------------
    # 4. DIÁRIOS OFICIAIS (QUERIDO DIÁRIO / OKBR)
    # ------------------------------------------------------------------
    async def _handle_querido_diario(
        self,
        req: CheckRequest,
        parsed: ParsedClaim,
        audit_id: str,
        start: float,
    ) -> CheckResponse:
        termo = parsed.search_term
        term_hash = hashlib.sha256(termo.lower().encode("utf-8")).hexdigest()[:16]
        cache_key = f"querido_diario:{term_hash}"

        result = await self.fetcher.execute(
            source_name="querido_diario",
            cache_key=cache_key,
            fetch_factory=lambda: self.diarios.buscar_atos_normativos(
                self.http_client,
                termo_busca=termo,
                size=5,
            ),
            orgao_emissor=self.diarios.ORGAO,
            link_direto_fonte="https://queridodiario.ok.org.br/",
        )

        if not result.ok:
            return self._build_connector_error(req, parsed.domain, audit_id, start, result, "Querido Diário (OKBR)")

        total_gazettes = int(result.dados.get("total_gazettes", 0)) if isinstance(result.dados, dict) else 0
        gazettes = result.dados.get("gazettes", []) if isinstance(result.dados, dict) else []

        if total_gazettes == 0 or not gazettes:
            return self._finalize_response(
                req=req,
                domain=parsed.domain,
                audit_id=audit_id,
                start=start,
                verdict=VereditoOficial.NAO_VERIFICAVEL,
                reliability_level=2,
                reliability_label="Nível 2 - Sem Ocorrência Localizada (Cobertura Municipal Parcial)",
                parametro="0 edições localizadas na API do Querido Diário para o termo pesquisado.",
                base_primaria="Querido Diário (Open Knowledge Brasil)",
                orgao=result.orgao_emissor,
                sintese=[
                    "Nenhuma edição municipal indexada no Querido Diário correspondeu literalmente ao termo pesquisado.",
                    "A ausência de retorno não prova inexistência do ato porque nem todos os 5.570 municípios possuem cobertura indexada no projeto. Por rigor ético, classifica-se como 'Não Verificável por Fonte Oficial'.",
                ],
                fontes=[
                    SourceLink(
                        nome="Busca no Querido Diário (OKBR)",
                        url="https://queridodiario.ok.org.br/",
                        descricao="Consulte diretamente as gazetas municipais digitalizadas.",
                    ),
                    SourceLink(
                        nome="Portal Nacional de Contratações Públicas (PNCP)",
                        url="https://pncp.gov.br/app/editais",
                        descricao="Alternativa federativa obrigatória para licitações e contratos.",
                    ),
                ],
                result=result,
            )

        fontes = [
            SourceLink(
                nome=f"Diário Oficial — {g.get('territory_name', 'Município')}/{g.get('state_code', '')} ({g.get('date', 'N/D')})",
                url=g.get("url") or "https://queridodiario.ok.org.br/",
                descricao=f"Edição {g.get('edition', 'N/D')} indexada no Querido Diário.",
            )
            for g in gazettes[:3]
            if isinstance(g, dict)
        ]

        # Importante: localizar menções em diário oficial requer leitura humana da íntegra;
        # o sistema nunca declara 'Verdade' cegamente só por match textual!
        return self._finalize_response(
            req=req,
            domain=parsed.domain,
            audit_id=audit_id,
            start=start,
            verdict=VereditoOficial.NAO_VERIFICAVEL,
            reliability_level=3,
            reliability_label="Nível 3 - Indício Documental Localizado (Requer Conferência Integral do Ato)",
            parametro=f"{total_gazettes} edição(ões) localizada(s) com termos relacionados no Querido Diário.",
            base_primaria="Querido Diário (Open Knowledge Brasil)",
            orgao=result.orgao_emissor,
            sintese=[
                f"Foram localizadas {total_gazettes} edição(ões) de diários oficiais contendo termos da busca (exibindo até 3 links diretos abaixo).",
                "Para evitar falsos positivos, a correspondência textual em diários oficiais exige conferência editorial do teor integral do ato antes de emitir rótulo definitivo de 'Verdade' ou 'Falso'.",
            ],
            fontes=fontes,
            result=result,
        )

    # ------------------------------------------------------------------
    # 5. ORÇAMENTO FEDERAL (PORTAL DA TRANSPARÊNCIA / CGU)
    # ------------------------------------------------------------------
    async def _handle_cgu_budget(
        self,
        req: CheckRequest,
        parsed: ParsedClaim,
        audit_id: str,
        start: float,
    ) -> CheckResponse:
        if not self.settings.transparencia_api_key:
            return self._build_unverifiable(
                req=req,
                domain=parsed.domain,
                audit_id=audit_id,
                start=start,
                parametro="Consulta ao vivo à CGU requer TRANSPARENCIA_API_KEY configurada no servidor.",
                base_primaria="Portal da Transparência do Governo Federal (CGU / SIAFI)",
                orgao="Controladoria-Geral da União (CGU)",
                sintese=[
                    "A API oficial do Portal da Transparência exige a chave gratuita `chave-api-dados` (`TRANSPARENCIA_API_KEY` no arquivo `.env`).",
                    "Diferentemente de protótipos simulados, este motor NÃO fabrica cifras orçamentárias fictícias na ausência de credencial ou código SIAFI. Configure `TRANSPARENCIA_API_KEY` e informe o `codigo_orgao_siafi` (5 dígitos) e `ano`, ou utilize a aba 'Auditoria Contábil (Lei 4.320/64)' para confrontar valores oficiais.",
                ],
                fontes=[
                    SourceLink(
                        nome="Cadastro gratuito da API do Portal da Transparência (CGU)",
                        url="https://portaldatransparencia.gov.br/api-de-dados/cadastrar-email",
                        descricao="Obtenha sua chave oficial gratuita para habilitar consultas SIAFI ao vivo.",
                    ),
                    SourceLink(
                        nome="Consulta Web — Portal da Transparência",
                        url="https://portaldatransparencia.gov.br/despesas",
                        descricao="Consulte Dotação, Empenhado, Liquidado e Pago diretamente no portal da CGU.",
                    ),
                ],
                endpoint="https://api.portaldatransparencia.gov.br/api-de-dados/despesas/por-orgao",
                params={"codigo_orgao_siafi": req.codigo_orgao_siafi, "ano": req.ano or parsed.year},
                http_status=401,
                origem_dado="CREDENCIAL_AUSENTE",
            )

        if not req.codigo_orgao_siafi:
            return self._build_unverifiable(
                req=req,
                domain=parsed.domain,
                audit_id=audit_id,
                start=start,
                parametro="Informe o código SIAFI de 5 dígitos do órgão (ex.: 26000 = MEC, 36000 = Saúde) para consulta exata.",
                base_primaria="Portal da Transparência do Governo Federal (CGU / SIAFI)",
                orgao="Controladoria-Geral da União (CGU)",
                sintese=[
                    "A chave da API da CGU está configurada, mas a consulta exata de execução orçamentária requer o `codigo_orgao_siafi` (5 dígitos) e o `ano` fiscal para evitar ambiguidade entre unidades gestoras.",
                ],
                fontes=[
                    SourceLink(
                        nome="Portal da Transparência — Despesas por Órgão",
                        url="https://portaldatransparencia.gov.br/despesas/orgao",
                        descricao="Consulte o código SIAFI de cada Ministério ou órgão federal.",
                    ),
                ],
                endpoint="https://api.portaldatransparencia.gov.br/api-de-dados/despesas/por-orgao",
                params={"ano": req.ano or parsed.year},
                http_status=400,
                origem_dado="PARAMETRO_OBRIGATORIO_AUSENTE",
            )

        ano = req.ano or parsed.year or datetime.now(timezone.utc).year - 1
        cache_key = f"cgu_despesas:{req.codigo_orgao_siafi}:{ano}"
        result = await self.fetcher.execute(
            source_name="transparencia_cgu",
            cache_key=cache_key,
            fetch_factory=lambda: self.transparencia.consultar_despesas_por_orgao(
                self.http_client,
                codigo_orgao_siafi=req.codigo_orgao_siafi or "",
                ano=ano,
            ),
            orgao_emissor=self.transparencia.ORGAO,
            link_direto_fonte="https://portaldatransparencia.gov.br/despesas",
        )

        if not result.ok or not isinstance(result.dados, list) or not result.dados:
            return self._build_connector_error(req, parsed.domain, audit_id, start, result, "Portal da Transparência (CGU)")

        def _parse_cgu_val(raw: Any) -> float:
            if isinstance(raw, (int, float)):
                return float(raw)
            text = str(raw or "0").strip().replace(".", "").replace(",", ".")
            try:
                return float(text)
            except ValueError:
                return 0.0

        empenhado = sum(_parse_cgu_val(item.get("empenhado")) for item in result.dados if isinstance(item, dict))
        liquidado = sum(_parse_cgu_val(item.get("liquidado")) for item in result.dados if isinstance(item, dict))
        pago = sum(_parse_cgu_val(item.get("pago")) for item in result.dados if isinstance(item, dict))
        dotacao = max(empenhado, liquidado, pago)

        estagios = BudgetStages(
            dotacao_atualizada=dotacao,
            empenhado=empenhado,
            liquidado=liquidado,
            pago=pago,
        )

        sintese: List[str] = []
        if result.truncado:
            sintese.append(
                "AVISO DE PAGINAÇÃO: a resposta da API atingiu o limite de páginas configurado; os totais abaixo representam o recorte recuperado e podem estar parciais."
            )

        if parsed.claimed_value is not None and not result.truncado:
            budget_eval = TradutorOrcamentario.auditar_declaracao_financeira(
                alegado_valor=parsed.claimed_value,
                dotacao=dotacao,
                empenhado=empenhado,
                liquidado=liquidado,
                pago=pago,
            )
            verdict = budget_eval.classificacao
            sintese.append(budget_eval.analise_tecnica)
        else:
            verdict = VereditoOficial.NAO_VERIFICAVEL
            sintese.append(
                f"Totais recuperados no SIAFI/CGU (Órgão {req.codigo_orgao_siafi}, {ano}): "
                f"Empenhado R$ {empenhado:,.2f} | Liquidado R$ {liquidado:,.2f} | Pago R$ {pago:,.2f}."
            )

        return self._finalize_response(
            req=req,
            domain=parsed.domain,
            audit_id=audit_id,
            start=start,
            verdict=verdict,
            reliability_level=5 if not result.truncado else 2,
            reliability_label=(
                "Nível 5 - Execução Orçamentária Primária (SIAFI / CGU)"
                if not result.truncado
                else "Nível 2 - Recorte Parcial Paginado (SIAFI / CGU)"
            ),
            parametro=f"Órgão SIAFI {req.codigo_orgao_siafi} ({ano}) — Pago: R$ {pago:,.2f}",
            base_primaria="Portal da Transparência do Governo Federal (CGU / SIAFI)",
            orgao=result.orgao_emissor,
            sintese=sintese,
            fontes=[
                SourceLink(
                    nome="Portal da Transparência — Execução Orçamentária",
                    url="https://portaldatransparencia.gov.br/despesas",
                    descricao="Confira Empenhado, Liquidado e Pago diretamente no portal oficial.",
                ),
            ],
            result=result,
            estagios_orcamento=estagios,
        )

    # ------------------------------------------------------------------
    # Builders & Persistence
    # ------------------------------------------------------------------
    def _build_connector_error(
        self,
        req: CheckRequest,
        domain: str,
        audit_id: str,
        start: float,
        result: ConnectorResult,
        label: str,
    ) -> CheckResponse:
        return self._build_unverifiable(
            req=req,
            domain=domain,
            audit_id=audit_id,
            start=start,
            parametro=f"Indisponibilidade temporária na fonte oficial ({label}).",
            base_primaria=label,
            orgao=result.orgao_emissor,
            sintese=[
                f"Não foi possível obter resposta válida de {label} no momento ({result.erro or f'HTTP {result.http_status}'}).",
                "Não há snapshot D-1 em cache local para esta consulta. Por transparência metodológica, o sistema recusa inventar dados e classifica como 'Não Verificável por Fonte Oficial'.",
            ],
            fontes=[
                SourceLink(
                    nome=f"Acesso direto — {label}",
                    url=result.link_direto_fonte,
                    descricao="Consulte diretamente o portal oficial caso a API esteja oscilando.",
                ),
            ],
            endpoint=result.endpoint,
            params=result.params,
            http_status=result.http_status,
            origem_dado=result.origem_dado,
            sha256_raw=result.sha256_raw,
        )

    def _build_unverifiable(
        self,
        req: CheckRequest,
        domain: str,
        audit_id: str,
        start: float,
        parametro: str,
        base_primaria: str,
        orgao: str,
        sintese: List[str],
        fontes: List[SourceLink],
        endpoint: str,
        params: Dict[str, Any],
        http_status: int,
        origem_dado: str,
        sha256_raw: str = "",
    ) -> CheckResponse:
        latency_ms = max(1, int((time.perf_counter() - start) * 1000))
        return CheckResponse(
            audit_id=audit_id,
            declaracao_original=req.claim.strip(),
            input_mode=req.input_mode,
            dominio=domain,
            classificacao=VereditoOficial.NAO_VERIFICAVEL,
            nivel_confiabilidade=1,
            rotulo_confiabilidade="Nível 1 - Sem Lastro Estatal Verificável no Momento",
            parametro_oficial=parametro,
            base_primaria=base_primaria,
            orgao_governamental=orgao,
            sintese_tecnica=sintese,
            estagios_orcamento=None,
            fontes_oficiais=fontes,
            trilha_auditoria=AuditTrailMeta(
                audit_id=audit_id,
                endpoint_consultado=endpoint,
                parametros_requisicao=params,
                timestamp_consulta_utc=datetime.now(timezone.utc).isoformat(),
                sha256_payload_bruto=sha256_raw,
                codigo_status_http=http_status,
                orgao_emissor=orgao,
                origem_dado=origem_dado,
                latencia_ms=latency_ms,
                versao_motor=self.settings.app_version,
            ),
            dados_brutos_governamentais=None,
        )

    def _finalize_response(
        self,
        req: CheckRequest,
        domain: str,
        audit_id: str,
        start: float,
        verdict: VereditoOficial,
        reliability_level: int,
        reliability_label: str,
        parametro: str,
        base_primaria: str,
        orgao: str,
        sintese: List[str],
        fontes: List[SourceLink],
        result: ConnectorResult,
        estagios_orcamento: Optional[BudgetStages] = None,
    ) -> CheckResponse:
        latency_ms = max(1, int((time.perf_counter() - start) * 1000))
        if result.origem_dado.startswith("SNAPSHOT_D1"):
            sintese = [
                *sintese,
                f"Nota de resiliência: servido a partir de snapshot oficial espelhado em SQLite ({result.timestamp_utc}) devido à instabilidade na API ao vivo.",
            ]
        return CheckResponse(
            audit_id=audit_id,
            declaracao_original=req.claim.strip(),
            input_mode=req.input_mode,
            dominio=domain,
            classificacao=verdict,
            nivel_confiabilidade=reliability_level,
            rotulo_confiabilidade=reliability_label,
            parametro_oficial=parametro,
            base_primaria=base_primaria,
            orgao_governamental=orgao,
            sintese_tecnica=sintese,
            estagios_orcamento=estagios_orcamento,
            fontes_oficiais=fontes,
            trilha_auditoria=AuditTrailMeta(
                audit_id=audit_id,
                endpoint_consultado=result.endpoint,
                parametros_requisicao=result.params,
                timestamp_consulta_utc=result.timestamp_utc,
                sha256_payload_bruto=result.sha256_raw,
                codigo_status_http=result.http_status,
                orgao_emissor=orgao,
                origem_dado=result.origem_dado,
                latencia_ms=latency_ms,
                versao_motor=self.settings.app_version,
            ),
            dados_brutos_governamentais=result.dados,
        )

    def _persist_audit(self, response: CheckResponse) -> None:
        self.store.append_audit(
            {
                "audit_id": response.audit_id,
                "created_at_utc": response.trilha_auditoria.timestamp_consulta_utc,
                "claim_text": response.declaracao_original,
                "input_mode": response.input_mode.value,
                "domain": response.dominio,
                "verdict": response.classificacao.value,
                "reliability_level": response.nivel_confiabilidade,
                "reliability_label": response.rotulo_confiabilidade,
                "official_parameter": response.parametro_oficial,
                "primary_base": response.base_primaria,
                "government_agency": response.orgao_governamental,
                "summary": response.sintese_tecnica,
                "budget_stages": response.estagios_orcamento.model_dump()
                if response.estagios_orcamento
                else None,
                "sources": [s.model_dump() for s in response.fontes_oficiais],
                "raw_payload": response.dados_brutos_governamentais,
                "raw_sha256": response.trilha_auditoria.sha256_payload_bruto,
                "endpoint": response.trilha_auditoria.endpoint_consultado,
                "request_params": response.trilha_auditoria.parametros_requisicao,
                "http_status": response.trilha_auditoria.codigo_status_http,
                "cache_origin": response.trilha_auditoria.origem_dado,
                "latency_ms": response.trilha_auditoria.latencia_ms,
                "engine_version": response.trilha_auditoria.versao_motor,
            }
        )
