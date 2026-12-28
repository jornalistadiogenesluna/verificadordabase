"""Esquemas Pydantic de entrada, saída e trilha de auditoria."""

from enum import Enum
from typing import Any, Dict, List, Optional, Union

from pydantic import BaseModel, Field


class VereditoOficial(str, Enum):
    VERDADE = "Verdade"
    IMPRECISO = "Impreciso"
    FALSO = "Falso"
    NAO_VERIFICAVEL = "Não Verificável por Fonte Oficial"


class InputMode(str, Enum):
    TEXTO = "Texto"
    VOZ = "Áudio (Microfone)"
    ARQUIVO = "Arquivo Áudio"


class BudgetStages(BaseModel):
    dotacao_atualizada: float = Field(..., ge=0)
    empenhado: float = Field(..., ge=0)
    liquidado: float = Field(..., ge=0)
    pago: float = Field(..., ge=0)


class SourceLink(BaseModel):
    nome: str
    url: str
    descricao: str


class AuditTrailMeta(BaseModel):
    audit_id: str
    endpoint_consultado: str
    parametros_requisicao: Dict[str, Any] = Field(default_factory=dict)
    timestamp_consulta_utc: str
    sha256_payload_bruto: str
    codigo_status_http: int
    orgao_emissor: str
    origem_dado: str
    latencia_ms: int
    versao_motor: str


class CheckRequest(BaseModel):
    claim: str = Field(..., min_length=3, max_length=2000, description="Declaração factual a auditar")
    input_mode: InputMode = InputMode.TEXTO
    codigo_orgao_siafi: Optional[str] = Field(
        default=None,
        pattern=r"^\d{5}$",
        description="Código SIAFI opcional de 5 dígitos para consulta direta na CGU",
    )
    ano: Optional[int] = Field(default=None, ge=1990, le=2035)
    uf: Optional[str] = Field(default=None, min_length=2, max_length=2)


class CheckResponse(BaseModel):
    audit_id: str
    declaracao_original: str
    input_mode: InputMode
    dominio: str
    classificacao: VereditoOficial
    nivel_confiabilidade: int = Field(..., ge=1, le=5)
    rotulo_confiabilidade: str
    parametro_oficial: str
    base_primaria: str
    orgao_governamental: str
    sintese_tecnica: List[str]
    estagios_orcamento: Optional[BudgetStages] = None
    fontes_oficiais: List[SourceLink]
    trilha_auditoria: AuditTrailMeta
    dados_brutos_governamentais: Optional[Union[Dict[str, Any], List[Any]]] = None


class AuditHistoryItem(BaseModel):
    audit_id: str
    created_at_utc: str
    claim_text: str
    dominio: str
    classificacao: VereditoOficial
    nivel_confiabilidade: int
    rotulo_confiabilidade: str
    orgao_governamental: str
    sha256_payload_bruto: str
    origem_dado: str
    latencia_ms: int


class BudgetAuditRequest(BaseModel):
    alegado_valor: float = Field(..., description="Valor financeiro declarado")
    dotacao: float = Field(..., ge=0, description="Dotação orçamentária atualizada")
    empenhado: float = Field(..., ge=0, description="Valor empenhado")
    liquidado: float = Field(..., ge=0, description="Valor liquidado")
    pago: float = Field(..., ge=0, description="Valor efetivamente pago")


class BudgetAuditResponse(BaseModel):
    classificacao: VereditoOficial
    desvio_relativo_pago_pct: Optional[float] = None
    detalhamento_estagios: BudgetStages
    analise_tecnica: str


class TranscriptionResponse(BaseModel):
    transcript: str
    provider: str
    model: str
    language: str
    filename: str
    mime_type: str
    size_bytes: int
    sha256_audio: str
    latency_ms: int

