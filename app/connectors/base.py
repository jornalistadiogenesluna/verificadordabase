"""Infraestrutura base dos conectores: hash SHA-256 de bytes brutos, Circuit Breaker (Closed/Open/Half-Open) e cache SQLite."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
import hashlib
import time
from typing import Any, Awaitable, Callable, Dict, Optional

from app.db.sqlite_store import SQLiteStore


def sha256_raw_bytes(payload: bytes) -> str:
    """Calcula SHA-256 sobre os bytes exatos retornados pelo servidor estatal."""
    return hashlib.sha256(payload).hexdigest()


@dataclass(frozen=True)
class ConnectorResult:
    """Contrato uniforme retornado por todos os conectores (inclusive em falha)."""

    ok: bool
    dados: Any
    endpoint: str
    params: Dict[str, Any]
    timestamp_utc: str
    sha256_raw: str
    http_status: int
    orgao_emissor: str
    link_direto_fonte: str
    origem_dado: str = "API_OFICIAL_AO_VIVO"
    erro: Optional[str] = None
    truncado: bool = False
    meta: Dict[str, Any] = field(default_factory=dict)


class CircuitState(str, Enum):
    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"


class CircuitBreaker:
    """Circuit Breaker com transição completa CLOSED -> OPEN -> HALF_OPEN -> CLOSED."""

    def __init__(self, failure_threshold: int = 3, recovery_seconds: float = 60.0):
        self.failure_threshold = max(1, failure_threshold)
        self.recovery_seconds = max(1.0, recovery_seconds)
        self._state = CircuitState.CLOSED
        self._failure_count = 0
        self._opened_at: Optional[float] = None

    @property
    def state(self) -> CircuitState:
        if self._state == CircuitState.OPEN and self._opened_at is not None:
            if (time.monotonic() - self._opened_at) >= self.recovery_seconds:
                self._state = CircuitState.HALF_OPEN
        return self._state

    def allow_request(self) -> bool:
        return self.state in (CircuitState.CLOSED, CircuitState.HALF_OPEN)

    def record_success(self) -> None:
        self._failure_count = 0
        self._opened_at = None
        self._state = CircuitState.CLOSED

    def record_failure(self) -> None:
        self._failure_count += 1
        if self._state == CircuitState.HALF_OPEN or self._failure_count >= self.failure_threshold:
            self._state = CircuitState.OPEN
            self._opened_at = time.monotonic()


class ResilientFetcher:
    """Orquestra Cache L1 (SQLite TTL) + Circuit Breaker por fonte + Fallback de Snapshot D-1."""

    def __init__(
        self,
        store: SQLiteStore,
        ttl_seconds: int = 900,
        failure_threshold: int = 3,
        recovery_seconds: float = 60.0,
    ):
        self.store = store
        self.ttl_seconds = ttl_seconds
        self.failure_threshold = failure_threshold
        self.recovery_seconds = recovery_seconds
        self._breakers: Dict[str, CircuitBreaker] = {}

    def get_breaker(self, source_name: str) -> CircuitBreaker:
        if source_name not in self._breakers:
            self._breakers[source_name] = CircuitBreaker(
                failure_threshold=self.failure_threshold,
                recovery_seconds=self.recovery_seconds,
            )
        return self._breakers[source_name]

    async def execute(
        self,
        source_name: str,
        cache_key: str,
        fetch_factory: Callable[[], Awaitable[ConnectorResult]],
        orgao_emissor: str,
        link_direto_fonte: str,
    ) -> ConnectorResult:
        """Executa consulta resiliente usando factory callable (evita corotina vazada em cache hit)."""
        # 1. Cache L1 persistido em SQLite com TTL
        cached = self.store.get_cache(cache_key)
        if cached is not None:
            return ConnectorResult(
                ok=True,
                dados=cached["dados"],
                endpoint=cached["endpoint"],
                params=cached["request_params"],
                timestamp_utc=cached["created_at_utc"],
                sha256_raw=cached["sha256"],
                http_status=cached["http_status"],
                orgao_emissor=orgao_emissor,
                link_direto_fonte=link_direto_fonte,
                origem_dado="CACHE_L1_SQLITE",
            )

        breaker = self.get_breaker(source_name)

        # 2. Se o circuito estiver aberto, serve snapshot D-1 sem atingir API instável
        if not breaker.allow_request():
            snapshot = self.store.get_snapshot(cache_key)
            if snapshot is not None:
                return ConnectorResult(
                    ok=True,
                    dados=snapshot["dados"],
                    endpoint=snapshot["endpoint"],
                    params=snapshot["request_params"],
                    timestamp_utc=snapshot["captured_at_utc"],
                    sha256_raw=snapshot["sha256"],
                    http_status=snapshot["http_status"],
                    orgao_emissor=orgao_emissor,
                    link_direto_fonte=link_direto_fonte,
                    origem_dado="SNAPSHOT_D1_CIRCUIT_OPEN",
                )
            return ConnectorResult(
                ok=False,
                dados=None,
                endpoint="",
                params={},
                timestamp_utc=datetime.now(timezone.utc).isoformat(),
                sha256_raw="",
                http_status=503,
                orgao_emissor=orgao_emissor,
                link_direto_fonte=link_direto_fonte,
                origem_dado="CIRCUIT_OPEN_SEM_SNAPSHOT",
                erro=f"Circuito aberto para '{source_name}' e nenhum snapshot local disponível.",
            )

        # 3. Chamada ao vivo via factory
        result = await fetch_factory()
        if result.ok:
            breaker.record_success()
            self.store.set_cache(
                cache_key=cache_key,
                source=source_name,
                dados=result.dados,
                raw_sha256=result.sha256_raw,
                http_status=result.http_status,
                endpoint=result.endpoint,
                request_params=result.params,
                ttl_seconds=self.ttl_seconds,
            )
            return result

        # 4. Falha na API oficial: registra no breaker e tenta snapshot D-1
        breaker.record_failure()
        snapshot = self.store.get_snapshot(cache_key)
        if snapshot is not None:
            return ConnectorResult(
                ok=True,
                dados=snapshot["dados"],
                endpoint=snapshot["endpoint"],
                params=snapshot["request_params"],
                timestamp_utc=snapshot["captured_at_utc"],
                sha256_raw=snapshot["sha256"],
                http_status=snapshot["http_status"],
                orgao_emissor=orgao_emissor,
                link_direto_fonte=link_direto_fonte,
                origem_dado="SNAPSHOT_D1_FALLBACK",
                meta={"aviso_fallback": result.erro or f"HTTP {result.http_status}"},
            )
        return result

    def breaker_states(self) -> Dict[str, str]:
        return {name: breaker.state.value for name, breaker in self._breakers.items()}
