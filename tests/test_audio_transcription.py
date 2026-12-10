from pathlib import Path
from threading import Event
import time
import wave

import httpx
import pytest
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox, QPlainTextEdit

from sp.app import config
from sp.app.ui import audio_player_dialog, audio_transcription


@pytest.fixture(autouse=True)
def isolated_config(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "GLOBAL_CONFIG", tmp_path / "preferences.json")


@pytest.fixture
def audio(tmp_path):
    source = tmp_path / "note.wav"
    with wave.open(str(source), "wb") as output:
        output.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
        output.writeframes(b"\0\0" * 48000)
    return source


def wait_for(predicate):
    deadline = time.monotonic() + 5
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(10)
    assert predicate()


@pytest.mark.parametrize("auth,field,value,header", [
    ("openai", "api_key", "secret", "Authorization"),
    ("proxy", "api_secret", "secret", "x-api-secret"),
    ("custom", "custom_header_value", "secret", "x-speech-key"),
])
def test_transcription_uploads_audio_and_selected_model_with_existing_auth(audio, auth, field, value, header):
    requests = []

    def response(request):
        requests.append(request)
        return httpx.Response(200, json={"text": "  Hello from the recording.  "})

    server = {"base_url": "https://speech.example/v1", "auth_mode": auth,
              field: value, "custom_header_name": "x-speech-key"}
    result = audio_transcription.transcribe_audio(audio, server, "speech-model", "/v1/audio/transcriptions",
                                                 transport=httpx.MockTransport(response))
    assert result == "Hello from the recording."
    assert requests[0].url == "https://speech.example/v1/audio/transcriptions"
    assert requests[0].headers[header] == ("Bearer secret" if auth == "openai" else "secret")
    assert requests[0].headers["Content-Type"].startswith("multipart/form-data;")
    assert b'name="file"' in requests[0].content
    assert b"RIFF" in requests[0].content
    assert b"speech-model" in requests[0].content
    assert b"chunking_strategy" not in requests[0].content
    assert audio.exists()


def test_provider_error_explains_model_and_preserves_audio(audio):
    transport = httpx.MockTransport(lambda request: httpx.Response(400, json={"error": {"message": "Model does not support audio"}}))
    with pytest.raises(audio_transcription.TranscriptionError) as failure:
        audio_transcription.transcribe_audio(audio, {"base_url": "https://speech.example"}, "chat-model",
                                             "/v1/audio/transcriptions", transport=transport)
    assert "Model does not support audio" in failure.value.details
    assert audio.exists()


def test_openai_uses_automatic_chunking_and_keeps_500_request_details(audio):
    def response(request):
        assert b'name="chunking_strategy"\r\n\r\nauto' in request.content
        return httpx.Response(500, text="Internal Server Error", headers={"x-request-id": "req_test"})

    with pytest.raises(audio_transcription.TranscriptionError, match="OpenAI had an error") as failure:
        audio_transcription.transcribe_audio(
            audio, {"base_url": "https://api.openai.com/v1"}, "gpt-transcribe", "/v1/audio/transcriptions",
            transport=httpx.MockTransport(response),
        )
    assert "HTTP 500" in failure.value.details
    assert "Request ID: req_test" in failure.value.details
    assert f"{audio.stat().st_size:,} bytes" in failure.value.details


def test_upload_progress_tracks_the_streamed_request_body(audio):
    progress = []

    def response(request):
        total = int(request.headers["Content-Length"])
        assert [(sent, length) for sent, length in progress if 0 < sent < length]
        assert progress[0] == (0, total)
        assert progress[-1] == (len(request.content), total)
        assert progress == sorted(progress)
        return httpx.Response(200, json={"text": "Done"})

    assert audio_transcription.transcribe_audio(
        audio, {"base_url": "https://speech.example"}, "speech-model", "/v1/audio/transcriptions",
        transport=httpx.MockTransport(response), upload_progress=lambda sent, total: progress.append((sent, total)),
    ) == "Done"


@pytest.mark.parametrize("payload", [{}, {"text": ""}, {"text": ["not text"]}])
def test_non_transcription_response_is_rejected(audio, payload):
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=payload))
    with pytest.raises(ValueError, match="no transcript text"):
        audio_transcription.transcribe_audio(audio, {"base_url": "https://speech.example"}, "speech-model",
                                             "/v1/audio/transcriptions", transport=transport)


def test_transcription_path_cannot_redirect_credentials_to_another_server():
    with pytest.raises(ValueError, match="selected server"):
        audio_transcription.transcription_url({"base_url": "https://speech.example"}, "https://other.example/transcribe")
    assert audio_transcription.transcription_url({"base_url": "https://speech.example"}, "/custom/audio") == "https://speech.example/custom/audio"


def configure_transcription():
    config._update_global_config({"servers": [{"name": "Speech", "base_url": "https://speech.example", "auth_mode": "openai"}],
                                  "default_ai_model": "chat-model"})
    config.save_audio_settings({"transcription_server": "Speech", "transcription_model": "speech-model"})


def player(qtbot, audio):
    popup = audio_player_dialog.AudioPlayerDialog()
    popup.output.setMuted(True)
    qtbot.addWidget(popup)
    popup.open_local(audio)
    return popup


