"""A full attachment pane following the owner's active page and vault."""
from pathlib import Path

from PySide6.QtWidgets import QMainWindow

from .attachments_panel import AttachmentsPanel
from .path_utils import path_to_colon


class AttachmentWindow(QMainWindow):
    def __init__(self, owner):
        super().__init__(None)
        self._stillpoint_owner = owner
        self.panel = AttachmentsPanel()
        self.setCentralWidget(self.panel)
        self.resize(760, 640)
        self.panel.plantumlEditorRequested.connect(owner._open_plantuml_editor)
        self.panel.mermaidEditorRequested.connect(owner._open_mermaid_editor)
        self.panel.excalidrawEditorRequested.connect(owner._open_excalidraw_editor)
        self.panel.attachmentsModified.connect(owner._on_local_attachment_changed)
        owner.right_panel.attachmentContextChanged.connect(self._page_changed)
        self.refresh()

    def _ensure_writable(self, *args, **kwargs):
        return self._stillpoint_owner._ensure_writable(*args, **kwargs)

    def _page_changed(self, *_args):
        if self.isVisible():
            self.refresh()

    def refresh(self):
        owner = self._stillpoint_owner
        source = owner.right_panel.attachments_panel
        self.panel.set_http_client(source._http_client)
        self.panel.set_auth_prompt(source._auth_prompt)
        if self.panel.vault_root != source.vault_root:
            self.panel.set_vault_root(source.vault_root)
        if (self.panel._remote_mode, self.panel._api_base) != (source._remote_mode, source._api_base):
            self.panel.set_remote_mode(source._remote_mode, source._api_base)
        self.panel.set_remote_vault_root(source._remote_vault_root)
        page = Path(owner.vault_root) / owner.current_path.lstrip("/") if owner.vault_root and owner.current_path else None
        self.panel.set_page(page)
        title = path_to_colon(owner.current_path) if owner.current_path else ""
        self.setWindowTitle(f"Attachments — {title}" if title else "Attachments")
