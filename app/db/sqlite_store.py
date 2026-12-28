"""Camada de persistência SQLite (modo WAL) para cache L1 com TTL, snapshots D-1 e trilha de auditoria append-only."""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import time
from typing import Any, Dict, Iterator, List, Optional


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS cache_entries (
    cache_key TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    raw_sha256 TEXT NOT NULL,
    http_status INTEGER NOT NULL,
    endpoint TEXT NOT NULL,
    request_params_json TEXT NOT NULL,
    created_at_utc TEXT NOT NULL,
    expires_at_epoch REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_cache_expires ON cache_entries(expires_at_epoch);

CREATE TABLE IF NOT EXISTS official_snapshots (
    snapshot_key TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    raw_sha256 TEXT NOT NULL,
    http_status INTEGER NOT NULL,
    endpoint TEXT NOT NULL,
    request_params_json TEXT NOT NULL,
    captured_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_trail (
    id TEXT PRIMARY KEY,
    created_at_utc TEXT NOT NULL,
    claim_text TEXT NOT NULL,
    input_mode TEXT NOT NULL,
    domain TEXT NOT NULL,
    verdict TEXT NOT NULL,
    reliability_level INTEGER NOT NULL,
    reliability_label TEXT NOT NULL,
    official_parameter TEXT NOT NULL,
    primary_base TEXT NOT NULL,
    government_agency TEXT NOT NULL,
    summary_json TEXT NOT NULL,
    budget_stages_json TEXT,
    sources_json TEXT NOT NULL,
    raw_payload_json TEXT,
    raw_sha256 TEXT NOT NULL,
    endpoint TEXT NOT NULL,
    request_params_json TEXT NOT NULL,
    http_status INTEGER NOT NULL,
    cache_origin TEXT NOT NULL,
    latency_ms INTEGER NOT NULL,
    engine_version TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_audit_created_at ON audit_trail(created_at_utc DESC);
CREATE INDEX IF NOT EXISTS idx_audit_domain ON audit_trail(domain);
CREATE INDEX IF NOT EXISTS idx_audit_verdict ON audit_trail(verdict);
"""


class SQLiteStore:
    """Repositório SQLite com WAL para cache expirável, snapshots de fallback e log imutável de auditoria."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            conn.execute("PRAGMA busy_timeout=5000;")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)

    # ------------------------------------------------------------------
    # Cache L1 com TTL
    # ------------------------------------------------------------------
    def get_cache(self, cache_key: str) -> Optional[Dict[str, Any]]:
        now_epoch = time.time()
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT cache_key, source, payload_json, raw_sha256, http_status,
                       endpoint, request_params_json, created_at_utc, expires_at_epoch
                FROM cache_entries
                WHERE cache_key = ?
                """,
                (cache_key,),
            ).fetchone()

            if row is None:
                return None

            if row["expires_at_epoch"] <= now_epoch:
                conn.execute("DELETE FROM cache_entries WHERE cache_key = ?", (cache_key,))
                return None

            return {
                "source": row["source"],
                "dados": json.loads(row["payload_json"]),
                "sha256": row["raw_sha256"],
                "http_status": row["http_status"],
                "endpoint": row["endpoint"],
                "request_params": json.loads(row["request_params_json"]),
                "created_at_utc": row["created_at_utc"],
            }

    def set_cache(
        self,
        cache_key: str,
        source: str,
        dados: Any,
        raw_sha256: str,
        http_status: int,
        endpoint: str,
        request_params: Dict[str, Any],
        ttl_seconds: int,
    ) -> None:
        now_utc = datetime.now(timezone.utc).isoformat()
        expires_at = time.time() + max(1, ttl_seconds)
        payload_json = json.dumps(dados, ensure_ascii=False)
        params_json = json.dumps(request_params, ensure_ascii=False)

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO cache_entries (
                    cache_key, source, payload_json, raw_sha256, http_status,
                    endpoint, request_params_json, created_at_utc, expires_at_epoch
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    source = excluded.source,
                    payload_json = excluded.payload_json,
                    raw_sha256 = excluded.raw_sha256,
                    http_status = excluded.http_status,
                    endpoint = excluded.endpoint,
                    request_params_json = excluded.request_params_json,
                    created_at_utc = excluded.created_at_utc,
                    expires_at_epoch = excluded.expires_at_epoch
                """,
                (
                    cache_key,
                    source,
                    payload_json,
                    raw_sha256,
                    http_status,
                    endpoint,
                    params_json,
                    now_utc,
                    expires_at,
                ),
            )
            # Atualiza também o snapshot de resiliência para uso quando o circuit breaker abrir
            conn.execute(
                """
                INSERT INTO official_snapshots (
                    snapshot_key, source, payload_json, raw_sha256, http_status,
                    endpoint, request_params_json, captured_at_utc
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(snapshot_key) DO UPDATE SET
                    source = excluded.source,
                    payload_json = excluded.payload_json,
                    raw_sha256 = excluded.raw_sha256,
                    http_status = excluded.http_status,
                    endpoint = excluded.endpoint,
                    request_params_json = excluded.request_params_json,
                    captured_at_utc = excluded.captured_at_utc
                """,
                (
                    cache_key,
                    source,
                    payload_json,
                    raw_sha256,
                    http_status,
                    endpoint,
                    params_json,
                    now_utc,
                ),
            )

    def get_snapshot(self, snapshot_key: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT snapshot_key, source, payload_json, raw_sha256, http_status,
                       endpoint, request_params_json, captured_at_utc
                FROM official_snapshots
                WHERE snapshot_key = ?
                """,
                (snapshot_key,),
            ).fetchone()
            if row is None:
                return None
            return {
                "source": row["source"],
                "dados": json.loads(row["payload_json"]),
                "sha256": row["raw_sha256"],
                "http_status": row["http_status"],
                "endpoint": row["endpoint"],
                "request_params": json.loads(row["request_params_json"]),
                "captured_at_utc": row["captured_at_utc"],
            }

    def purge_expired_cache(self) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM cache_entries WHERE expires_at_epoch <= ?",
                (time.time(),),
            )
            return cur.rowcount

    # ------------------------------------------------------------------
    # Trilha de Auditoria Imutável (Append-Only)
    # ------------------------------------------------------------------
    def append_audit(self, record: Dict[str, Any]) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO audit_trail (
                    id, created_at_utc, claim_text, input_mode, domain, verdict,
                    reliability_level, reliability_label, official_parameter,
                    primary_base, government_agency, summary_json, budget_stages_json,
                    sources_json, raw_payload_json, raw_sha256, endpoint,
                    request_params_json, http_status, cache_origin, latency_ms, engine_version
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record["audit_id"],
                    record["created_at_utc"],
                    record["claim_text"],
                    record["input_mode"],
                    record["domain"],
                    record["verdict"],
                    record["reliability_level"],
                    record["reliability_label"],
                    record["official_parameter"],
                    record["primary_base"],
                    record["government_agency"],
                    json.dumps(record["summary"], ensure_ascii=False),
                    json.dumps(record["budget_stages"], ensure_ascii=False)
                    if record.get("budget_stages") is not None
                    else None,
                    json.dumps(record["sources"], ensure_ascii=False),
                    json.dumps(record["raw_payload"], ensure_ascii=False)
                    if record.get("raw_payload") is not None
                    else None,
                    record["raw_sha256"],
                    record["endpoint"],
                    json.dumps(record["request_params"], ensure_ascii=False),
                    record["http_status"],
                    record["cache_origin"],
                    record["latency_ms"],
                    record["engine_version"],
                ),
            )

    def list_audits(self, limit: int = 25) -> List[Dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 100))
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, created_at_utc, claim_text, domain, verdict,
                       reliability_level, reliability_label, government_agency,
                       raw_sha256, cache_origin, latency_ms
                FROM audit_trail
                ORDER BY created_at_utc DESC
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
            return [dict(row) for row in rows]

    def get_audit_by_id(self, audit_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM audit_trail WHERE id = ?",
                (audit_id,),
            ).fetchone()
            if row is None:
                return None
            data = dict(row)
            data["summary"] = json.loads(data.pop("summary_json"))
            budget_raw = data.pop("budget_stages_json")
            data["budget_stages"] = json.loads(budget_raw) if budget_raw else None
            data["sources"] = json.loads(data.pop("sources_json"))
            raw_payload = data.pop("raw_payload_json")
            data["raw_payload"] = json.loads(raw_payload) if raw_payload else None
            data["request_params"] = json.loads(data.pop("request_params_json"))
            return data

    def health_stats(self) -> Dict[str, int]:
        with self._connect() as conn:
            audits = conn.execute("SELECT COUNT(*) FROM audit_trail").fetchone()[0]
            cache = conn.execute("SELECT COUNT(*) FROM cache_entries").fetchone()[0]
            snapshots = conn.execute("SELECT COUNT(*) FROM official_snapshots").fetchone()[0]
            return {
                "audit_trail_rows": int(audits),
                "cache_entries": int(cache),
                "official_snapshots": int(snapshots),
            }
