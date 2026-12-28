"""Ponto de entrada FastAPI do verificaDaBase (API REST + Frontend estático + Lifespan SQLite/DuckDB/HTTPX)."""

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
import httpx

from app.api.routes import router as api_router
from app.config import Settings, settings as default_settings
from app.db.duckdb_engine import DuckDBCensoEscolarEngine
from app.db.sqlite_store import SQLiteStore
from app.services.audio_transcriber import AudioTranscriber
from app.services.orchestrator import FactCheckOrchestrator


PROJECT_ROOT = Path(__file__).resolve().parent.parent
FRONTEND_DIR = PROJECT_ROOT / "frontend"


def create_app(
    custom_settings: Optional[Settings] = None,
    http_transport: Optional[httpx.AsyncBaseTransport] = None,
) -> FastAPI:
    """Factory do aplicativo FastAPI (facilita injeção de configurações e transporte HTTP em testes)."""
    cfg = custom_settings or default_settings

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        sqlite_store = SQLiteStore(cfg.sqlite_db_path)
        sqlite_store.purge_expired_cache()
        duckdb_engine = DuckDBCensoEscolarEngine(cfg.duckdb_parquet_dir)

        client_kwargs = {
            "timeout": httpx.Timeout(cfg.http_timeout_seconds),
            "follow_redirects": True,
            "headers": {
                "User-Agent": f"{cfg.app_name}/{cfg.app_version} (Auditoria de Dados Publicos - LAI 12.527/2011)",
                "Accept": "application/json",
            },
        }
        if http_transport is not None:
            client_kwargs["transport"] = http_transport

        async with httpx.AsyncClient(**client_kwargs) as http_client:
            app.state.settings = cfg
            app.state.sqlite_store = sqlite_store
            app.state.duckdb_engine = duckdb_engine
            app.state.transcriber = AudioTranscriber(
                settings=cfg,
                http_client=http_client,
            )
            app.state.orchestrator = FactCheckOrchestrator(
                settings=cfg,
                store=sqlite_store,
                duckdb_engine=duckdb_engine,
                http_client=http_client,
            )
            yield

    app = FastAPI(
        title=cfg.app_name,
        version=cfg.app_version,
        description="Auditoria factual baseada exclusivamente em bases públicas oficiais do Estado Brasileiro.",
        lifespan=lifespan,
    )

    if cfg.cors_origin_list:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cfg.cors_origin_list,
            allow_credentials=False,
            allow_methods=["GET", "POST"],
            allow_headers=["Content-Type"],
        )

    @app.middleware("http")
    async def add_security_headers(request: Request, call_next) -> Response:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return response

    app.include_router(api_router)

    if FRONTEND_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")

        @app.get("/", include_in_schema=False)
        async def serve_index() -> FileResponse:
            return FileResponse(FRONTEND_DIR / "index.html")

    return app


app = create_app()
