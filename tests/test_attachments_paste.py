from pathlib import Path
import httpx
import pytest
from PySide6.QtCore import QBuffer, QIODevice, QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMainWindow

from sp.app.ui.attachments_panel import AttachmentsPanel


def make_panel(qtbot, tmp_path):
    page = tmp_path / "Page" / "Page.md"
    page.parent.mkdir()
    page.write_text("Keep this note unchanged.")
    panel = AttachmentsPanel()
    qtbot.addWidget(panel)
    panel.set_page(page)
    return panel, page


def clipboard_files(*paths):
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(path)) for path in paths])
    QApplication.clipboard().setMimeData(mime)


def clipboard_image(*, encoded=False):
    image = QImage(12, 9, QImage.Format_ARGB32)
    image.fill(Qt.red)
    if encoded:
        buffer = QBuffer()
        buffer.open(QIODevice.WriteOnly)
        assert image.save(buffer, "PNG")
        mime = QMimeData()
        mime.setData("image/png", buffer.data())
        QApplication.clipboard().setMimeData(mime)
    else:
        QApplication.clipboard().setImage(image)
    return image


@pytest.mark.parametrize("encoded", [False, True])
def test_paste_image_numbers_refreshes_and_leaves_note_unchanged(qtbot, tmp_path, encoded):
    panel, page = make_panel(qtbot, tmp_path)
    existing = page.parent / "paste_image_001.png"
    existing.write_bytes(b"do not replace")
    changes = []
    panel.attachmentsModified.connect(changes.append)
    image = clipboard_image(encoded=encoded)
    QTest.keyClick(panel.attachments_list, Qt.Key_V, Qt.ControlModifier)
    destination = page.parent / "paste_image_002.png"
    assert QImage(str(destination)) == image
    assert existing.read_bytes() == b"do not replace"
    assert page.read_text() == "Keep this note unchanged."
    assert panel.attachments_list.count() == 2
    assert changes == ["attachments pasted"]


def test_paste_files_keeps_names_and_resolves_collisions(qtbot, tmp_path):
    panel, page = make_panel(qtbot, tmp_path)
    sources = tmp_path / "sources"
    sources.mkdir()
    paths = []
    for name in ("report.pdf", "photo.jpg", "archive.zip"):
        path = sources / name
        path.write_bytes(name.encode())
        paths.append(path)
    (page.parent / "report.pdf").write_bytes(b"original")
    clipboard_files(*paths, paths[0])
    # File-manager previews must not turn an original image file into a PNG.
    mime = QApplication.clipboard().mimeData()
    image = QImage(3, 3, QImage.Format_RGB32)
    image.fill(Qt.blue)
    mime.setImageData(image)
    panel._paste_attachments()
    for name, source in zip(("report (1).pdf", "photo.jpg", "archive.zip"), paths):
        assert (page.parent / name).read_bytes() == source.read_bytes()
        assert source.exists()
    assert (page.parent / "report.pdf").read_bytes() == b"original"
    assert not list(page.parent.glob("paste_image_*.png"))
    assert panel.attachments_list.count() == 4


def test_browser_image_with_source_url_uses_buffer(qtbot, tmp_path):
    panel, page = make_panel(qtbot, tmp_path)
    image = clipboard_image(encoded=True)
    QApplication.clipboard().mimeData().setUrls([QUrl("https://example.test/image.png")])
    panel._paste_attachments()
    assert QImage(str(page.parent / "paste_image_001.png")) == image


def test_copy_failure_cleans_partial_attachment(qtbot, tmp_path, monkeypatch):
    panel, page = make_panel(qtbot, tmp_path)
    source = tmp_path / "report.pdf"
    source.write_bytes(b"file contents")
    clipboard_files(source)
    def fail_copy(stream, output):
        output.write(b"partial")
        raise OSError("disk full")
    monkeypatch.setattr("sp.app.ui.attachments_panel.shutil.copyfileobj", fail_copy)
    panel._paste_attachments()
    assert list(page.parent.iterdir()) == [page]
    assert "disk full" in panel.attachments_list.toolTip()


def test_filter_keeps_native_text_paste(qtbot, tmp_path, qapp):
    panel, page = make_panel(qtbot, tmp_path)
    panel.show()
    panel.activateWindow()
    panel.filename_filter.setFocus()
    qapp.processEvents()
    QApplication.clipboard().setText("report")
    QTest.keyClick(panel.filename_filter, Qt.Key_V, Qt.ControlModifier)
    assert panel.filename_filter.text() == "report"
    assert list(page.parent.iterdir()) == [page]


@pytest.mark.parametrize("content", ["text", "directory", "remote_url"])
def test_unsupported_clipboard_leaves_attachments_unchanged(qtbot, tmp_path, content):
    panel, page = make_panel(qtbot, tmp_path)
    if content == "text":
        QApplication.clipboard().setText("Some note text")
    elif content == "directory":
        clipboard_files(tmp_path)
    else:
        mime = QMimeData()
        mime.setUrls([QUrl("https://example.test/image.png")])
        QApplication.clipboard().setMimeData(mime)
    panel._paste_attachments()
    assert list(page.parent.iterdir()) == [page]


