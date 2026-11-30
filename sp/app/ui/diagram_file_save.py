"""Version-checked saves shared by the PlantUML and Mermaid editors."""
from dataclasses import dataclass
import hashlib
from pathlib import Path

from PySide6.QtCore import QDir, QIODevice, QLockFile, QSaveFile
from PySide6.QtWidgets import QDialog, QMessageBox

from .diagram_recovery import remove_recovery
from .merge_conflict_dialog import MergeConflictDialog


@dataclass(frozen=True)
class DiagramRevision:
    content: str
    fingerprint: tuple | None
    digest: str = ""


def _fingerprint(info):
    return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size


def read_diagram_revision(path: Path) -> DiagramRevision:
    try:
        before = path.stat()
    except FileNotFoundError:
        return DiagramRevision("", None)
    data = path.read_bytes()
    after = path.stat()
    if _fingerprint(before) != _fingerprint(after):
        raise OSError("The diagram changed while it was being read. Try again.")
    content = data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    return DiagramRevision(content, _fingerprint(after), hashlib.sha256(data).hexdigest())


def _write_source(path, content):
    output = QSaveFile(str(path))
    if not output.open(QIODevice.WriteOnly):
        raise OSError(output.errorString())
    data = content.encode("utf-8")
    if output.write(data) != len(data):
        output.cancelWriting()
        raise OSError(output.errorString())
    if not output.commit():
        raise OSError(output.errorString())


def save_diagram_source(window) -> bool:
    """Review external edits before writing; never make a stale save implicit."""
    window._write_recovery_snapshot()
    path = window.file_path
    try:
        baseline = getattr(window, "_disk_revision", None)
        if baseline is None:
            QMessageBox.warning(window, "Save paused", "The original diagram could not be read safely. Reopen it before saving. Your edits remain in this window.")
            return False
        current = read_diagram_revision(path)
        content = window.editor.toPlainText()
        use_saved = False
        if current != baseline:
            description = "was deleted" if current.fingerprint is None else "was saved or changed"
            dialog = MergeConflictDialog(
                current.content, content, str(path), parent=window,
                window_title="Diagram Changed on Disk",
                title=(f"{path.name} {description} by another window or process since this editor last loaded or saved it. "
                       "Saving is paused. Compare the latest saved file with your unsaved changes before continuing. "
                       "Cancel keeps your edits in this window and leaves the saved file unchanged."),
                local_label="Latest saved file" if current.fingerprint else "File deleted from disk",
                remote_label="Your unsaved changes",
                local_action_label="Use Saved File" if current.fingerprint else None,
                remote_action_label="Save My Changes",
            )
            if dialog.exec() != QDialog.Accepted:
                window.statusBar().showMessage("Save paused: the diagram changed on disk. Your edits are preserved.", 8000)
                return False
            use_saved = dialog.selected_source == "local"
            content = current.content if use_saved else dialog.merged_text()
            if not use_saved and content != window.editor.toPlainText():
                window.editor.setPlainText(content)
                window._write_recovery_snapshot()

        # Serialize StillPoint saves across processes. Never hold a lock while
        # the user compares versions in a dialog.
        key = hashlib.sha256(str(path.resolve()).encode("utf-8")).hexdigest()
        lock = QLockFile(str(Path(QDir.tempPath()) / f"stillpoint-diagram-save-{key}.lock"))
        lock.setStaleLockTime(0)
        if not lock.tryLock(0):
            QMessageBox.warning(window, "Save paused", "Another StillPoint editor is saving this diagram. Your edits are preserved; try saving again.")
            return False
        try:
            if read_diagram_revision(path) != current:
                QMessageBox.warning(window, "Diagram Changed Again", "The diagram changed again while you were reviewing it. Nothing was overwritten. Your edits remain in this window; save again to compare the latest version.")
                return False
            if not use_saved:
                if window._on_save is not None:
                    ok, message = window._on_save(content)
                    if not ok:
                        QMessageBox.critical(window, "Error", message or "Failed to save file.")
                        return False
                _write_source(path, content)
            revision = read_diagram_revision(path)
            if revision.content != content:
                raise OSError("The diagram changed immediately after saving. Your edits are preserved; compare the file before saving again.")
        finally:
            lock.unlock()
        if use_saved:
            window.editor.setPlainText(content)
        window._disk_revision = revision
        window._last_saved_content = content
        window._editor_dirty = False
        window.editor.document().setModified(False)
        remove_recovery(path)
        window._update_render_status_label()
        window.fileSaved.emit(str(path))
        window.statusBar().showMessage(f"{'Reloaded' if use_saved else 'Saved'} {path.name}", 2500)
        return True
    except Exception as exc:
        QMessageBox.critical(window, "Error", f"Failed to save file: {exc}")
        return False
