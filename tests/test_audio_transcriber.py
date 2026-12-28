"""Testes unitários e de integração do serviço real de transcrição de áudio (Gemini Transcribe 1 e Whisper API)."""

import hashlib
from types import SimpleNamespace

from fastapi.testclient import TestClient
import httpx
import pytest

from app.config import Settings
from app.main import create_app
from app.services import audio_transcriber
from app.services.audio_transcriber import normalize_audio_mime, TranscriptionValidationError


def test_normalize_audio_mime_valid_and_invalid():
    assert normalize_audio_mime("entrevista.mp3", "audio/mpeg") == "audio/mp3"
    assert normalize_audio_mime("fala.wav", "audio/x-wav") == "audio/wav"
    assert normalize_audio_mime("nota.m4a", "application/octet-stream") == "audio/m4a"
    with pytest.raises(TranscriptionValidationError):
        normalize_audio_mime("documento.pdf", "application/pdf")


def test_transcribe_endpoint_returns_503_when_no_key_configured(tmp_path):
    cfg = Settings(
        sqlite_db_path=tmp_path / "t1.db",
        duckdb_parquet_dir=tmp_path / "parquet",
        gemini_api_key="",
        openai_api_key="",
    )
    app = create_app(custom_settings=cfg)
    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/transcribe",
            files={"file": ("entrevista.mp3", b"ID3fakeaudiobytes", "audio/mpeg")},
            data={"language": "pt-BR"},
        )
        assert resp.status_code == 503
        assert "GEMINI_API_KEY" in resp.json()["detail"]


def test_transcribe_endpoint_rejects_invalid_mime_and_oversized(tmp_path):
    cfg = Settings(
        sqlite_db_path=tmp_path / "t2.db",
        duckdb_parquet_dir=tmp_path / "parquet",
        gemini_api_key="test-key",
        max_audio_upload_mb=1,
    )
    app = create_app(custom_settings=cfg)
    with TestClient(app) as client:
        r_bad = client.post(
            "/api/v1/transcribe",
            files={"file": ("malicioso.exe", b"MZ...", "application/x-msdownload")},
        )
        assert r_bad.status_code == 400

        r_big = client.post(
            "/api/v1/transcribe",
            files={"file": ("grande.mp3", b"0" * (1024 * 1024 + 10), "audio/mpeg")},
        )
        assert r_big.status_code == 400


def test_transcribe_endpoint_whisper_api_via_mock_transport(tmp_path):
    audio_payload = b"RIFF....WAVEfmt mock-audio-data"
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        return httpx.Response(
            200,
            json={"text": "A taxa de desemprego no Brasil ficou em 5,2%."},
        )

    cfg = Settings(
        sqlite_db_path=tmp_path / "t3.db",
        duckdb_parquet_dir=tmp_path / "parquet",
        transcription_provider="whisper",
        openai_api_key="sk-test-whisper",
        whisper_api_base_url="https://api.openai.com/v1",
        whisper_model="whisper-1",
    )
    app = create_app(custom_settings=cfg, http_transport=httpx.MockTransport(handler))

    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/transcribe",
            files={"file": ("debate.wav", audio_payload, "audio/wav")},
            data={"language": "pt-BR"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["provider"] == "whisper"
        assert body["model"] == "whisper-1"
        assert body["transcript"] == "A taxa de desemprego no Brasil ficou em 5,2%."
        assert body["sha256_audio"] == hashlib.sha256(audio_payload).hexdigest()
        assert captured["url"] == "https://api.openai.com/v1/audio/transcriptions"
        assert captured["auth"] == "Bearer sk-test-whisper"


def test_transcribe_endpoint_gemini_sdk_interactions(tmp_path, monkeypatch):
    audio_payload = b"ID3-gemini-test-bytes"
    called = {}

    class FakeInteractions:
        def create(self, **kwargs):
            called.update(kwargs)
            return SimpleNamespace(output_text="A taxa Selic hoje está em 13,75% ao ano.")

    class FakeClient:
        def __init__(self, **kwargs):
            called["client_kwargs"] = kwargs
            self.interactions = FakeInteractions()

    monkeypatch.setattr(audio_transcriber.genai, "Client", FakeClient)

    cfg = Settings(
        sqlite_db_path=tmp_path / "t4.db",
        duckdb_parquet_dir=tmp_path / "parquet",
        transcription_provider="auto",
        gemini_api_key="AIza-test-key",
        gemini_transcribe_model="gemini-transcribe-1",
    )
    app = create_app(custom_settings=cfg)

    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/transcribe",
            files={"file": ("entrevista.mp3", audio_payload, "audio/mpeg")},
            data={"language": "pt-BR"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["provider"] == "gemini"
        assert body["model"] == "gemini-transcribe-1"
        assert body["transcript"] == "A taxa Selic hoje está em 13,75% ao ano."
        assert body["sha256_audio"] == hashlib.sha256(audio_payload).hexdigest()
        assert called["client_kwargs"]["http_options"] == {"api_version": "v1beta"}
        assert called["model"] == "gemini-transcribe-1"
        assert called["input"][0]["type"] == "audio"
        assert called["input"][0]["mime_type"] == "audio/mp3"
