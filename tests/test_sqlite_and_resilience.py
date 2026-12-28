"""Testes do SQLite WAL (cache com TTL, snapshots D-1 e trilha de auditoria) e Circuit Breaker."""

import time

import pytest

from app.connectors.base import CircuitBreaker, CircuitState, ConnectorResult, ResilientFetcher
from app.db.sqlite_store import SQLiteStore


def test_sqlite_cache_ttl_and_snapshot(tmp_path):
    store = SQLiteStore(tmp_path / "test.db")
    store.set_cache(
        cache_key="bcb:432",
        source="bcb_sgs",
        dados=[{"data": "28/12/2026", "valor": "15.00"}],
        raw_sha256="abc123",
        http_status=200,
        endpoint="https://api.bcb.gov.br/test",
        request_params={"formato": "json"},
        ttl_seconds=1,
    )

    hit = store.get_cache("bcb:432")
    assert hit is not None
    assert hit["sha256"] == "abc123"

    # Aguarda expiração do TTL
    time.sleep(1.1)
    assert store.get_cache("bcb:432") is None

    # Snapshot D-1 permanece disponível para fallback
    snap = store.get_snapshot("bcb:432")
    assert snap is not None
    assert snap["dados"][0]["valor"] == "15.00"


def test_circuit_breaker_lifecycle():
    cb = CircuitBreaker(failure_threshold=2, recovery_seconds=1.0)
    assert cb.state == CircuitState.CLOSED
    cb.record_failure()
    assert cb.state == CircuitState.CLOSED
    cb.record_failure()
    assert cb.state == CircuitState.OPEN
    assert cb.allow_request() is False

    time.sleep(1.05)
    assert cb.state == CircuitState.HALF_OPEN
    assert cb.allow_request() is True

    cb.record_success()
    assert cb.state == CircuitState.CLOSED


@pytest.mark.asyncio
async def test_resilient_fetcher_uses_snapshot_when_api_fails(tmp_path):
    store = SQLiteStore(tmp_path / "resilience.db")
    fetcher = ResilientFetcher(store=store, ttl_seconds=1, failure_threshold=2, recovery_seconds=60.0)
    calls = 0

    async def ok_factory() -> ConnectorResult:
        nonlocal calls
        calls += 1
        return ConnectorResult(
            ok=True,
            dados=[{"valor": "14.25"}],
            endpoint="https://api.bcb.gov.br/432",
            params={},
            timestamp_utc="2026-12-28T00:00:00+00:00",
            sha256_raw="hash_ok",
            http_status=200,
            orgao_emissor="BCB",
            link_direto_fonte="https://www3.bcb.gov.br/sgspub/",
        )

    # 1ª chamada: ao vivo
    r1 = await fetcher.execute("bcb", "k1", ok_factory, "BCB", "https://www3.bcb.gov.br/")
    assert r1.origem_dado == "API_OFICIAL_AO_VIVO"
    assert calls == 1

    # 2ª chamada dentro do TTL: cache L1 sem chamar factory
    r2 = await fetcher.execute("bcb", "k1", ok_factory, "BCB", "https://www3.bcb.gov.br/")
    assert r2.origem_dado == "CACHE_L1_SQLITE"
    assert calls == 1

    # Expira TTL e simula falha da API -> serve snapshot D-1
    time.sleep(1.1)

    async def fail_factory() -> ConnectorResult:
        return ConnectorResult(
            ok=False,
            dados=None,
            endpoint="https://api.bcb.gov.br/432",
            params={},
            timestamp_utc="2026-12-28T00:01:00+00:00",
            sha256_raw="",
            http_status=503,
            orgao_emissor="BCB",
            link_direto_fonte="https://www3.bcb.gov.br/",
            erro="HTTP 503",
        )

    r3 = await fetcher.execute("bcb", "k1", fail_factory, "BCB", "https://www3.bcb.gov.br/")
    assert r3.ok is True
    assert r3.origem_dado == "SNAPSHOT_D1_FALLBACK"
    assert r3.dados == [{"valor": "14.25"}]
