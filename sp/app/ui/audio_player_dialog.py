"""Compact Qt playback for local and authenticated remote audio attachments."""
from __future__ import annotations

from pathlib import Path
import shutil
import tempfile
import threading

from PySide6.QtCore import (
    QCoreApplication, QElapsedTimer, QLocale, QObject, QRunnable,
    QSize, QThreadPool, QTimer, QUrl, Qt, Signal,
)
from PySide6.QtGui import QIcon
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QMessageBox, QProgressBar, QPushButton, QSlider, QVBoxLayout,
)

from .audio_window import AudioWindow
from sp.app import config
from .audio_transcription import TranscriptionWorker
from .transcript_window import TranscriptWindow


def audio_time(milliseconds: int) -> str:
    seconds = max(0, milliseconds // 1000)
    minutes, seconds = divmod(seconds, 60)
    return f"{minutes:02d}:{seconds:02d}"


class _DownloadSignals(QObject):
    finished = Signal(object, object)


class _AudioDownload(QRunnable):
    def __init__(self, client, remote_path, destination, cancelled):
        super().__init__()
        self.signals = _DownloadSignals()
        self.client = client
        self.remote_path = remote_path
        self.destination = destination
        self.cancelled = cancelled

    def run(self):
        error = None
        try:
            with self.client.stream("GET", "/api/file/raw", params={"path": self.remote_path}, timeout=5) as response:
                response.raise_for_status()
                with self.destination.open("wb") as output:
                    for chunk in response.iter_bytes(64 * 1024):
                        if self.cancelled.is_set():
                            return
                        output.write(chunk)
        except Exception as exc:
            error = exc
        finally:
            if self.cancelled.is_set():
                shutil.rmtree(self.destination.parent, ignore_errors=True)
        if not self.cancelled.is_set():
            self.signals.finished.emit(self, error)


class AudioPlayerDialog(AudioWindow):
    def __init__(self, parent=None, *, video=False):
        super().__init__(parent)
        self._video = video
        self.setWindowTitle("Video player" if video else "Audio player")
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.resize(380, 180)
        self._download = None
        self._temporary_dir = None
        self._remote = None
        self._auth_retried = False
        self._audio_path = None
        self._transcription = None
        self._transcript_text = ""
        self._transcript_window = None
        self._transcription_error_details = ""
        self.player = QMediaPlayer(self)
        self.output = QAudioOutput(self)
        volume = config.load_audio_settings()["playback_volume"]
        self.output.setVolume(volume / 100)
        self.player.setAudioOutput(self.output)
        self.player.durationChanged.connect(self._duration_changed)
        self.player.positionChanged.connect(self._position_changed)
        self.player.playbackStateChanged.connect(self._playback_changed)
        self.player.seekableChanged.connect(self._seekable_changed)
        self.player.errorOccurred.connect(lambda _code, text: self._error(f"Could not play this audio: {text}"))

        layout = QVBoxLayout(self)
        self.title = QLabel("Audio player")
        self.title.setTextFormat(Qt.PlainText)
        font = self.title.font()
        font.setBold(True)
        self.title.setFont(font)
        self.title.setWordWrap(True)
        layout.addWidget(self.title)
        self.add_drag_handle(self.title)
        if video:
            from PySide6.QtMultimediaWidgets import QVideoWidget
            self.video_widget = QVideoWidget()
            self.video_widget.setMinimumSize(480, 270)
            self.player.setVideoOutput(self.video_widget)
            layout.addWidget(self.video_widget)
            self.resize(640, 440)
        self.seek = QSlider(Qt.Horizontal)
        self.seek.setRange(0, 0)
        self.seek.setEnabled(False)
        self.seek.setAccessibleName("Playback position")
        self.seek.valueChanged.connect(self._seek)
        layout.addWidget(self.seek)
        self.time_label = QLabel("00:00 / 00:00")
        layout.addWidget(self.time_label)
        controls = QHBoxLayout()
        self.play_button = QPushButton()
        self.play_button.setIconSize(QSize(32, 32))
        self.play_button.setFixedSize(52, 52)
        self.play_button.setToolTip("Play")
        self.play_button.setAccessibleName("Play")
        self.play_button.setIcon(QIcon(str(Path(__file__).resolve().parents[2] / "assets" / "play.svg")))
        self.play_button.setAutoDefault(False)
        self.play_button.clicked.connect(self._toggle_playback)
        controls.addWidget(self.play_button)
        self.stop_button = QPushButton()
        self.stop_button.setIconSize(QSize(32, 32))
        self.stop_button.setFixedSize(52, 52)
        self.stop_button.setToolTip("Stop")
        self.stop_button.setAccessibleName("Stop")
        self.stop_button.setIcon(QIcon(str(Path(__file__).resolve().parents[2] / "assets" / "stop.svg")))
        self.stop_button.setAutoDefault(False)
        self.stop_button.clicked.connect(self.player.stop)
        controls.addWidget(self.stop_button)
        controls.addWidget(QLabel("Volume"))
        self.volume = QSlider(Qt.Horizontal)
        self.volume.setRange(0, 100)
        self.volume.setValue(volume)
        self.volume.setAccessibleName("Playback volume")
        self.volume.valueChanged.connect(lambda value: self.output.setVolume(value / 100))
        self.volume.valueChanged.connect(lambda value: config.save_audio_settings({"playback_volume": value}))
        controls.addWidget(self.volume, 1)
        layout.addLayout(controls)
        self.message = QLabel()
        self.message.setTextFormat(Qt.PlainText)
        self.message.setWordWrap(True)
        self.message.hide()
        layout.addWidget(self.message)
        self.transcription_progress = QProgressBar()
        self.transcription_progress.hide()
        layout.addWidget(self.transcription_progress)
        self._transcription_clock = QElapsedTimer()
        self._transcription_timer = QTimer(self, interval=1000)
        self._transcription_timer.timeout.connect(self._update_transcription_wait)
        self.retry_button = QPushButton("Retry download")
        self.retry_button.setAutoDefault(False)
        self.retry_button.clicked.connect(self._download_remote)
        self.retry_button.hide()
        layout.addWidget(self.retry_button)
        transcription_actions = QHBoxLayout()
        self.transcribe_button = QPushButton()
        self.transcribe_button.setIconSize(QSize(32, 32))
        self.transcribe_button.setFixedSize(52, 52)
        self.transcribe_button.setToolTip("Transcribe")
        self.transcribe_button.setAccessibleName("Transcribe")
        self.transcribe_button.setIcon(QIcon(str(Path(__file__).resolve().parents[2] / "assets" / "transcribe.svg")))
        self.transcribe_button.setAutoDefault(False)
        self.transcribe_button.setToolTip("Send this recording to the transcription server selected in Preferences → Audio")
        self.transcribe_button.setVisible(not video)
        self.transcribe_button.clicked.connect(self._transcribe)
        transcription_actions.addWidget(self.transcribe_button)
        self.retry_transcription_button = QPushButton("Retry transcription")
        self.retry_transcription_button.clicked.connect(self._transcribe)
        self.error_details_button = QPushButton("Error details…")
        self.error_details_button.clicked.connect(self._show_transcription_error_details)
        self.open_transcript_button = QPushButton("Open transcript")
        self.open_transcript_button.clicked.connect(self._open_transcript)
        for button in (self.retry_transcription_button, self.error_details_button, self.open_transcript_button):
            button.setAutoDefault(False)
            button.hide()
            transcription_actions.addWidget(button)
        transcription_actions.addStretch()
        layout.addLayout(transcription_actions)
        self._set_ready(False)
        QCoreApplication.instance().aboutToQuit.connect(self._reset)

    def open_local(self, path: Path):
        self._reset()
        self._remote = None
        self._set_title(path.name)
        if not path.is_file():
            self._error("This audio attachment no longer exists.")
            return
        self._load(path)

    def open_remote(self, client, remote_path: str, auth_prompt=None):
        self._reset()
        self._set_title(Path(remote_path).name)
        self._remote = (client, remote_path, auth_prompt)
        self._auth_retried = False
        self._download_remote()

    def _set_title(self, name):
        self.title.setText(name)
        self.setWindowTitle(f"{'Video' if self._video else 'Audio'} · {name}")

    def _load(self, path):
        self._audio_path = Path(path)
        self.message.hide()
        self.retry_button.hide()
        self._set_ready(True)
        self.player.setSource(QUrl.fromLocalFile(str(path)))
        if self.player.error() == QMediaPlayer.NoError:
            self.player.play()

    def _download_remote(self):
        if self._download is not None or self._remote is None:
            return
        self._set_ready(False)
        self.message.setText("Downloading audio…")
        self.message.show()
        self.retry_button.hide()
        client, path, _auth = self._remote
        try:
            if self._temporary_dir is None:
                self._temporary_dir = Path(tempfile.mkdtemp(prefix="stillpoint-audio-"))
            destination = self._temporary_dir / ("audio" + Path(path).suffix)
            worker = _AudioDownload(client, path, destination, threading.Event())
            self._download = worker
            worker.signals.finished.connect(self._download_finished)
            QThreadPool.globalInstance().start(worker)
        except OSError as exc:
            self._error(str(exc))
            self.retry_button.show()

    def _download_finished(self, worker, error):
        if worker is not self._download:
            return
        self._download = None
        if error is not None:
            status = getattr(getattr(error, "response", None), "status_code", None)
            auth = self._remote[2]
            if status == 401 and auth and not self._auth_retried:
                self._auth_retried = True
                try:
                    authenticated = auth()
                except Exception:
                    authenticated = False
                if authenticated:
                    self._download_remote()
                    return
            self._error(f"Could not download this audio: {error}")
            self.retry_button.show()
            return
        self._load(worker.destination)

    def _set_ready(self, ready):
        self.play_button.setEnabled(ready)
        self.stop_button.setEnabled(ready)
        self.seek.setEnabled(ready and self.player.isSeekable())
        self.transcribe_button.setEnabled(ready and self._audio_path is not None and self._transcription is None)

    def _transcribe(self):
        if self._audio_path is None or self._transcription is not None:
            return
        self._clear_transcription_error()
        from .ai_chat_panel import ServerManager
        settings = config.load_audio_settings()
        server = ServerManager().get_server(settings["transcription_server"])
        model = settings["transcription_model"]
        if server is None or not model:
            self.message.setText("Choose a transcription server and speech-to-text model in Preferences → Audio first.")
            self.message.show()
            self.adjustSize()
            return
        worker = TranscriptionWorker(self._audio_path, server, model, settings["transcription_path"], self._temporary_dir)
        self._transcription = worker
        worker.signals.upload_progress.connect(self._upload_progress)
        worker.signals.finished.connect(self._transcription_finished)
        self.transcribe_button.setEnabled(False)
        self.transcribe_button.setToolTip("Transcription in progress")
        self.transcribe_button.setAccessibleName("Transcription in progress")
        self.message.setText(f"Uploading to {server['name']}…")
        self.message.show()
        self.transcription_progress.setAccessibleName("Audio upload progress")
        self.transcription_progress.setRange(0, 100)
        self.transcription_progress.setValue(0)
        self.transcription_progress.show()
        worker.start()

    def _upload_progress(self, worker, sent, total):
        if worker is not self._transcription:
            return
        if sent < total:
            locale = QLocale()
            self.message.setText(f"Uploading audio · {locale.formattedDataSize(sent, 1)} / "
                                 f"{locale.formattedDataSize(total, 1)}")
            self.transcription_progress.setValue(sent * 100 // total)
        else:
            self.transcription_progress.setAccessibleName("Server transcription in progress")
            self.transcription_progress.setRange(0, 0)
            self._transcription_clock.start()
            self._update_transcription_wait()
            self._transcription_timer.start()

    def _update_transcription_wait(self):
        elapsed = audio_time(self._transcription_clock.elapsed())
        self.message.setText(f"Transcribing with {self._transcription.server['name']} · {elapsed} elapsed")

    def _transcription_finished(self, worker, text, error):
        if worker is not self._transcription:
            return
        self._transcription = None
        self._transcription_timer.stop()
        self.transcription_progress.hide()
        self.transcribe_button.setToolTip("Transcribe")
        self.transcribe_button.setAccessibleName("Transcribe")
        self.transcribe_button.setEnabled(self._audio_path is not None)
        if error:
            self.message.setText(str(error))
            self.message.show()
            self._transcription_error_details = error.details
            self.transcribe_button.hide()
            self.retry_transcription_button.show()
            self.error_details_button.setVisible(bool(error.details))
        else:
            self.message.hide()
            self._transcript_text = text
            self._transcript_window = None
            self.open_transcript_button.show()
            self._open_transcript()
        self.adjustSize()

    def _clear_transcription_error(self):
        self._transcription_error_details = ""
        self.retry_transcription_button.hide()
        self.error_details_button.hide()
        self.transcribe_button.setVisible(not self._video)

    def _show_transcription_error_details(self):
        dialog = QMessageBox(QMessageBox.Warning, "Transcription error", self.message.text(),
                             QMessageBox.Ok, self)
        dialog.setTextFormat(Qt.PlainText)
        dialog.setDetailedText(self._transcription_error_details)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.open()

    def _open_transcript(self):
        if self._transcript_window is None:
            folder = self._audio_path.parent if self._remote is None and self._audio_path else Path.home()
            self._transcript_window = TranscriptWindow(self.title.text(), folder, self._transcript_text)
            self._transcript_window.finished.connect(self._transcript_closed)
        window = self._transcript_window
        if window.isMinimized():
            window.showNormal()
        else:
            window.show()
        window.raise_()
        window.activateWindow()

    def _transcript_closed(self):
        window = self.sender()
        if window is self._transcript_window:
            self._transcript_text = window.editor.toPlainText()
            self._transcript_window = None

    def _seekable_changed(self, seekable):
        self.seek.setEnabled(seekable)

    def _duration_changed(self, duration):
        self.seek.setRange(0, min(duration, 2147483647))
        self._position_changed(self.player.position())

    def _position_changed(self, position):
        if not self.seek.isSliderDown():
            self.seek.blockSignals(True)
            self.seek.setValue(position)
            self.seek.blockSignals(False)
        self.time_label.setText(f"{audio_time(self.seek.value())} / {audio_time(self.player.duration())}")

    def _seek(self, position):
        self.player.setPosition(position)
        self.time_label.setText(f"{audio_time(position)} / {audio_time(self.player.duration())}")

    def _playback_changed(self, state):
        self.play_button.setToolTip("Pause" if state == QMediaPlayer.PlayingState else "Play")
        self.play_button.setAccessibleName("Pause" if state == QMediaPlayer.PlayingState else "Play")
        self.play_button.setIcon(QIcon(str(Path(__file__).resolve().parents[2] / "assets" /
                                          ("pause.svg" if state == QMediaPlayer.PlayingState else "play.svg"))))

    def _toggle_playback(self):
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
        else:
            if self.player.mediaStatus() == QMediaPlayer.EndOfMedia:
                self.player.setPosition(0)
            self.player.play()

    def _error(self, message):
        self._set_ready(False)
        self.message.setText(message)
        self.message.show()
        self.adjustSize()

    def _reset(self):
        if self._transcription is not None:
            self._transcription.cancelled.set()
            self._transcription = None
        self._transcription_timer.stop()
        self.transcription_progress.hide()
        self._audio_path = None
        self.transcribe_button.setToolTip("Transcribe")
        self.transcribe_button.setAccessibleName("Transcribe")
        self._clear_transcription_error()
        self._transcript_text = ""
        self._transcript_window = None
        self.open_transcript_button.hide()
        if self._download is not None:
            self._download.cancelled.set()
            self._download = None
        self.player.stop()
        self.player.setSource(QUrl())
        if self._temporary_dir is not None:
            shutil.rmtree(self._temporary_dir, ignore_errors=True)
            self._temporary_dir = None
        self.message.hide()
        self.retry_button.hide()
        self._set_ready(False)
        self.seek.setRange(0, 0)
        self.time_label.setText("00:00 / 00:00")

    def done(self, result):
        self._reset()
        super().done(result)

    def closeEvent(self, event):
        self._reset()
        super().closeEvent(event)
