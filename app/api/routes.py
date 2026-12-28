"""Endpoints REST da API verificaDaBase (/api/v1/*)."""

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile

from app.models.schemas import (
    AuditHistoryItem,
    BudgetAuditRequest,
    BudgetAuditResponse,
    CheckRequest,
    CheckResponse,
    TranscriptionResponse,
    VereditoOficial,
)
from app.services.audio_transcriber import (
    TranscriptionNotConfiguredError,
    TranscriptionProviderError,
    TranscriptionValidationError,
)
from app.services.budget_auditor import TradutorOrcamentario


router = APIRouter(prefix="/api/v1", tags=["verificaDaBase"])


@router.get("/health")
async def health_check(request: Request) -> Dict[str, Any]:
    """Status operacional do backend, SQLite WAL, DuckDB Parquet e Circuit Breakers."""
    orch = request.app.state.orchestrator
    store = request.app.state.sqlite_store
    duckdb_engine = request.app.state.duckdb_engine
    transcriber = request.app.state.transcriber
    cfg = request.app.state.settings

    return {
        "status": "ok",
        "app": cfg.app_name,
        "version": cfg.app_version,
        "cgu_api_key_configured": bool(cfg.transparencia_api_key),
        "transcription": transcriber.available_providers(),
        "sqlite": store.health_stats(),
        "duckdb": duckdb_engine.health_status(),
        "circuit_breakers": orch.fetcher.breaker_states(),
    }


@router.post("/check", response_model=CheckResponse)
async def check_claim(payload: CheckRequest, request: Request) -> CheckResponse:
    """Executa auditoria real em bases oficiais e persiste a trilha SHA-256 no SQLite."""
    orch = request.app.state.orchestrator
    return await orch.check_claim(payload)


@router.get("/history", response_model=List[AuditHistoryItem])
async def get_audit_history(
    request: Request,
    limit: int = Query(default=20, ge=1, le=100),
) -> List[AuditHistoryItem]:
    """Retorna histórico persistido de auditorias da tabela append-only `audit_trail`."""
    store = request.app.state.sqlite_store
    rows = store.list_audits(limit=limit)
    return [
        AuditHistoryItem(
            audit_id=r["id"],
            created_at_utc=r["created_at_utc"],
            claim_text=r["claim_text"],
            dominio=r["domain"],
            classificacao=VereditoOficial(r["verdict"]),
            nivel_confiabilidade=r["reliability_level"],
            rotulo_confiabilidade=r["reliability_label"],
            orgao_governamental=r["government_agency"],
            sha256_payload_bruto=r["raw_sha256"],
            origem_dado=r["cache_origin"],
            latencia_ms=r["latency_ms"],
        )
        for r in rows
    ]


@router.get("/audit/{audit_id}")
async def get_audit_detail(audit_id: str, request: Request) -> Dict[str, Any]:
    """Recupera registro completo de auditoria, incluindo payload bruto e hash SHA-256."""
    store = request.app.state.sqlite_store
    record = store.get_audit_by_id(audit_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Registro de auditoria não encontrado.")
    return record


@router.post("/budget/audit", response_model=BudgetAuditResponse)
async def audit_budget_stages(payload: BudgetAuditRequest) -> BudgetAuditResponse:
    """Confronto contábil determinístico dos 4 estágios da despesa pública (Lei nº 4.320/1964)."""
    try:
        return TradutorOrcamentario.auditar_declaracao_financeira(
            alegado_valor=payload.alegado_valor,
            dotacao=payload.dotacao,
            empenhado=payload.empenhado,
            liquidado=payload.liquidado,
            pago=payload.pago,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/transcribe", response_model=TranscriptionResponse)
async def transcribe_audio(
    request: Request,
    file: UploadFile = File(..., description="Arquivo de áudio (.mp3, .wav, .m4a, .ogg, .flac, .webm)"),
    language: str = Form(default="pt-BR"),
    provider: Optional[str] = Form(default=None, description="auto | gemini | whisper"),
) -> TranscriptionResponse:
    """Transcreve áudio de entrevista via API real (Gemini Transcribe 1 ou Whisper)."""
    transcriber = request.app.state.transcriber
    audio_bytes = await file.read()
    try:
        return await transcriber.transcribe(
            audio_bytes=audio_bytes,
            filename=file.filename or "audio.mp3",
            content_type=file.content_type,
            language=language,
            provider=provider,
        )
    except TranscriptionValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except TranscriptionNotConfiguredError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except TranscriptionProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
