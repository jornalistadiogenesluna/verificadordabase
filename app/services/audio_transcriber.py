"""Serviço real de transcrição de arquivos de áudio via API (Google Gemini Transcribe 1 e OpenAI/Compatible Whisper).

Sem simulações: se nenhuma chave estiver configurada (`GEMINI_API_KEY` ou `OPENAI_API_KEY`),
retorna `TranscriptionNotConfiguredError` (HTTP 503) de forma transparente.
"""

import asyncio
import base64
import hashlib
from pathlib import Path
import time
from typing import Any, Dict, Optional

from google import genai
import httpx

from app.config import Settings
from app.models.schemas import TranscriptionResponse


EXT_TO_MIME = {
    ".mp3": "audio/mp3",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".flac": "audio/flac",
    ".m4a": "audio/m4a",
    ".mp4": "audio/m4a",
    ".webm": "audio/webm",
    ".aac": "audio/aac",
    ".opus": "audio/opus",
    ".aiff": "audio/aiff",
}

MIME_NORMALIZATION = {
    "audio/mpeg": "audio/mp3",
    "audio/mp3": "audio/mp3",
    "audio/wav": "audio/wav",
    "audio/x-wav": "audio/wav",
    "audio/wave": "audio/wav",
    "audio/ogg": "audio/ogg",
    "audio/flac": "audio/flac",
    "audio/x-flac": "audio/flac",
    "audio/m4a": "audio/m4a",
    "audio/x-m4a": "audio/m4a",
    "audio/mp4": "audio/m4a",
    "audio/webm": "audio/webm",
    "audio/aac": "audio/aac",
    "audio/opus": "audio/opus",
    "audio/aiff": "audio/aiff",
}

ALLOWED_PROVIDERS = frozenset({"auto", "gemini", "whisper"})


class TranscriptionNotConfiguredError(RuntimeError):
    """Lançada quando nenhum provedor de transcrição possui credencial configurada."""


class TranscriptionValidationError(ValueError):
    """Lançada quando o arquivo enviado excede tamanho limite ou tem formato não suportado."""


class TranscriptionProviderError(RuntimeError):
    """Lançada quando o provedor externo (Gemini/Whisper) retorna erro."""


def normalize_audio_mime(filename: str, content_type: Optional[str]) -> str:
    """Normaliza e valida o MIME type do áudio enviado."""
    ct = (content_type or "").split(";")[0].strip().lower()
    if ct in MIME_NORMALIZATION:
        return MIME_NORMALIZATION[ct]

    ext = Path(filename or "").suffix.lower()
    if ext in EXT_TO_MIME:
        return EXT_TO_MIME[ext]

    raise TranscriptionValidationError(
        f"Formato de áudio não suportado ('{content_type or ext or 'desconhecido'}'). "
        "Formatos aceitos: MP3, WAV, M4A, OGG, FLAC, WEBM, AAC, OPUS."
    )


