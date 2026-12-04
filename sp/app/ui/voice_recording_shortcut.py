"""Start a standalone audio recording from a desktop-wide hotkey."""
from sp.app import config
from .quick_capture_shortcut import QuickCaptureShortcut


class VoiceRecordingShortcut(QuickCaptureShortcut):
    action_name = "voice_recording"
    label = description = "Record audio"
    lock_name = ".stillpoint-voice-recording.lock"
    fallback = "Choose Record audio in the tray."
    status_action = "_record_voice_note_action"

    def _load_sequence(self):
        return config.load_audio_settings()["recording_hotkey"]

    def _present(self, window):
        dialog = window._record_voice_note(global_only=True, auto_start=True)
        if dialog is not None:
            self._hotkeys.activate_window(dialog)
