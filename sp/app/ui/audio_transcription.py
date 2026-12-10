"""Explicit speech-to-text requests using existing AI server configuration."""
from pathlib import Path
import os
import shutil
import threading
from urllib.parse import urlsplit

import httpx
from PySide6.QtCore import QObject, Signal

from sp.app import config
from .ai_api import build_auth_headers, compose_url, format_api_error


class TranscriptionError(ValueError):
    def __init__(self, message, details=""):
        super().__init__(message)
        self.details = details


def transcription_url(server: dict, path: str) -> str:
    base = str(server.get("base_url") or "").rstrip("/")
    if not base:
        raise ValueError("The transcription server has no base URL.")
    parsed = urlsplit(path)
    if parsed.scheme or parsed.netloc or not path.startswith("/") or path.startswith("//"):
        raise ValueError("The transcription API path must be a path on the selected server, such as /v1/audio/transcriptions.")
    # Both common server conventions work: https://host and https://host/v1.
    if base.endswith("/v1") and path.startswith("/v1/"):
        path = path[3:]
    return compose_url(base, path)


def _http_error(exc, service, model, size):
    response = exc.response
    status = response.status_code
    if status >= 500:
        message = (f"{service} had an error while processing this transcription (HTTP {status}). "
                   "Try again in a moment.")
    else:
        message = {
            401: "The transcription service rejected your credentials. Check the server’s API key.",
            403: "The transcription service denied access. Check your account and model permissions.",
            404: "The transcription endpoint or model was unavailable. Check Preferences → Audio.",
            413: "The recording exceeds the server’s upload limit. Compress it further or split it into shorter files.",
            429: "The transcription service hit a rate or usage limit. Check your account limits or try again later.",
        }.get(status, f"{service} rejected the audio transcription request (HTTP {status}). See error details.")
    details = f"{format_api_error(exc, model)}\nAudio file size: {size:,} bytes"
    if request_id := response.headers.get("x-request-id"):
        details += f"\nRequest ID: {request_id}"
    return TranscriptionError(message, details)


class _UploadProgress(httpx.SyncByteStream):
    def __init__(self, stream, total, report):
        self.stream, self.total, self.report = stream, total, report

    def __iter__(self):
        sent = 0
        last_percent = 0
        self.report(sent, self.total)
        for chunk in self.stream:
            yield chunk
            sent += len(chunk)
            percent = sent * 100 // self.total
            if percent != last_percent:
                last_percent = percent
                self.report(sent, self.total)

    def close(self):
        self.stream.close()


def transcribe_audio(source: Path, server: dict, model: str, path: str, *, transport=None,
                     upload_progress=None) -> str:
    if not model.strip():
        raise ValueError("Choose a default model for transcription in Preferences → Audio.")
    url = transcription_url(server, path)
    openai = urlsplit(url).hostname == "api.openai.com"
    service = "OpenAI" if openai else server.get("name") or "The transcription service"
    headers = build_auth_headers(server)
    timeout = httpx.Timeout(connect=config.load_ai_chat_connect_timeout(), read=120, write=120, pool=5)
    media_type = {".m4a": "audio/mp4", ".wav": "audio/wav", ".mp3": "audio/mpeg", ".flac": "audio/flac", ".ogg": "audio/ogg"}.get(source.suffix.lower(), "application/octet-stream")
    fields = {"model": model, "response_format": "json"}
    if openai and model == "gpt-transcribe":
        fields["chunking_strategy"] = "auto"
    try:
        with source.open("rb") as audio, httpx.Client(
            headers=headers, verify=bool(server.get("verify_ssl", True)), timeout=timeout, transport=transport,
        ) as client:
            size = os.fstat(audio.fileno()).st_size
            request = client.build_request("POST", url, data=fields,
                                           files={"file": (source.name, audio, media_type)})
            if upload_progress is not None:
                total = int(request.headers["Content-Length"])
                request.stream = _UploadProgress(request.stream, total, upload_progress)
            response = client.send(request)
            response.raise_for_status()
            payload = response.json()
    except httpx.HTTPStatusError as exc:
        raise _http_error(exc, service, model, size) from exc
    except httpx.ReadTimeout as exc:
        raise TranscriptionError(f"{service} took too long to reply. Try again or use a shorter recording.", str(exc)) from exc
    except httpx.RequestError as exc:
        raise TranscriptionError(f"Could not complete the request to {service}. Check your connection and try again.", str(exc)) from exc
    text = payload.get("text") if isinstance(payload, dict) else None
    if not isinstance(text, str) or not text.strip():
        raise ValueError("The transcription server returned no transcript text. Check that the selected model supports audio transcription.")
    return text.strip()


class _TranscriptionSignals(QObject):
    upload_progress = Signal(object, "qint64", "qint64")
    finished = Signal(object, str, object)


class TranscriptionWorker:
    def __init__(self, source, server, model, path, temporary_dir=None):
        self.signals = _TranscriptionSignals()
        self.source, self.server, self.model, self.path = source, server, model, path
        self.temporary_dir = temporary_dir
        self.cancelled = threading.Event()

    def start(self):
        # A remote inference call may outlive its popup. It must not keep Qt's
        # global thread pool (and application shutdown) waiting for that server.
        threading.Thread(target=self.run, name="voice-note-transcription", daemon=True).start()

    def run(self):
        text = ""
        error = None
        try:
            if not self.cancelled.is_set():
                text = transcribe_audio(self.source, self.server, self.model, self.path,
                                        upload_progress=self._report_upload)
        except Exception as exc:
            error = exc if isinstance(exc, TranscriptionError) else TranscriptionError(str(exc))
        finally:
            if self.cancelled.is_set() and self.temporary_dir:
                shutil.rmtree(self.temporary_dir, ignore_errors=True)
        if not self.cancelled.is_set():
            self.signals.finished.emit(self, text, error)

    def _report_upload(self, sent, total):
        if not self.cancelled.is_set():
            self.signals.upload_progress.emit(self, sent, total)