class AudioTranscriber:
    """Transcritor de entrevistas em áudio via Gemini (`gemini-transcribe-1`) ou Whisper API."""

    def __init__(self, settings: Settings, http_client: httpx.AsyncClient):
        self.settings = settings
        self.http_client = http_client

    def available_providers(self) -> Dict[str, Any]:
        gemini_ready = bool(self.settings.gemini_api_key.strip())
        whisper_ready = bool(self.settings.openai_api_key.strip())
        return {
            "configured_mode": self.settings.transcription_provider.lower(),
            "gemini_ready": gemini_ready,
            "gemini_model": self.settings.gemini_transcribe_model,
            "whisper_ready": whisper_ready,
            "whisper_model": self.settings.whisper_model,
            "ready": gemini_ready or whisper_ready,
            "max_upload_mb": self.settings.max_audio_upload_mb,
        }

    def _resolve_provider(self, requested: Optional[str]) -> str:
        mode = (requested or self.settings.transcription_provider or "auto").strip().lower()
        if mode not in ALLOWED_PROVIDERS:
            raise TranscriptionValidationError(
                f"Provedor de transcrição inválido: '{mode}'. Use 'auto', 'gemini' ou 'whisper'."
            )

        has_gemini = bool(self.settings.gemini_api_key.strip())
        has_whisper = bool(self.settings.openai_api_key.strip())

        if mode == "gemini":
            if not has_gemini:
                raise TranscriptionNotConfiguredError(
                    "Provedor 'gemini' solicitado, mas GEMINI_API_KEY não está configurada no .env."
                )
            return "gemini"

        if mode == "whisper":
            if not has_whisper:
                raise TranscriptionNotConfiguredError(
                    "Provedor 'whisper' solicitado, mas OPENAI_API_KEY não está configurada no .env."
                )
            return "whisper"

        # mode == "auto"
        if has_gemini:
            return "gemini"
        if has_whisper:
            return "whisper"
        raise TranscriptionNotConfiguredError(
            "Nenhuma API de transcrição configurada. Defina GEMINI_API_KEY (Gemini Transcribe 1) "
            "ou OPENAI_API_KEY (Whisper) no arquivo .env."
        )

    async def transcribe(
        self,
        audio_bytes: bytes,
        filename: str,
        content_type: Optional[str] = None,
        language: str = "pt-BR",
        provider: Optional[str] = None,
    ) -> TranscriptionResponse:
        start = time.perf_counter()

        if not audio_bytes:
            raise TranscriptionValidationError("Arquivo de áudio vazio.")

        max_bytes = max(1, int(self.settings.max_audio_upload_mb)) * 1024 * 1024
        if len(audio_bytes) > max_bytes:
            raise TranscriptionValidationError(
                f"Arquivo excede o limite de {self.settings.max_audio_upload_mb} MB."
            )

        mime_type = normalize_audio_mime(filename, content_type)
        selected_provider = self._resolve_provider(provider)
        sha256_audio = hashlib.sha256(audio_bytes).hexdigest()

        if selected_provider == "gemini":
            transcript, model_used = await self._transcribe_gemini(
                audio_bytes=audio_bytes,
                mime_type=mime_type,
                language=language,
            )
        else:
            transcript, model_used = await self._transcribe_whisper(
                audio_bytes=audio_bytes,
                filename=filename or "audio.mp3",
                mime_type=mime_type,
                language=language,
            )

        latency_ms = max(1, int((time.perf_counter() - start) * 1000))
        return TranscriptionResponse(
            transcript=transcript.strip(),
            provider=selected_provider,
            model=model_used,
            language=language,
            filename=Path(filename or "audio").name,
            mime_type=mime_type,
            size_bytes=len(audio_bytes),
            sha256_audio=sha256_audio,
            latency_ms=latency_ms,
        )

    async def _transcribe_gemini(
        self,
        audio_bytes: bytes,
        mime_type: str,
        language: str,
    ) -> tuple[str, str]:
        """Transcrição oficial via Google GenAI SDK (`gemini-transcribe-1`, Interactions API v1beta)."""
        model = self.settings.gemini_transcribe_model
        audio_b64 = base64.b64encode(audio_bytes).decode("ascii")

        def _call_sdk() -> str:
            client = genai.Client(
                api_key=self.settings.gemini_api_key.strip(),
                http_options={"api_version": "v1beta"},
            )
            interaction = client.interactions.create(
                model=model,
                input=[{"type": "audio", "data": audio_b64, "mime_type": mime_type}],
                generation_config={
                    "transcription_config": {
                        "mode": "verbatim",
                        "language_codes": [language],
                    }
                },
            )
            return (interaction.output_text or "").strip()

        try:
            text = await asyncio.to_thread(_call_sdk)
        except Exception as exc:
            raise TranscriptionProviderError(f"Erro na API Gemini ({model}): {exc}") from exc

        if not text:
            raise TranscriptionProviderError(
                f"A API Gemini ({model}) retornou transcrição vazia para o áudio enviado."
            )
        return text, model

    async def _transcribe_whisper(
        self,
        audio_bytes: bytes,
        filename: str,
        mime_type: str,
        language: str,
    ) -> tuple[str, str]:
        """Transcrição oficial via OpenAI Whisper API (ou servidor compatível com /audio/transcriptions)."""
        base_url = self.settings.whisper_api_base_url.rstrip("/")
        url = f"{base_url}/audio/transcriptions"
        model = self.settings.whisper_model
        iso_lang = language.split("-")[0].lower() if language else "pt"

        headers = {"Authorization": f"Bearer {self.settings.openai_api_key.strip()}"}
        files = {"file": (Path(filename).name, audio_bytes, mime_type)}
        data = {
            "model": model,
            "language": iso_lang,
            "response_format": "json",
        }

        try:
            resp = await self.http_client.post(
                url,
                headers=headers,
                files=files,
                data=data,
                timeout=httpx.Timeout(120.0),
            )
        except httpx.HTTPError as exc:
            raise TranscriptionProviderError(f"Falha HTTP ao conectar na API Whisper: {exc}") from exc

        if resp.status_code != 200:
            raise TranscriptionProviderError(
                f"API Whisper retornou HTTP {resp.status_code}: {resp.text[:300]}"
            )

        try:
            payload = resp.json()
        except ValueError as exc:
            raise TranscriptionProviderError(f"Resposta inválida da API Whisper: {exc}") from exc

        text = str(payload.get("text", "")).strip()
        if not text:
            raise TranscriptionProviderError("A API Whisper retornou transcrição vazia.")
        return text, model