def test_transcribe_is_explicit_and_text_can_be_reviewed_copied_and_saved(qtbot, audio, monkeypatch, tmp_path):
    configure_transcription()
    calls = []
    long_transcript = "Recognized words from a long recording.\n" * 1000

    def transcribe(source, server, model, path, **_kwargs):
        calls.append((source, server["name"], model, path))
        return long_transcript

    monkeypatch.setattr(audio_transcription, "transcribe_audio", transcribe)
    popup = player(qtbot, audio)
    QTest.qWait(20)
    assert calls == []
    popup.transcribe_button.click()
    wait_for(lambda: popup._transcript_window is not None)
    assert calls == [(audio, "Speech", "speech-model", "/v1/audio/transcriptions")]
    window = popup._transcript_window
    assert window.isVisible() and window.isWindow()
    assert popup.findChild(QPlainTextEdit) is None
    assert window.editor.toPlainText() == long_transcript
    window.editor.setPlainText("Corrected words.")
    window.close()
    assert popup._transcript_window is None
    popup.open_transcript_button.click()
    window = popup._transcript_window
    popup.close()
    assert window.isVisible()
    window.copy_button.click()
    assert QApplication.clipboard().text() == "Corrected words."
    destination = tmp_path / "transcript.txt"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(destination), "Text files (*.txt)"))
    window.save_button.click()
    assert destination.read_text() == "Corrected words."
    assert audio.exists()
    assert config.load_default_ai_model() == "chat-model"
    window.close()


def test_player_switches_from_upload_percent_to_elapsed_transcription(qtbot, audio, monkeypatch):
    configure_transcription()
    finish_upload, finish_transcription = Event(), Event()

    def transcribe(*args, upload_progress):
        upload_progress(50, 100)
        assert finish_upload.wait(5)
        upload_progress(100, 100)
        assert finish_transcription.wait(5)
        return "Done."

    monkeypatch.setattr(audio_transcription, "transcribe_audio", transcribe)
    popup = audio_player_dialog.AudioPlayerDialog()
    qtbot.addWidget(popup)
    popup._audio_path = audio
    popup._set_ready(True)
    popup.transcribe_button.click()
    bar = popup.transcription_progress
    try:
        wait_for(lambda: bar.value() == 50)
        assert bar.isVisible() and bar.maximum() == 100
        assert "Uploading audio" in popup.message.text()

        finish_upload.set()
        wait_for(lambda: bar.minimum() == bar.maximum() == 0)
        assert bar.isVisible()
        assert "Transcribing with Speech" in popup.message.text()
        wait_for(lambda: "00:01 elapsed" in popup.message.text())

        finish_transcription.set()
        wait_for(lambda: popup._transcript_window is not None)
        assert popup._transcript_window.editor.toPlainText() == "Done."
        assert bar.isHidden()
        assert not popup._transcription_timer.isActive()
    finally:
        finish_upload.set()
        finish_transcription.set()
    popup.close()


def test_unconfigured_transcription_does_not_send_audio(qtbot, audio, monkeypatch):
    calls = []
    monkeypatch.setattr(audio_transcription, "transcribe_audio", lambda *args: calls.append(args))
    popup = player(qtbot, audio)
    popup.transcribe_button.click()
    assert calls == []
    assert "Preferences → Audio" in popup.message.text()
    assert popup.transcribe_button.isEnabled()
    popup.close()


def test_failed_transcription_can_retry_without_losing_audio(qtbot, audio, monkeypatch):
    configure_transcription()
    attempts = []

    def transcribe(*args, **_kwargs):
        attempts.append(args)
        if len(attempts) == 1:
            raise audio_transcription.TranscriptionError("Speech service unavailable", "HTTP 500\nRequest ID: req_test")
        return "Retry succeeded."

    monkeypatch.setattr(audio_transcription, "transcribe_audio", transcribe)
    popup = player(qtbot, audio)
    popup.transcribe_button.click()
    wait_for(lambda: popup._transcription is None)
    assert "Speech service unavailable" in popup.message.text()
    assert "req_test" not in popup.message.text()
    popup.error_details_button.click()
    details = popup.findChild(QMessageBox)
    assert "Request ID: req_test" in details.detailedText()
    details.accept()
    assert audio.exists()
    popup.retry_transcription_button.click()
    wait_for(lambda: popup._transcript_window is not None)
    assert popup._transcript_window.editor.toPlainText() == "Retry succeeded."
    popup.close()


def test_closing_player_ignores_pending_transcription(qtbot, audio, monkeypatch):
    configure_transcription()
    entered, release, finished = Event(), Event(), Event()

    def transcribe(*args, **_kwargs):
        entered.set()
        release.wait(3)
        finished.set()
        return "Late reply"

    monkeypatch.setattr(audio_transcription, "transcribe_audio", transcribe)
    popup = player(qtbot, audio)
    popup.transcribe_button.click()
    wait_for(entered.is_set)
    worker = popup._transcription
    popup.close()
    release.set()
    wait_for(finished.is_set)
    assert worker.cancelled.is_set()
    assert audio.exists()
