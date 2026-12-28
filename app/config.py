"""Configurações centralizadas da aplicação via variáveis de ambiente."""

from pathlib import Path
from typing import List

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "verificaDaBase"
    app_version: str = "1.0.0"
    app_env: str = "development"

    transparencia_api_key: str = ""

    # Transcrição de áudio via API (Gemini Transcribe 1 / OpenAI Whisper ou compatível)
    transcription_provider: str = "auto"  # auto | gemini | whisper
    gemini_api_key: str = ""
    gemini_transcribe_model: str = "gemini-transcribe-1"
    openai_api_key: str = ""
    whisper_api_base_url: str = "https://api.openai.com/v1"
    whisper_model: str = "whisper-1"
    max_audio_upload_mb: int = 20

    sqlite_db_path: Path = Path("data/verificadabase.db")
    duckdb_parquet_dir: Path = Path("data/parquet/censo_escolar")

    http_timeout_seconds: float = 6.0
    cache_ttl_seconds: int = 900
    circuit_failure_threshold: int = 3
    circuit_recovery_seconds: float = 60.0

    cors_origins: str = "http://127.0.0.1:8000,http://localhost:8000"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def cors_origin_list(self) -> List[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


settings = Settings()