def test_paste_respects_read_only_owner_and_missing_page(qtbot, tmp_path):
    panel, page = make_panel(qtbot, tmp_path)
    window = QMainWindow()
    qtbot.addWidget(window)
    window.setCentralWidget(panel)
    window._ensure_writable = lambda *args, **kwargs: False
    clipboard_image()
    panel._paste_attachments()
    assert list(page.parent.iterdir()) == [page]
    assert "writable page" in window.statusBar().currentMessage()
    panel.set_page(None)
    panel._paste_attachments()
    assert list(page.parent.iterdir()) == [page]


@pytest.mark.parametrize("operation,image", [("paste", False), ("paste", True), ("drop", False)])
def test_remote_clipboard_upload_uses_unique_names_and_retries_stream(qtbot, tmp_path, monkeypatch, image, operation):
    uploaded = []
    existing = {"paste_image_001.png", "report.pdf"}
    attempts = []

    def request(req):
        if req.method == "GET":
            return httpx.Response(200, json={"attachments": [
                {"attachment_path": f"/Page/{name}"} for name in sorted(existing)]})
        assert req.url.path == "/files/attach"
        assert b"/Page/Page.md" in req.content
        attempts.append(req.content)
        if len(attempts) == 1:
            return httpx.Response(401)
        name = "paste_image_002.png" if image else "report (1).pdf"
        assert f'filename="{name}"'.encode() in req.content
        assert b"PNG" in req.content if image else b"file contents" in req.content
        existing.add(name)
        uploaded.append(name)
        return httpx.Response(200, json={"attachments": [f"/Page/{name}"]})

    client = httpx.Client(base_url="https://example.test", transport=httpx.MockTransport(request))
    panel = AttachmentsPanel(api_client=client, auth_prompt=lambda: True)
    qtbot.addWidget(panel)
    panel.set_remote_mode(True, "https://example.test")
    panel.set_remote_vault_root("/vault")
    monkeypatch.setattr(panel, "_get_remote_cache_root", lambda: tmp_path / "cache")
    panel.set_page(Path("/vault/Page/Page.md"))
    if image:
        clipboard_image()
    else:
        source = tmp_path / "report.pdf"
        source.write_bytes(b"file contents")
        clipboard_files(source)
    if operation == "drop":
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(source))])
        assert drop_files(panel.attachments_list.viewport(), mime).isAccepted()
    else:
        panel._paste_attachments()
    assert len(uploaded) == 1
    assert len(attempts) == 2
    assert panel.attachments_list.count() == 3
    client.close()


def drop_files(target, mime):
    actions = Qt.CopyAction | Qt.MoveAction
    enter = QDragEnterEvent(QPoint(5, 5), actions, mime, Qt.LeftButton, Qt.NoModifier)
    QApplication.sendEvent(target, enter)
    if not enter.isAccepted():
        return enter
    move = QDragMoveEvent(QPoint(5, 5), actions, mime, Qt.LeftButton, Qt.NoModifier)
    QApplication.sendEvent(target, move)
    assert move.isAccepted()
    drop = QDropEvent(QPointF(5, 5), actions, mime, Qt.LeftButton, Qt.NoModifier)
    drop.setDropAction(Qt.MoveAction)
    QApplication.sendEvent(target, drop)
    return drop


@pytest.mark.parametrize("target", ["pane", "list", "filter"])
def test_drop_files_copies_resolves_collisions_and_refreshes(qtbot, tmp_path, target):
    panel, page = make_panel(qtbot, tmp_path)
    source = tmp_path / "report.pdf"
    source.write_bytes(b"new contents")
    (page.parent / "report.pdf").write_bytes(b"original contents")
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(source))])
    QApplication.clipboard().setText("Keep clipboard unchanged")
    changes = []
    panel.attachmentsModified.connect(changes.append)
    widget = {"pane": panel, "list": panel.attachments_list.viewport(), "filter": panel.filename_filter}[target]
    drop = drop_files(widget, mime)
    assert drop.isAccepted()
    assert drop.dropAction() == Qt.CopyAction
    assert source.read_bytes() == b"new contents"
    assert (page.parent / "report.pdf").read_bytes() == b"original contents"
    assert (page.parent / "report (1).pdf").read_bytes() == b"new contents"
    assert page.read_text() == "Keep this note unchanged."
    assert QApplication.clipboard().text() == "Keep clipboard unchanged"
    assert panel.attachments_list.count() == 2
    assert changes == ["attachments dropped"]


@pytest.mark.parametrize("invalid", ["directory", "url", "text", "no_page", "read_only"])
def test_drop_rejects_unsupported_or_unwritable_targets(qtbot, tmp_path, invalid):
    panel, page = make_panel(qtbot, tmp_path)
    source = tmp_path / "report.pdf"
    source.write_bytes(b"file contents")
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(source))])
    if invalid == "directory":
        mime.setUrls([QUrl.fromLocalFile(str(tmp_path))])
    elif invalid == "url":
        mime.setUrls([QUrl("https://example.test/report.pdf")])
    elif invalid == "text":
        mime = QMimeData()
        mime.setText("not a file")
    elif invalid == "no_page":
        panel.set_page(None)
    else:
        window = QMainWindow()
        qtbot.addWidget(window)
        window.setCentralWidget(panel)
        window._ensure_writable = lambda *args, **kwargs: False
    assert not drop_files(panel.attachments_list.viewport(), mime).isAccepted()
    assert list(page.parent.iterdir()) == [page]
