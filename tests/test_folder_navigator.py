from pathlib import Path
import json
import os
import shutil
import subprocess
import sys
import types

import pytest
from PySide6.QtGui import QPalette

from sp.app.folder_navigator.core import (ConflictError, atomic_save, content_matches,
    fuzzy_score, inside, pruned_relative_path, read_text,
    rich_markdown_fallback_reason, walk_files)
from sp.app.folder_navigator.catalog import (
    CATALOG_DIRECTORY, CATALOG_FILENAME, FolderCatalog,
)
from sp.app.folder_navigator.tabular import read_delimited_preview, read_workbook_preview
from sp.app.folder_navigator.editors import format_markdown_table


def test_symlink_boundary_and_cancel(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "inside.txt").write_text("hello")
    (outside / "secret.txt").write_text("secret")
    (root / "escape").symlink_to(outside, target_is_directory=True)
    (root / "file-link").symlink_to(outside / "secret.txt")
    assert not inside(root, root / "escape" / "secret.txt")
    assert not inside(root, root / "file-link")
    assert list(walk_files(root, root)) == [root / "inside.txt"]
    assert list(walk_files(root, root, canceled=lambda: True)) == []


def test_workbook_preview_rejects_archive_expansion_bomb(tmp_path, monkeypatch):
    import zipfile
    import sp.app.folder_navigator.tabular as tabular

    path = tmp_path / "bomb.xlsx"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("xl/sharedStrings.xml", b"x" * 256)
    monkeypatch.setattr(tabular, "MAX_WORKBOOK_UNCOMPRESSED_BYTES", 128)

    with pytest.raises(ValueError, match="expands beyond"):
        tabular.read_workbook_preview(path)


def test_preview_allocation_limits_guard_pdf_and_svg(tmp_path, monkeypatch):
    import sp.app.folder_navigator.window as module

    pdf = tmp_path / "large.pdf"
    pdf.write_bytes(b"%PDF" + b"x" * 64)
    monkeypatch.setattr(module, "MAX_PDF_PREVIEW_BYTES", 32)
    with pytest.raises(ValueError, match="preview limit"):
        module.pdf_view(pdf)

    monkeypatch.setattr(module, "DIAGRAM_PREVIEW_MAX_PIXELS", 10_000)
    image = module.Window._rasterize_diagram_svg(
        '<svg xmlns="http://www.w3.org/2000/svg" width="10000" height="10000" '
        'viewBox="0 0 10000 10000"><rect width="10000" height="10000"/></svg>'
    )
    assert image.width() * image.height() <= 10_000

    monkeypatch.setattr(module, "DIAGRAM_PREVIEW_MAX_SVG_BYTES", 16)
    with pytest.raises(ValueError, match="SVG exceeds"):
        module.Window._rasterize_diagram_svg("<svg>more than sixteen bytes</svg>")


def test_excalidraw_sidecar_is_scaled_before_background_decode(
        tmp_path, monkeypatch, app):
    import time
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage
    import sp.app.folder_navigator.window as module

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(module, "DIAGRAM_PREVIEW_MAX_PIXELS", 10_000)
    drawing = tmp_path / "drawing.excalidraw"
    drawing.write_text("{}", encoding="utf-8")
    sidecar = tmp_path / "drawing.excalidraw.png"
    image = QImage(1000, 500, QImage.Format_ARGB32)
    image.fill(Qt.white)
    assert image.save(str(sidecar))

    window = module.Window(tmp_path)
    window.open_file(drawing)
    deadline = time.monotonic() + 2
    while getattr(window.active_tab(), "viewer", None) is None:
        assert time.monotonic() < deadline
        app.processEvents()
        time.sleep(.01)

    preview = window.active_tab().viewer.original
    assert preview.width() * preview.height() <= 10_000
    window.close()


def test_atomic_save_detects_changes_and_preserves_newlines(tmp_path):
    path = tmp_path / "notes.md"
    path.write_bytes(b"one\r\ntwo\r\n")
    loaded = read_text(path)
    path.write_bytes(b"someone else\r\n")
    with pytest.raises(ConflictError):
        atomic_save(path, "mine\n", loaded)
    assert path.read_bytes() == b"someone else\r\n"
    result = atomic_save(path, "mine\n", loaded, overwrite=True)
    assert path.read_bytes() == b"mine\r\n"
    assert result == read_text(path).fingerprint


def test_binary_and_invalid_encoding_are_not_editable(tmp_path):
    path = tmp_path / "source.txt"
    for data in (b"hello\x00world", b"\xff\xfe\xff"):
        path.write_bytes(data)
        with pytest.raises(ValueError):
            read_text(path)


def test_large_markdown_guard_detects_bytes_lines_and_long_lines(monkeypatch):
    import sp.app.folder_navigator.core as core

    monkeypatch.setattr(core, "MAX_RICH_MARKDOWN_BYTES", 20)
    monkeypatch.setattr(core, "MAX_RICH_MARKDOWN_LINES", 3)
    monkeypatch.setattr(core, "MAX_RICH_MARKDOWN_LINE_CHARS", 8)

    assert "file size" in rich_markdown_fallback_reason("short", 21)
    assert "4 lines" in rich_markdown_fallback_reason("a\nb\nc\nd", 7)
    assert "character line" in rich_markdown_fallback_reason("123456789", 9)
    assert rich_markdown_fallback_reason("123456789\n" + "x" * 100, 10) == "a 9-character line"
    assert rich_markdown_fallback_reason("a\nb", 3) is None


def test_copied_html_code_block_opens_without_regex_highlighting(tmp_path, app, monkeypatch):
    from sp.app.folder_navigator.window import Window
    from sp.app.folder_navigator.editors import SourceEditor

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    path = tmp_path / "integration.md"
    span = '<span data-testid="renderer-code-block-line-1" class="token property">"eventType"</span>'
    content = "# Integration\n\n`" + span * 40 + "`\n"
    path.write_text(content, encoding="utf-8")
    assert "character line" in rich_markdown_fallback_reason(
        content, path.stat().st_size
    )

    window = Window(tmp_path)
    try:
        window.open_file(path, defer_enhancements=True)
        assert isinstance(window.active_tab().editor, SourceEditor)
        window.open_file(path, pinned=True)
        tab = window.active_tab()
        assert tab.pinned
        assert isinstance(tab.editor, SourceEditor)
        assert tab.editor.syntax_highlighter is None
        assert tab.editor.toPlainText() == content
        assert "Full Markdown preview skipped" in window.statusBar().currentMessage()
    finally:
        window.close()


def test_markdown_flyover_opens_full_editor_on_pin(tmp_path, app, monkeypatch):
    from sp.app.folder_navigator.window import Window
    from sp.app.ui.markdown_editor import MarkdownEditor

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    path = tmp_path / "note.md"
    path.write_text("# Heading\n\nA short note.\n", encoding="utf-8")
    window = Window(tmp_path)
    try:
        window.open_file(path, defer_enhancements=True)
        assert isinstance(window.active_tab().editor, MarkdownEditor)
        window.open_file(path, pinned=True)
        assert isinstance(window.active_tab().editor, MarkdownEditor)
        assert window.active_tab().pinned
        assert window.active_tab().property("folderMarkdownRendered")
    finally:
        window.close()


def test_supplied_wms_hover_files_keep_event_loop_responsive(tmp_path, app, monkeypatch):
    import time
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.editors import SourceEditor
    from sp.app.folder_navigator.window import Window
    from sp.app.ui.markdown_editor import MarkdownEditor

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    source_folder = Path(__file__).resolve().parents[1] / "dev-assets" / "mac-hang"
    folder = tmp_path / "mac-hang"
    shutil.copytree(
        source_folder,
        folder,
        ignore=shutil.ignore_patterns(".sp_folder"),
    )
    large = folder / "3.3 WMS Integration.md"
    regular = folder / "3.3.1 WMS Events and Payloads.md"
    window = Window(folder)
    try:
        window.open_file(large, defer_enhancements=True)
        assert isinstance(window.active_tab().editor, SourceEditor)
        window.open_file(regular, defer_enhancements=True)
        deadline = time.monotonic() + 2
        while not window.active_tab().property("folderMarkdownRendered") and time.monotonic() < deadline:
            QTest.qWait(10)
        assert isinstance(window.active_tab().editor, MarkdownEditor)
        assert window.active_tab().property("folderMarkdownRendered")
        window.open_file(large, pinned=True)
        assert isinstance(window.active_tab().editor, SourceEditor)
        assert "Full Markdown preview skipped" in window.statusBar().currentMessage()
    finally:
        window.close()


def test_failed_full_markdown_preview_keeps_editable_source(tmp_path, app, monkeypatch):
    from sp.app.folder_navigator.editors import SourceEditor
    from sp.app.folder_navigator.window import Window
    from sp.app.ui.markdown_editor import MarkdownEditor

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    path = tmp_path / "note.md"
    path.write_text("# Heading\n", encoding="utf-8")

    def fail_render(_self, _content):
        raise ValueError("invalid preview")

    monkeypatch.setattr(MarkdownEditor, "set_markdown", fail_render)
    window = Window(tmp_path)
    try:
        window.open_file(path, pinned=True)
        assert isinstance(window.active_tab().editor, SourceEditor)
        assert window.active_tab().editor.toPlainText() == "# Heading\n"
        assert "Full Markdown preview failed" in window.statusBar().currentMessage()
    finally:
        window.close()


def test_utf16_round_trip(tmp_path):
    path = tmp_path / "wide.txt"
    path.write_bytes("first\r\nsecond\r\n".encode("utf-16"))
    loaded = read_text(path)
    atomic_save(path, "first\nupdated\n", loaded)
    assert path.read_bytes().decode("utf-16") == "first\r\nupdated\r\n"


def test_format_markdown_table_aligns_columns_and_preserves_cell_pipes():
    source = (
        "Before\n\n"
        "Name | Reference | Score\n"
        "--- | :---: | ---:\n"
        "Ada | [Page|label] | 9\n"
        "Grace Hopper | `a|b` | 100\n\n"
        "After\n"
    )

    formatted, changed = format_markdown_table(source, 4)

    assert changed
    assert "| Name         |  Reference   | Score |" in formatted
    assert "| Ada          | [Page|label] |     9 |" in formatted
    assert "| Grace Hopper |    `a|b`     |   100 |" in formatted
    assert formatted.startswith("Before\n\n")
    assert formatted.endswith("\n\nAfter\n")


def test_rich_markdown_table_style_is_folder_navigator_only(
        tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window
    from sp.app.ui.markdown_editor import MarkdownEditor

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    path = tmp_path / "table.md"
    path.write_text("| Name | Value |\n| --- | ---: |\n| A | 1 |\n")
    window = Window(tmp_path)
    window.open_file(path)
    ordinary_editor = MarkdownEditor()

    assert window.active_tab().editor.highlighter._folder_navigator_table_style
    assert not ordinary_editor.highlighter._folder_navigator_table_style
    assert (
        window.active_tab().editor.highlighter.folder_table_header_format.background().color()
        != window.active_tab().editor.highlighter.table_format.background().color()
    )
    ordinary_editor.close()
    window.close()


def test_folder_navigator_format_table_action_is_one_dirty_edit(
        tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    path = tmp_path / "table.md"
    path.write_text("| Name|Value |\n|---|---:|\n|Long name|2|\n")
    window = Window(tmp_path)
    window.open_file(path, pinned=True)
    tab = window.active_tab()
    cursor = tab.editor.textCursor()
    cursor.setPosition(tab.editor.document().findBlockByNumber(2).position())
    tab.editor.setTextCursor(cursor)

    window._format_active_markdown_table()

    assert "| Name      | Value |" in tab.text_for_save()
    assert "| Long name |     2 |" in tab.text_for_save()
    assert tab.dirty
    tab.editor.undo()
    assert "| Name|Value |" in tab.text_for_save()
    tab.editor.document().setModified(False)
    window.close()


def test_large_markdown_opens_lightweight_with_explicit_render_button(
        tmp_path, monkeypatch, app):
    import sp.app.folder_navigator.core as core
    from sp.app.folder_navigator.editors import SourceEditor
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(core, "MAX_RICH_MARKDOWN_BYTES", 32)
    path = tmp_path / "large.md"
    path.write_text("# Large\n\n" + "table row\n" * 20)
    window = Window(tmp_path)
    window.open_file(path, pinned=True)
    tab = window.active_tab()

    assert isinstance(tab.editor, SourceEditor)
    assert tab.property("folderLargeMarkdownSource")
    assert tab.editor.syntax_highlighter is None
    assert "lightweight mode" in tab.notice.text()
    assert tab.rich_markdown_button.text() == "Render Full Markdown"
    assert tab.rich_markdown_button.isEnabled()
    window.close()


def test_delimited_preview_detects_dialect_header_and_multiline_cells(tmp_path):
    path = tmp_path / "people.csv"
    path.write_text(
        'name;notes;score\r\nAlice;"first line\nsecond line";10\r\nBob;ok;20\r\n',
        encoding="utf-8",
    )

    preview = read_delimited_preview(path)

    assert preview.delimiter == ";"
    assert preview.has_header
    assert preview.rows == [
        ["name", "notes", "score"],
        ["Alice", "first line\nsecond line", "10"],
        ["Bob", "ok", "20"],
    ]
    assert not preview.truncated


def test_tsv_preview_uses_extension_fallback_for_ambiguous_content(tmp_path):
    path = tmp_path / "single.tsv"
    path.write_text("one\ttwo\n", encoding="utf-8")

    preview = read_delimited_preview(path)

    assert preview.delimiter == "\t"
    assert preview.rows == [["one", "two"]]


@pytest.mark.parametrize("empty", [False, True])
def test_workbook_preview_lazily_uses_calamine_and_selects_sheet(tmp_path, monkeypatch, empty):
    import zipfile

    class Sheet:
        end = None if empty else (1, 1)
        total_height = 1
        total_width = 1

        def iter_rows(self):
            assert not empty, "Empty sheets must not reach the native iterator"
            return iter((("label", "value"), ("answer", 42)))

    class Workbook:
        sheet_names = ["First", "Second"]

        @classmethod
        def from_path(cls, path):
            return cls()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get_sheet_by_name(self, name):
            assert name == "Second"
            return Sheet()

    monkeypatch.setitem(
        sys.modules, "python_calamine", types.SimpleNamespace(CalamineWorkbook=Workbook)
    )
    path = tmp_path / "book.xlsx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")

    preview = read_workbook_preview(path, "Second")

    assert preview.sheet_names == ("First", "Second")
    assert preview.sheet_name == "Second"
    assert preview.rows == ([] if empty else [["label", "value"], ["answer", "42"]])
    assert (preview.total_rows, preview.total_columns) == ((0, 0) if empty else (2, 2))


def test_quick_open_ranking_and_content_matching():
    assert fuzzy_score("read", "README.md") > fuzzy_score("read", "docs/other-readme.md")
    assert fuzzy_score("main", "src/main.py", opened=True) > fuzzy_score("main", "src/main.py")
    assert fuzzy_score("xyz", "src/main.py") is None
    assert list(content_matches("A Cat\ncatfish", "cat", whole=True)) == [(1, "A Cat")]


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_folder_navigator_restores_full_screen_and_exposes_shortcut_reference(tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QListWidget, QTextBrowser
    from sp.app.folder_navigator.window import Window
    from sp.app.ui.keyboard_shortcuts_dialog import KeyboardShortcutsDialog

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / "docs"
    root.mkdir()
    page = root / "Note.md"
    page.write_text("# Note\n\nBody.\n", encoding="utf-8")
    window = Window(root)
    window.show()
    try:
        window.open_file(page)
        editor = window.active_tab().editor
        editor.set_vi_mode_enabled(True)
        editor.setFocus()
        QTest.qWait(60)
        QTest.keyClick(editor, Qt.Key_F, Qt.ShiftModifier)
        assert window.isFullScreen()
        assert window.full_screen_action.isChecked()

        tab = window.active_tab()
        tab.set_reading_view(True)
        reader = tab.reading_view.browser
        app.processEvents()
        assert reader.hasFocus()
        for full_screen in (False, True):
            QTest.keyClick(reader, Qt.Key_F, Qt.ShiftModifier)
            assert window.isFullScreen() is full_screen
            assert tab.reading_view_enabled

        window.tree.setFocus()
        QTest.keyClick(window.tree, Qt.Key_Question, Qt.ShiftModifier)
        assert window.findChild(KeyboardShortcutsDialog) is None
        window.tree.vi_enabled = True
        QTest.keyClick(window.tree, Qt.Key_Question, Qt.ShiftModifier)
        dialog = window.findChild(KeyboardShortcutsDialog)
        categories = dialog.findChild(QListWidget)
        browser = dialog.findChild(QTextBrowser)
        assert "Window and panels" in [categories.item(row).text() for row in range(categories.count())]
        assert "Shift+F" in browser.toPlainText()
        assert "Show keyboard shortcuts" in browser.toPlainText()
        dialog.reject()
    finally:
        window.close()

    reopened = Window(root)
    reopened.show()
    try:
        assert reopened.isFullScreen()
        assert reopened.full_screen_action.isChecked()
        reopened.full_screen_action.trigger()
        assert not reopened.isFullScreen()
    finally:
        reopened.close()

    reopened = Window(root)
    try:
        assert not reopened.isFullScreen()
        assert not reopened.full_screen_action.isChecked()
    finally:
        reopened.close()


def test_files_focus_can_toggle_full_screen_and_filter_by_text_or_mask(tmp_path, monkeypatch, app):
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / "files"
    root.mkdir()
    nested = root / "subfolder" / "drafts"
    nested.mkdir(parents=True)
    (nested / "notes.md").touch()
    (nested / "skip.txt").touch()
    (root / "notes-empty").mkdir()
    (root / "empty.md").mkdir()
    (root / "unrelated").mkdir()
    (root / "group" / "notes-nested").mkdir(parents=True)
    (root / "hidden-docs").mkdir()
    (root / "hidden-docs" / ".hidden.md").touch()
    for name in ("notes.md", "notes.txt", "guide.md", "report.txt"):
        (root / name).touch()
    window = Window(root)

    def visible_names():
        model = window.model
        root_index = window.tree.rootIndex()
        return {
            model.fileName(model.index(row, 0, root_index))
            for row in range(model.rowCount(root_index))
            if not window.tree.isRowHidden(row, root_index)
        }

    def expect_names(*names):
        expected = set(names)
        for _ in range(50):
            if visible_names() == expected:
                break
            QTest.qWait(10)
        assert visible_names() == expected

    try:
        window.show()
        window.rail.setCurrentWidget(window.folder_page)
        all_names = (
            "subfolder", "notes-empty", "empty.md", "unrelated", "group", "hidden-docs",
            "notes.md", "notes.txt", "guide.md", "report.txt",
        )
        expect_names(*all_names)
        window.tree.setFocus()
        QTest.keyClick(window.tree, Qt.Key_F, Qt.ShiftModifier)
        assert window.isFullScreen()
        QTest.keyClick(window.rail.tabBar(), Qt.Key_F, Qt.ShiftModifier)
        assert not window.isFullScreen()

        QTest.keyClick(window.tree, Qt.Key_Slash)
        assert window.file_filter_input.hasFocus()
        app.sendEvent(window.file_filter_input, QKeyEvent(QEvent.KeyPress, Qt.Key_F, Qt.ShiftModifier, "F"))
        assert window.file_filter_input.text() == "F"
        assert not window.isFullScreen()
        window.file_filter_input.clear()
        QTest.keyClicks(window.file_filter_input, "NoTeS")
        expect_names("subfolder", "notes-empty", "group", "notes.md", "notes.txt")
        assert window.model.hasChildren(window.model.index(str(root / "group")))
        assert not window.model.hasChildren(window.model.index(str(root / "notes-empty")))
        window.tree.expand(window.model.index(str(root / "subfolder")))
        window.tree.expand(window.model.index(str(nested)))
        for _ in range(50):
            if not window.model.canFetchMore(window.model.index(str(nested))):
                index = window.model.index(str(nested / "notes.md"))
                if index.isValid():
                    break
            QTest.qWait(10)
        assert window.tree.visualRect(window.model.index(str(nested / "notes.md"))).isValid()
        QTest.keyClick(window.file_filter_input, Qt.Key_Escape)
        assert window.file_filter_input.isHidden()
        assert window.tree.hasFocus()
        expect_names(*all_names)

        window._set_file_masks(["*.txt"])
        expect_names("subfolder", "notes.txt", "report.txt")
        QTest.keyClick(window.tree, Qt.Key_Slash)
        QTest.keyClicks(window.file_filter_input, "*.md")
        expect_names("subfolder", "notes.md", "guide.md")
        window.toggle_hidden(True)
        expect_names("subfolder", "hidden-docs", "notes.md", "guide.md")
        window.toggle_hidden(False)
        expect_names("subfolder", "notes.md", "guide.md")
        QTest.keyClick(window.file_filter_input, Qt.Key_Return)
        assert window.tree.hasFocus()
        QTest.keyClick(window.tree, Qt.Key_Escape)
        expect_names("subfolder", "notes.txt", "report.txt")
        assert window.state["file_masks"] == ["*.txt"]

        QTest.keyClick(window.tree, Qt.Key_F, Qt.ShiftModifier)
        assert window.isFullScreen()
    finally:
        window.close()


def test_question_mark_opens_shortcuts_in_vi_navigation_and_types_in_insert_mode(
        tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    source = tmp_path / "source.txt"
    source.write_text("text", encoding="utf-8")
    window = Window(tmp_path)
    try:
        window.show()
        window.open_file(source, pinned=True)
        editor = window.active_tab().editor
        editor.set_vi_mode_enabled(True)
        editor.setFocus()
        opened = []
        monkeypatch.setattr(window, "_open_keyboard_shortcuts", lambda: opened.append(True))
        QTest.keyClick(editor, Qt.Key_Question)
        assert opened == [True]
        assert editor.toPlainText() == "text"

        QTest.keyClick(editor, Qt.Key_I)
        QTest.keyClicks(editor, "?")
        assert opened == [True]
        assert editor.toPlainText() == "?text"
        editor.document().setModified(False)

        window.tree.vi_enabled = True
        window.tree.setFocus()
        QTest.keyClick(window.tree, Qt.Key_Slash)
        QTest.keyClicks(window.file_filter_input, "?")
        assert window.file_filter_input.text() == "?"
        assert opened == [True]
    finally:
        window.close()


def test_csv_opens_in_incremental_table_and_can_switch_to_raw_text(
        tmp_path, monkeypatch, app):
    import time
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import SpreadsheetView, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    path = tmp_path / "data.csv"
    path.write_text(
        "name,value\n" + "".join(f"item-{row},{row}\n" for row in range(650)),
        encoding="utf-8",
    )
    window = Window(tmp_path)
    window.show()
    window.open_file(path, pinned=True)
    deadline = time.monotonic() + 3
    while not getattr(window.active_tab(), "viewer", None) and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.01)

    viewer = window.active_tab().viewer
    assert isinstance(viewer, SpreadsheetView)
    assert viewer.model.rowCount() == 500
    assert viewer.model.canFetchMore()
    viewer.model.fetchMore()
    assert viewer.model.rowCount() == 650
    assert viewer.model.headerData(0, Qt.Horizontal) == "name"

    viewer.table.setFocus()
    app.processEvents()
    base_size = viewer.table.font().pointSizeF()
    for modifier, delta, expected in (
            (Qt.ControlModifier, 120, base_size + 1),
            (Qt.MetaModifier, -120, base_size)):
        wheel = QWheelEvent(
            QPointF(10, 10), QPointF(10, 10), QPoint(), QPoint(0, delta),
            Qt.NoButton, modifier, Qt.NoScrollPhase, False,
        )
        app.sendEvent(viewer.table.viewport(), wheel)
        assert viewer.table.font().pointSizeF() == expected

    window._set_folder_rail_visible(False)
    viewer.table.setFocus()
    app.processEvents()
    QTest.keyClick(viewer.table, Qt.Key_Escape)
    app.processEvents()
    assert not window.rail.isHidden()
    assert window.tree.hasFocus()

    viewer.sourceRequested.emit()
    app.processEvents()
    assert window.active_tab().editor is not None
    assert window.active_tab().pinned
    assert "item-649,649" in window.active_tab().editor.toPlainText()
    window.close()


@pytest.mark.parametrize("value", [
    "A long description with details that should remain readable. " * 5,
    "x" * 300,
])
def test_table_cell_tooltip_wraps_full_value_with_readable_contrast(app, value):
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QHelpEvent, QTextOption
    from sp.app.folder_navigator.tabular import TablePreview
    from sp.app.folder_navigator.window import SpreadsheetView

    view = SpreadsheetView(TablePreview([["description"], [value]], has_header=True))
    view.resize(700, 380)
    view.show()
    app.processEvents()

    index = view.model.index(0, 0)
    position = view.table.visualRect(index).center()
    global_position = view.table.viewport().mapToGlobal(position)
    event = QHelpEvent(QEvent.ToolTip, position, global_position)
    assert view.table.viewportEvent(event)

    tip = view.table._cell_tooltip
    assert tip.isVisible()
    assert tip.toPlainText() == value
    assert tip.wordWrapMode() == QTextOption.WrapAtWordBoundaryOrAnywhere
    assert tip.font().pointSizeF() >= 12
    assert tip.width() <= view.table.viewport().width() - 24
    assert tip.height() > tip.fontMetrics().lineSpacing() * 2
    assert "color: #f8fafc" in tip.styleSheet()
    assert "background: #243041" in tip.styleSheet()

    view.set_preview(TablePreview([["replacement"]]))
    assert not tip.isVisible()
    view.close()


def test_large_table_cell_keeps_full_value_and_opens_editable_copy_buffer(
        tmp_path, monkeypatch, app):
    import csv
    import sp.app.folder_navigator.window as module
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.tabular import MAX_CELL_CHARS, read_delimited_preview
    from sp.app.folder_navigator.window import CellContentDialog, SpreadsheetView

    payload = json.dumps(
        {"items": [f"item-{index}" for index in range(900)]}, indent=2
    )
    assert len(payload) > MAX_CELL_CHARS
    path = tmp_path / "large-cell.csv"
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["payload"])
        writer.writerow([payload])

    preview = read_delimited_preview(path)
    assert preview.rows[1][0] == payload
    view = SpreadsheetView(preview)
    view.show()
    app.processEvents()
    index = view.model.index(0, 0)
    assert len(index.data(Qt.DisplayRole)) < len(payload)
    assert index.data(Qt.DisplayRole).endswith("…")
    assert index.data(Qt.ToolTipRole) == payload

    opened = []
    monkeypatch.setattr(
        module.CellContentDialog,
        "exec",
        lambda dialog: opened.append(dialog.editor.toPlainText()) or 0,
    )
    view.table.doubleClicked.emit(index)
    assert opened == [payload]
    view.table.setCurrentIndex(index)
    view.table.setFocus()
    QTest.keyClick(view.table, Qt.Key_Return)
    assert opened == [payload, payload]

    dialog = CellContentDialog(payload)
    assert not dialog.editor.isReadOnly()
    assert dialog.editor.lineWrapMode() == dialog.editor.LineWrapMode.WidgetWidth
    assert not dialog.copy_button.icon().isNull()
    dialog.editor.appendPlainText("edited in the buffer")
    dialog.copy_button.click()
    assert app.clipboard().text() == payload + "\nedited in the buffer"
    assert dialog.copy_button.text() == "Copied"
    dialog.close()
    view.close()


def test_table_cell_editor_save_request_updates_delimited_file(tmp_path, app):
    import csv
    from sp.app.folder_navigator.tabular import (
        read_delimited_preview,
        update_delimited_cell,
    )

    path = tmp_path / "editable.csv"
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["name", "payload"])
        writer.writerow(["alpha", "old"])
        writer.writerow(["omega", "untouched"])

    edited = '{\n  "saved": true,\n  "items": [1, 2, 3]\n}'
    update_delimited_cell(path, 1, 1, edited)
    preview = read_delimited_preview(path)

    assert preview.rows == [
        ["name", "payload"],
        ["alpha", edited],
        ["omega", "untouched"],
    ]


def test_enter_on_csv_cell_opens_editor_and_saves_changed_buffer(
        tmp_path, monkeypatch, app):
    import time
    import sp.app.folder_navigator.window as module
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.tabular import read_delimited_preview
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    path = tmp_path / "editable.csv"
    path.write_text("name,payload\nalpha,old\n", encoding="utf-8")
    window = Window(tmp_path)
    window.show()
    window.open_file(path, pinned=True)
    deadline = time.monotonic() + 3
    while not getattr(window.active_tab(), "viewer", None) and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.01)
    viewer = window.active_tab().viewer
    index = viewer.model.index(0, 1)
    viewer.table.setCurrentIndex(index)
    viewer.table.setFocus()

    edited = "changed\nmultiline value"

    def edit_and_save(dialog):
        dialog.editor.setPlainText(edited)
        return module.QDialog.Accepted

    monkeypatch.setattr(module.CellContentDialog, "exec", edit_and_save)
    QTest.keyClick(viewer.table, Qt.Key_Return)

    assert read_delimited_preview(path).rows[1][1] == edited
    assert viewer.preview.rows[1][1] == edited
    assert "Saved row 2, column 2" in window.statusBar().currentMessage()
    window.close()


def test_table_zoom_scales_rendered_column_headers(app):
    from sp.app.folder_navigator.tabular import TablePreview
    from sp.app.folder_navigator.window import SpreadsheetView

    view = SpreadsheetView(
        TablePreview([["Column heading"], ["cell value"]], has_header=True)
    )
    view.show()
    app.processEvents()
    header = view.table.horizontalHeader()
    initial_size = header.font().pointSizeF()
    initial_height = header.sizeHint().height()

    view.set_zoom_steps(5)
    app.processEvents()

    assert header.font().pointSizeF() == initial_size + 5
    assert f"font-size: {initial_size + 5:.2f}pt" in header.styleSheet()
    assert header.sizeHint().height() > initial_height
    view.close()


def test_workbook_ctrl_or_cmd_t_opens_quick_worksheet_picker(app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.tabular import TablePreview
    from sp.app.folder_navigator.window import SpreadsheetView

    view = SpreadsheetView(
        TablePreview(
            [["value"], ["two"]],
            has_header=True,
            sheet_names=("Alpha", "Beta", "Gamma"),
            sheet_name="Beta",
        )
    )
    chosen = []
    view.sheetRequested.connect(chosen.append)
    view.resize(700, 420)
    view.show()
    view.table.setFocus()
    app.processEvents()

    QTest.keyClick(view.table, Qt.Key_T, Qt.ControlModifier)
    app.processEvents()
    picker = view.sheet_picker
    assert picker is not None
    assert picker.isVisible()
    assert picker.list_widget.currentItem().text() == "Beta"
    assert "picker_popup.bg" not in picker.styleSheet()
    QTest.keyClick(picker.list_widget, Qt.Key_Escape)
    assert not picker.isVisible()

    view.table.setFocus()
    QTest.keyClick(view.table, Qt.Key_T, Qt.MetaModifier)
    app.processEvents()
    picker = view.sheet_picker
    assert picker is not None
    assert picker.isVisible()
    QTest.keyClick(picker.list_widget, Qt.Key_Up)
    QTest.keyClick(picker.list_widget, Qt.Key_Return)

    assert chosen == ["Alpha"]
    assert view.sheet_selector.currentText() == "Alpha"
    view.close()


def test_stale_table_worker_result_cannot_replace_newer_file(
        tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.core import fingerprint
    from sp.app.folder_navigator.tabular import TablePreview
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    path = tmp_path / "data.csv"
    path.write_text("old\n", encoding="utf-8")
    old_signature = fingerprint(path)
    window = Window(tmp_path)
    monkeypatch.setattr(window, "_load_delimited_preview", lambda *_a, **_k: None)
    window.open_file(path, pinned=True)
    path.write_text("new content\n", encoding="utf-8")

    window._show_table_preview(
        path, TablePreview([["stale"]]), True, None,
        signature=old_signature,
    )

    assert getattr(window.active_tab(), "viewer", None) is None
    window.close()


def test_table_preview_supports_vi_cell_navigation_and_header_sorting(app):
    from PySide6.QtCore import QItemSelectionModel, Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.tabular import TablePreview
    from sp.app.folder_navigator.window import SpreadsheetView

    view = SpreadsheetView(
        TablePreview(
            [["name", "value"]]
            + [[f"item-{value}", str(value)] for value in range(100, 0, -1)],
            has_header=True,
        ),
        allow_source=True,
        vi_enabled=True,
    )
    view.resize(500, 220)
    view.show()
    view.activateWindow()
    app.processEvents()
    view.table.setCurrentIndex(view.model.index(0, 0))
    view.table.setFocus()
    QTest.keyClick(view.table, Qt.Key_L)
    QTest.keyClick(view.table, Qt.Key_J)
    assert (view.table.currentIndex().row(), view.table.currentIndex().column()) == (1, 1)

    QTest.keyClick(view.table, Qt.Key_G, Qt.ShiftModifier)
    assert (view.table.currentIndex().row(), view.table.currentIndex().column()) == (99, 1)
    QTest.keyClick(view.table, Qt.Key_G)
    assert (view.table.currentIndex().row(), view.table.currentIndex().column()) == (0, 1)

    QTest.keyClick(
        view.table, Qt.Key_J, Qt.ControlModifier | Qt.ShiftModifier
    )
    app.processEvents()
    page_down_row = view.table.currentIndex().row()
    assert page_down_row > 1
    QTest.keyClick(
        view.table, Qt.Key_K, Qt.ControlModifier | Qt.ShiftModifier
    )
    app.processEvents()
    assert view.table.currentIndex().row() < page_down_row

    selection = view.table.selectionModel()
    selection.setCurrentIndex(
        view.model.index(0, 0),
        QItemSelectionModel.ClearAndSelect,
    )
    QTest.keyClick(view.table, Qt.Key_L, Qt.ShiftModifier)
    QTest.keyClick(view.table, Qt.Key_J, Qt.ShiftModifier)
    assert {
        (index.row(), index.column()) for index in selection.selectedIndexes()
    } == {(0, 0), (0, 1), (1, 0), (1, 1)}
    QTest.keyClick(view.table, Qt.Key_C)
    assert app.clipboard().text() == "item-100\t100\nitem-99\t99"

    selection.setCurrentIndex(
        view.model.index(0, 0),
        QItemSelectionModel.ClearAndSelect,
    )
    QTest.keyClick(view.table, Qt.Key_Right, Qt.ShiftModifier)
    QTest.keyClick(view.table, Qt.Key_Down, Qt.ShiftModifier)
    assert len(selection.selectedIndexes()) == 4
    selection.setCurrentIndex(
        view.model.index(0, 0),
        QItemSelectionModel.ClearAndSelect,
    )
    QTest.keyClick(view.table, Qt.Key_N, Qt.ShiftModifier)
    assert {(index.row(), index.column()) for index in selection.selectedIndexes()} == {
        (0, 0), (1, 0)
    }
    QTest.keyClick(view.table, Qt.Key_U, Qt.ShiftModifier)
    assert [(index.row(), index.column()) for index in selection.selectedIndexes()] == [(0, 0)]

    view.table.horizontalHeader().sectionClicked.emit(1)
    assert view.model.data(view.model.index(0, 1)) == "1"
    assert view.model.data(view.model.index(99, 1)) == "100"
    view.table.horizontalHeader().sectionClicked.emit(1)
    assert view.model.data(view.model.index(0, 1)) == "100"
    view.close()


def test_table_preview_filters_selected_column_and_keeps_sorting(app):
    from PySide6.QtCore import Qt
    from sp.app.folder_navigator.tabular import TablePreview
    from sp.app.folder_navigator.window import SpreadsheetView

    view = SpreadsheetView(
        TablePreview(
            [
                ["name", "region", "amount"],
                ["Alpha", "East", "20"],
                ["Beta", "West", "10"],
                ["Gamma", "Northeast", "30"],
            ],
            has_header=True,
        )
    )
    view.filter_column.setCurrentIndex(view.filter_column.findData(1))
    view.filter_text.setText("east")
    view._apply_filter()

    assert view.model._data_row_count() == 2
    assert [
        view.model.data(view.model.index(row, 0))
        for row in range(view.model.rowCount())
    ] == ["Alpha", "Gamma"]
    assert "2 matching rows" in view.summary.text()

    view.table.horizontalHeader().sectionClicked.emit(2)
    assert view.model.data(view.model.index(0, 2)) == "20"
    assert view.model.data(view.model.index(1, 2)) == "30"
    view.filter_column.setCurrentIndex(view.filter_column.findData(-1))
    view.filter_text.setText("beta")
    view._apply_filter()
    assert view.model._data_row_count() == 1
    assert view.model.data(view.model.index(0, 0), Qt.DisplayRole) == "Beta"
    view.close()


def test_table_preview_excel_style_column_value_filters(app):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QDialog
    from sp.app.folder_navigator.tabular import TablePreview
    from sp.app.folder_navigator.window import ColumnFilterPopup, SpreadsheetView

    view = SpreadsheetView(
        TablePreview(
            [
                ["name", "region", "amount"],
                ["Alpha", "East", "20"],
                ["Beta", "West", "10"],
                ["Gamma", "East", "30"],
                ["Blank", "", "5"],
            ],
            has_header=True,
        )
    )
    assert view.value_filter_button.text() == "Filter Off"
    view.value_filter_button.setChecked(True)
    assert view.filter_header.filter_enabled
    assert view.value_filter_button.text() == "Filter On"
    assert "spreadsheetValueFilterToggle:checked" in view.value_filter_button.styleSheet()
    assert view.model.distinct_values(1) == ["", "East", "West"]

    values = view.model.distinct_values(1)
    view._set_column_value_filter(1, {"East"}, values)
    assert view.model._data_row_count() == 2
    assert 1 in view.filter_header.active_filter_columns
    assert [
        view.model.data(view.model.index(row, 0), Qt.DisplayRole)
        for row in range(view.model.rowCount())
    ] == ["Alpha", "Gamma"]
    # Other dropdowns reflect the rows admitted by already-active columns.
    assert view.model.distinct_values(2) == ["20", "30"]
    assert "2 matching rows" in view.summary.text()

    view._set_column_value_filter(1, set(values), values)
    assert view.model._data_row_count() == 4
    assert not view.model.value_filters
    view.value_filter_button.setChecked(False)
    assert not view.filter_header.filter_enabled
    assert view.value_filter_button.text() == "Filter Off"

    popup = ColumnFilterPopup("Region", ["East", "North", "West"], {"West"})
    popup.search.setText("east")
    popup.values_model.set_all(True)
    assert popup.selected_values() == {"East", "West"}
    popup.values_model.set_all(False)
    assert popup.selected_values() == {"West"}
    popup.apply_button.click()
    assert popup.result() == QDialog.Accepted

    clear_popup = ColumnFilterPopup("Region", ["East", "North", "West"], {"East"})
    clear_popup.search.setText("east")
    clear_popup.clear_button.click()
    assert clear_popup.selected_values() == {"East", "North", "West"}
    assert clear_popup.result() == QDialog.Accepted
    view.close()


def test_table_value_filter_reports_bounded_preview_and_disables_unsafe_tables(
        app, monkeypatch):
    import sp.app.folder_navigator.window as navigator
    from sp.app.folder_navigator.tabular import TablePreview

    bounded = navigator.SpreadsheetView(
        TablePreview([["name"], ["A"], ["B"]], has_header=True, truncated=True)
    )
    messages = []
    bounded.statusRequested.connect(lambda message, timeout: messages.append((message, timeout)))
    bounded.value_filter_button.setChecked(True)
    assert "loaded preview rows only" in messages[-1][0]
    bounded.close()

    monkeypatch.setattr(navigator, "VALUE_FILTER_MAX_ROWS", 1)
    unsafe = navigator.SpreadsheetView(
        TablePreview([["name"], ["A"], ["B"]], has_header=True)
    )
    assert not unsafe.value_filter_button.isEnabled()
    assert unsafe.value_filter_button.text() == "Filter Unavailable"
    assert "disabled" in unsafe.value_filter_disabled_reason
    assert not unsafe.filter_header.filter_enabled
    unsafe.close()


def test_ctrl_shift_enter_opens_tree_selection_with_os_handler(
        tmp_path, monkeypatch, app):
    import time
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    path = tmp_path / "native.txt"
    path.write_text("open me", encoding="utf-8")
    opened = []
    monkeypatch.setattr("sp.app.folder_navigator.window.open_path_in_system",
                        lambda target: opened.append(str(target)) or True)
    window = Window(tmp_path)
    window.show()
    deadline = time.monotonic() + 2
    index = window.model.index(str(path))
    while not index.isValid() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.01)
        index = window.model.index(str(path))
    window.rail.setCurrentWidget(window.tree)
    window.tree.setCurrentIndex(index)
    window.tree.setFocus()
    app.processEvents()

    QTest.keyClick(
        window.tree, Qt.Key_Return, Qt.ControlModifier | Qt.ShiftModifier
    )
    app.processEvents()

    assert opened == [str(path)]
    window.close()


def test_preview_pinning_and_stale_restore(tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    for name in ("a.md", "b.md", "c.md"):
        (tmp_path / name).write_text(name)
    window = Window(tmp_path)
    window.open_file(tmp_path / "a.md")
    window.open_file(tmp_path / "b.md")
    assert [tab.path.name for tab in window.all_tabs()] == ["b.md"]
    assert "Preview" in window.tabs.tabToolTip(0)
    window.keep_open(0)
    assert "Pinned" in window.tabs.tabToolTip(0)
    window.open_file(tmp_path / "c.md")
    assert [tab.path.name for tab in window.all_tabs()] == ["b.md", "c.md"]
    window.active_tab().editor.insertPlainText("changed")
    assert window.active_tab().pinned and window.active_tab().dirty
    assert "Unsaved changes" in window.tabs.tabToolTip(window.tabs.currentIndex())
    window.open_file(tmp_path / "a.md")
    assert len(window.all_tabs()) == 3
    window.active_tab().editor.document().setModified(False)
    for tab in window.all_tabs():
        tab.editor.document().setModified(False)
    window.close()


def test_closing_last_tab_returns_focus_to_folder_tree(tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    path = tmp_path / "notes.txt"
    other_path = tmp_path / "other.txt"
    path.write_text("notes")
    other_path.write_text("other")
    window = Window(tmp_path)
    window.show()
    window.open_file(path, pinned=True)
    window.active_tab().editor.setFocus()
    window.active_tab().editor.document().setModified(False)

    window.close_tab(0)
    app.processEvents()

    assert window.tabs.count() == 0
    assert window.rail.currentIndex() == 0
    assert window.tree.hasFocus()
    assert Path(window.model.filePath(window.tree.currentIndex())) == path

    QTest.keyClick(window.tree, Qt.Key_Down)
    app.processEvents()

    assert Path(window.model.filePath(window.tree.currentIndex())) == other_path
    window.close()


def test_launch_focuses_folder_tree_with_vi_navigation_ready(
        tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    (tmp_path / ".stillpoint_config.json").write_text(
        '{"enable_vi_mode": true}', encoding="utf-8"
    )
    first = tmp_path / "alpha.txt"
    second = tmp_path / "bravo.txt"
    first.write_text("alpha", encoding="utf-8")
    second.write_text("bravo", encoding="utf-8")

    window = Window(tmp_path)
    window.show()
    QTest.qWait(100)
    app.processEvents()

    assert window.rail.currentIndex() == 0
    assert window.tree.hasFocus()
    current = window.tree.currentIndex()
    assert current.isValid()
    adjacent = window.tree.indexAbove(current)
    key = Qt.Key_K
    if not adjacent.isValid():
        adjacent = window.tree.indexBelow(current)
        key = Qt.Key_J
    assert adjacent.isValid()

    QTest.keyClick(window.tree, key)
    app.processEvents()

    assert window.tree.currentIndex() == adjacent
    assert window.tree.hasFocus()
    if window.active_tab() and window.active_tab().editor:
        window.active_tab().editor.document().setModified(False)
    window.close()


def test_unhandled_escape_returns_focus_to_folder_tree(tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    path = tmp_path / "notes.txt"
    path.write_text("notes")
    window = Window(tmp_path)
    window.show()
    window.open_file(path, pinned=True)
    editor = window.active_tab().editor
    editor.setFocus()

    QTest.keyClick(editor, Qt.Key_Escape)
    app.processEvents()

    assert window.tree.hasFocus()
    assert Path(window.model.filePath(window.tree.currentIndex())) == path
    editor.document().setModified(False)
    window.close()


def test_editor_context_menu_is_shared_and_reveals_file(
        tmp_path, monkeypatch, app) -> None:
    from PySide6.QtCore import QPoint, Qt
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    nested = tmp_path / "nested"
    nested.mkdir()
    markdown_path = nested / "notes.md"
    source_path = nested / "notes.py"
    markdown_path.write_text("# Notes\n")
    source_path.write_text("print('notes')\n")
    window = Window(tmp_path)
    window.show()
    window.open_file(markdown_path, pinned=True)
    window.open_file(source_path, pinned=True)
    app.processEvents()

    markdown_tab, source_tab = window.all_tabs()
    assert markdown_tab.editor.contextMenuPolicy() == Qt.CustomContextMenu
    assert source_tab.editor.contextMenuPolicy() == Qt.CustomContextMenu
    markdown_menu = window._create_editor_context_menu(markdown_tab, QPoint())
    source_menu = window._create_editor_context_menu(source_tab, QPoint())
    markdown_actions = [action.text().replace("&", "") for action in markdown_menu.actions()]
    source_actions = [action.text().replace("&", "") for action in source_menu.actions()]

    assert [
        action for action in markdown_actions
        if action not in {"Copy as Markdown", "Copy as Plain Text", "Format Markdown Table"}
    ] == source_actions
    assert "Copy as Markdown" in markdown_actions
    assert "Copy as Plain Text" in markdown_actions
    assert "Copy as Plain Text" not in source_actions
    assert "Copy as Markdown" not in source_actions
    assert "Format Markdown Table" in markdown_actions
    assert "Format Markdown Table" not in source_actions
    assert markdown_actions[-1] == "Reveal in Folder"
    assert not ({"Page", "Navigate", "Move", "AI Actions"} & set(markdown_actions))

    markdown_tab.editor.insertPlainText("unsaved ")
    next(action for action in markdown_menu.actions()
         if action.text() == "Copy as Markdown").trigger()
    assert app.clipboard().text() == markdown_tab.editor.to_markdown().strip()
    assert app.clipboard().text() != markdown_path.read_text()

    markdown_menu.actions()[-1].trigger()
    app.processEvents()
    current = window.tree.currentIndex()
    assert Path(window.model.filePath(current)) == markdown_path
    assert window.tree.hasFocus()
    assert window.tree.isExpanded(window.model.index(str(nested)))

    markdown_tab.editor.document().setModified(False)
    source_tab.editor.document().setModified(False)
    markdown_menu.deleteLater()
    source_menu.deleteLater()
    window.close()


def test_child_process_is_detached(tmp_path, monkeypatch):
    from sp.app.folder_navigator import launch
    captured = {}
    def fake_popen(command, **kwargs):
        captured.update(command=command, kwargs=kwargs)
        return object()
    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr(
        "sp.app.config.load_effective_theme_preference",
        lambda: "midnight-blue.json",
    )
    monkeypatch.setattr(
        "sp.app.config.get_active_vault",
        lambda: str(tmp_path / "vault"),
    )
    launch.launch(tmp_path)
    assert captured["command"][1:3] == ["-m", "sp.app.folder_navigator"]
    assert captured["kwargs"]["env"]["SP_FOLDER_NAVIGATOR_THEME_OVERRIDE"] == "midnight-blue.json"
    assert "SP_THEME_OVERRIDE" not in captured["kwargs"]["env"]
    assert captured["kwargs"]["env"]["SP_FOLDER_NAVIGATOR_STILLPOINT_VAULT"] == str(
        tmp_path / "vault"
    )
    source_root = str(Path(launch.__file__).resolve().parents[3])
    assert captured["kwargs"]["env"]["PYTHONPATH"].split(os.pathsep)[0] == source_root
    if os.name != "nt":
        assert captured["kwargs"]["start_new_session"]
    monkeypatch.setattr(__import__("sys"), "frozen", True, raising=False)
    launch.launch(tmp_path)
    assert captured["command"][1] == "--folder-navigator"


def test_child_folder_navigator_preserves_launching_vault_theme(tmp_path, monkeypatch):
    from sp.app.folder_navigator import launch

    captured = {}

    def fake_popen(command, **kwargs):
        captured.update(command=command, kwargs=kwargs)
        return object()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setenv("SP_FOLDER_NAVIGATOR_THEME_OVERRIDE", "ember-rose.json")
    monkeypatch.setattr(
        "sp.app.config.load_effective_theme_preference",
        lambda: "midnight-blue.json",
    )

    launch.launch(tmp_path)

    assert captured["kwargs"]["env"]["SP_FOLDER_NAVIGATOR_THEME_OVERRIDE"] == "ember-rose.json"


def test_folder_breadcrumb_launches_when_no_instance_is_open(qapp, tmp_path, monkeypatch):
    from PySide6.QtCore import Qt
    from sp.app.folder_navigator import instances
    from sp.app.folder_navigator import window as navigator

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    child = tmp_path / "child"
    child.mkdir()
    launched = []
    monkeypatch.setattr(navigator, "launch", lambda path: launched.append(path))
    monkeypatch.setattr(instances, "activate_existing", lambda *args, **kwargs: False)

    window = navigator.Window(tmp_path)
    window._open_folder_breadcrumb(child)
    window._open_folder_breadcrumb(child, Qt.ControlModifier)
    assert launched == [child, child]
    monkeypatch.setattr(instances, "activate_existing", lambda *args, **kwargs: True)
    window._open_folder_breadcrumb(child)
    assert launched == [child, child]
    window.close()


def test_frozen_macos_launch_uses_companion_app(tmp_path, monkeypatch):
    from sp.app.folder_navigator import launch

    main_executable = tmp_path / "StillPoint.app" / "Contents" / "MacOS" / "StillPoint"
    main_executable.parent.mkdir(parents=True)
    main_executable.touch()
    companion = tmp_path / "StillPoint Folder Navigator.app"
    companion.mkdir()
    root = tmp_path / "folder"
    root.mkdir()
    captured = {}

    monkeypatch.setattr(subprocess, "Popen", lambda command, **kwargs: captured.update(
        command=command, kwargs=kwargs
    ))
    monkeypatch.setattr(launch.sys, "frozen", True, raising=False)
    monkeypatch.setattr(launch.sys, "platform", "darwin")
    monkeypatch.setattr(launch.sys, "executable", str(main_executable))

    launch.launch(root)

    assert captured["command"] == [
        "open", "-na", str(companion), "--args", str(root.resolve())
    ]


def test_macos_folder_navigator_sets_native_application_icon(qapp, tmp_path, monkeypatch):
    from sp.app.folder_navigator import icon as icon_module

    icon_path = tmp_path / "FolderNavigator.icns"
    icon_path.touch()
    native_calls = []

    monkeypatch.setattr(icon_module.sys, "platform", "darwin")
    monkeypatch.setattr(icon_module, "get_folder_navigator_icon_path", lambda: icon_path)
    monkeypatch.setattr(
        icon_module,
        "_set_macos_application_icon",
        lambda path: native_calls.append(path) or True,
    )

    icon_module.configure_folder_navigator_application(qapp)

    assert native_calls == [icon_path]


def test_sqlite_catalog_is_persistent_scoped_and_excludes_metadata(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    visible = root / "notes.md"
    visible.write_text("notes")
    hidden = root / ".private.md"
    hidden.write_text("private")
    nested = root / "projects" / "roadmap.md"
    nested.parent.mkdir()
    nested.write_text("roadmap")

    catalog = FolderCatalog(root)
    generation = catalog.begin_refresh()
    assert catalog.upsert_paths([visible, hidden, nested], {nested}, generation) == 3
    catalog.finish_refresh(generation, complete=True)

    assert catalog.path == root / CATALOG_DIRECTORY / CATALOG_FILENAME
    assert catalog.path.is_file()
    assert catalog.count() == 3
    assert catalog.candidates("note", root) == [visible]
    assert catalog.candidates("road", nested.parent) == []
    assert catalog.candidates(
        "road", nested.parent, include_excluded=True
    ) == [nested]
    assert hidden in catalog.candidates("private", root, include_excluded=True)
    assert catalog.directory_candidates(
        "proj", root, include_excluded=True
    ) == [nested.parent]
    assert catalog.count() == FolderCatalog(root).count()
    assert catalog.path not in list(walk_files(root, root, hidden=True))


def test_sqlite_catalog_only_prunes_after_complete_refresh(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    first = root / "first.txt"
    second = root / "second.txt"
    first.write_text("first")
    second.write_text("second")
    catalog = FolderCatalog(root)

    generation = catalog.begin_refresh()
    catalog.upsert_paths([first, second], generation=generation)
    catalog.finish_refresh(generation, complete=True)

    generation = catalog.begin_refresh()
    catalog.upsert_paths([first], generation=generation)
    catalog.finish_refresh(generation, complete=False)
    assert set(catalog.candidates("", root, include_excluded=True)) == {first, second}

    generation = catalog.begin_refresh()
    catalog.upsert_paths([first], generation=generation)
    catalog.finish_refresh(generation, complete=True)
    assert catalog.candidates("", root, include_excluded=True) == [first]


def test_catalog_persists_layout_and_large_directory_notices(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    crowded = root / "crowded"
    crowded.mkdir()
    catalog = FolderCatalog(root)
    generation = catalog.begin_refresh()
    catalog.record_skipped_directories([(crowded, 901)], generation)
    catalog.set_ui_states({"tree_header": "header-state", "sort_column": "1"})
    catalog.finish_refresh(generation, complete=True)

    reopened = FolderCatalog(root)
    assert reopened.ui_states()["tree_header"] == "header-state"
    assert reopened.ui_states()["sort_column"] == "1"
    assert reopened.skipped_directories() == [(crowded, 901)]


def test_walk_files_skips_overfull_directories(tmp_path):
    crowded = tmp_path / "crowded"
    crowded.mkdir()
    for index in range(5):
        (crowded / f"{index}.txt").write_text(str(index))
    skipped = []
    paths = list(walk_files(
        tmp_path,
        tmp_path,
        hidden=True,
        max_directory_entries=3,
        skipped=lambda path, count: skipped.append((path, count)),
    ))
    assert paths == []
    assert skipped == [(crowded, 5)]


def test_walk_files_always_prunes_generated_and_vcs_trees(tmp_path):
    visible = tmp_path / "visible.txt"
    visible.write_text("visible")
    for directory in (
        ".git", ".stillpoint", "node_modules", ".venv", "__pycache__", "build", "dist",
        "target", ".next", "cmake-build-debug", "package.egg-info",
    ):
        child = tmp_path / directory
        child.mkdir()
        (child / "noise.txt").write_text("noise")
    (tmp_path / "bundle.min.js").write_text("generated")
    (tmp_path / "module.pyc").write_bytes(b"generated")
    (tmp_path / ".stillpoint_folder_navigator.json").write_text("{}")

    assert list(walk_files(tmp_path, tmp_path, hidden=True)) == [visible]


def test_generated_pruning_keeps_ambiguous_authored_folders():
    for relative in (
        Path("assets/logo.svg"),
        Path("generated/schema.py"),
        Path("public/index.html"),
        Path("src/main.py"),
    ):
        assert not pruned_relative_path(relative)
    for relative in (
        Path("build/app.js"),
        Path("target/release/app"),
        Path("cmake-build-release/output.o"),
        Path("web/app.min.js"),
    ):
        assert pruned_relative_path(relative)


def test_catalog_scan_state_is_persistent(tmp_path):
    catalog = FolderCatalog(tmp_path)
    assert catalog.scan_state() == "not_started"
    generation = catalog.begin_refresh()
    catalog.finish_refresh(generation, complete=False, state="partial")

    assert FolderCatalog(tmp_path).scan_state() == "partial"


def test_large_folder_catalog_pauses_at_budget_and_can_continue(
        tmp_path, monkeypatch, app):
    import time
    import sp.app.folder_navigator.window as module

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(module, "MAX_INDEX_FILES", 2)
    monkeypatch.setattr(module, "MAX_INDEX_SECONDS", 60.0)
    for index in range(5):
        (tmp_path / f"file-{index}.txt").write_text(str(index))
    window = module.Window(tmp_path)
    window.show()

    window._warm_catalog()
    deadline = time.monotonic() + 3
    while window.catalog_running and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.01)

    assert window.catalog_state == "partial"
    assert window.catalog_indexed_this_run == 2
    assert window.index_continue_button.isVisibleTo(window)

    window._continue_catalog_indexing()
    deadline = time.monotonic() + 3
    while window.catalog_running and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.01)

    assert window.catalog_state == "complete"
    assert window.catalog_count == 5
    window.close()


def test_git_catalog_walk_avoids_ignored_and_generated_outputs(
        tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (root / ".gitignore").write_text("ignored-output/\n", encoding="utf-8")
    source = root / "src" / "main.py"
    source.parent.mkdir()
    source.write_text("print('human')\n", encoding="utf-8")
    ignored = root / "ignored-output" / "bundle.js"
    ignored.parent.mkdir()
    ignored.write_text("compiled", encoding="utf-8")
    tracked_build = root / "dist" / "bundle.js"
    tracked_build.parent.mkdir()
    tracked_build.write_text("compiled", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(root), "add", "-f", "dist/bundle.js"], check=True
    )

    window = Window(root)
    paths = window._git_catalog_paths()

    assert source in paths
    assert ignored not in paths
    assert tracked_build not in paths
    window.close()


def test_tree_columns_and_sort_persist_in_sqlite(tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from sp.app.folder_navigator.window import Window
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / "root"
    root.mkdir()

    window = Window(root)
    window.tree.setColumnWidth(1, 177)
    window.tree.setColumnHidden(2, True)
    window.tree.sortByColumn(1, Qt.DescendingOrder)
    window._persist_sqlite_layout()
    window.close()

    restored = Window(root)
    assert restored.tree.columnWidth(1) == 177
    assert restored.tree.isColumnHidden(2)
    assert restored.tree.header().sortIndicatorSection() == 1
    assert restored.tree.header().sortIndicatorOrder() == Qt.DescendingOrder
    restored.close()


def test_ctrl_tab_cycles_all_open_tabs(tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    paths = [tmp_path / name for name in ("a.txt", "b.txt", "c.txt")]
    for path in paths:
        path.write_text(path.name)
    window = Window(tmp_path)
    for path in paths:
        window.open_file(path, pinned=True)

    assert window.active_tab().path == paths[2]
    window.cycle_tab(1)
    assert window.active_tab().path == paths[1]
    window.cycle_tab(1)
    assert window.active_tab().path == paths[0]
    window.cycle_tab(1)
    assert window.active_tab().path == paths[2]
    window.close()


def test_standard_zoom_actions_route_to_active_viewer(tmp_path, monkeypatch, app):
    from PySide6.QtGui import QAction, QKeySequence
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    path = tmp_path / "notes.txt"
    path.write_text("notes", encoding="utf-8")
    window = Window(tmp_path)
    window.open_file(path, pinned=True)
    tab = window.active_tab()
    calls = []
    monkeypatch.setattr(tab.editor, "zoomIn", lambda amount=1: calls.append(("in", amount)))
    monkeypatch.setattr(tab.editor, "zoomOut", lambda amount=1: calls.append(("out", amount)))

    actions = {
        action.text().replace("&", ""): action
        for action in window.findChildren(QAction)
    }
    zoom_in = actions["Zoom In"]
    zoom_out = actions["Zoom Out"]
    assert zoom_in.shortcut().matches(QKeySequence(QKeySequence.ZoomIn)) == QKeySequence.ExactMatch
    assert zoom_out.shortcut().matches(QKeySequence(QKeySequence.ZoomOut)) == QKeySequence.ExactMatch

    zoom_in.trigger()
    zoom_out.trigger()
    assert calls == [("in", 1), ("out", 1)]
    tab.editor.document().setModified(False)
    window.close()


def test_quick_open_uses_ctrl_j_and_ctrl_p_prints_through_stillpoint(
        tmp_path, monkeypatch, app):
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QAction, QDesktopServices, QKeySequence
    from sp.app.folder_navigator.window import Window

    vault = tmp_path / "vault"
    folder = vault / "notes"
    folder.mkdir(parents=True)
    page = folder / "hello world.md"
    page.write_text("# Hello\n", encoding="utf-8")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("SP_FOLDER_NAVIGATOR_STILLPOINT_VAULT", str(vault))
    monkeypatch.setenv("SP_FOLDER_NAVIGATOR_API_BASE", "http://127.0.0.1:8765")
    window = Window(folder)
    window.open_file(page, pinned=True)
    options = {
        "include_subpages": False,
        "depth": 1,
        "include_header": True,
        "include_toc": False,
        "toc_title": "",
        "auto_pop_browser": True,
    }
    monkeypatch.setattr(window, "_show_print_dialog", lambda _path: options)
    monkeypatch.setattr(window, "_get_stillpoint_print_token", lambda _base: "print token")
    opened = []
    monkeypatch.setattr(
        QDesktopServices, "openUrl", lambda url: opened.append(QUrl(url)) or True
    )
    actions = {
        action.text().replace("&", ""): action
        for action in window.findChildren(QAction)
    }

    assert actions["Quick Open"].shortcut().matches(
        QKeySequence("Ctrl+J")
    ) == QKeySequence.ExactMatch
    assert actions["Print Page"].shortcut().matches(
        QKeySequence(QKeySequence.Print)
    ) == QKeySequence.ExactMatch

    actions["Print Page"].trigger()

    assert len(opened) == 1
    assert bytes(opened[0].toEncoded()).decode("ascii") == (
        "http://127.0.0.1:8765/print/notes/hello%20world.md"
        "?mode=page&auto=1&header=1&toc=0&token=print%20token"
    )
    window.active_tab().editor.document().setModified(False)
    window.close()


def test_print_outside_vault_stages_current_buffer_on_server(
        tmp_path, monkeypatch, app):
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices
    from sp.app.folder_navigator.window import Window

    folder = tmp_path / "outside"
    folder.mkdir()
    page = folder / "draft.md"
    page.write_text("# Disk\n", encoding="utf-8")
    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("SP_FOLDER_NAVIGATOR_STILLPOINT_VAULT", str(vault))
    monkeypatch.setenv("SP_FOLDER_NAVIGATOR_API_BASE", "http://127.0.0.1:8765")
    window = Window(folder)
    window.open_file(page, pinned=True)
    window.active_tab().editor.insertPlainText("current buffer")
    options = {
        "include_subpages": False,
        "depth": 1,
        "include_header": True,
        "include_toc": False,
        "toc_title": "",
        "auto_pop_browser": False,
    }
    monkeypatch.setattr(window, "_show_print_dialog", lambda _path: options)
    monkeypatch.setattr(window, "_get_stillpoint_print_token", lambda _base: "token")
    staged = []
    monkeypatch.setattr(
        window,
        "_create_stillpoint_print_preview",
        lambda base, path, content: staged.append((base, path, content)) or "preview-id",
    )
    opened = []
    monkeypatch.setattr(
        QDesktopServices, "openUrl", lambda url: opened.append(QUrl(url)) or True
    )

    window.print_active()

    assert len(staged) == 1
    assert staged[0][0] == "http://127.0.0.1:8765"
    assert staged[0][1] == page
    assert "current buffer" in staged[0][2]
    assert bytes(opened[0].toEncoded()).decode("ascii") == (
        "http://127.0.0.1:8765/print-preview/preview-id"
        "?auto=0&header=1&toc=0&token=token"
    )
    window.active_tab().editor.document().setModified(False)
    window.close()


def test_zoom_is_shared_persisted_and_routes_to_folder_tree(
        tmp_path, monkeypatch, app):
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from sp.app.folder_navigator.window import Window

    home = tmp_path / "home"
    root = tmp_path / "root"
    home.mkdir()
    root.mkdir()
    paths = [root / name for name in ("one.txt", "two.txt", "three.txt")]
    for path in paths:
        path.write_text(path.name, encoding="utf-8")
    monkeypatch.setattr(Path, "home", lambda: home)
    window = Window(root)
    window.show()
    window.open_file(paths[0], pinned=True)
    first = window.active_tab().editor
    first.setFocus()
    app.processEvents()
    editor_size = first.document().defaultFont().pointSizeF()

    window._zoom_active_view(1)
    assert first.document().defaultFont().pointSizeF() == editor_size + 1
    window.open_file(paths[1], pinned=True)
    assert window.active_tab().editor.document().defaultFont().pointSizeF() == editor_size + 1

    tree_size = window.tree.font().pointSizeF()
    window.tree.setFocus()
    app.processEvents()
    tree_wheel = QWheelEvent(
        QPointF(10, 10), QPointF(10, 10), QPoint(), QPoint(0, 120),
        Qt.NoButton, Qt.ControlModifier, Qt.NoScrollPhase, False,
    )
    app.sendEvent(window.tree.viewport(), tree_wheel)
    assert window.tree.font().pointSizeF() == tree_size + 1
    assert window.editor_zoom_steps == 1
    assert window.folder_zoom_steps == 1
    window.close()

    restored = Window(root)
    assert restored.editor_zoom_steps == 1
    assert restored.folder_zoom_steps == 1
    assert restored.tree.font().pointSizeF() == tree_size + 1
    restored.open_file(paths[2], pinned=True)
    assert restored.active_tab().editor.document().defaultFont().pointSizeF() == editor_size + 1
    restored.close()


def test_command_palette_uses_ctrl_shift_p_and_all_menu_actions(
        tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    window = Window(tmp_path)
    window.show()
    window.activateWindow()
    window.tree.setFocus()
    app.processEvents()

    QTest.keyClick(window.tree, Qt.Key_P, Qt.ControlModifier | Qt.ShiftModifier)
    app.processEvents()

    assert window.command_palette.isVisible()
    labels = {
        str(action.property("commandLabel"))
        for action in window.command_palette.entries
    }
    assert "File / Add Bookmark to StillPoint" in labels
    assert "View / Zoom In" in labels
    assert "View / Columns / Size" in labels
    assert "Go / Quick Open" in labels
    assert "Go / Reveal in Folder" in labels
    assert "Go / Filter From Here" in labels
    assert len(window.command_palette.entries) == len(window._collect_command_actions())

    hidden = window.hidden_action.isChecked()
    window.command_palette.actionTriggered.emit(window.hidden_action)
    assert window.hidden_action.isChecked() is not hidden
    window.close()


def test_command_palette_reveals_the_active_tab_in_folder(
        tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    nested = tmp_path / "nested"
    nested.mkdir()
    first_path = tmp_path / "first.txt"
    active_path = nested / "active.txt"
    first_path.write_text("First\n", encoding="utf-8")
    active_path.write_text("Active\n", encoding="utf-8")
    window = Window(tmp_path)
    window.show()
    window.open_file(first_path, pinned=True)
    window.open_file(active_path, pinned=True)
    app.processEvents()

    assert window.active_tab().path == active_path
    assert window.reveal_active_tab_action.isEnabled()
    window.command_palette.actionTriggered.emit(window.reveal_active_tab_action)
    app.processEvents()

    current = window.tree.currentIndex()
    assert Path(window.model.filePath(current)) == active_path
    assert window.tree.isExpanded(window.model.index(str(nested)))

    for tab in window.all_tabs():
        if tab.editor:
            tab.editor.document().setModified(False)
    window.close()


def test_filter_from_here_uses_selected_folder_or_file_parent(
        tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    folder = tmp_path / "nested"
    folder.mkdir()
    path = folder / "note.txt"
    path.write_text("note", encoding="utf-8")
    window = Window(tmp_path)
    window.tree.setCurrentIndex(window.model.index(str(path)))

    window.filter_from_here()

    assert window.scope == folder
    assert Path(window.model.filePath(window.tree.rootIndex())) == folder
    window.close()


def test_filtered_escape_folds_scope_then_clears_filter(tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    scope = tmp_path / "scope"
    nested = scope / "nested"
    nested.mkdir(parents=True)
    window = Window(tmp_path)
    try:
        window.show()
        window.apply_filter(scope)
        nested_index = window.model.index(str(nested))
        window.tree.expand(nested_index)
        window.tree.setCurrentIndex(nested_index)
        window.tree.setFocus()

        QTest.keyClick(window.tree, Qt.Key_Escape)
        assert window.scope == scope
        assert not window.tree.isExpanded(nested_index)
        assert window.tree.currentIndex() == nested_index
        assert not window.filter_label.isHidden()

        QTest.keyClick(window.tree, Qt.Key_Escape)
        assert window.scope == scope
        assert not window.tree.currentIndex().isValid()
        assert not window.filter_label.isHidden()

        QTest.keyClick(window.tree, Qt.Key_Escape)
        assert window.scope == tmp_path
        assert not window.clear_filter_action.isEnabled()
        assert window.filter_label.isHidden()
    finally:
        window.close()


def test_tree_escape_collapses_and_selects_one_parent_per_press(
        tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    parent = tmp_path / "parent"
    child = parent / "child"
    grandchild = child / "grandchild"
    grandchild.mkdir(parents=True)
    window = Window(tmp_path)
    try:
        window.show()
        parent_index = window.model.index(str(parent))
        child_index = window.model.index(str(child))
        grandchild_index = window.model.index(str(grandchild))
        window.tree.expand(parent_index)
        window.tree.expand(child_index)
        window.tree.setCurrentIndex(grandchild_index)
        window.tree.setFocus()

        QTest.keyClick(window.tree, Qt.Key_Escape)
        assert window.tree.currentIndex() == child_index
        assert not window.tree.isExpanded(child_index)
        assert window.tree.isExpanded(parent_index)

        QTest.keyClick(window.tree, Qt.Key_Escape)
        assert window.tree.currentIndex() == parent_index
        assert not window.tree.isExpanded(parent_index)
    finally:
        window.close()


def test_tree_defaults_to_folders_first_and_preserves_explicit_sort(tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    (tmp_path / "z-folder").mkdir()
    (tmp_path / "a-folder").mkdir()
    (tmp_path / "b-file.txt").write_text("b", encoding="utf-8")
    (tmp_path / "c-file.txt").write_text("c", encoding="utf-8")
    window = Window(tmp_path)
    try:
        root_index = window.tree.rootIndex()
        QTest.qWait(120)
        app.processEvents()
        children = [window.model.index(row, 0, root_index)
                    for row in range(window.model.rowCount(root_index))]
        assert [window.model.isDir(index) for index in children] == [True, True, False, False]
        window.tree.sortByColumn(0, Qt.DescendingOrder)
        assert window.tree.header().sortIndicatorOrder() == Qt.DescendingOrder
    finally:
        window.close()


def test_add_bookmark_to_stillpoint_saves_folder_root(
        tmp_path, monkeypatch, app):
    from sp.app import config
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("SP_FOLDER_NAVIGATOR_STILLPOINT_VAULT", str(tmp_path / "vault"))
    saved = []
    resets = []
    monkeypatch.setattr(config, "push_active_vault_context", lambda vault: ("token", vault))
    monkeypatch.setattr(config, "reset_active_vault_context", resets.append)
    monkeypatch.setattr(config, "load_folder_bookmarks", lambda: ["/existing"])
    monkeypatch.setattr(config, "save_folder_bookmarks", lambda paths: saved.append(list(paths)))
    window = Window(tmp_path)

    window._bookmark_in_stillpoint()

    assert saved == [["/existing", str(tmp_path.resolve())]]
    assert resets == [("token", str(tmp_path / "vault"))]
    window.close()


def test_picker_shares_live_model_and_filter(tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Picker, Window
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    folder = tmp_path / "nested"
    folder.mkdir()
    (folder / "test.txt").write_text("test")
    window = Window(tmp_path)
    window.apply_filter(folder)
    picker = Picker(window)
    assert picker.tree.model() is window.tree.model()
    assert Path(window.model.filePath(picker.tree.rootIndex())) == folder
    picker.close()
    window.close()


def test_quick_open_enter_focuses_opened_editor(tmp_path, monkeypatch, app):
    import time
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Picker, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    path = tmp_path / "target.txt"
    path.write_text("target", encoding="utf-8")
    window = Window(tmp_path)
    window.show()
    window.catalog_db.upsert_paths([path])
    window.tree.setFocus()
    picker = Picker(window, quick=True)
    picker.show()
    picker.query.setText("target")
    deadline = time.monotonic() + 2
    while picker.list.count() < 1 and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.01)
    assert picker.list.count() >= 1

    QTest.keyClick(picker.query, Qt.Key_Return)
    deadline = time.monotonic() + 2
    while (
        (window.active_tab() is None or not window.active_tab().editor.hasFocus())
        and time.monotonic() < deadline
    ):
        app.processEvents()
        time.sleep(.01)

    assert window.active_tab().path == path
    assert window.active_tab().editor.hasFocus()
    window.active_tab().editor.document().setModified(False)
    window.close()


def test_quick_open_folder_target_reveals_without_filtering(tmp_path, monkeypatch, app):
    import time
    from PySide6.QtCore import Qt
    from sp.app.folder_navigator.window import Picker, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    folder = tmp_path / "human-notes"
    folder.mkdir()
    page = folder / "page.md"
    page.write_text("# Page\n", encoding="utf-8")
    window = Window(tmp_path)
    window.catalog_db.upsert_paths([page])
    picker = Picker(window, quick=True)
    picker.query.setText("human")
    deadline = time.monotonic() + 2
    folder_row = -1
    while folder_row < 0 and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.01)
        for row in range(picker.list.count()):
            if picker.list.item(row).data(Qt.UserRole + 1):
                folder_row = row
                break
    assert folder_row >= 0

    picker.list.setCurrentRow(folder_row)
    picker.accept_file()
    app.processEvents()

    assert window.scope == tmp_path
    assert Path(window.model.filePath(window.tree.rootIndex())) == tmp_path
    assert Path(window.model.filePath(window.tree.currentIndex())) == folder
    window.close()


def test_quick_open_lists_matching_folders_before_files(tmp_path, monkeypatch, app):
    import time
    from PySide6.QtCore import Qt
    from sp.app.folder_navigator.window import Picker, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    folder = tmp_path / "match-folder"
    folder.mkdir()
    child = folder / "notes.txt"
    child.write_text("notes", encoding="utf-8")
    file = tmp_path / "match-file.txt"
    file.write_text("match", encoding="utf-8")
    window = Window(tmp_path)
    try:
        window.catalog_db.upsert_paths([file, child])
        picker = Picker(window, quick=True)
        picker.query.setText("match")
        deadline = time.monotonic() + 2
        while picker.list.count() < 2 and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(.01)
        assert picker.list.count() >= 2
        assert picker.list.item(0).data(Qt.UserRole + 1)
        assert not picker.list.item(1).data(Qt.UserRole + 1)
        picker.close()
    finally:
        window.close()


def test_folder_navigator_vi_picker_keys(tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    invoked = []
    monkeypatch.setattr(Window, "bookmark_picker", lambda self: invoked.append("bookmark"))
    monkeypatch.setattr(Window, "folder_picker", lambda self: invoked.append("folder"))
    window = Window(tmp_path)
    window.tree.vi_enabled = True
    window.show()
    window.tree.setFocus()

    QTest.keyClick(window.tree, Qt.Key_F)
    QTest.keyClick(window.tree, Qt.Key_V)

    assert invoked == ["bookmark", "folder"]
    window.close()


@pytest.mark.parametrize("suffix", [".txt", ".md"])
def test_folder_navigator_editor_vi_picker_keys(tmp_path, monkeypatch, app, suffix):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    path = tmp_path / f"notes{suffix}"
    path.write_text("Notes", encoding="utf-8")
    window = Window(tmp_path)
    window.open_file(path)
    editor = window.active_tab().editor
    editor.set_vi_mode_enabled(True)
    if suffix == ".md":
        editor.set_vi_mode(True)
    invoked = []
    monkeypatch.setattr(window, "bookmark_picker", lambda: invoked.append("bookmark"))
    monkeypatch.setattr(window, "folder_picker", lambda: invoked.append("folder"))
    window.show()
    editor.setFocus()

    QTest.keyClick(editor, Qt.Key_F)
    QTest.keyClick(editor, Qt.Key_V)

    assert invoked == ["bookmark", "folder"]
    editor.document().setModified(False)
    window.close()


def test_bookmark_picker_fuzzy_selects_bookmarked_folder(tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QDialog
    from sp.app.folder_navigator.window import BookmarkPicker, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    folder = tmp_path / "project-notes"
    folder.mkdir()
    window = Window(tmp_path)
    window.toggle_bookmark(folder)
    picker = BookmarkPicker(window)
    picker.show()
    picker.query.setText("prnt")
    assert picker.list.count() == 1

    QTest.keyClick(picker.query, Qt.Key_Return)

    assert picker.result() == QDialog.Accepted
    assert picker.selected_path == folder
    window.close()


def test_bookmarks_can_be_reordered_and_persisted(tmp_path, monkeypatch, app):
    from PySide6.QtCore import QPoint
    from sp.app.folder_navigator.window import BookmarkButton, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    folders = [tmp_path / name for name in ("alpha", "beta", "gamma")]
    for folder in folders:
        folder.mkdir()
    window = Window(tmp_path)
    try:
        for folder in folders:
            window.toggle_bookmark(folder)

        assert all(
            isinstance(window.bookmark_buttons[str(folder)], BookmarkButton)
            for folder in folders
        )
        monkeypatch.setattr(window, "_bookmark_drag_insert_pos", lambda _pos: 3)
        first = str(folders[0])
        window._on_bookmark_drag_start(first)
        window._on_bookmark_drag_end(first, QPoint())

        assert window._bookmarks() == [
            str(folders[1]), str(folders[2]), str(folders[0])
        ]
        saved = json.loads(window.settings_path.read_text(encoding="utf-8"))
        assert saved[str(tmp_path.resolve())]["bookmarks"] == window._bookmarks()
    finally:
        window.close()


def test_bookmark_picker_includes_stillpoint_folder_navigator(
        tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QDialog
    from sp.app.folder_navigator.window import BookmarkPicker, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    folder = tmp_path / "another-project"
    folder.mkdir()
    window = Window(tmp_path)
    picker = BookmarkPicker(window, [str(folder)])
    picker.show()
    picker.query.setText("another")

    assert picker.list.count() == 1
    item = picker.list.item(0)
    assert not item.icon().isNull()
    assert item.data(Qt.UserRole + 1) is True
    QTest.keyClick(picker.query, Qt.Key_Return)
    assert picker.result() == QDialog.Accepted
    assert picker.selected_path == folder
    assert picker.selected_folder_navigator
    window.close()


def test_bookmark_picker_activates_selected_folder_navigator(
        tmp_path, monkeypatch, app):
    from PySide6.QtCore import QTimer
    from sp.app.folder_navigator.window import BookmarkPicker, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    folder = tmp_path / "another-project"
    folder.mkdir()
    window = Window(tmp_path)
    monkeypatch.setattr(window, "_stillpoint_folder_bookmarks", lambda: [str(folder)])
    activated = []
    monkeypatch.setattr(window, "_open_folder_breadcrumb", lambda path: activated.append(path))
    original_exec = BookmarkPicker.exec

    def choose_first(picker):
        QTimer.singleShot(0, picker.choose)
        return original_exec(picker)

    monkeypatch.setattr(BookmarkPicker, "exec", choose_first)
    window.bookmark_picker()

    assert activated == [folder]
    window.close()


def test_quick_open_supports_standard_vi_selection_chord(
        tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QListWidgetItem
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Picker, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    window = Window(tmp_path)
    picker = Picker(window, quick=True)
    picker.list.clear()
    for label in ("first", "second", "third"):
        picker.list.addItem(QListWidgetItem(label))
    picker.list.setCurrentRow(0)
    picker.show()
    picker.query.setFocus()

    QTest.keyClick(
        picker.query,
        Qt.Key_J,
        Qt.ControlModifier | Qt.ShiftModifier,
    )
    assert picker.list.currentRow() == 1

    picker.list.setFocus()
    QTest.keyClick(
        picker.list,
        Qt.Key_K,
        Qt.ControlModifier | Qt.ShiftModifier,
    )
    assert picker.list.currentRow() == 0
    picker.close()
    window.close()


def test_stale_tabs_omitted_and_quick_open_invalidates(tmp_path, monkeypatch, app):
    import json
    from sp.app.folder_navigator.window import Window
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    missing = tmp_path / "deleted.txt"
    settings = {str(tmp_path.resolve()): {"pinned": [str(missing)]}}
    (tmp_path / ".stillpoint_folder_navigator.json").write_text(json.dumps(settings))
    window = Window(tmp_path)
    assert window.tabs.count() == 0
    window.catalog.add(missing)
    window._refresh_disk()
    assert missing not in window.catalog
    window.close()


def test_external_drop_copies_files_and_folders_and_updates_catalog(
        tmp_path, monkeypatch, app):
    import time
    from PySide6.QtWidgets import QAbstractItemView
    from sp.app.folder_navigator.window import Window

    home = tmp_path / "home"
    root = tmp_path / "root"
    source_area = tmp_path / "outside"
    home.mkdir()
    root.mkdir()
    source_area.mkdir()
    source_file = source_area / "loose.txt"
    source_file.write_text("loose", encoding="utf-8")
    source_folder = source_area / "bundle"
    source_folder.mkdir()
    nested_file = source_folder / "nested.md"
    nested_file.write_text("# Nested\n", encoding="utf-8")
    monkeypatch.setattr(Path, "home", lambda: home)
    window = Window(root)

    assert window.tree.acceptDrops()
    assert window.tree.dragDropMode() == QAbstractItemView.DragDrop
    assert window.tree.dragEnabled()
    window._copy_dropped_paths([source_file, source_folder], root)

    deadline = time.monotonic() + 5
    copied_file = root / source_file.name
    copied_nested = root / source_folder.name / nested_file.name
    while time.monotonic() < deadline:
        app.processEvents()
        if copied_file.exists() and copied_nested.exists() and window.catalog_db \
                and copied_nested in window.catalog_db.candidates(
                    "nested", root, include_excluded=True
                ):
            break
        time.sleep(.01)

    assert copied_file.read_text(encoding="utf-8") == "loose"
    assert copied_nested.read_text(encoding="utf-8") == "# Nested\n"
    assert source_file.exists()
    assert nested_file.exists()
    assert copied_file in window.catalog_db.candidates(
        "loose", root, include_excluded=True
    )
    assert copied_nested in window.catalog_db.candidates(
        "nested", root, include_excluded=True
    )
    window.close()


def test_external_drop_does_not_overwrite_existing_file(
        tmp_path, monkeypatch, app):
    import time
    from sp.app.folder_navigator.window import Window

    home = tmp_path / "home"
    root = tmp_path / "root"
    source_area = tmp_path / "outside"
    home.mkdir()
    root.mkdir()
    source_area.mkdir()
    existing = root / "same.txt"
    existing.write_text("keep", encoding="utf-8")
    source = source_area / "same.txt"
    source.write_text("replace", encoding="utf-8")
    monkeypatch.setattr(Path, "home", lambda: home)
    window = Window(root)

    window._copy_dropped_paths([source], root)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and "already exists" not in window.statusBar().currentMessage():
        app.processEvents()
        time.sleep(.01)

    assert existing.read_text(encoding="utf-8") == "keep"
    assert "already exists" in window.statusBar().currentMessage()
    window.close()


def test_tree_drag_out_publishes_native_file_urls(tmp_path):
    import json
    from sp.app.folder_navigator.window import NavigatorTree

    file_path = tmp_path / "report with spaces Ω.txt"
    folder_path = tmp_path / "reference folder"
    file_path.write_text("report", encoding="utf-8")
    folder_path.mkdir()

    mime = NavigatorTree._drag_mime_data([file_path, folder_path])

    assert mime.hasUrls()
    assert mime.hasFormat("text/uri-list")
    assert [Path(url.toLocalFile()) for url in mime.urls()] == [
        file_path.absolute(),
        folder_path.absolute(),
    ]
    assert json.loads(bytes(mime.data(NavigatorTree.INTERNAL_PATHS_MIME))) == [
        str(file_path),
        str(folder_path),
    ]


def test_tree_drag_edge_scrolling_and_cleanup(tmp_path, monkeypatch, app):
    from PySide6.QtCore import QPoint
    from sp.app.folder_navigator.window import NavigatorTree

    tree = NavigatorTree()
    tree.resize(300, 240)
    tree.show()
    app.processEvents()
    monkeypatch.setattr(tree, "_drop_directory", lambda point: tmp_path)
    bar = tree.verticalScrollBar()
    bar.setRange(0, 100)
    bar.setSingleStep(2)
    bar.setValue(50)
    tree._drag_position = QPoint(20, 1)
    tree._scroll_during_drag()
    assert bar.value() == 48
    tree._drag_position = QPoint(20, tree.viewport().height() - 1)
    tree._scroll_during_drag()
    assert bar.value() == 50
    tree._drag_position = QPoint(20, tree.viewport().height() // 2)
    tree._scroll_during_drag()
    assert bar.value() == 50
    tree._drag_scroll_timer.start()
    tree._clear_drag_feedback()
    assert not tree._drag_scroll_timer.isActive()
    assert tree._drag_target is None
    assert tree._drag_position is None
    tree.close()


def test_tree_drag_out_defaults_to_copy_but_keeps_internal_move(
        tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    import sp.app.folder_navigator.window as module

    source = tmp_path / "source.txt"
    source.write_text("source", encoding="utf-8")
    tree = module.NavigatorTree()
    monkeypatch.setattr(tree, "_selected_drag_paths", lambda: [source])
    captured = {}

    class FakeDrag:
        def __init__(self, parent):
            captured["parent"] = parent

        def setMimeData(self, mime):
            captured["mime"] = mime

        def setPixmap(self, pixmap):
            captured["pixmap"] = pixmap

        def setHotSpot(self, point):
            captured["hotspot"] = point

        def exec(self, actions, default_action):
            captured["actions"] = actions
            captured["default"] = default_action

    monkeypatch.setattr(module, "QDrag", FakeDrag)

    tree.startDrag(Qt.CopyAction | Qt.MoveAction)

    assert captured["parent"] is tree
    assert not captured["pixmap"].isNull()
    assert captured["mime"].urls()[0].toLocalFile() == str(source.absolute())
    assert captured["actions"] & Qt.CopyAction
    assert captured["actions"] & Qt.MoveAction
    assert captured["default"] == Qt.CopyAction
    tree.close()


def test_internal_drop_moves_selected_files_and_folder_and_updates_open_tabs(
        tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window

    home = tmp_path / "home"
    root = tmp_path / "root"
    destination = root / "destination"
    folder = root / "bundle"
    home.mkdir()
    destination.mkdir(parents=True)
    folder.mkdir()
    first = root / "first.txt"
    second = root / "second.txt"
    nested = folder / "nested.md"
    first.write_text("first", encoding="utf-8")
    second.write_text("second", encoding="utf-8")
    nested.write_text("# Nested\n", encoding="utf-8")
    monkeypatch.setattr(Path, "home", lambda: home)
    window = Window(root)
    window.open_file(first, pinned=True)
    window.open_file(nested, pinned=True)
    window.toggle_bookmark(folder)
    window.catalog_db.upsert_paths([first, second, nested])

    window._move_dropped_paths([first, second, folder, nested], destination)

    moved_first = destination / first.name
    moved_second = destination / second.name
    moved_folder = destination / folder.name
    moved_nested = moved_folder / nested.name
    assert moved_first.read_text(encoding="utf-8") == "first"
    assert moved_second.read_text(encoding="utf-8") == "second"
    assert moved_nested.read_text(encoding="utf-8") == "# Nested\n"
    assert not first.exists() and not second.exists() and not folder.exists()
    assert {tab.path for tab in window.all_tabs()} == {moved_first, moved_nested}
    assert window.active_tab().path == moved_nested
    assert str(moved_folder) in window._bookmarks()
    assert moved_first in window.catalog_db.candidates("first", root)
    assert moved_nested in window.catalog_db.candidates("nested", root)
    assert nested not in window.catalog_db.candidates("nested", root)
    window.close()


def test_internal_drop_rejects_collisions_descendants_and_dirty_tabs(
        tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window

    home = tmp_path / "home"
    root = tmp_path / "root"
    destination = root / "destination"
    folder = root / "bundle"
    home.mkdir()
    destination.mkdir(parents=True)
    folder.mkdir()
    child = folder / "child"
    child.mkdir()
    first = root / "first.txt"
    second = root / "second.txt"
    first.write_text("first", encoding="utf-8")
    second.write_text("second", encoding="utf-8")
    (destination / first.name).write_text("keep", encoding="utf-8")
    monkeypatch.setattr(Path, "home", lambda: home)
    window = Window(root)

    window._move_dropped_paths([first, second], destination)
    assert first.exists() and second.exists()
    assert (destination / first.name).read_text(encoding="utf-8") == "keep"
    window._move_dropped_paths([folder], child)
    assert folder.exists() and child.exists()

    window.open_file(second, pinned=True)
    window.active_tab().editor.insertPlainText("unsaved")
    window._move_dropped_paths([second], destination)
    assert second.exists() and not (destination / second.name).exists()
    window.active_tab().editor.document().setModified(False)
    window.close()


def test_tree_internal_drop_routes_selected_rows_as_move(tmp_path, monkeypatch, app):
    import json
    from PySide6.QtCore import QItemSelectionModel, QMimeData, QPointF, Qt
    from sp.app.folder_navigator.window import Window

    home = tmp_path / "home"
    root = tmp_path / "root"
    target = root / "target"
    home.mkdir()
    target.mkdir(parents=True)
    files = [root / "one.txt", root / "two.txt"]
    for path in files:
        path.write_text(path.stem, encoding="utf-8")
    monkeypatch.setattr(Path, "home", lambda: home)
    window = Window(root)
    window.show()
    app.processEvents()
    selection = window.tree.selectionModel()
    selection.clearSelection()
    for path in files:
        selection.select(
            window.model.index(str(path)),
            QItemSelectionModel.Select | QItemSelectionModel.Rows,
        )
    assert set(window.tree._selected_drag_paths()) == set(files)

    mime = QMimeData()
    mime.setData(
        window.tree.INTERNAL_PATHS_MIME,
        json.dumps([str(path) for path in window.tree._selected_drag_paths()]).encode(),
    )
    monkeypatch.setattr(window.tree, "_drop_directory", lambda point: target)

    class Drop:
        action = None
        accepted = False

        def source(self):
            return window.tree

        def mimeData(self):
            return mime

        def position(self):
            return QPointF(0, 0)

        def setDropAction(self, action):
            self.action = action

        def accept(self):
            self.accepted = True

    event = Drop()
    window.tree.dropEvent(event)
    assert event.accepted and event.action == Qt.MoveAction
    assert all((target / path.name).exists() and not path.exists() for path in files)
    window.close()


def test_search_limit_and_cancel(tmp_path, monkeypatch, app):
    import time
    from PySide6.QtCore import Qt
    import sp.app.folder_navigator.window as module
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(module, "MAX_RESULTS", 3)
    for index in range(8):
        (tmp_path / f"hit-{index}.txt").write_text("hit\n")
    window = module.Window(tmp_path)
    window.search_input.setText("hit")
    window.run_search()
    deadline = time.monotonic() + 3
    while "Complete" not in window.search_progress.text() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.01)
    assert sum(bool(window.search_results.item(i).data(Qt.UserRole))
               for i in range(window.search_results.count())) == 3
    assert "limit 3 reached" in window.search_progress.text()
    window.search_input.setText("other")
    window.run_search()
    window.search_cancel.set()
    deadline = time.monotonic() + 3
    while "Canceled" not in window.search_progress.text() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.01)
    assert "Canceled" in window.search_progress.text()
    window.close()


def test_ripgrep_search_prunes_generated_trees_and_honors_ignore_toggle(
        tmp_path, monkeypatch, app):
    import re
    import shutil
    import threading
    from sp.app.folder_navigator.window import Window

    rg = shutil.which("rg")
    if not rg:
        pytest.skip("ripgrep is not installed")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    (tmp_path / ".git").mkdir()
    (tmp_path / ".gitignore").write_text("ignored.txt\n")
    visible = tmp_path / "visible.txt"
    visible.write_text("needle")
    ignored = tmp_path / "ignored.txt"
    ignored.write_text("needle")
    generated = tmp_path / "node_modules"
    generated.mkdir()
    (generated / "dependency.txt").write_text("needle")
    window = Window(tmp_path)

    default = window._ripgrep_search(
        rg, tmp_path, "needle", re.compile("needle", re.IGNORECASE),
        case=False, whole=False, regex=False, include_ignored=False,
        canceled=threading.Event(),
    )
    included = window._ripgrep_search(
        rg, tmp_path, "needle", re.compile("needle", re.IGNORECASE),
        case=False, whole=False, regex=False, include_ignored=True,
        canceled=threading.Event(),
    )

    assert {record[0] for record in default} == {visible}
    assert {record[0] for record in included} == {visible, ignored}
    window.close()


def test_regex_filename_search_runs_in_bounded_ripgrep_process(
        tmp_path, monkeypatch, app):
    import shutil
    import threading
    from sp.app.folder_navigator.window import Window

    rg = shutil.which("rg")
    if not rg:
        pytest.skip("ripgrep is not installed")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    matching = tmp_path / "report-12.md"
    matching.write_text("", encoding="utf-8")
    (tmp_path / "report-final.md").write_text("", encoding="utf-8")
    window = Window(tmp_path)

    records = window._ripgrep_search(
        rg, tmp_path, r"^report-[0-9]+\.md$", None,
        case=True, whole=False, regex=True, include_ignored=True,
        canceled=threading.Event(),
    )

    assert records == [(matching, None, "Filename match")]
    window.close()


def test_regex_search_refuses_unsafe_python_fallback(
        tmp_path, monkeypatch, app):
    import sp.app.folder_navigator.window as module

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(module.shutil, "which", lambda _name: None)
    window = module.Window(tmp_path)
    window.search_input.setText("(a+)+$")
    window.search_regex.setChecked(True)

    window.run_search()

    assert "requires ripgrep" in window.search_progress.text()
    window.close()


def test_ripgrep_executable_prefers_pyinstaller_bundle(tmp_path, monkeypatch):
    import sp.app.folder_navigator.window as module

    executable = "rg.exe" if sys.platform == "win32" else "rg"
    bundled = tmp_path / executable
    bundled.write_bytes(b"bundled")
    monkeypatch.setattr(module.sys, "_MEIPASS", str(tmp_path), raising=False)
    monkeypatch.setattr(module.shutil, "which", lambda _name: "/path/rg")

    assert module._ripgrep_executable() == str(bundled)


def test_ripgrep_executable_uses_path_outside_bundle(monkeypatch):
    import sp.app.folder_navigator.window as module

    monkeypatch.delattr(module.sys, "_MEIPASS", raising=False)
    monkeypatch.setattr(module.shutil, "which", lambda _name: "/path/rg")

    assert module._ripgrep_executable() == "/path/rg"


def test_closing_navigator_suppresses_late_worker_qt_signals(
        tmp_path, monkeypatch, app):
    import threading
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    window = Window(tmp_path)
    started = threading.Event()
    release = threading.Event()
    emitted = []

    def job():
        started.set()
        release.wait(2)
        emitted.append(window._emit_bridge_result(("late-result",)))

    future = window._submit_preview_job(job)
    assert started.wait(1)
    window.close()
    release.set()
    future.result(timeout=2)

    assert window._closing_event.is_set()
    assert emitted == [False]


def test_corrupt_structured_settings_fall_back_safely(tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    settings_path = tmp_path / ".stillpoint_folder_navigator.json"
    settings_path.write_text(json.dumps({
        str(tmp_path): {
            "splitter": "not-a-size-list",
            "rail": {"bad": "value"},
            "rail_width": [],
            "chat_width": {},
            "geometry": [],
            "selected": {},
            "pinned": [None, {}],
            "expanded": "not-a-list",
            "bookmarks": {},
        },
    }), encoding="utf-8")

    window = Window(tmp_path)

    assert window.state["splitter"] == [300, 800]
    assert window.rail.currentIndex() == 0
    assert window._bookmarks() == []
    window.state["expanded"] = "broken"
    window._remember_expansion(window.model.index(str(tmp_path)), True)
    assert isinstance(window.state["expanded"], list)
    window.close()


def test_persist_failure_does_not_break_window_shutdown(tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    window = Window(tmp_path)
    window.settings_path = tmp_path / "missing-parent" / "settings.json"

    window._persist()
    window.close()

    assert not window.settings_path.with_suffix(".tmp").exists()


def test_image_preview_and_outside_bookmark(tmp_path, monkeypatch, app):
    import time
    from PySide6.QtGui import QImage
    from sp.app.folder_navigator.window import ImageView, Window
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / "root"
    root.mkdir()
    image = QImage(12, 18, QImage.Format_ARGB32)
    image.fill(0xff223344)
    assert image.save(str(root / "test.png"))
    window = Window(root)
    window.open_file(root / "test.png")
    deadline = time.monotonic() + 2
    while not window.active_tab().findChild(ImageView) and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.01)
    assert window.active_tab().findChild(ImageView)
    window.toggle_bookmark(tmp_path)
    assert not window._bookmarks()
    window.close()


def test_markdown_tabs_use_stillpoint_editor_and_heading_picker(tmp_path, monkeypatch, app):
    from PySide6.QtGui import QColor, QTextFormat
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Window
    from sp.app.ui.markdown_editor import MarkdownEditor

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    page = tmp_path / "notes.md"
    page.write_text("# First\n\ntext\n\n## Second\n", encoding="utf-8")
    window = Window(tmp_path)
    window.open_file(page)
    tab = window.active_tab()
    assert isinstance(tab.editor, MarkdownEditor)
    assert tab.text_for_save().startswith("# First")
    window._reveal_editor_line(tab, 5)
    assert tab.editor.textCursor().blockNumber() == 4
    flashes = [selection for selection in tab.editor.extraSelections()
               if selection.format.property(QTextFormat.UserProperty) == 9991]
    assert len(flashes) == 1
    assert flashes[0].format.background().color() == QColor(window._folder_identity_accent)
    QTest.qWait(260)
    assert not any(selection.format.property(QTextFormat.UserProperty) == 9991
                   for selection in tab.editor.extraSelections())
    tab.editor.document().setModified(False)
    window.close()


def test_heading_picker_supports_platform_vi_navigation_chord(app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import HeadingPicker

    picker = HeadingPicker([
        (1, "First", 1),
        (2, "Second", 5),
        (2, "Third", 9),
    ])
    picker.show()
    picker.query.setFocus()
    assert picker.results.currentRow() == 0

    QTest.keyClick(picker.query, Qt.Key_Down)
    assert picker.results.currentRow() == 1
    assert picker.query.hasFocus()
    QTest.keyClick(picker.query, Qt.Key_Up)
    assert picker.results.currentRow() == 0
    assert picker.query.hasFocus()

    QTest.keyClick(picker.query, Qt.Key_J, Qt.ControlModifier | Qt.ShiftModifier)
    assert picker.results.currentRow() == 1
    QTest.keyClick(picker.query, Qt.Key_K, Qt.ControlModifier | Qt.ShiftModifier)
    assert picker.results.currentRow() == 0

    picker.results.setFocus()
    QTest.keyClick(picker.results, Qt.Key_J, Qt.ControlModifier | Qt.ShiftModifier)
    assert picker.results.currentRow() == 1
    picker.reject()


def test_heading_picker_t_shortcut_focuses_filter_and_accepts_navigation(
        tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtTest import QTest
    import sp.app.folder_navigator.editors as editors
    from sp.app.folder_navigator.window import HeadingPicker, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(editors.config, "load_vi_mode_enabled", lambda: True)
    page = tmp_path / "notes.md"
    page.write_text("# First\n\ntext\n\n## Second\n", encoding="utf-8")
    window = Window(tmp_path)
    window.show()
    window.open_file(page)
    editor = window.active_tab().editor
    editor.setFocus()
    observed = {}

    def operate_picker():
        picker = next(
            widget for widget in app.topLevelWidgets()
            if isinstance(widget, HeadingPicker) and widget.isVisible()
        )
        observed["query_focus"] = picker.query.hasFocus()
        QTest.keyClicks(picker.query, "sec")
        observed["filtered_count"] = picker.results.count()
        QTest.keyClick(picker.query, Qt.Key_J, Qt.ControlModifier | Qt.ShiftModifier)
        observed["selected_row"] = picker.results.currentRow()
        QTest.keyClick(picker.query, Qt.Key_Return)

    QTimer.singleShot(20, operate_picker)
    QTest.keyClick(editor, Qt.Key_T)

    assert observed == {
        "query_focus": True,
        "filtered_count": 1,
        "selected_row": 0,
    }
    assert editor.textCursor().blockNumber() == 4
    editor.document().setModified(False)
    window.close()


def test_source_tabs_use_pygments_and_global_vi_setting(tmp_path, monkeypatch, app):
    import sp.app.folder_navigator.editors as editors
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(editors.config, "load_vi_mode_enabled", lambda: True)
    source = tmp_path / "sample.py"
    source.write_text("def answer():\n    return 42\n", encoding="utf-8")
    window = Window(tmp_path)
    window.open_file(source)
    editor = window.active_tab().editor
    assert isinstance(editor, editors.SourceEditor)
    assert editor.syntax_highlighter.lexer.name == "Python"
    assert editor._vi_feature_enabled is True
    editor.document().setModified(False)
    window.close()


def test_pygments_highlighter_reuses_token_formats(app):
    from pygments.token import Token
    from sp.app.folder_navigator.editors import SourceEditor

    editor = SourceEditor("sample.py")
    first = editor.syntax_highlighter._format_for_token(Token.Keyword)
    second = editor.syntax_highlighter._format_for_token(Token.Keyword)

    assert first is second
    assert len(editor.syntax_highlighter._formats) == 1
    editor.close()


def test_text_editor_status_rail_tracks_cursor_selection_and_file_format(
        tmp_path, monkeypatch, app):
    from PySide6.QtGui import QTextCursor
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    source = tmp_path / "sample.py"
    source.write_bytes(b"one\r\ntwo")
    window = Window(tmp_path)
    window.open_file(source)
    tab = window.active_tab()

    assert tab.cursor_status.text() == "Ln 1, Col 1  ·  2 lines"
    assert tab.file_status.text() == "Python  ·  UTF-8  ·  CRLF  ·  Editable"

    cursor = tab.editor.textCursor()
    cursor.movePosition(QTextCursor.MoveOperation.Down)
    cursor.movePosition(QTextCursor.MoveOperation.Right)
    cursor.movePosition(
        QTextCursor.MoveOperation.Right,
        QTextCursor.MoveMode.KeepAnchor,
        2,
    )
    tab.editor.setTextCursor(cursor)

    assert tab.cursor_status.text() == "Ln 2, Col 4  ·  2 selected  ·  2 lines"
    tab.editor.document().setModified(False)
    window.close()


def test_markdown_editor_status_rail_shows_heading_at_cursor(tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    source = tmp_path / "page.md"
    source.write_text("## Title\n\nOrdinary text\n")
    window = Window(tmp_path)
    window.open_file(source)
    tab = window.active_tab()
    assert "(Heading 2 - ##)" in tab.cursor_status.text()
    cursor = tab.editor.document().find("Ordinary")
    tab.editor.setTextCursor(cursor)
    assert "Heading" not in tab.cursor_status.text()
    tab.editor.document().setModified(False)
    window.close()


def test_search_result_click_reveals_line_in_existing_tab(tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QListWidgetItem
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    source = tmp_path / "sample.txt"
    source.write_text("one\ntwo\nthree\n", encoding="utf-8")
    window = Window(tmp_path)
    window.open_file(source)
    item = QListWidgetItem("Line 3: three")
    item.setData(Qt.UserRole, (source, 3))
    window._open_search_item(item)
    assert window.active_tab().editor.textCursor().blockNumber() == 2
    assert window.active_tab().editor.extraSelections()
    window.active_tab().editor.document().setModified(False)
    window.close()


def test_filter_chicklet_and_remove_action_stay_in_sync(tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window
    from sp.app.ui.theme import theme_value

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    nested = tmp_path / "nested"
    nested.mkdir()
    window = Window(tmp_path)
    assert window.filter_label.isHidden()
    window.apply_filter(nested)
    assert window.filter_label.parentWidget() is window.statusBar()
    assert not window.filter_label.isHidden()
    assert window.filter_label.text() == "Filtered"
    assert str(nested) in window.filter_label.toolTip()
    assert str(theme_value("main_window.filter_badge.bg", "#c62828")) in window.filter_label.styleSheet()
    assert window.folder_panel_header.detail_label.text() == nested.name
    assert str(theme_value("main_window.filter_badge.bg", "#c62828")) in (
        window.folder_panel_header.detail_label.styleSheet()
    )
    assert window.clear_filter_action.isEnabled()
    window.clear_filter_action.trigger()
    assert window.scope == window.root
    assert window.folder_panel_header.detail_label.text() == window.root.name
    assert window.folder_panel_header.detail_label.styleSheet() == ""
    assert window.filter_label.isHidden()
    assert not window.clear_filter_action.isEnabled()
    window.apply_filter(nested)
    window.filter_label.click()
    assert window.scope == window.root
    assert window.filter_label.isHidden()
    assert not window.clear_filter_action.isEnabled()
    window.close()


def test_folder_filter_is_restored_for_vault(tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    nested = tmp_path / "nested"
    nested.mkdir()
    first = Window(tmp_path)
    first.apply_filter(nested)
    first.close()

    restored = Window(tmp_path)
    try:
        assert restored.scope == nested
        assert Path(restored.model.filePath(restored.tree.rootIndex())) == nested
        assert not restored.filter_label.isHidden()
    finally:
        restored.close()


def test_restored_active_tab_is_revealed_in_folder_tree(tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    nested = tmp_path / "one" / "two"
    nested.mkdir(parents=True)
    target = nested / "active.md"
    target.write_text("# Active\n", encoding="utf-8")
    first = Window(tmp_path)
    # Ordinary preview tabs (not only pinned tabs) are remembered.
    first.open_file(target)
    first.close()

    restored = Window(tmp_path)
    try:
        restored.show()
        for _ in range(20):
            app.processEvents()
            restored._focus_folder_tree_on_launch(str(nested))
            if Path(restored.model.filePath(restored.tree.currentIndex())) == target:
                break
        assert restored.active_tab().path == target
        assert Path(restored.model.filePath(restored.tree.currentIndex())) == target
        assert restored.tree.isExpanded(restored.model.index(str(nested)))
        app.processEvents()
        assert restored.tree.viewport().rect().intersects(
            restored.tree.visualRect(restored.tree.currentIndex())
        )
    finally:
        restored.close()


def test_folder_tree_is_horizontally_left_aligned_at_startup(tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    (tmp_path / "a-file-with-a-long-name.txt").write_text("x", encoding="utf-8")
    window = Window(tmp_path)
    try:
        window.resize(420, 500)
        window.show()
        window.tree.setColumnWidth(0, 900)
        app.processEvents()
        scrollbar = window.tree.horizontalScrollBar()
        scrollbar.setValue(scrollbar.maximum())
        assert scrollbar.value() > 0

        window._left_align_folder_tree_on_launch(3)

        assert scrollbar.value() == 0
        assert window._startup_left_align_pending is False
    finally:
        window.close()


def test_empty_folders_do_not_report_expandable_children(tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    empty = tmp_path / "empty"
    populated = tmp_path / "populated"
    empty.mkdir()
    populated.mkdir()
    (populated / "child.txt").write_text("child", encoding="utf-8")
    window = Window(tmp_path)
    try:
        empty_index = window.model.index(str(empty))
        populated_index = window.model.index(str(populated))

        assert window.model.hasChildren(empty_index) is False
        assert window.model.hasChildren(populated_index) is True
    finally:
        window.close()


def test_image_preview_honors_orientation_and_fits(tmp_path, monkeypatch, app):
    import time
    from PIL import Image
    from sp.app.folder_navigator.window import ImageView, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / "root"
    root.mkdir()
    image_path = root / "rotated.jpg"
    image = Image.new("RGB", (2000, 1000), "navy")
    exif = Image.Exif()
    exif[274] = 6
    image.save(image_path, exif=exif)
    window = Window(root)
    window.show()
    window.open_file(image_path)
    deadline = time.monotonic() + 3
    view = None
    while view is None and time.monotonic() < deadline:
        app.processEvents()
        view = window.active_tab().findChild(ImageView)
    assert view is not None
    app.processEvents()
    assert (view.original.width(), view.original.height()) == (1000, 2000)
    assert view.zoom < 1.0
    initial_zoom = view.zoom
    window.tabs.setFocus()
    app.processEvents()
    window._zoom_active_view(1)
    assert view.zoom > initial_zoom
    window._zoom_active_view(-1)
    assert view.zoom == pytest.approx(initial_zoom)
    window.close()


def test_pdf_preview_refreshes_after_disk_change(tmp_path, monkeypatch, app):
    from PySide6.QtWidgets import QWidget
    from sp.app.folder_navigator import window as module
    from sp.app.folder_navigator.core import fingerprint

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    path = tmp_path / "sample.pdf"
    path.write_bytes(b"original PDF")
    previews = []

    def preview(source, **kwargs):
        previews.append(Path(source).read_bytes())
        return QWidget()

    monkeypatch.setattr(module, "pdf_view", preview)
    window = module.Window(tmp_path)
    window.open_file(path, pinned=True)
    tab = window.active_tab()
    original_view = tab.viewer
    window._refresh_disk()
    assert previews == [b"original PDF"]
    assert tab.viewer is original_view

    replacement = tmp_path / "replacement.pdf"
    replacement.write_bytes(b"updated PDF content")
    replacement.replace(path)
    window._refresh_disk()
    assert previews == [b"original PDF", b"updated PDF content"]
    assert tab.viewer is not original_view
    assert tab.preview_signature == fingerprint(path)
    window._refresh_disk()
    assert len(previews) == 2
    window.close()


def test_pdf_preview_uses_shared_zoom_commands(tmp_path, monkeypatch, app):
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QNativeGestureEvent, QPainter, QPdfWriter, QPointingDevice, QWheelEvent
    from PySide6.QtPdfWidgets import QPdfView
    from PySide6.QtWidgets import QPushButton
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    pdf_path = tmp_path / "sample.pdf"
    writer = QPdfWriter(str(pdf_path))
    painter = QPainter(writer)
    painter.drawText(100, 100, "sample")
    painter.end()
    window = Window(tmp_path)
    window.open_file(pdf_path, pinned=True)
    viewer = window.active_tab().viewer.findChild(QPdfView)

    initial_zoom = viewer.zoomFactor()
    viewer.setZoomMode(QPdfView.ZoomMode.FitToWidth)
    window._zoom_active_view(1)
    assert viewer.zoomMode() == QPdfView.ZoomMode.Custom
    assert viewer.zoomFactor() > initial_zoom
    window._zoom_active_view(-1)
    assert viewer.zoomFactor() == pytest.approx(initial_zoom)

    controls = window.active_tab().viewer.findChildren(QPushButton)
    fit_page = next(button for button in controls if button.text() == "Fit Page")
    zoom_in = next(button for button in controls if button.text() == "Zoom In")
    fit_page.click()
    assert viewer.zoomMode() == QPdfView.ZoomMode.FitInView
    zoom_in.click()
    assert viewer.zoomMode() == QPdfView.ZoomMode.Custom

    for modifier in (Qt.ControlModifier, Qt.MetaModifier):
        before = viewer.zoomFactor()
        event = QWheelEvent(
            QPointF(10, 10), QPointF(10, 10), QPoint(), QPoint(0, 120),
            Qt.NoButton, modifier, Qt.ScrollUpdate, False,
        )
        app.sendEvent(viewer.viewport(), event)
        assert event.isAccepted()
        assert viewer.zoomFactor() > before

    before = viewer.zoomFactor()
    plain_wheel = QWheelEvent(
        QPointF(10, 10), QPointF(10, 10), QPoint(), QPoint(0, 120),
        Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False,
    )
    app.sendEvent(viewer.viewport(), plain_wheel)
    assert viewer.zoomFactor() == pytest.approx(before)

    before = viewer.zoomFactor()
    point = QPointF(10, 10)
    for target in (viewer.viewport(), viewer):
        pinch = QNativeGestureEvent(
            Qt.ZoomNativeGesture, QPointingDevice.primaryPointingDevice(),
            2, point, point, point, 0.1, QPointF(),
        )
        app.sendEvent(target, pinch)
        assert pinch.isAccepted()
        assert viewer.zoomFactor() > before
        before = viewer.zoomFactor()
    window.close()


@pytest.mark.parametrize("suffix", [".png", ".pdf"])
def test_tree_enter_focuses_zoomable_preview_and_keyboard_zooms(tmp_path, monkeypatch, app, suffix):
    import time
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage, QPainter, QPdfWriter
    from PySide6.QtPdfWidgets import QPdfView
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import ImageView, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    path = tmp_path / f"sample{suffix}"
    if suffix == ".png":
        image = QImage(1000, 700, QImage.Format_ARGB32)
        image.fill(Qt.white)
        assert image.save(str(path))
    else:
        writer = QPdfWriter(str(path))
        painter = QPainter(writer)
        painter.drawText(100, 100, "sample")
        painter.end()
    window = Window(tmp_path)
    window.resize(1000, 700)
    window.show()
    QTest.qWait(100)
    window.tree.vi_enabled = True
    window.reveal_tree(path)
    QTest.keyClick(window.tree, Qt.Key_Return)

    deadline = time.monotonic() + 3
    while getattr(window.active_tab(), "viewer", None) is None:
        assert time.monotonic() < deadline
        QTest.qWait(20)
    QTest.qWait(50)
    viewer = window.active_tab().viewer
    if isinstance(viewer, ImageView):
        target = viewer
        zoom = lambda: viewer.zoom
    else:
        target = viewer.findChild(QPdfView)
        zoom = target.zoomFactor
    assert target.hasFocus()
    for in_key, out_key, modifier in (
        (Qt.Key_K, Qt.Key_J, Qt.ShiftModifier),
        (Qt.Key_Up, Qt.Key_Down, Qt.ShiftModifier),
        (Qt.Key_Equal, Qt.Key_Minus, Qt.ControlModifier),
    ):
        before = zoom()
        QTest.keyClick(target, in_key, modifier)
        assert zoom() > before
        QTest.keyClick(target, out_key, modifier)
        assert zoom() == pytest.approx(before)
    QTest.keyClick(target, Qt.Key_Escape)
    assert window.tree.hasFocus()
    window.close()


def test_pdf_search_shortcuts_counts_navigation_and_query_reset(tmp_path, app):
    import time
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QPainter, QPdfWriter
    from PySide6.QtPdfWidgets import QPdfView
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import pdf_view

    pdf_path = tmp_path / "searchable.pdf"
    writer = QPdfWriter(str(pdf_path))
    painter = QPainter(writer)
    painter.drawText(100, 100, "needle alpha needle")
    painter.drawText(100, 200, "other needle token token token")
    painter.end()

    preview = pdf_view(pdf_path, vi_enabled=True)
    preview.show()
    preview.activateWindow()
    app.processEvents()
    viewer = preview.findChild(QPdfView)
    viewer.setFocus()
    app.processEvents()
    QTest.keyClick(viewer, Qt.Key_F, Qt.ControlModifier)
    assert preview.pdf_search.hasFocus()
    assert not preview.pdf_search_bar.isHidden()
    viewer.setFocus()
    QTest.keyClick(viewer, Qt.Key_Slash)
    assert preview.pdf_search.hasFocus()

    def wait_for_count(expected):
        deadline = time.monotonic() + 3
        while preview.search_model.count() != expected:
            assert time.monotonic() < deadline
            app.processEvents()
            QTest.qWait(10)

    preview.pdf_search.setText("needle")
    wait_for_count(3)
    app.processEvents()
    assert preview.pdf_search_status.text() == "1 of 3 · Start"
    assert not preview.pdf_previous_match.isEnabled()
    assert preview.pdf_next_match.isEnabled()
    assert preview.pdf_previous_match.text() == ""
    assert preview.pdf_next_match.text() == ""
    assert not preview.pdf_previous_match.icon().isNull()
    assert not preview.pdf_next_match.icon().isNull()

    # The current hit is painted in opaque orange with a dark outline, making
    # it visually distinct from Qt's pale highlights for the other hits.
    image = viewer.viewport().grab().toImage()
    result = preview.search_model.resultAtIndex(0)
    highlight_pixels = []
    for pdf_rect in result.rectangles():
        rect = viewer._viewport_rect_for_pdf_rect(0, pdf_rect).toAlignedRect()
        for y in range(max(0, rect.top()), min(image.height(), rect.bottom() + 1)):
            for x in range(max(0, rect.left()), min(image.width(), rect.right() + 1)):
                highlight_pixels.append(image.pixelColor(x, y))
    assert any(
        color.red() - color.green() > 30
        and color.green() - color.blue() > 30
        for color in highlight_pixels
    )

    preview.pdf_next_match.click()
    preview.pdf_next_match.click()
    assert viewer.currentSearchResultIndex() == 2
    assert preview.pdf_search_status.text() == "3 of 3 · End"
    assert not preview.pdf_next_match.isEnabled()

    preview.pdf_previous_match.click()
    preview.pdf_previous_match.click()
    assert viewer.currentSearchResultIndex() == 0
    assert preview.pdf_search_status.text() == "1 of 3 · Start"
    assert not preview.pdf_previous_match.isEnabled()
    preview.pdf_next_match.click()
    preview.pdf_next_match.click()

    # Even when the new query has the same number of results, it starts from
    # the first new match instead of retaining the previous query's index.
    preview.pdf_search.setText("token")
    wait_for_count(3)
    app.processEvents()
    assert viewer.currentSearchResultIndex() == 0
    assert preview.pdf_search_status.text() == "1 of 3 · Start"

    preview.pdf_search.setText("other")
    wait_for_count(1)
    app.processEvents()
    assert viewer.currentSearchResultIndex() == 0
    assert preview.pdf_search_status.text() == "1 of 1 · Only match"

    preview.pdf_search.setText("missing")
    wait_for_count(0)
    app.processEvents()
    assert preview.pdf_search_status.text() == "No matches"
    assert not preview.pdf_previous_match.isEnabled()
    assert not preview.pdf_next_match.isEnabled()

    QTest.keyClick(preview.pdf_search, Qt.Key_Escape)
    app.processEvents()
    assert preview.pdf_search_bar.isHidden()
    assert preview.pdf_search.text() == ""
    assert preview.search_model.searchString() == ""
    assert viewer.hasFocus()
    preview.close()


def test_pdf_search_navigation_scrolls_each_match_page_into_view(tmp_path, app):
    import time
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QPainter, QPdfWriter
    from PySide6.QtPdfWidgets import QPdfView
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import pdf_view

    pdf_path = tmp_path / "search-pages.pdf"
    writer = QPdfWriter(str(pdf_path))
    painter = QPainter(writer)
    painter.drawText(100, 100, "needle on first page")
    writer.newPage()
    painter.drawText(100, 100, "needle on second page")
    painter.end()
    preview = pdf_view(pdf_path)
    preview.show()
    app.processEvents()
    viewer = preview.findChild(QPdfView)
    preview.pdf_search.setText("needle")
    deadline = time.monotonic() + 3
    while preview.search_model.count() != 2:
        assert time.monotonic() < deadline
        app.processEvents()
        QTest.qWait(10)

    assert viewer.pageNavigator().currentPage() == 0
    preview.pdf_search.setFocus()
    QTest.keyClick(preview.pdf_search, Qt.Key_Return)
    app.processEvents()
    assert viewer.currentSearchResultIndex() == 1
    assert viewer.pageNavigator().currentPage() == 1

    preview.pdf_previous_match.click()
    app.processEvents()
    assert viewer.currentSearchResultIndex() == 0
    assert viewer.pageNavigator().currentPage() == 0
    preview.close()


def test_pdf_drag_selection_context_menu_copies_text(tmp_path, app):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtGui import QPainter, QPdfWriter
    from PySide6.QtPdfWidgets import QPdfView
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from sp.app.folder_navigator.window import pdf_view

    pdf_path = tmp_path / "selectable.pdf"
    writer = QPdfWriter(str(pdf_path))
    painter = QPainter(writer)
    painter.drawText(1000, 1000, "Copy this PDF text")
    painter.end()

    preview = pdf_view(pdf_path)
    preview.resize(900, 600)
    preview.show()
    app.processEvents()
    viewer = preview.findChild(QPdfView)

    empty_menu = viewer.create_context_menu()
    empty_copy = next(action for action in empty_menu.actions()
                      if action.text() == "Copy")
    assert not empty_copy.isEnabled()
    empty_menu.deleteLater()

    text_bounds = preview.document.getAllText(0).boundingRectangle()
    viewport_bounds = viewer._viewport_rect_for_pdf_rect(0, text_bounds)
    start = QPoint(
        round(viewport_bounds.left() + 1), round(viewport_bounds.center().y())
    )
    end = QPoint(
        round(viewport_bounds.right() - 1), round(viewport_bounds.center().y())
    )
    QTest.mousePress(viewer.viewport(), Qt.LeftButton, Qt.NoModifier, start)
    QTest.mouseMove(viewer.viewport(), end, 20)
    QTest.mouseRelease(viewer.viewport(), Qt.LeftButton, Qt.NoModifier, end)
    app.processEvents()

    assert viewer.selected_text() == "Copy this PDF text"
    menu = viewer.create_context_menu()
    copy_action = next(action for action in menu.actions()
                       if action.text() == "Copy")
    assert copy_action.isEnabled()
    QApplication.clipboard().clear()
    copy_action.trigger()
    assert QApplication.clipboard().text() == "Copy this PDF text"
    menu.deleteLater()
    preview.close()


def test_pdf_shift_enter_focuses_pdf_keyboard_surface(tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QPainter, QPdfWriter
    from PySide6.QtPdfWidgets import QPdfView
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    pdf_path = tmp_path / "keyboard.pdf"
    writer = QPdfWriter(str(pdf_path))
    painter = QPainter(writer)
    for page in range(3):
        painter.drawText(100, 100, f"page {page + 1}")
        if page < 2:
            writer.newPage()
    painter.end()

    window = Window(tmp_path)
    window.resize(900, 500)
    window.tree.vi_enabled = True
    window.show()
    window._suppress_tree_preview = True
    index = window.model.index(str(pdf_path))
    window.tree.setCurrentIndex(index)
    window._suppress_tree_preview = False
    window.tree.setFocus()
    QTest.keyClick(window.tree, Qt.Key_Return, Qt.ShiftModifier)
    app.processEvents()

    preview = window.active_tab().viewer
    viewer = preview.findChild(QPdfView)
    assert viewer.hasFocus()
    QTest.keyClick(viewer, Qt.Key_Slash)
    app.processEvents()
    assert preview.pdf_search.hasFocus()
    assert not preview.pdf_search_bar.isHidden()

    QTest.keyClick(preview.pdf_search, Qt.Key_Escape)
    app.processEvents()
    assert preview.pdf_search_bar.isHidden()
    assert viewer.hasFocus()

    scrollbar = viewer.verticalScrollBar()
    scrollbar.setValue(0)
    page_step = scrollbar.pageStep()
    assert page_step > 1

    QTest.keyClick(viewer, Qt.Key_Down)
    app.processEvents()
    down_value = scrollbar.value()
    assert 0 < down_value < page_step

    QTest.keyClick(viewer, Qt.Key_J)
    app.processEvents()
    j_value = scrollbar.value()
    assert down_value < j_value < page_step

    QTest.keyClick(viewer, Qt.Key_Up)
    app.processEvents()
    assert scrollbar.value() < j_value
    QTest.keyClick(viewer, Qt.Key_K)
    app.processEvents()
    assert scrollbar.value() == 0

    QTest.keyClick(viewer, Qt.Key_PageDown)
    app.processEvents()
    assert scrollbar.value() >= page_step
    window.close()


def test_scroll_shortcuts_page_source_and_pdf_previews(tmp_path, monkeypatch, app):
    from PySide6.QtGui import QPainter, QPdfWriter
    from PySide6.QtPdfWidgets import QPdfView
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    source = tmp_path / "long.txt"
    source.write_text("\n".join(f"line {index}" for index in range(600)), encoding="utf-8")
    pdf_path = tmp_path / "long.pdf"
    writer = QPdfWriter(str(pdf_path))
    painter = QPainter(writer)
    for page in range(4):
        painter.drawText(100, 100, f"page {page + 1}")
        if page < 3:
            writer.newPage()
    painter.end()

    window = Window(tmp_path)
    window.resize(900, 600)
    window.show()
    window.open_file(source, pinned=True)
    app.processEvents()
    editor = window.active_tab().editor
    editor.setFocus()
    editor.verticalScrollBar().setValue(0)
    window._scroll_active_view(1)
    assert editor.verticalScrollBar().value() > 0
    window._scroll_active_view(-1)
    assert editor.verticalScrollBar().value() == 0

    window.open_file(pdf_path, pinned=True)
    app.processEvents()
    pdf = window.active_tab().viewer.findChild(QPdfView)
    pdf.setFocus()
    pdf.verticalScrollBar().setValue(0)
    window._scroll_active_view(1)
    assert pdf.verticalScrollBar().value() > 0
    window._scroll_active_view(-1)
    assert pdf.verticalScrollBar().value() == 0

    sequences = {
        shortcut.key().toString()
        for shortcut in window.preview_scroll_shortcuts
    }
    assert {"Ctrl+Shift+J", "Ctrl+Shift+K"}.issubset(sequences)
    window.close()


def test_tree_shift_enter_focuses_editor_and_applies_vi_cursor_style(tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    import sp.app.folder_navigator.editors as editors
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(editors.config, "load_vi_mode_enabled", lambda: True)
    monkeypatch.setattr(editors.config, "load_vi_cursor_style", lambda: "line")
    source = tmp_path / "sample.py"
    source.write_text("print('focused')\n", encoding="utf-8")
    window = Window(tmp_path)
    window.show()
    index = window.model.index(str(source))
    window.tree.setCurrentIndex(index)
    window.tree.setFocus()

    QTest.keyClick(window.tree, Qt.Key_Return, Qt.ShiftModifier)
    app.processEvents()

    editor = window.active_tab().editor
    assert editor.hasFocus()
    assert editor._vi_cursor_style == "line"
    assert editor.cursorWidth() == 2
    editor.document().setModified(False)
    window.close()


def test_markdown_tree_preview_and_plain_enter_focuses_preview(tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    import sp.app.folder_navigator.editors as editors
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(editors.config, "load_vi_mode_enabled", lambda: True)
    first = tmp_path / "first.md"
    second = tmp_path / "second.md"
    first.write_text("# First\n", encoding="utf-8")
    second.write_text("# Second\n", encoding="utf-8")
    window = Window(tmp_path)
    window.tree_markdown_open_delay_ms = 20
    window.show()
    window.tree.setFocus()

    for path in (first, second):
        index = window.model.index(str(path))
        window.tree.setCurrentIndex(index)
        QTest.qWait(30)
        app.processEvents()
        assert window.tree.hasFocus()
        assert window.active_tab().path == path
        assert not window.active_tab().dirty

    QTest.keyClick(window.tree, Qt.Key_Return)
    app.processEvents()
    assert window.active_tab().editor.hasFocus()
    assert not window.active_tab().pinned
    assert window.tabs.count() == 1
    for tab in window.all_tabs():
        tab.editor.document().setModified(False)
    window.close()


def test_tree_shift_enter_keeps_preview_and_next_selection_gets_new_preview(
        tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    first = tmp_path / "first.txt"
    second = tmp_path / "second.txt"
    first.write_text("first\n", encoding="utf-8")
    second.write_text("second\n", encoding="utf-8")
    window = Window(tmp_path)
    window.show()
    window.tree.setCurrentIndex(window.model.index(str(first)))
    window.tree.setFocus()
    QTest.qWait(window.tree_source_open_delay_ms + 20)
    app.processEvents()
    preview_tab = window.active_tab()
    assert preview_tab.path == first
    assert not preview_tab.pinned

    QTest.keyClick(window.tree, Qt.Key_Return, Qt.ShiftModifier)
    app.processEvents()
    first_tab = window.active_tab()
    assert first_tab is preview_tab
    assert first_tab.path == first
    assert first_tab.pinned
    assert first_tab.editor.hasFocus()
    assert window.tabs.count() == 1

    window.tree.setCurrentIndex(window.model.index(str(second)))
    QTest.qWait(window.tree_source_open_delay_ms + 20)
    app.processEvents()
    assert window.tabs.count() == 2
    assert window.active_tab().path == second
    assert not window.active_tab().pinned
    assert window.tabs.indexOf(first_tab) >= 0
    window.close()


def test_tree_double_click_opens_permanent_tab_without_replacing_preview(
        tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    preview = tmp_path / "preview.txt"
    opened = tmp_path / "opened.txt"
    next_preview = tmp_path / "next.txt"
    preview.write_text("preview\n", encoding="utf-8")
    opened.write_text("opened\n", encoding="utf-8")
    next_preview.write_text("next\n", encoding="utf-8")
    window = Window(tmp_path)
    window.show()
    window.tree.setCurrentIndex(window.model.index(str(preview)))
    window.open_file(preview)
    preview_tab = window.active_tab()

    window.tree.doubleClicked.emit(window.model.index(str(opened)))
    app.processEvents()

    assert window.tabs.count() == 2
    assert window.tabs.indexOf(preview_tab) >= 0
    assert not preview_tab.pinned
    assert window.active_tab().path == opened
    assert window.active_tab().pinned
    assert window.active_tab().editor.hasFocus()

    window.open_file(next_preview)
    assert window.tabs.count() == 2
    assert window.tabs.widget(0).path == next_preview
    assert not window.tabs.widget(0).pinned
    assert window.tabs.widget(1).path == opened

    window.tree.doubleClicked.emit(window.model.index(str(preview)))
    app.processEvents()
    assert window.tabs.count() == 3
    assert window.active_tab().path == preview
    assert window.active_tab().pinned

    window.tree.doubleClicked.emit(window.model.index(str(opened)))
    app.processEvents()
    assert window.tabs.count() == 3
    window.close()


def test_markdown_preview_render_is_debounced_during_tree_flybys(
        tmp_path, monkeypatch, app):
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    first = tmp_path / "first.md"
    second = tmp_path / "second.md"
    first.write_text("# First\n", encoding="utf-8")
    second.write_text("# Second\n", encoding="utf-8")
    window = Window(tmp_path)
    window.tree_markdown_open_delay_ms = 80
    window.markdown_preview_delay_ms = 80
    window.show()
    window.tree.setFocus()

    window.tree.setCurrentIndex(window.model.index(str(first)))
    assert window.active_tab() is None
    window.tree.setCurrentIndex(window.model.index(str(second)))
    assert window.active_tab() is None

    QTest.qWait(300)
    app.processEvents()

    second_tab = window.active_tab()
    assert window.tree.hasFocus()
    assert second_tab.path == second
    assert window.tabs.count() == 1
    assert second_tab.property("folderMarkdownRendered")
    assert not second_tab.editor.toPlainText().startswith("#")
    assert second_tab.text_for_save().startswith("# Second")
    second_tab.editor.document().setModified(False)
    window.close()


def test_rendered_markdown_hover_remains_replaceable_preview(
        tmp_path, monkeypatch, app):
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    markdown = tmp_path / "hover.md"
    plain = tmp_path / "next.txt"
    markdown.write_text("# Hovered\n", encoding="utf-8")
    plain.write_text("next\n", encoding="utf-8")
    window = Window(tmp_path)
    window.tree_markdown_open_delay_ms = 30
    window.markdown_preview_delay_ms = 30
    window.show()
    window.tree.setFocus()

    window.tree.setCurrentIndex(window.model.index(str(markdown)))
    QTest.qWait(120)
    app.processEvents()
    markdown_tab = window.active_tab()
    assert markdown_tab.property("folderMarkdownRendered")
    assert not markdown_tab.dirty
    assert not markdown_tab.pinned

    window.tree.setCurrentIndex(window.model.index(str(plain)))
    QTest.qWait(window.tree_source_open_delay_ms + 20)
    app.processEvents()
    assert window.tabs.count() == 1
    assert window.active_tab().path == plain
    window.active_tab().editor.document().setModified(False)
    window.close()


@pytest.mark.parametrize(
    "first_text",
    ["+CamelCase\n", "![alt](missing.png)\n"],
)
def test_markdown_render_normalization_stays_clean_and_replaceable(
        tmp_path, monkeypatch, app, first_text):
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    first = tmp_path / "first.md"
    second = tmp_path / "second.md"
    first.write_text(first_text, encoding="utf-8")
    second.write_text("# Second\n", encoding="utf-8")
    window = Window(tmp_path)
    window.tree_markdown_open_delay_ms = 20
    window.markdown_preview_delay_ms = 20
    window.show()
    window.tree.setFocus()

    window.tree.setCurrentIndex(window.model.index(str(first)))
    QTest.qWait(100)
    app.processEvents()
    first_tab = window.active_tab()
    assert first_tab.path == first
    assert not first_tab.dirty
    assert not first_tab.pinned
    assert not window.tabs.tabText(window.tabs.indexOf(first_tab)).startswith("● ")

    window.tree.setCurrentIndex(window.model.index(str(second)))
    QTest.qWait(100)
    app.processEvents()

    assert window.tabs.count() == 1
    assert window.active_tab().path == second
    assert not window.active_tab().dirty
    window.active_tab().editor.document().setModified(False)
    window.close()


def test_source_flyby_defers_pygments_until_selection_lingers(
        tmp_path, monkeypatch, app):
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.editors import SourceEditor
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    first = tmp_path / "first.py"
    second = tmp_path / "second.py"
    first.write_text("print('first')\n", encoding="utf-8")
    second.write_text("print('second')\n", encoding="utf-8")
    window = Window(tmp_path)
    window.tree_source_open_delay_ms = 80
    window.markdown_preview_delay_ms = 80
    window.show()
    window.tree.setFocus()

    window.tree.setCurrentIndex(window.model.index(str(first)))
    assert window.active_tab() is None
    window.tree.setCurrentIndex(window.model.index(str(second)))
    assert window.active_tab() is None

    QTest.qWait(100)
    app.processEvents()
    second_tab = window.active_tab()
    assert isinstance(second_tab.editor, SourceEditor)
    assert second_tab.editor.syntax_highlighter is None

    QTest.qWait(100)
    app.processEvents()
    assert window.tabs.count() == 1
    assert window.active_tab().path == second
    assert second_tab.editor.syntax_highlighter is not None
    second_tab.editor.document().setModified(False)
    window.close()


def test_folder_navigator_uses_distinct_application_icon(tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.icon import get_folder_navigator_icon
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    icon = get_folder_navigator_icon()
    window = Window(tmp_path)

    assert not icon.isNull()
    assert not get_folder_navigator_icon().isNull()
    assert not window.windowIcon().isNull()
    window.close()


def test_folder_navigator_has_distinct_restrained_window_identity(
        tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    document = tmp_path / "notes.txt"
    document.write_text("notes")
    window = Window(tmp_path)

    assert window.windowTitle() == f"{tmp_path.name} — StillPoint Folder Navigator"
    assert window.identity_bar.title_label.text() == "FOLDER NAVIGATOR"
    assert not window.identity_bar.detail_label.isVisible()
    assert window.identity_bar.minimumHeight() == 28
    assert window.identity_bar.maximumHeight() == 28
    assert window.menuBar().cornerWidget(Qt.Corner.TopRightCorner) is window.identity_bar
    assert not hasattr(window, "columns_toolbar")
    assert window.rail.tabText(0) == "Files"
    assert window.tree.indentation() == 12
    assert window.folder_panel_header.title_label.text() == "FILES"
    assert window.folder_panel_header.detail_label.text() == tmp_path.name
    assert window.folder_panel_header.isAncestorOf(window.hidden_files_button)
    assert not window.hidden_files_button.icon().isNull()
    assert window.folder_panel_header.isAncestorOf(window.collapse_all_button)
    assert not window.collapse_all_button.icon().isNull()
    assert window.collapse_all_button.toolTip() == "Collapse all folders"
    assert set(window.column_buttons) == {1, 2, 3}
    for column, button in window.column_buttons.items():
        assert window.folder_panel_header.isAncestorOf(button)
        assert button.defaultAction() is window.column_actions[column]
        assert button.isCheckable()
    assert (
        window.folder_panel_header.header_layout.indexOf(window.collapse_all_button)
        == window.folder_panel_header.header_layout.indexOf(window.hidden_files_button) + 1
    )
    assert window._folder_identity_accent in window.identity_bar.styleSheet()
    assert "QTreeView::item:hover" in window.tree.styleSheet()
    assert "border-bottom: 1px solid" in window.tree.styleSheet()

    window.open_file(document, pinned=True)
    assert window.windowTitle() == (
        f"{tmp_path.name} — {document.name} — StillPoint Folder Navigator"
    )
    window.active_tab().editor.document().setModified(False)
    window.close()


def test_folder_header_collapse_all_button_collapses_tree(
        tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    folder = tmp_path / "folder"
    nested = folder / "nested"
    nested.mkdir(parents=True)
    window = Window(tmp_path)
    window.show()
    app.processEvents()
    folder_index = window.model.index(str(folder))
    window.tree.expand(folder_index)
    assert window.tree.isExpanded(folder_index)

    window.collapse_all_button.click()

    assert not window.tree.isExpanded(folder_index)
    assert window.tree.hasFocus()
    window.close()


def test_git_status_error_wraps_without_expanding_window(
        tmp_path, monkeypatch, app):
    import sp.app.folder_navigator.window as module
    from PySide6.QtWidgets import QSizePolicy
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    (tmp_path / ".git").mkdir()
    window = Window(tmp_path)
    window.resize(760, 600)
    window.show()
    app.processEvents()
    initial_width = window.width()
    long_error = "git failed at " + "/very-long-segment" * 100
    monkeypatch.setattr(
        module.subprocess,
        "run",
        lambda *args, **kwargs: (_ for _ in ()).throw(OSError(long_error)),
    )

    window.refresh_git_status()
    app.processEvents()

    assert window.git_status_label.wordWrap()
    assert window.git_status_label.minimumWidth() == 0
    assert (
        window.git_status_label.sizePolicy().horizontalPolicy()
        == QSizePolicy.Policy.Ignored
    )
    assert window.width() == initial_width
    assert long_error in window.git_status_label.text()
    window.close()


def test_folder_navigator_persists_root_specific_folder_color(
        tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    document = tmp_path / "notes.txt"
    document.write_text("folder color\n", encoding="utf-8")
    window = Window(tmp_path)
    window.open_file(document, pinned=True)
    original_tab_picker_style = window.tab_overflow_button.styleSheet()
    window._set_folder_identity_accent("#8b6fcb")

    assert window._folder_identity_accent == "#8b6fcb"
    assert window.state["identity_accent"] == "#8b6fcb"
    assert window.folder_color_actions["#8b6fcb"].isChecked()
    assert "#8b6fcb" in window.identity_bar.styleSheet()
    assert window.tab_overflow_button.text() == "Tabs ▾"
    assert "border: 1px solid" in window.tab_overflow_button.styleSheet()
    assert window.tab_overflow_button.styleSheet() != original_tab_picker_style
    assert window.palette().color(QPalette.Base).name() != app.palette().color(QPalette.Base).name()
    assert window.active_tab().editor.palette().color(QPalette.Base) == window.palette().color(QPalette.Base)
    assert window.active_tab().editor._folder_navigator_vi_cursor_color == "#8b6fcb"
    window.close()

    restored = Window(tmp_path)
    try:
        assert restored._folder_identity_accent == "#8b6fcb"
        assert restored.state["identity_accent"] == "#8b6fcb"
        assert restored.folder_color_actions["#8b6fcb"].isChecked()
    finally:
        restored.close()


def test_folder_reading_view_follows_root_color_changes(tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    document = tmp_path / "notes.md"
    document.write_text("# Notes\n\n- Readable list item\n", encoding="utf-8")
    previous_stylesheet = app.styleSheet()
    app.setStyleSheet("QWidget { background: #00251f; color: #caffef; }")
    window = Window(tmp_path)
    try:
        window._set_folder_identity_accent("#b51b42")
        window.open_file(document, pinned=True)
        tab = window.active_tab()
        tab.reading_view._apply_theme_mode(True)
        tab.set_reading_view(True)
        assert (
            f"background: {window.palette().color(QPalette.Base).name()}"
            in tab.reading_view.last_html
        )
        for accent in ("#b51b42", "#8b6fcb"):
            window._set_folder_identity_accent(accent)
            paper = window.palette().color(QPalette.Base).name()
            text = window.palette().color(QPalette.Text).name()
            assert f"background: {paper}" in tab.reading_view.last_html
            assert f"color: {text}" in tab.reading_view.last_html
            tab.reading_view.match_editor_layout(tab.editor)
            tab._refresh_reading_view()
            assert f"background: {paper}" in tab.reading_view.last_html
            assert f"color: {text}" in tab.reading_view.last_html
    finally:
        window.close()
        app.setStyleSheet(previous_stylesheet)


def test_preview_in_colored_folder_leaves_pinned_reader_rendered(tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    note = tmp_path / "pinned.md"
    note.write_text("# Pinned note\n", encoding="utf-8")
    source = tmp_path / "preview.txt"
    source.write_text("preview", encoding="utf-8")
    window = Window(tmp_path)
    try:
        window._set_folder_identity_accent("#8b6fcb")
        window.open_file(note, pinned=True)
        pinned = window.active_tab()
        pinned.set_reading_view(True)
        document = pinned.reading_view.browser.document()
        revision = document.revision()

        window.open_file(source, defer_enhancements=True)
        assert window.active_tab().editor._folder_navigator_vi_cursor_color == "#8b6fcb"
        assert document.revision() == revision
    finally:
        window.close()


def test_hidden_files_toggle_persists_and_syncs_with_view_action(
        tmp_path, monkeypatch, app):
    from PySide6.QtCore import QDir
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    (tmp_path / ".secret.txt").write_text("secret", encoding="utf-8")
    window = Window(tmp_path)

    assert not window.hidden_files_button.isChecked()
    assert not window.hidden_action.isChecked()
    closed_icon_key = window.hidden_files_button.icon().cacheKey()
    window.hidden_files_button.click()

    assert window.hidden_files_button.isChecked()
    assert window.hidden_action.isChecked()
    assert window.model.filter() & QDir.Hidden
    assert window.hidden_files_button.icon().cacheKey() != closed_icon_key
    saved = json.loads(window.settings_path.read_text(encoding="utf-8"))
    assert saved[str(tmp_path)]["hidden"] is True
    window.close()

    restored = Window(tmp_path)
    assert restored.hidden_files_button.isChecked()
    assert restored.hidden_action.isChecked()
    assert restored.model.filter() & QDir.Hidden
    restored.close()


def test_git_repository_header_controls_run_expected_commands(
        tmp_path, monkeypatch, app):
    import sp.app.folder_navigator.window as module
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    (tmp_path / ".git").mkdir()
    calls = []
    monkeypatch.setattr(
        Window,
        "_run_git_command",
        lambda self, arguments, title: calls.append((arguments, title)),
    )
    monkeypatch.setattr(
        module.QInputDialog,
        "getText",
        lambda *args, **kwargs: ("Ship the reader", True),
    )
    window = Window(tmp_path)

    for button in (
        window.git_refresh_button,
        window.git_pull_button,
        window.git_commit_button,
        window.git_push_button,
    ):
        assert button is not None
        assert window.git_panel_header.isAncestorOf(button)
        assert not window.folder_panel_header.isAncestorOf(button)
        assert not button.icon().isNull() or bool(button.text())

    assert window.rail.indexOf(window.git_page) == 2
    assert window.rail.tabText(2) == "Git"

    window.git_commit_button.setEnabled(True)
    window.git_push_button.setEnabled(True)
    window.git_pull_button.click()
    window.git_commit_button.click()
    window.git_push_button.click()

    assert calls == [
        (["pull"], "Git Pull"),
        (["commit", "-m", "Ship the reader"], "Git Commit"),
        (["push"], "Git Push"),
    ]
    window.close()


def test_folder_navigator_git_buttons_follow_changes_and_unpushed_commits(
        tmp_path, monkeypatch, app):
    import sp.app.folder_navigator.window as module
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    (tmp_path / ".git").mkdir()
    output = {"value": b"## main...origin/main\0"}
    monkeypatch.setattr(
        module.subprocess,
        "run",
        lambda *args, **kwargs: module.subprocess.CompletedProcess(
            args[0], 0, stdout=output["value"], stderr=b""
        ),
    )
    window = Window(tmp_path)

    window.refresh_git_status()
    assert not window.git_commit_button.isEnabled()
    assert not window.git_push_button.isEnabled()
    assert window.git_commit_button.toolTip() == "No changes to commit"
    assert window.git_push_button.toolTip() == "No commits to push"

    output["value"] = b"## main...origin/main\0 M tracked.txt\0"
    window.refresh_git_status()
    assert window.git_commit_button.isEnabled()
    assert window.git_push_button.isEnabled()

    output["value"] = b"## main...origin/main\0" + b"".join(
        f" M file-{index}.txt\0".encode() for index in range(11)
    )
    window.refresh_git_status()
    assert window.git_commit_button.isEnabled()
    assert not window.git_push_button.isEnabled()

    output["value"] = b"## main...origin/main [ahead 1]\0"
    window.refresh_git_status()
    assert not window.git_commit_button.isEnabled()
    assert window.git_push_button.isEnabled()
    window.close()


def test_folder_navigator_push_stages_only_listed_small_change_set(
        tmp_path, monkeypatch, app):
    import sp.app.folder_navigator.window as module
    from PySide6.QtWidgets import QDialog
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    (tmp_path / ".git").mkdir()
    window = Window(tmp_path)
    window._git_status_entries = [
        {"path": "one.md", "original": None, "index": " ", "worktree": "M"},
        {"path": "two.md", "original": None, "index": "?", "worktree": "?"},
    ]
    calls: list[object] = []

    class _Dialog:
        def __init__(self, paths, _parent):
            calls.append(("dialog", paths))

        @staticmethod
        def exec():
            return QDialog.Accepted

        @staticmethod
        def should_stage():
            return True

        @staticmethod
        def commit_message():
            return "Update notes"

    monkeypatch.setattr(module, "CommitBeforePushDialog", _Dialog)
    monkeypatch.setattr(
        window,
        "_run_git_quiet_command",
        lambda arguments, message: calls.append(("quiet", arguments, message)) or True,
    )
    monkeypatch.setattr(
        window,
        "_run_git_command",
        lambda arguments, title: calls.append(("run", arguments, title)),
    )

    window._git_push()

    assert calls == [
        ("dialog", ["one.md", "two.md"]),
        ("quiet", ["add", "--", "one.md", "two.md"], "Staged 2 files"),
        (
            "quiet",
            ["commit", "--only", "-m", "Update notes", "--", "one.md", "two.md"],
            "Changes committed",
        ),
        ("run", ["push"], "Git Push"),
    ]
    window.close()


def test_git_header_icon_has_visible_symbol_fallback(tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    (tmp_path / ".git").mkdir()
    window = Window(tmp_path)

    window._configure_header_button_icon(
        window.git_pull_button,
        "git-pull.svg",
        force_symbol=True,
    )

    assert window.git_pull_button.text() == "↓"
    assert window.git_pull_button.icon().isNull()
    assert (
        window.git_pull_button.toolButtonStyle()
        == Qt.ToolButtonStyle.ToolButtonTextOnly
    )
    window.close()


def test_git_status_tab_groups_actionable_states_and_ignores_folder_cache(
        tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QLabel
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    tracked = tmp_path / "tracked.txt"
    both = tmp_path / "both.txt"
    tracked.write_text("original\n", encoding="utf-8")
    both.write_text("original\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "tracked.txt", "both.txt"], check=True)
    subprocess.run(
        [
            "git", "-C", str(tmp_path),
            "-c", "user.name=StillPoint Tests",
            "-c", "user.email=tests@example.invalid",
            "commit", "-qm", "initial",
        ],
        check=True,
    )
    tracked.write_text("working tree\n", encoding="utf-8")
    both.write_text("staged\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "both.txt"], check=True)
    both.write_text("staged and changed\n", encoding="utf-8")
    (tmp_path / "new file.txt").write_text("new\n", encoding="utf-8")
    nested_path = Path("a-very-long-folder-name") / "another-long-folder-name" / "visible-file-name.txt"
    nested_file = tmp_path / nested_path
    nested_file.parent.mkdir(parents=True)
    nested_file.write_text("nested\n", encoding="utf-8")

    window = Window(tmp_path)
    window.refresh_git_status()

    ignore_lines = (tmp_path / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert ignore_lines.count(".sp_folder/") == 1
    assert window.rail.indexOf(window.git_page) == 2
    entries = [
        window.git_status_list.item(i).data(Qt.UserRole)
        for i in range(window.git_status_list.count())
        if isinstance(window.git_status_list.item(i).data(Qt.UserRole), dict)
    ]
    categories = [
        window.git_status_list.item(i).data(Qt.UserRole + 2)
        for i in range(window.git_status_list.count())
        if isinstance(window.git_status_list.item(i).data(Qt.UserRole), dict)
    ]
    assert "staged" in categories
    assert "changed" in categories
    assert "untracked" in categories
    assert sum(entry["path"] == "both.txt" for entry in entries) == 2
    assert any(entry["path"] == "new file.txt" for entry in entries)
    nested_item = next(
        window.git_status_list.item(row)
        for row in range(window.git_status_list.count())
        if isinstance(window.git_status_list.item(row).data(Qt.UserRole), dict)
        and window.git_status_list.item(row).data(Qt.UserRole)["path"]
        == nested_path.as_posix()
    )
    assert nested_item.text() == ""
    assert nested_path.as_posix() in nested_item.toolTip()
    assert not window.git_status_list.wordWrap()
    assert window.git_status_list.textElideMode() == Qt.TextElideMode.ElideMiddle
    assert "border-bottom: 1px solid palette(mid)" in window.git_status_list.styleSheet()
    headings = [
        window.git_status_list.item(row)
        for row in range(window.git_status_list.count())
        if not isinstance(window.git_status_list.item(row).data(Qt.UserRole), dict)
    ]
    assert headings and all(
        window.git_status_list.itemWidget(item).objectName() == "vaultGitSectionRow"
        for item in headings
    )
    assert all(item.text() == "" for item in headings)
    nested_row = window.git_status_list.itemWidget(nested_item)
    assert nested_row.findChild(QLabel, "vaultGitStatusCode").text() == "NEW"
    assert nested_row.findChild(QLabel, "vaultGitFilePath").toolTip() == nested_path.as_posix()
    assert not any(".sp_folder" in entry["path"] for entry in entries)

    nested_item.setSelected(True)
    window.git_status_list.setCurrentItem(nested_item)
    window.refresh_git_status()
    refreshed_nested = next(
        window.git_status_list.item(row)
        for row in range(window.git_status_list.count())
        if isinstance(window.git_status_list.item(row).data(Qt.UserRole), dict)
        and window.git_status_list.item(row).data(Qt.UserRole)["path"]
        == nested_path.as_posix()
    )
    assert refreshed_nested.isSelected()
    assert window.git_status_list.currentItem() is refreshed_nested

    window._ensure_folder_metadata_ignored()
    assert (tmp_path / ".gitignore").read_text(encoding="utf-8").splitlines().count(
        ".sp_folder/"
    ) == 1
    window.close()


def test_git_status_keyboard_navigation_skips_headings_and_activates_files(app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QListWidgetItem
    from sp.app.folder_navigator.window import GitStatusList

    status_list = GitStatusList({})
    heading = QListWidgetItem("Changes")
    heading.setFlags(Qt.NoItemFlags)
    status_list.addItem(heading)
    items = []
    for path in ("one.txt", "two.txt"):
        item = QListWidgetItem(path)
        item.setData(Qt.UserRole, {"path": path})
        status_list.addItem(item)
        items.append(item)
    clicked = []
    activated = []
    status_list.itemClicked.connect(lambda item: clicked.append(item.text()))
    status_list.itemActivated.connect(lambda item: activated.append(item.text()))
    status_list.setCurrentItem(items[0])

    QTest.keyClick(status_list, Qt.Key_Down)
    QTest.keyClick(status_list, Qt.Key_K)
    QTest.keyClick(status_list, Qt.Key_Return, Qt.ShiftModifier)

    assert clicked == ["two.txt", "one.txt"]
    assert activated == ["one.txt"]
    status_list.deleteLater()


def test_git_status_single_click_opens_non_markdown_as_read_only_diff(
        tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from sp.app.folder_navigator.editors import SourceEditor
    from sp.app.folder_navigator.window import GitDiffView, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    source = tmp_path / "settings.json"
    content = '{\n  "enabled": true\n}\n'
    source.write_text(content, encoding="utf-8")
    window = Window(tmp_path)
    try:
        window.refresh_git_status()
        item = next(
            window.git_status_list.item(row)
            for row in range(window.git_status_list.count())
            if isinstance(
                window.git_status_list.item(row).data(Qt.UserRole), dict
            )
            and window.git_status_list.item(row).data(Qt.UserRole)["path"]
            == source.name
        )

        window.git_status_list.itemClicked.emit(item)

        tab = window.active_tab()
        assert tab.path == source
        assert tab.property("folderGitDiff")
        assert isinstance(tab.viewer, GitDiffView)
        assert tab.viewer.editor.isReadOnly()
        assert '+  "enabled": true' in tab.viewer.diff_text

        window.git_status_list.itemActivated.emit(item)
        assert isinstance(window.active_tab().editor, SourceEditor)
        assert window.active_tab().editor.toPlainText() == content
    finally:
        window.close()


def test_git_diff_uses_section_specific_staged_and_worktree_baselines(
        tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from sp.app.folder_navigator.window import GitDiffView, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    source = tmp_path / "both.txt"
    source.write_text("original\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "both.txt"], check=True)
    subprocess.run(
        [
            "git", "-C", str(tmp_path),
            "-c", "user.name=StillPoint Tests",
            "-c", "user.email=tests@example.invalid",
            "commit", "-qm", "initial",
        ],
        check=True,
    )
    source.write_text("staged\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "both.txt"], check=True)
    source.write_text("working\n", encoding="utf-8")
    window = Window(tmp_path)
    try:
        window.refresh_git_status()
        items = [
            window.git_status_list.item(row)
            for row in range(window.git_status_list.count())
            if isinstance(window.git_status_list.item(row).data(Qt.UserRole), dict)
            and window.git_status_list.item(row).data(Qt.UserRole)["path"] == "both.txt"
        ]
        staged = next(
            item for item in items
            if item.data(Qt.UserRole + 2) == "staged"
        )
        changed = next(
            item for item in items
            if item.data(Qt.UserRole + 2) == "changed"
        )

        window.git_status_list.itemClicked.emit(staged)
        viewer = window.active_tab().viewer
        assert isinstance(viewer, GitDiffView)
        assert "-original" in viewer.diff_text
        assert "+staged" in viewer.diff_text
        assert "+working" not in viewer.diff_text

        window.git_status_list.itemClicked.emit(changed)
        viewer = window.active_tab().viewer
        assert "-staged" in viewer.diff_text
        assert "+working" in viewer.diff_text
        assert "+staged" not in viewer.diff_text
    finally:
        window.close()


def test_git_diff_binary_summary_and_hunk_navigation(tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QImage
    from sp.app.folder_navigator.window import GitDiffView, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    binary = tmp_path / "payload.bin"
    binary.write_bytes(b"header\x00payload\xff")
    window = Window(tmp_path)
    try:
        window.refresh_git_status()
        item = next(
            window.git_status_list.item(row)
            for row in range(window.git_status_list.count())
            if isinstance(window.git_status_list.item(row).data(Qt.UserRole), dict)
            and window.git_status_list.item(row).data(Qt.UserRole)["path"]
            == binary.name
        )
        window.git_status_list.itemClicked.emit(item)
        viewer = window.active_tab().viewer
        assert viewer.is_binary
        assert "Binary file changed" in viewer.editor.toPlainText()
        assert not viewer.next_button.isEnabled()

        image_path = tmp_path / "preview.png"
        image = QImage(5, 4, QImage.Format.Format_ARGB32)
        image.fill(QColor("#3b82f6"))
        assert image.save(str(image_path))
        window.refresh_git_status()
        image_item = next(
            window.git_status_list.item(row)
            for row in range(window.git_status_list.count())
            if isinstance(window.git_status_list.item(row).data(Qt.UserRole), dict)
            and window.git_status_list.item(row).data(Qt.UserRole)["path"]
            == image_path.name
        )
        window.git_status_list.itemClicked.emit(image_item)
        image_viewer = window.active_tab().viewer
        assert image_viewer.is_binary
        assert image_viewer.editor is None
        assert image_viewer.image_splitter.count() == 2

        text_viewer = GitDiffView(
            tmp_path / "two-hunks.txt",
            "changed",
            "@@ -1 +1 @@\n-old\n+new\n context\n@@ -20 +20 @@\n-before\n+after\n",
        )
        assert text_viewer.hunk_lines == [0, 4]
        assert text_viewer.current_hunk == 0
        text_viewer.move_hunk(1)
        assert text_viewer.current_hunk == 1
        assert text_viewer.hunk_label.text() == "Change 2 of 2"
        text_viewer.move_hunk(1)
        assert text_viewer.current_hunk == 0
        text_viewer.deleteLater()
    finally:
        window.close()


def test_git_status_multiselect_context_actions(tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QListWidgetItem
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    staged = tmp_path / "staged.txt"
    changed = tmp_path / "changed name.txt"
    staged.write_text("staged", encoding="utf-8")
    changed.write_text("changed", encoding="utf-8")
    window = Window(tmp_path)
    window.git_status_list.clear()
    entries = [
        {"path": "staged.txt", "original": None, "index": "A", "worktree": " "},
        {"path": "changed name.txt", "original": None, "index": " ", "worktree": "M"},
    ]
    for entry in entries:
        item = QListWidgetItem(entry["path"])
        item.setData(Qt.UserRole, entry)
        window.git_status_list.addItem(item)
        item.setSelected(True)

    menu = window._create_git_context_menu()
    labels = [action.text() for action in menu.actions()]
    assert labels == ["Git Log History", "Stage", "Unstage", "Add to .gitignore"]

    quiet_calls = []
    monkeypatch.setattr(
        window,
        "_run_git_quiet_command",
        lambda arguments, message: quiet_calls.append((arguments, message)),
    )
    window._git_stage_entries(entries)
    window._git_ignore_entries(entries)
    ignored = (tmp_path / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "/staged.txt" in ignored
    assert "/changed\\ name.txt" in ignored
    window._git_unstage_entries(entries)

    assert quiet_calls == [
        (["add", "-A", "--", "staged.txt", "changed name.txt"], "Staged 2 files"),
        (
            ["rm", "--cached", "-r", "--", "staged.txt", "changed name.txt"],
            "Unstaged 2 files",
        ),
    ]
    menu.deleteLater()
    window.close()


def test_git_untracked_multiselect_context_removes_only_untracked_files(
        tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QListWidgetItem
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    window = Window(tmp_path)
    window.git_status_list.clear()
    entries = [
        {"path": "one.txt", "original": None, "index": "?", "worktree": "?"},
        {"path": "two.txt", "original": None, "index": "?", "worktree": "?"},
        {"path": "tracked.txt", "original": None, "index": " ", "worktree": "M"},
    ]
    for entry in entries:
        (tmp_path / entry["path"]).write_text(entry["path"], encoding="utf-8")
        item = QListWidgetItem(entry["path"])
        item.setData(Qt.UserRole, entry)
        item.setData(
            Qt.UserRole + 2,
            "untracked" if entry["index"] == "?" else "changed",
        )
        window.git_status_list.addItem(item)
        item.setSelected(True)

    removed = []
    monkeypatch.setattr(
        window,
        "_delete_files",
        lambda selected: removed.extend(selected),
    )
    monkeypatch.setattr(window, "refresh_git_status", lambda: None)
    menu = window._create_git_context_menu()
    action = next(
        action for action in menu.actions()
        if action.text() == "Remove Untracked File(s)…"
    )
    action.trigger()

    assert removed == [tmp_path / "one.txt", tmp_path / "two.txt"]
    menu.deleteLater()
    window.close()


def test_git_status_hover_buttons_use_file_action_assets(
        tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QListWidgetItem
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    window = Window(tmp_path)
    status_list = window.git_status_list
    status_list.clear()
    calls = []
    monkeypatch.setattr(
        window,
        "_git_hover_action",
        lambda action, entry: calls.append((action, entry["path"])),
    )
    status_list.actionRequested.disconnect()
    status_list.actionRequested.connect(window._git_hover_action)

    specs = [
        ("untracked.txt", "?", "?", "untracked", {"stage", "remove"}),
        ("changed.txt", " ", "M", "changed", {"stage"}),
        ("staged.txt", "A", " ", "staged", {"unstage"}),
    ]
    for path, index_code, worktree_code, category, expected in specs:
        entry = {
            "path": path,
            "original": None,
            "index": index_code,
            "worktree": worktree_code,
        }
        item = QListWidgetItem(path)
        item.setData(Qt.UserRole, entry)
        item.setData(Qt.UserRole + 2, category)
        status_list.addItem(item)
        status_list._show_actions_for_item(item)
        shown = {
            name for name, button in status_list._hover_buttons.items()
            if not button.isHidden()
        }
        assert shown == expected
        assert all(
            not status_list._hover_buttons[name].icon().isNull()
            for name in expected
        )

    status_list._show_actions_for_item(status_list.item(0))
    status_list._hover_buttons["remove"].click()
    status_list._hover_buttons["stage"].click()
    status_list._show_actions_for_item(status_list.item(2))
    status_list._hover_buttons["unstage"].click()

    assert calls == [
        ("remove", "untracked.txt"),
        ("stage", "untracked.txt"),
        ("unstage", "staged.txt"),
    ]
    window.close()


def test_git_status_hover_multiselect_anchors_first_and_applies_to_selection(
        tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QListWidgetItem
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    window = Window(tmp_path)
    status_list = window.git_status_list
    status_list.clear()
    specs = [
        ("untracked.txt", "?", "?", "untracked"),
        ("changed.txt", " ", "M", "changed"),
        ("staged.txt", "A", " ", "staged"),
    ]
    for path, index_code, worktree_code, category in specs:
        entry = {
            "path": path,
            "original": None,
            "index": index_code,
            "worktree": worktree_code,
        }
        item = QListWidgetItem(path)
        item.setData(Qt.UserRole, entry)
        item.setData(Qt.UserRole + 2, category)
        status_list.addItem(item)
        item.setSelected(True)

    calls = []
    monkeypatch.setattr(
        window,
        "_git_stage_entries",
        lambda entries: calls.append(("stage", [entry["path"] for entry in entries])),
    )
    monkeypatch.setattr(
        window,
        "_git_unstage_entries",
        lambda entries: calls.append(("unstage", [entry["path"] for entry in entries])),
    )
    monkeypatch.setattr(
        window,
        "_git_remove_untracked_entries",
        lambda entries: calls.append(("remove", [entry["path"] for entry in entries])),
    )

    status_list._show_actions_for_item(status_list.item(2))

    assert status_list._hover_item is status_list.item(0)
    assert {
        name for name, button in status_list._hover_buttons.items()
        if not button.isHidden()
    } == {"stage", "unstage", "remove"}
    for action in ("stage", "unstage", "remove"):
        status_list._hover_buttons[action].click()

    assert calls == [
        ("stage", ["untracked.txt", "changed.txt"]),
        ("unstage", ["staged.txt"]),
        ("remove", ["untracked.txt"]),
    ]
    window.close()


def test_non_git_folder_omits_git_header_controls(tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    window = Window(tmp_path)

    assert window.git_pull_button is None
    assert window.git_commit_button is None
    assert window.git_push_button is None
    assert window.git_refresh_button is None
    assert window.git_page is None
    window.close()


def test_disabled_git_tab_still_ignores_folder_metadata(tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".stillpoint_folder_navigator.json").write_text(
        json.dumps({str(tmp_path): {"git_enabled": False}}),
        encoding="utf-8",
    )

    window = Window(tmp_path)

    assert window.git_page is None
    assert ".sp_folder/" in (tmp_path / ".gitignore").read_text(
        encoding="utf-8"
    ).splitlines()
    window.close()


def test_folder_header_terminal_button_opens_navigator_root(
        tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    opened = []
    monkeypatch.setattr(
        Window,
        "terminal",
        lambda self, folder: opened.append(Path(folder)),
    )
    window = Window(tmp_path)

    assert window.folder_panel_header.isAncestorOf(window.terminal_button)
    assert not window.terminal_button.icon().isNull()
    assert window.terminal_button.accessibleName() == "Open terminal here"

    window.terminal_button.click()

    assert opened == [tmp_path]
    window.close()


@pytest.mark.parametrize(
    ("platform", "expected_command"),
    [
        ("darwin", ["open", "-a", "Terminal"]),
        ("win32", ["cmd.exe", "/K", "cd", "/d"]),
        ("linux", ["native-test-terminal", "--fresh"]),
    ],
)
def test_folder_terminal_uses_native_platform_launcher(
        tmp_path, monkeypatch, app, platform, expected_command):
    import sp.app.folder_navigator.window as module
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(module.sys, "platform", platform)
    monkeypatch.setenv("TERMINAL", "native-test-terminal --fresh")
    clean_env = {"SP_TEST_CLEAN_ENV": "1"}
    monkeypatch.setattr(module, "external_process_environment", lambda: clean_env)
    calls = []
    monkeypatch.setattr(
        module.subprocess,
        "Popen",
        lambda command, **kwargs: calls.append((command, kwargs)),
    )
    window = Window(tmp_path)

    window.terminal(tmp_path)

    command, options = calls[-1]
    assert command[:len(expected_command)] == expected_command
    if platform == "darwin":
        assert command[-1] == str(tmp_path.resolve())
    else:
        assert options["cwd"] == str(tmp_path.resolve())
    assert options["env"] is clean_env
    window.close()


@pytest.mark.parametrize("dismiss_key", ["escape", "enter"])
def test_git_command_dialog_streams_terminal_output(tmp_path, qtbot, dismiss_key):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import GitCommandDialog

    dialog = GitCommandDialog(tmp_path, ["--version"], "Git Version")
    qtbot.addWidget(dialog)
    dialog.show()
    for _ in range(50):
        if dialog.ok_button.isEnabled():
            break
        QTest.qWait(100)
    assert dialog.ok_button.isEnabled()

    output = dialog.output.toPlainText()
    assert "$ git --version" in output
    assert "git version" in output
    assert "[git exited with code 0]" in output
    assert "background: #07110a" in dialog.output.styleSheet()
    QTest.keyClick(
        dialog,
        Qt.Key_Escape if dismiss_key == "escape" else Qt.Key_Return,
    )
    QTest.qWait(10)
    assert not dialog.isVisible()


def test_system_git_forces_native_arm_slice_on_apple_silicon(monkeypatch):
    import sp.app.folder_navigator.window as module

    monkeypatch.setattr(module, "_is_apple_silicon", lambda: True)
    monkeypatch.setattr(module.shutil, "which", lambda name: "/usr/bin/git")

    assert module._git_command("status", "--short") == [
        "/usr/bin/arch", "-arm64", "/usr/bin/git", "status", "--short",
    ]


def test_non_system_git_keeps_its_selected_executable(monkeypatch):
    import sp.app.folder_navigator.window as module

    monkeypatch.setattr(module, "_is_apple_silicon", lambda: True)
    monkeypatch.setattr(module.shutil, "which", lambda name: "/opt/homebrew/bin/git")

    assert module._git_command("status") == ["/opt/homebrew/bin/git", "status"]


def test_breadcrumb_reuses_segments_without_showing_detached_windows(app):
    from PySide6.QtWidgets import QToolButton
    from sp.app.ui.utility_header import CompactToolbarIdentity

    identity = CompactToolbarIdentity("Folder Navigator")
    identity.show()
    identity.set_breadcrumb([
        ("root", "root", "root"),
        ("first.txt", "first", "first"),
    ])
    widgets = list(identity._breadcrumb_widgets)
    selected = []
    identity.breadcrumbActivated.connect(selected.append)

    identity.set_breadcrumb([
        ("root", "root", "root"),
        ("second.txt", "second", "second"),
    ])
    assert identity._breadcrumb_widgets == widgets
    button = identity._breadcrumb_widgets[-1]
    assert isinstance(button, QToolButton)
    button.click()
    assert selected == ["second"]

    identity.set_breadcrumb([("root", "root", "root")])
    assert all(not widget.isVisible() for widget in widgets)
    assert all(widget.parent() is identity.breadcrumb_container for widget in widgets)
    identity.close()


def test_folder_navigator_process_disables_only_inprocess_mermaid_webengine(monkeypatch):
    from sp.app.folder_navigator.icon import configure_folder_navigator_process

    monkeypatch.delenv("SP_DISABLE_MERMAID_WEB_PREVIEW", raising=False)
    monkeypatch.delenv("SP_MERMAID_DISABLE_INPROCESS_WEBENGINE", raising=False)
    configure_folder_navigator_process()

    assert os.environ["SP_MERMAID_DISABLE_INPROCESS_WEBENGINE"] == "1"
    assert "SP_DISABLE_MERMAID_WEB_PREVIEW" not in os.environ


@pytest.mark.parametrize("suffix", [".py", ".md"])
def test_vi_escape_returns_editor_focus_to_selected_file(
        tmp_path, monkeypatch, app, suffix):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    import sp.app.folder_navigator.editors as editors
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(editors.config, "load_vi_mode_enabled", lambda: True)
    source = tmp_path / f"sample{suffix}"
    source.write_text("editor focus\n", encoding="utf-8")
    window = Window(tmp_path)
    window.show()
    index = window.model.index(str(source))
    window.tree.setCurrentIndex(index)
    window.tree.setFocus()
    QTest.keyClick(window.tree, Qt.Key_Return, Qt.ShiftModifier)
    app.processEvents()

    editor = window.active_tab().editor
    assert editor.hasFocus()

    QTest.keyClick(editor, Qt.Key_G, Qt.ShiftModifier)
    assert editor.textCursor().atEnd()
    QTest.keyClick(editor, Qt.Key_G)
    assert editor.textCursor().position() == 0

    cursor = editor.textCursor()
    cursor.setPosition(5)
    editor.setTextCursor(cursor)
    QTest.keyClick(editor, Qt.Key_I)
    QTest.keyClicks(editor, "new ")
    position = editor.textCursor().position()
    QTest.keyClick(editor, Qt.Key_Escape)
    app.processEvents()
    assert editor.hasFocus()
    assert editor.textCursor().position() == position
    QTest.keyClick(editor, Qt.Key_Escape)
    app.processEvents()
    assert editor.hasFocus()
    assert editor.textCursor().positionInBlock() == 0
    QTest.keyClick(editor, Qt.Key_Escape)
    app.processEvents()

    assert window.tree.hasFocus()
    assert window.tree.currentIndex() == index
    editor.document().setModified(False)
    window.close()


def test_source_editor_page_navigation_and_vi_page_chords(tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QTextCursor
    from PySide6.QtTest import QTest
    import sp.app.folder_navigator.editors as editors

    monkeypatch.setattr(editors.config, "load_vi_mode_enabled", lambda: True)
    editor = editors.SourceEditor("sample.py")
    editors.configure_source_editor(editor)
    editor.resize(500, 180)
    editor.setPlainText("\n".join(f"line {number}" for number in range(200)))
    editor.show()
    editor.moveCursor(QTextCursor.Start)
    editor.setFocus()
    app.processEvents()

    QTest.keyClick(editor, Qt.Key_PageDown)
    page_down_block = editor.textCursor().blockNumber()
    assert page_down_block > 0
    QTest.keyClick(editor, Qt.Key_PageUp)
    assert editor.textCursor().blockNumber() < page_down_block

    editor.moveCursor(QTextCursor.Start)
    QTest.keyClick(editor, Qt.Key_J, Qt.ControlModifier | Qt.ShiftModifier)
    chord_down_block = editor.textCursor().blockNumber()
    assert chord_down_block > 0
    QTest.keyClick(editor, Qt.Key_K, Qt.ControlModifier | Qt.ShiftModifier)
    assert editor.textCursor().blockNumber() < chord_down_block
    editor.close()


def test_source_editor_vi_selection_and_clipboard_commands(monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QTextCursor
    from PySide6.QtTest import QTest
    import sp.app.folder_navigator.editors as editors

    monkeypatch.setattr(editors.config, "load_vi_mode_enabled", lambda: True)
    editor = editors.SourceEditor("sample.py")
    editors.configure_source_editor(editor)
    editor.setPlainText("abc\ndef\nghi")
    editor.show()
    editor.moveCursor(QTextCursor.Start)
    editor.setFocus()

    QTest.keyClick(editor, Qt.Key_Right, Qt.ShiftModifier)
    assert editor.textCursor().selectedText() == "a"
    QTest.keyClick(editor, Qt.Key_C)
    assert app.clipboard().text() == "a"
    QTest.keyClick(editor, Qt.Key_X)
    assert editor.toPlainText() == "bc\ndef\nghi"
    QTest.keyClick(editor, Qt.Key_P)
    assert editor.toPlainText() == "abc\ndef\nghi"

    editor.moveCursor(QTextCursor.Start)
    QTest.keyClick(editor, Qt.Key_N, Qt.ShiftModifier)
    assert editor.textCursor().hasSelection()
    assert "abc" in editor.textCursor().selectedText()
    QTest.keyClick(editor, Qt.Key_U, Qt.ShiftModifier)
    assert not editor.textCursor().hasSelection()
    editor.close()


def test_source_editor_native_shift_arrow_selection_without_vi(monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QTextCursor
    from PySide6.QtTest import QTest
    import sp.app.folder_navigator.editors as editors

    monkeypatch.setattr(editors.config, "load_vi_mode_enabled", lambda: False)
    editor = editors.SourceEditor("sample.txt")
    editors.configure_source_editor(editor)
    editor.setPlainText("native selection")
    editor.show()
    editor.moveCursor(QTextCursor.Start)
    editor.setFocus()
    QTest.keyClick(editor, Qt.Key_Right, Qt.ShiftModifier)
    assert editor.textCursor().selectedText() == "n"
    editor.close()


def test_source_editor_vi_slash_opens_find_bar(tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    import sp.app.folder_navigator.editors as editors
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(editors.config, "load_vi_mode_enabled", lambda: True)
    source = tmp_path / "sample.txt"
    source.write_text("find this text\n", encoding="utf-8")
    window = Window(tmp_path)
    window.show()
    window.open_file(source)
    tab = window.active_tab()
    tab.editor.setFocus()

    QTest.keyClick(tab.editor, Qt.Key_Slash)
    app.processEvents()

    assert not tab.find_bar.isHidden()
    assert tab.find_query.hasFocus()
    assert tab.text_for_save() == "find this text\n"
    tab.editor.document().setModified(False)
    window.close()


@pytest.mark.parametrize("suffix", [".txt", ".md"])
def test_find_enter_cycles_results_and_escape_closes_bar(
        tmp_path, monkeypatch, app, suffix):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    source = tmp_path / f"sample{suffix}"
    source.write_text("needle one needle two\n", encoding="utf-8")
    window = Window(tmp_path)
    window.show()
    window.open_file(source, pinned=True)
    tab = window.active_tab()
    if suffix == ".md":
        window._schedule_markdown_preview(tab, immediate=True)

    tab._show_find()
    tab.find_query.setText("needle")
    QTest.keyClick(tab.find_query, Qt.Key_Return)
    app.processEvents()
    assert tab.editor.textCursor().selectionStart() == 0
    assert tab.find_query.hasFocus()

    QTest.keyClick(tab.find_query, Qt.Key_Return)
    app.processEvents()
    assert tab.editor.textCursor().selectionStart() == 11
    assert tab.find_query.hasFocus()

    QTest.keyClick(tab.find_query, Qt.Key_Escape)
    app.processEvents()
    assert tab.find_bar.isHidden()
    assert tab.editor.hasFocus()
    assert not window.tree.hasFocus()
    tab.editor.document().setModified(False)
    window.close()


def test_folder_and_editor_panels_show_active_focus_border(tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    source = tmp_path / "sample.txt"
    source.write_text("focus borders\n", encoding="utf-8")
    window = Window(tmp_path)
    window.show()
    window.open_file(source)
    app.processEvents()

    window.tree.setFocus()
    app.processEvents()
    rail_pane = window.rail.styleSheet().split("}", 1)[0]
    editor_pane = window.tabs.styleSheet().split("}", 1)[0]
    assert f"4px solid {window._folder_identity_accent}" in rail_pane
    assert f"4px solid {window._folder_identity_accent}" not in editor_pane

    window.active_tab().editor.setFocus()
    app.processEvents()
    rail_pane = window.rail.styleSheet().split("}", 1)[0]
    editor_pane = window.tabs.styleSheet().split("}", 1)[0]
    assert f"4px solid {window._folder_identity_accent}" not in rail_pane
    assert f"4px solid {window._folder_identity_accent}" in editor_pane
    window.active_tab().editor.document().setModified(False)
    window.close()


@pytest.mark.parametrize("choice", ["Save Changes", "Discard", "Cancel"])
def test_unsaved_file_dialog_defaults_to_save_and_accepts_keyboard_choice(
        tmp_path, monkeypatch, app, choice):
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from sp.app.folder_navigator.window import Window
    from sp.app.ui.save_changes_dialog import SaveChangesDialog

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    path = tmp_path / "note.txt"
    path.write_text("original", encoding="utf-8")
    window = Window(tmp_path)
    window.show()
    window.open_file(path, pinned=True)
    tab = window.active_tab()
    tab.editor.insertPlainText("edited")
    expected = tab.editor.toPlainText()
    errors = []

    def choose():
        dialog = QApplication.activeModalWidget()
        try:
            assert isinstance(dialog, SaveChangesDialog)
            QTest.qWait(20)
            assert dialog.defaultButton().text() == "Save Changes"
            assert dialog.defaultButton().hasFocus()
            key = Qt.Key_Down if choice == "Discard" else Qt.Key_K
            for _ in dialog.buttons():
                if QApplication.focusWidget().text() == choice:
                    break
                QTest.keyClick(QApplication.focusWidget(), key)
            assert QApplication.focusWidget().text() == choice
            QTest.keyClick(QApplication.focusWidget(), Qt.Key_Return)
        except BaseException as exc:
            errors.append(exc)
            if dialog is not None:
                dialog.reject()

    QTimer.singleShot(0, choose)
    window.close_tab(window.tabs.currentIndex())
    try:
        assert not errors
        assert window.tabs.count() == (1 if choice == "Cancel" else 0)
        assert path.read_text(encoding="utf-8") == (expected if choice == "Save Changes" else "original")
    finally:
        if window.active_tab() is not None:
            window.active_tab().editor.document().setModified(False)
        window.close()


def test_ctrl_shift_b_toggles_and_persists_folder_rail(
        tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    source = tmp_path / "sample.txt"
    source.write_text("rail toggle\n", encoding="utf-8")
    window = Window(tmp_path)
    window.show()
    window.open_file(source, pinned=True)
    window.tree.setFocus()
    app.processEvents()

    QTest.keyClick(window.tree, Qt.Key_B, Qt.ControlModifier | Qt.ShiftModifier)
    app.processEvents()
    assert window.rail.isHidden()
    assert window.active_tab().editor.hasFocus()
    assert not window.rail_visibility_action.isChecked()

    QTest.keyClick(
        window.active_tab().editor,
        Qt.Key_B,
        Qt.ControlModifier | Qt.ShiftModifier,
    )
    app.processEvents()
    assert not window.rail.isHidden()
    assert window.rail_visibility_action.isChecked()

    QTest.keyClick(
        window.active_tab().editor,
        Qt.Key_B,
        Qt.ControlModifier | Qt.ShiftModifier,
    )
    app.processEvents()
    assert window.rail.isHidden()
    window.active_tab().editor.document().setModified(False)
    window.close()

    restored = Window(tmp_path)
    assert restored.rail.isHidden()
    restored.close()


def test_collapsed_folder_rail_uses_minibar_and_reopens_selected_tab(
        tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    (tmp_path / ".git").mkdir()
    source = tmp_path / "sample.txt"
    source.write_text("minibar\n", encoding="utf-8")
    window = Window(tmp_path)
    window.show()
    window.open_file(source, pinned=True)
    app.processEvents()

    window._set_folder_rail_visible(False)
    app.processEvents()
    assert window.rail.isHidden()
    assert window.folder_rail_minibar.isVisible()
    assert window.folder_rail_container.width() == 28
    assert [
        window.folder_rail_minibar_bar.tabText(index)
        for index in range(window.folder_rail_minibar_bar.count())
    ] == ["Files", "Search", "Git"]

    window._expand_folder_rail_from_minibar(1)
    app.processEvents()
    assert not window.rail.isHidden()
    assert window.rail.currentIndex() == 1
    assert window.folder_rail_minibar.isHidden()
    window.active_tab().editor.document().setModified(False)
    window.close()


def test_window_activation_repairs_missing_folder_navigator_focus(
        tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    source = tmp_path / "sample.txt"
    source.write_text("activation focus\n", encoding="utf-8")
    window = Window(tmp_path)
    window.show()
    window.activateWindow()
    window.open_file(source, pinned=True)
    window.menuBar().setFocus()
    app.processEvents()

    window._repair_focus_after_activation()
    app.processEvents()
    assert window.active_tab().editor.hasFocus()

    window.active_tab().editor.document().setModified(False)
    window.close_tab(0)
    window._set_folder_rail_visible(False)
    window.menuBar().setFocus()
    window._repair_focus_after_activation()
    app.processEvents()
    assert not window.rail.isHidden()
    assert window.tree.hasFocus()
    window.close()


def test_specialized_editor_labels_are_extension_specific():
    from sp.app.folder_navigator.window import Window

    assert Window._specialized_editor_label(Path("diagram.puml")) == "Open with PlantUML Editor"
    assert Window._specialized_editor_label(Path("diagram.MMD")) == "Open with Mermaid Editor"
    assert Window._specialized_editor_label(Path("board.excalidraw")) == "Open Excalidraw"
    assert Window._specialized_editor_label(Path("notes.md")) is None


@pytest.mark.parametrize(
    ("suffix", "editor_label"),
    [
        (".puml", "Open with PlantUML Editor"),
        (".mmd", "Open with Mermaid Editor"),
    ],
)
def test_diagram_enter_focuses_preview_and_double_click_opens_editor(
        tmp_path, monkeypatch, app, suffix, editor_label):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    source = tmp_path / f"diagram{suffix}"
    source.write_text("diagram source\n", encoding="utf-8")
    window = Window(tmp_path)
    window.show()
    opened = []
    monkeypatch.setattr(window, "_open_specialized_editor", opened.append)
    monkeypatch.setattr(window, "_load_diagram_preview", lambda *_args, **_kwargs: None)
    index = window.model.index(str(source))
    window.tree.setCurrentIndex(index)
    window.tree.setFocus()

    QTest.keyClick(window.tree, Qt.Key_Return, Qt.ShiftModifier)
    assert opened == []
    tab = window.active_tab()
    assert tab.path == source
    assert tab.pinned
    from PySide6.QtGui import QImage
    image = QImage(2400, 1600, QImage.Format_ARGB32)
    image.fill(Qt.white)
    window._show_diagram_preview(source, window._diagram_preview_signature(source),
                                 None, image, None)
    app.processEvents()
    viewer = tab.viewer
    assert viewer.hasFocus(), (window.focusWidget(), window.tabs, tab.property("folderNavigatorPendingContentFocus"))
    viewer._vi_enabled = True
    viewer.actual()
    app.processEvents()
    for key, modifiers in ((Qt.Key_J, Qt.ShiftModifier), (Qt.Key_Down, Qt.ShiftModifier)):
        before = viewer.zoom
        QTest.keyClick(viewer, key, modifiers)
        assert viewer.zoom < before
    for key in (Qt.Key_K, Qt.Key_Up):
        before = viewer.zoom
        QTest.keyClick(viewer, key, Qt.ShiftModifier)
        assert viewer.zoom > before
    for key in (Qt.Key_J, Qt.Key_Down):
        bar = viewer.scroll.verticalScrollBar()
        bar.setValue(0)
        QTest.keyClick(viewer, key)
        assert bar.value() > 0
    window.tree.doubleClicked.emit(index)

    assert opened == [source]
    menu = window._create_tree_context_menu(index)
    labels = [action.text() for action in menu.actions() if not action.isSeparator()]
    assert labels[:3] == [
        editor_label,
        "Open File",
        "Open in Default Application",
    ]
    menu.deleteLater()
    window.close()


@pytest.mark.parametrize("suffix", [".puml", ".mmd"])
def test_diagram_context_open_file_replaces_preview_with_source_editor(
        tmp_path, monkeypatch, app, suffix):
    from sp.app.folder_navigator.editors import SourceEditor
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    source = tmp_path / f"diagram{suffix}"
    source.write_text("diagram source\n", encoding="utf-8")
    window = Window(tmp_path)
    monkeypatch.setattr(window, "_load_diagram_preview", lambda *_args, **_kwargs: None)
    window.show()
    window.open_file(source)
    assert window.active_tab().editor is None

    menu = window._create_tree_context_menu(window.model.index(str(source)))
    next(action for action in menu.actions() if action.text() == "Open File").trigger()
    app.processEvents()

    assert window.active_tab().path == source
    assert window.active_tab().pinned
    assert isinstance(window.active_tab().editor, SourceEditor)
    assert window.active_tab().editor.hasFocus()
    window.active_tab().editor.document().setModified(False)
    menu.deleteLater()
    window.close()


@pytest.mark.parametrize("suffix", [".puml", ".mmd"])
def test_diagram_selection_renders_preview_and_refreshes_after_disk_save(
        tmp_path, monkeypatch, app, suffix):
    import time
    from types import SimpleNamespace
    from PySide6.QtWidgets import QAbstractButton
    from sp.app.folder_navigator.window import ImageView, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    calls = []

    def render(_renderer, source, **_kwargs):
        calls.append(source)
        return SimpleNamespace(
            success=True,
            svg_content=(
                '<svg xmlns="http://www.w3.org/2000/svg" width="80" height="40">'
                '<rect width="80" height="40" fill="#4488cc"/></svg>'
            ),
            error_message=None,
            stderr=None,
        )

    if suffix == ".puml":
        monkeypatch.setattr(
            "sp.app.plantuml_renderer.PlantUMLRenderer.render_svg", render
        )
        initial = "@startuml\nA -> B\n@enduml\n"
        updated = "@startuml\nA -> C\n@enduml\n"
    else:
        monkeypatch.setattr(
            "sp.app.mermaid_renderer.MermaidRenderer.render_svg", render
        )
        monkeypatch.setattr(
            "sp.app.mermaid_renderer.MermaidRenderer.render_png",
            lambda *_args, **_kwargs: SimpleNamespace(
                success=False,
                png_bytes=None,
                error_message="PNG unavailable in test",
                stderr="",
            ),
        )
        initial = "flowchart TD\nA --> B\n"
        updated = "flowchart TD\nA --> C\n"
    path = tmp_path / f"diagram{suffix}"
    path.write_text(initial, encoding="utf-8")
    other = tmp_path / "notes.txt"
    other.write_text("ordinary preview", encoding="utf-8")
    window = Window(tmp_path)
    revealed = []
    window.reveal_tree = lambda selected: revealed.append(Path(selected))
    window.open_file(path)

    deadline = time.monotonic() + 2
    while not isinstance(getattr(window.active_tab(), "viewer", None), ImageView):
        assert time.monotonic() < deadline
        app.processEvents()
        time.sleep(.01)
    assert window.active_tab().editor is None
    assert calls == [initial]
    open_label = (
        "Open in PlantUML Editor" if suffix == ".puml"
        else "Open in Mermaid Editor"
    )
    buttons = {
        button.text(): button
        for button in window.active_tab().viewer.findChildren(QAbstractButton)
    }
    assert open_label in buttons
    assert "Fit" in buttons
    assert "1:1" in buttons
    assert "−" in buttons
    assert "+" in buttons
    assert "↓ Export" in buttons
    export_actions = {
        action.text(): action
        for action in window.active_tab().viewer._diagram_menu().actions()
        if not action.isSeparator()
    }
    assert set(export_actions) == {
        "Export as SVG…", "Export as PNG…", "Copy SVG", "Copy PNG",
        "Reveal in Folder", open_label,
    }
    export_actions["Copy PNG"].trigger()
    assert not app.clipboard().pixmap().isNull()
    export_actions["Copy SVG"].trigger()
    assert app.clipboard().text().startswith('<svg xmlns="http://www.w3.org/2000/svg"')
    export_actions["Reveal in Folder"].trigger()
    assert revealed == [path]
    assert "background-color: #ffffff" in window.active_tab().viewer.label.styleSheet()

    # Flyover tabs are disposable, but the expensive render is reusable while
    # the source fingerprint remains unchanged.
    window.open_file(other)
    assert window._index_for(path) == -1
    window.open_file(path)
    deadline = time.monotonic() + 2
    while not isinstance(getattr(window.active_tab(), "viewer", None), ImageView):
        assert time.monotonic() < deadline
        app.processEvents()
        time.sleep(.01)
    assert calls == [initial]
    assert next(iter(window.diagram_preview_cache.values()))[1] is not None

    path.write_text(updated, encoding="utf-8")
    window._refresh_disk()
    deadline = time.monotonic() + 2
    while calls != [initial, updated]:
        assert time.monotonic() < deadline
        app.processEvents()
        time.sleep(.01)
    assert isinstance(window.active_tab().viewer, ImageView)
    window.close()


def test_uncached_diagram_preview_uses_animated_loading_state(
        tmp_path, monkeypatch, app):
    import threading
    import time
    from types import SimpleNamespace
    from sp.app.folder_navigator.window import ImageView, PreviewLoadingView, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    started = threading.Event()
    release = threading.Event()

    def render(_renderer, _source, **_kwargs):
        started.set()
        release.wait(2)
        return SimpleNamespace(
            success=True,
            svg_content=(
                '<svg xmlns="http://www.w3.org/2000/svg" width="80" height="40">'
                '<rect width="80" height="40" fill="#4488cc"/></svg>'
            ),
            error_message=None,
            stderr=None,
        )

    monkeypatch.setattr(
        "sp.app.mermaid_renderer.MermaidRenderer.render_svg", render
    )
    monkeypatch.setattr(
        "sp.app.mermaid_renderer.MermaidRenderer.render_png",
        lambda *_args, **_kwargs: SimpleNamespace(
            success=False,
            png_bytes=None,
            error_message="PNG unavailable in test",
            stderr="",
        ),
    )
    path = tmp_path / "diagram.mmd"
    path.write_text("flowchart TD\nA --> B\n", encoding="utf-8")
    window = Window(tmp_path)
    window.open_file(path)

    deadline = time.monotonic() + 2
    while not started.is_set():
        assert time.monotonic() < deadline
        app.processEvents()
        time.sleep(.01)
    placeholder = window.active_tab().placeholder
    assert isinstance(placeholder, PreviewLoadingView)
    assert placeholder.timer.isActive()
    first_frame = placeholder.spinner.text()
    deadline = time.monotonic() + .5
    while placeholder.spinner.text() == first_frame and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.01)
    assert placeholder.spinner.text() != first_frame

    release.set()
    deadline = time.monotonic() + 2
    while not isinstance(getattr(window.active_tab(), "viewer", None), ImageView):
        assert time.monotonic() < deadline
        app.processEvents()
        time.sleep(.01)
    assert not placeholder.timer.isActive()
    window.close()


def test_diagram_render_failure_is_bounded_and_keeps_folder_rail_usable(
        tmp_path, monkeypatch, app):
    from PySide6.QtWidgets import QAbstractScrollArea, QPlainTextEdit, QSizePolicy
    from sp.app.folder_navigator.window import DiagramErrorView, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    path = tmp_path / "broken.mmd"
    path.write_text("@startuml\n" + ("participant VeryLongName\n" * 1000), encoding="utf-8")
    window = Window(tmp_path)
    monkeypatch.setattr(window, "_load_diagram_preview", lambda *_args, **_kwargs: None)
    window.resize(1100, 720)
    window.show()
    window.open_file(path)
    window.splitter.setSizes([280, 820])
    app.processEvents()
    rail_width_before = window.splitter.sizes()[0]

    error = "Mermaid render error: " + ("unrecognized source " * 5000)
    signature = window._diagram_preview_signature(path)
    window._show_diagram_preview(path, signature, None, None, error)
    app.processEvents()

    tab = window.active_tab()
    assert isinstance(tab.viewer, DiagramErrorView)
    assert error not in tab.notice.text()
    assert len(tab.viewer.details.toPlainText()) < len(error)
    assert "additional characters omitted" in tab.viewer.details.toPlainText()
    assert tab.viewer.details.lineWrapMode() == QPlainTextEdit.LineWrapMode.WidgetWidth
    assert (
        tab.viewer.details.sizeAdjustPolicy()
        == QAbstractScrollArea.SizeAdjustPolicy.AdjustIgnored
    )
    assert tab.viewer.sizePolicy().horizontalPolicy() == QSizePolicy.Policy.Ignored
    assert window.splitter.sizes()[0] >= min(200, rail_width_before)
    assert window.folder_rail_container.width() >= 80
    window.close()


@pytest.mark.parametrize(
    ("name", "preview_kind", "loader_name", "contents"),
    [
        ("report.docx", "document", "_load_document_preview", b"document"),
        ("data.csv", "table", "_load_delimited_preview", b"a,b\n1,2\n"),
        ("workbook.xlsx", "workbook", "_load_workbook_preview", b"workbook"),
        ("diagram.mmd", "diagram", "_load_diagram_preview", b"flowchart TD\nA --> B\n"),
    ],
)
def test_rich_preview_types_share_animated_loading_state(
        tmp_path, monkeypatch, app, name, preview_kind, loader_name, contents):
    from sp.app.folder_navigator.window import PreviewLoadingView, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    path = tmp_path / name
    path.write_bytes(contents)
    window = Window(tmp_path)
    setattr(window, loader_name, lambda *_args, **_kwargs: None)
    window.open_file(path, defer_enhancements=True)
    window.preview_hydration_timer.stop()
    window._hydrate_pending_preview()

    tab = window.active_tab()
    assert tab.preview_kind == preview_kind
    assert isinstance(tab.placeholder, PreviewLoadingView)
    assert tab.placeholder.timer.isActive()
    assert tab.placeholder.message.text()
    window.close()


def test_tree_flyovers_only_hydrate_the_diagram_selection_that_settles(
        tmp_path, monkeypatch, app):
    import time
    from types import SimpleNamespace
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import ImageView, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    calls = []

    def render(_renderer, source, **_kwargs):
        calls.append(source)
        return SimpleNamespace(
            success=True,
            svg_content=(
                '<svg xmlns="http://www.w3.org/2000/svg" width="80" height="40">'
                '<rect width="80" height="40" fill="#4488cc"/></svg>'
            ),
            error_message=None,
            stderr=None,
        )

    monkeypatch.setattr(
        "sp.app.plantuml_renderer.PlantUMLRenderer.render_svg", render
    )
    first = tmp_path / "first.puml"
    second = tmp_path / "second.puml"
    first_source = "@startuml\nA -> B\n@enduml\n"
    second_source = "@startuml\nA -> C\n@enduml\n"
    first.write_text(first_source, encoding="utf-8")
    second.write_text(second_source, encoding="utf-8")

    window = Window(tmp_path)
    window.preview_hydration_delay_ms = 80
    window.show()
    window.tree.setFocus()
    window.tree.setCurrentIndex(window.model.index(str(first)))
    assert window.active_tab().path == first
    assert not window.active_tab().property("folderPreviewHydrated")
    window.tree.setCurrentIndex(window.model.index(str(second)))
    assert window.active_tab().path == second
    assert calls == []

    deadline = time.monotonic() + 2
    while not isinstance(getattr(window.active_tab(), "viewer", None), ImageView):
        assert time.monotonic() < deadline
        QTest.qWait(10)
        app.processEvents()

    assert calls == [second_source]
    assert window.active_tab().property("folderPreviewHydrated")
    window.close()


def test_disposable_preview_queue_cancels_stale_work_before_it_starts(
        tmp_path, monkeypatch):
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    window = Window(tmp_path)
    window.preview_executor.shutdown(wait=False, cancel_futures=True)
    window.preview_executor = ThreadPoolExecutor(max_workers=1)
    blocker_started = threading.Event()
    release_blocker = threading.Event()
    calls = []

    def blocker():
        blocker_started.set()
        release_blocker.wait(2)

    window._submit_preview_job(blocker, kind="test", disposable=True)
    assert blocker_started.wait(1)
    stale = window._submit_preview_job(
        lambda: calls.append("stale"), kind="test", disposable=True
    )

    window._cancel_disposable_preview_jobs()
    current = window._submit_preview_job(
        lambda: calls.append("current"), kind="test", disposable=False
    )
    release_blocker.set()
    deadline = time.monotonic() + 2
    while not current.done() and time.monotonic() < deadline:
        time.sleep(.01)

    assert stale.cancelled()
    assert calls == ["current"]
    assert window.preview_metrics["test"]["completed"] == 2
    window.close()


def test_decoded_image_preview_is_reused_after_disposable_tab_is_replaced(
        tmp_path, monkeypatch, app):
    import time
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage, QImageReader
    from sp.app.folder_navigator.window import ImageView, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    path = tmp_path / "large.png"
    image = QImage(320, 240, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.blue)
    assert image.save(str(path), "PNG")
    other = tmp_path / "notes.txt"
    other.write_text("ordinary preview", encoding="utf-8")
    reads = []
    original_read = QImageReader.read

    def counted_read(reader):
        reads.append(reader.fileName())
        return original_read(reader)

    monkeypatch.setattr(QImageReader, "read", counted_read)
    window = Window(tmp_path)
    window.open_file(path)
    deadline = time.monotonic() + 2
    while not isinstance(getattr(window.active_tab(), "viewer", None), ImageView):
        assert time.monotonic() < deadline
        app.processEvents()
        time.sleep(.01)
    assert reads == [str(path)]

    window.open_file(other)
    window.open_file(path)
    deadline = time.monotonic() + 2
    while not isinstance(getattr(window.active_tab(), "viewer", None), ImageView):
        assert time.monotonic() < deadline
        app.processEvents()
        time.sleep(.01)
    assert reads == [str(path)]
    assert len(window.image_preview_cache) == 1
    assert window.preview_metrics["image"]["cache_hits"] == 1

    previous_viewer = window.active_tab().viewer
    image.fill(Qt.GlobalColor.red)
    assert image.save(str(path), "PNG")
    window._refresh_disk()
    deadline = time.monotonic() + 2
    while window.active_tab().viewer is previous_viewer:
        assert time.monotonic() < deadline
        app.processEvents()
        time.sleep(.01)
    assert reads == [str(path), str(path)]
    assert len(window.image_preview_cache) == 1
    window.close()


def test_image_tree_flyover_uses_thumbnail_then_zoom_loads_full_resolution(
        tmp_path, monkeypatch, app):
    import time
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage, QImageReader
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import (
        IMAGE_FLYOVER_MAX_PIXELS, ImageView, Window,
    )

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    path = tmp_path / "large.png"
    image = QImage(2000, 1500, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.darkCyan)
    assert image.save(str(path), "PNG")
    reads = []
    original_read = QImageReader.read

    def counted_read(reader):
        reads.append(reader.scaledSize())
        return original_read(reader)

    monkeypatch.setattr(QImageReader, "read", counted_read)
    window = Window(tmp_path)
    window.preview_hydration_delay_ms = 20
    window.show()
    window.tree.setCurrentIndex(window.model.index(str(path)))

    deadline = time.monotonic() + 3
    while not isinstance(getattr(window.active_tab(), "viewer", None), ImageView):
        assert time.monotonic() < deadline
        app.processEvents()
        time.sleep(.01)
    thumbnail = window.active_tab().viewer
    assert thumbnail.original.width() * thumbnail.original.height() <= IMAGE_FLYOVER_MAX_PIXELS
    assert window.active_tab().preview_image_quality == "thumbnail"
    assert not reads[0].isEmpty()

    window.tree.setFocus()
    QTest.keyClick(window.tree, Qt.Key_Return)
    QTest.qWait(30)
    assert thumbnail.hasFocus()
    QTest.keyClick(thumbnail, Qt.Key_Up, Qt.ShiftModifier)
    zoomed_width = thumbnail.original.width() * thumbnail.zoom
    deadline = time.monotonic() + 3
    while (getattr(window.active_tab(), "preview_image_quality", None) != "full"
           or window.active_tab().viewer is thumbnail):
        assert time.monotonic() < deadline
        app.processEvents()
        time.sleep(.01)
    assert window.active_tab().viewer.original.size() == image.size()
    assert window.active_tab().viewer.original.width() * window.active_tab().viewer.zoom == pytest.approx(zoomed_width)
    assert window.active_tab().viewer.hasFocus()
    assert reads[-1].isEmpty()
    assert len(window.image_preview_cache) == 2
    window.keep_open(window.tabs.currentIndex())
    app.processEvents()
    assert len(reads) == 2
    window.close()


def test_diagram_image_view_uses_standard_mouse_and_trackpad_navigation(
        tmp_path, app):
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QImage, QWheelEvent
    from sp.app.folder_navigator.window import ImageView

    path = tmp_path / "diagram.puml"
    path.write_text("@startuml\n@enduml\n", encoding="utf-8")
    image = QImage(1000, 1000, QImage.Format_ARGB32)
    image.fill(Qt.white)
    viewer = ImageView(
        path,
        image,
        canvas_color="#ffffff",
        svg_text='<svg xmlns="http://www.w3.org/2000/svg"/>',
    )
    viewer.resize(300, 300)
    viewer.show()
    app.processEvents()
    viewer.actual()
    app.processEvents()
    viewer.scroll.verticalScrollBar().setValue(100)

    trackpad = QWheelEvent(
        QPointF(10, 10), QPointF(10, 10), QPoint(0, -30), QPoint(),
        Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False,
    )
    viewer.label.wheelEvent(trackpad)
    assert viewer.scroll.verticalScrollBar().value() == 130
    assert viewer.zoom == 1.0

    mouse_wheel = QWheelEvent(
        QPointF(10, 10), QPointF(10, 10), QPoint(), QPoint(0, 120),
        Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False,
    )
    viewer.label.wheelEvent(mouse_wheel)
    assert viewer.zoom == pytest.approx(1.1)
    assert viewer.scroll.verticalScrollBar().value() > 130

    windows_trackpad = QWheelEvent(
        QPointF(10, 10), QPointF(10, 10), QPoint(), QPoint(0, -120),
        Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False,
    )
    viewer.label.wheelEvent(windows_trackpad)
    assert viewer.zoom == pytest.approx(1.1)
    assert viewer.hasFocus()
    viewer.close()


@pytest.mark.parametrize("suffix", [".puml", ".mmd"])
def test_interacting_with_diagram_preview_focuses_it_and_escape_returns_to_tree(
        tmp_path, monkeypatch, app, suffix):
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QImage, QWheelEvent
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import ImageView, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    source = tmp_path / f"diagram{suffix}"
    source.write_text("diagram source\n", encoding="utf-8")
    image = QImage(200, 100, QImage.Format_ARGB32)
    image.fill(Qt.white)
    window = Window(tmp_path)
    window.show()
    monkeypatch.setattr(window, "_load_diagram_preview", lambda *_args, **_kwargs: None)
    window.open_file(source)
    tab = window.active_tab()
    viewer = ImageView(
        source,
        image,
        canvas_color="#ffffff",
        svg_text='<svg xmlns="http://www.w3.org/2000/svg"/>',
    )
    tab.layout().addWidget(viewer)
    tab.viewer = viewer
    tab.placeholder.hide()
    app.processEvents()
    window.tree.setFocus()

    zoom = QWheelEvent(
        QPointF(10, 10), QPointF(10, 10), QPoint(), QPoint(0, 120),
        Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False,
    )
    viewer.label.wheelEvent(zoom)
    assert viewer.hasFocus()

    QTest.keyClick(viewer, Qt.Key_Escape)
    app.processEvents()
    assert window.tree.hasFocus()
    assert Path(window.model.filePath(window.tree.currentIndex())) == source
    window.close()


def test_diagram_preview_fits_window_until_manually_zoomed(tmp_path, app):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage
    from sp.app.folder_navigator.window import ImageView

    path = tmp_path / "diagram.mmd"
    path.write_text("flowchart TD\nA --> B\n", encoding="utf-8")
    image = QImage(80, 40, QImage.Format_ARGB32)
    image.fill(Qt.white)
    viewer = ImageView(path, image, fit_upscale=True)
    viewer.resize(400, 300)
    viewer.show()
    app.processEvents()
    assert viewer.zoom > 1

    first_zoom = viewer.zoom
    viewer.resize(600, 400)
    app.processEvents()
    assert viewer.zoom > first_zoom

    viewer.zoom_out()
    manual_zoom = viewer.zoom
    viewer.resize(500, 350)
    app.processEvents()
    assert viewer.zoom == pytest.approx(manual_zoom)

    viewer.fit()
    assert viewer.zoom > manual_zoom
    viewer.close()


def test_excalidraw_selection_uses_saved_png_preview(tmp_path, monkeypatch, app):
    import time
    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QPushButton
    from sp.app.folder_navigator.window import ImageView, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    path = tmp_path / "board.excalidraw"
    path.write_text('{"type":"excalidraw","elements":[]}', encoding="utf-8")
    preview = path.with_name(f"{path.name}.png")
    image = QImage(64, 48, QImage.Format.Format_ARGB32)
    image.fill(0xff4488cc)
    assert image.save(str(preview), "PNG")

    window = Window(tmp_path)
    window.open_file(path)
    deadline = time.monotonic() + 2
    while not isinstance(getattr(window.active_tab(), "viewer", None), ImageView):
        assert time.monotonic() < deadline
        app.processEvents()
        time.sleep(.01)

    assert window.active_tab().editor is None
    assert any(
        button.text() == "Open in Excalidraw Editor"
        for button in window.active_tab().viewer.findChildren(QPushButton)
    )
    other = tmp_path / "notes.txt"
    other.write_text("ordinary preview", encoding="utf-8")
    assert len(window.diagram_preview_cache) == 1
    window.open_file(other)
    assert window._index_for(path) == -1
    window.open_file(path)
    # A cache hit is scheduled onto the UI loop and launches no decoder job.
    assert window.diagram_preview_inflight == set()
    deadline = time.monotonic() + 2
    while not isinstance(getattr(window.active_tab(), "viewer", None), ImageView):
        assert time.monotonic() < deadline
        app.processEvents()
        time.sleep(.01)
    window.close()


def test_excalidraw_editor_url_targets_selected_vault_file(
        tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window

    vault = tmp_path / "vault"
    vault.mkdir()
    drawing = vault / "diagrams" / "board.excalidraw"
    drawing.parent.mkdir()
    drawing.write_text('{"type":"excalidraw","elements":[]}', encoding="utf-8")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("SP_FOLDER_NAVIGATOR_STILLPOINT_VAULT", str(vault))
    monkeypatch.setenv("SP_FOLDER_NAVIGATOR_API_BASE", "http://127.0.0.1:8765")
    monkeypatch.setenv("SP_FOLDER_NAVIGATOR_LOCAL_UI_TOKEN", "local token")
    window = Window(vault)

    assert window._excalidraw_editor_url(drawing) == (
        "http://127.0.0.1:8765/excalidraw/edit?"
        "path=%2Fdiagrams%2Fboard.excalidraw&token=local%20token"
    )
    window.close()


def test_excalidraw_editor_url_uses_scoped_grant_outside_vault(
        tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window

    vault = tmp_path / "vault"
    vault.mkdir()
    outside = tmp_path / "outside.excalidraw"
    outside.write_text('{"type":"excalidraw","elements":[]}', encoding="utf-8")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("SP_FOLDER_NAVIGATOR_STILLPOINT_VAULT", str(vault))
    monkeypatch.setenv("SP_FOLDER_NAVIGATOR_API_BASE", "http://127.0.0.1:8765")
    monkeypatch.setenv("SP_FOLDER_NAVIGATOR_LOCAL_UI_TOKEN", "local token")
    window = Window(tmp_path)
    grants = []
    monkeypatch.setattr(
        window,
        "_create_excalidraw_grant",
        lambda api_base, path: grants.append((api_base, path))
        or ("external:opaque-grant", "opaque-grant"),
    )

    url, grant = window._excalidraw_editor_url(outside, include_grant=True)

    assert grants == [("http://127.0.0.1:8765", outside.resolve())]
    assert url == (
        "http://127.0.0.1:8765/excalidraw/edit?"
        "path=external%3Aopaque-grant&token=local%20token"
    )
    assert grant == "opaque-grant"
    window.close()


@pytest.mark.parametrize(
    ("suffix", "expected_fragment"),
    [
        (".puml", "@startuml"),
        (".mmd", "flowchart TD"),
        (".excalidraw", '"type": "excalidraw"'),
    ],
)
def test_new_diagram_inline_name_preserves_extension_and_opens_editor(
        tmp_path, monkeypatch, app, suffix, expected_fragment):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    window = Window(tmp_path)
    opened = []
    monkeypatch.setattr(window, "_open_specialized_editor", opened.append)
    monkeypatch.setattr(
        window, "_load_diagram_preview", lambda _path, **_kwargs: None
    )
    window._begin_new_file(
        tmp_path,
        window.model.index(str(tmp_path)),
        diagram_suffix=suffix,
    )

    assert window.new_file_edit.text() == f"diagram{suffix}"
    assert window.new_file_edit.selectedText() == "diagram"
    QTest.keyClicks(window.new_file_edit, "architecture")
    QTest.keyClick(window.new_file_edit, Qt.Key_Return)
    app.processEvents()

    created = tmp_path / f"architecture{suffix}"
    assert created.is_file()
    assert expected_fragment in created.read_text(encoding="utf-8")
    assert opened == [created]
    assert window.active_tab().path == created
    window.close()


def test_folder_context_menu_exposes_all_new_diagram_actions(
        tmp_path, monkeypatch, app):
    from PySide6.QtWidgets import QMenu
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    window = Window(tmp_path)
    menu = QMenu(window)
    window._add_new_diagram_actions(
        menu, tmp_path, window.model.index(str(tmp_path))
    )

    assert [action.text() for action in menu.actions()] == [
        "New PlantUML Diagram",
        "New Mermaid Diagram",
        "New Excalidraw Diagram",
    ]
    window.close()


def test_file_context_menu_groups_actions_and_renames_open_file(
        tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    source = tmp_path / "notes.txt"
    source.write_text("hello", encoding="utf-8")
    window = Window(tmp_path)
    window.show()
    window.open_file(source, pinned=True)
    window.toggle_bookmark(source)
    window.catalog_db.upsert_paths([source])

    menu = window._create_tree_context_menu(window.model.index(str(source)))
    labels = [action.text() for action in menu.actions() if not action.isSeparator()]
    assert labels == [
        "Open", "Open in New Tab", "Keep Open", "Open in Default Application",
        "Rename…", "Make a Copy", "Delete File…", "Copy", "Paste", "New", "Add to AI Chat Context", "Remove Bookmark",
        "Reveal in File Manager", "Copy Path", "Open Terminal Here",
    ]
    new_menu = next(action.menu() for action in menu.actions() if action.text() == "New")
    assert [action.text() for action in new_menu.actions() if not action.isSeparator()] == [
        "File", "Folder", "New PlantUML Diagram", "New Mermaid Diagram",
        "New Excalidraw Diagram",
    ]

    rename_action = next(action for action in menu.actions() if action.text() == "Rename…")
    conflict = tmp_path / "taken.txt"
    conflict.write_text("keep", encoding="utf-8")
    rename_action.trigger()
    app.processEvents()
    edit = window.rename_file_edit
    assert edit.text() == "notes.txt"
    assert edit.selectedText() == "notes"
    assert edit.geometry().y() == window.tree.visualRect(window.model.index(str(source))).y()
    QTest.keyClicks(edit, "taken")
    QTest.keyClick(edit, Qt.Key_Return)
    assert source.exists() and conflict.read_text(encoding="utf-8") == "keep"
    assert window.rename_file_edit is edit

    QTest.keyClicks(edit, "renamed.txt")
    QTest.keyClick(edit, Qt.Key_Return)
    target = tmp_path / "renamed.txt"
    assert target.read_text(encoding="utf-8") == "hello"
    assert not source.exists()
    assert window.active_tab().path == target
    assert str(target) in window._bookmarks() and str(source) not in window._bookmarks()
    assert target in window.catalog_db.candidates("renamed", tmp_path)
    assert source not in window.catalog_db.candidates("notes", tmp_path)
    assert window.rename_file_edit is None
    menu.deleteLater()
    window.close()


def test_inline_rename_escape_keeps_file(tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    source = tmp_path / "notes.md"
    source.write_text("# Notes\n", encoding="utf-8")
    window = Window(tmp_path)
    window.show()
    window._rename_file(source)
    edit = window.rename_file_edit
    QTest.keyClicks(edit, "other")
    QTest.keyClick(edit, Qt.Key_Escape)
    app.processEvents()

    assert window.rename_file_edit is None
    assert source.exists()
    assert not (tmp_path / "other.md").exists()
    window.close()


@pytest.mark.parametrize("vi_enabled", [False, True])
def test_tree_keyboard_renames_file_and_folder(tmp_path, monkeypatch, app, vi_enabled):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / "root"
    folder = root / "old.folder"
    folder.mkdir(parents=True)
    source = folder / "notes.txt"
    source.write_text("hello", encoding="utf-8")
    window = Window(root)
    window.show()
    QTest.qWait(100)
    window.tree.vi_enabled = vi_enabled
    key = Qt.Key_R if vi_enabled else Qt.Key_F2
    window.open_file(source, pinned=True)
    window.reveal_tree(source)
    QTest.keyClick(window.tree, key)
    app.processEvents()
    assert window.rename_file_edit.hasFocus()
    assert window.rename_file_edit.selectedText() == "notes"
    QTest.keyClicks(window.rename_file_edit, "renamed")
    QTest.keyClick(window.rename_file_edit, Qt.Key_Return)
    renamed = folder / "renamed.txt"
    assert renamed.read_text(encoding="utf-8") == "hello"
    assert window.tree.hasFocus()
    assert window.model.filePath(window.tree.currentIndex()) == str(renamed)

    window.toggle_bookmark(folder)
    window.toggle_bookmark(renamed)
    window.reveal_tree(folder)
    window.active_tab().editor.insertPlainText("unsaved")
    QTest.keyClick(window.tree, key)
    assert window.rename_file_edit is None
    assert "Save changes" in window.statusBar().currentMessage()
    window.active_tab().editor.document().setModified(False)
    QTest.keyClick(window.tree, key)
    app.processEvents()
    assert window.rename_file_edit.selectedText() == "old.folder"
    QTest.keyClicks(window.rename_file_edit, "new-folder")
    QTest.keyClick(window.rename_file_edit, Qt.Key_Return)
    target = root / "new-folder"
    assert (target / renamed.name).read_text(encoding="utf-8") == "hello"
    assert window.active_tab().path == target / renamed.name
    assert set(window._bookmarks()) == {str(target), str(target / renamed.name)}
    assert window.tree.hasFocus()
    assert window.model.filePath(window.tree.currentIndex()) == str(target)
    QTest.keyClick(window.tree, key)
    app.processEvents()
    QTest.keyClick(window.rename_file_edit, Qt.Key_Escape)
    assert window.rename_file_edit is None
    assert window.tree.hasFocus()
    window.close()


def test_file_delete_confirms_and_protects_unsaved_tab(tmp_path, monkeypatch, app):
    from PySide6.QtWidgets import QMessageBox
    from sp.app.folder_navigator.window import NavigatorConfirmationDialog, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    source = tmp_path / "notes.txt"
    source.write_text("hello", encoding="utf-8")
    window = Window(tmp_path)
    window.open_file(source, pinned=True)
    window.toggle_bookmark(source)
    window.catalog_db.upsert_paths([source])
    moved = []
    monkeypatch.setattr(window, "_move_file_to_trash", lambda path: (moved.append(path), path.unlink(), True)[-1])
    monkeypatch.setattr(NavigatorConfirmationDialog, "question", lambda *args, **kwargs: QMessageBox.Cancel)
    window._delete_file(source)
    assert source.exists() and moved == []

    window.active_tab().editor.insertPlainText("unsaved")
    monkeypatch.setattr(NavigatorConfirmationDialog, "question", lambda *args, **kwargs: QMessageBox.Yes)
    window._delete_file(source)
    assert source.exists() and moved == []

    window.active_tab().editor.document().setModified(False)
    window._delete_file(source)
    assert moved == [source]
    assert not source.exists()
    assert window._index_for(source) == -1
    assert str(source) not in window._bookmarks()
    assert source not in window.catalog_db.candidates("notes", tmp_path)
    window.close()


@pytest.mark.parametrize(("name", "expected"), [("b.txt", "c.txt"), ("d.txt", "c.txt")])
def test_keyboard_delete_keeps_nearest_file_selected(tmp_path, monkeypatch, app, name, expected):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QMessageBox
    from sp.app.folder_navigator.window import NavigatorConfirmationDialog, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / "root"
    root.mkdir()
    for filename in ("a.txt", "b.txt", "c.txt", "d.txt"):
        (root / filename).write_text(filename, encoding="utf-8")
    window = Window(root)
    window.show()
    QTest.qWait(100)
    deleted = root / name
    window.open_file(deleted, pinned=True)
    window.reveal_tree(deleted)
    monkeypatch.setattr(NavigatorConfirmationDialog, "question", lambda *args: QMessageBox.Yes)
    monkeypatch.setattr(window, "_move_file_to_trash", lambda path: (path.unlink(), True)[1])

    QTest.keyClick(window.tree, Qt.Key_Delete)
    QTest.qWait(250)
    assert not deleted.exists()
    assert window.model.filePath(window.tree.currentIndex()) == str(root / expected)
    assert window.tree.hasFocus()
    assert window.active_tab().path == root / expected
    window.close()


def test_delete_selects_next_visible_folder_and_skips_removed_subtree(tmp_path, monkeypatch, app):
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QMessageBox
    from sp.app.folder_navigator.window import NavigatorConfirmationDialog, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / "root"
    first = root / "a-folder"
    next_folder = root / "b-folder"
    first.mkdir(parents=True)
    next_folder.mkdir()
    note = first / "note.txt"
    note.write_text("text", encoding="utf-8")
    window = Window(root)
    window.show()
    QTest.qWait(100)
    window.open_file(note, pinned=True)
    window.reveal_tree(note)
    window.reveal_tree(first)
    assert window.tree.isExpanded(window.model.index(str(first)))
    monkeypatch.setattr(NavigatorConfirmationDialog, "question", lambda *args: QMessageBox.Yes)
    monkeypatch.setattr(window, "_move_file_to_trash",
                        lambda path: (path.rename(tmp_path / "removed"), True)[1])

    window._delete_folder(first)
    QTest.qWait(250)
    assert not first.exists()
    assert window.model.filePath(window.tree.currentIndex()) == str(next_folder)
    assert window.tree.hasFocus()
    window.close()


def test_delete_only_child_selects_parent_folder(tmp_path, monkeypatch, app):
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QMessageBox
    from sp.app.folder_navigator.window import NavigatorConfirmationDialog, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / "root"
    folder = root / "folder"
    folder.mkdir(parents=True)
    note = folder / "note.txt"
    note.write_text("text", encoding="utf-8")
    window = Window(root)
    window.show()
    QTest.qWait(100)
    window.open_file(note, pinned=True)
    window.reveal_tree(note)
    monkeypatch.setattr(NavigatorConfirmationDialog, "question", lambda *args: QMessageBox.Yes)
    monkeypatch.setattr(window, "_move_file_to_trash", lambda path: (path.unlink(), True)[1])

    window._delete_file(note)
    QTest.qWait(250)
    assert window.model.filePath(window.tree.currentIndex()) == str(folder)
    assert window.tree.hasFocus()
    assert window.active_tab() is None
    window.close()


def test_partial_multifile_delete_selects_nearest_surviving_file(tmp_path, monkeypatch, app):
    from PySide6.QtCore import QItemSelectionModel
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QMessageBox
    from sp.app.folder_navigator.window import NavigatorConfirmationDialog, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / "root"
    root.mkdir()
    paths = [root / f"{letter}.txt" for letter in "abcd"]
    for path in paths:
        path.write_text(path.name, encoding="utf-8")
    window = Window(root)
    window.show()
    QTest.qWait(100)
    window.reveal_tree(paths[1])
    window.tree.selectionModel().select(window.model.index(str(paths[2])),
                                        QItemSelectionModel.Select | QItemSelectionModel.Rows)
    monkeypatch.setattr(NavigatorConfirmationDialog, "question", lambda *args: QMessageBox.Yes)

    def trash(path):
        if path != paths[1]:
            return False
        path.unlink()
        return True

    monkeypatch.setattr(window, "_move_file_to_trash", trash)
    window._delete_files(paths[1:3])
    QTest.qWait(250)
    assert not paths[1].exists()
    assert paths[2].exists()
    assert window.model.filePath(window.tree.currentIndex()) == str(paths[2])
    assert window.tree.hasFocus()
    window.close()


@pytest.mark.parametrize("folder", [False, True])
def test_delete_confirmation_supports_vi_navigation(tmp_path, monkeypatch, app, folder):
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QMessageBox
    from sp.app.folder_navigator.window import NavigatorConfirmationDialog, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / "root"
    root.mkdir()
    path = root / "target"
    if folder:
        nested = path / "nested" / "empty"
        nested.mkdir(parents=True)
        (path / ".hidden").write_text("hidden", encoding="utf-8")
        (nested.parent / "file.txt").write_text("contents", encoding="utf-8")
    else:
        path.write_text("contents", encoding="utf-8")
    window = Window(root)
    window.show()
    QTest.qWait(100)
    window.reveal_tree(path)
    moved = []
    destination = tmp_path / "trashed-target"

    def trash(item):
        moved.append(item)
        item.rename(destination)
        return True

    monkeypatch.setattr(window, "_move_file_to_trash", trash)
    errors = []

    def choose(confirm):
        dialog = QApplication.activeModalWidget()
        try:
            assert isinstance(dialog, NavigatorConfirmationDialog)
            QTest.qWait(20)
            cancel = dialog.button(QMessageBox.No if folder else QMessageBox.Cancel)
            yes = dialog.button(QMessageBox.Yes)
            if folder:
                assert "4 items" in dialog.text()
                assert "2 folders and 2 files" in dialog.text()
            assert dialog.defaultButton() is cancel
            assert cancel.hasFocus()
            QTest.keyClick(cancel, Qt.Key_J)
            assert yes.hasFocus()
            QTest.keyClick(yes, Qt.Key_K)
            assert cancel.hasFocus()
            if confirm:
                QTest.keyClick(cancel, Qt.Key_K)
                assert yes.hasFocus()
            QTest.keyClick(QApplication.focusWidget(), Qt.Key_Return)
        except BaseException as exc:
            errors.append(exc)
            if dialog is not None:
                dialog.reject()

    QTimer.singleShot(0, lambda: choose(False))
    QTest.keyClick(window.tree, Qt.Key_Delete)
    assert not errors
    assert not moved
    assert path.exists()
    QTimer.singleShot(0, lambda: choose(True))
    QTest.keyClick(window.tree, Qt.Key_Delete)
    assert not errors
    assert moved == [path]
    assert not path.exists()
    if folder:
        assert (destination / "nested" / "file.txt").is_file()
        assert (destination / ".hidden").is_file()
    else:
        assert destination.is_file()
    window.close()


def test_delete_empty_directory_moves_to_trash_without_confirmation(tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import NavigatorConfirmationDialog, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / "root"
    empty = root / "a-empty"
    neighbor = root / "b-neighbor"
    empty.mkdir(parents=True)
    neighbor.mkdir()
    window = Window(root)
    window.show()
    QTest.qWait(100)
    window.reveal_tree(empty)
    monkeypatch.setattr(NavigatorConfirmationDialog, "question", lambda *args: pytest.fail("Empty folder prompted"))
    monkeypatch.setattr(window, "_move_file_to_trash",
                        lambda path: (path.rename(tmp_path / "trashed"), True)[1])

    QTest.keyClick(window.tree, Qt.Key_Delete)
    QTest.qWait(150)
    assert not empty.exists()
    assert (tmp_path / "trashed").is_dir()
    assert window.model.filePath(window.tree.currentIndex()) == str(neighbor)
    window.close()


def test_delete_folder_with_only_hidden_file_still_requires_confirmation(tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QMessageBox
    from sp.app.folder_navigator.window import NavigatorConfirmationDialog, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / "root"
    folder = root / "folder"
    folder.mkdir(parents=True)
    hidden = folder / ".hidden"
    hidden.touch()
    window = Window(root)
    window.show()
    QTest.qWait(100)
    window.reveal_tree(folder)
    questions = []
    monkeypatch.setattr(NavigatorConfirmationDialog, "question",
                        lambda parent, title, text, buttons, default: questions.append((text, default)) or QMessageBox.No)
    monkeypatch.setattr(window, "_move_file_to_trash", lambda path: pytest.fail("Canceled deletion proceeded"))

    QTest.keyClick(window.tree, Qt.Key_Delete)
    assert questions == [(
        'Are you sure you want to move "folder" and the 1 item underneath it to Trash?\n\n0 folders and 1 file',
        QMessageBox.No,
    )]
    assert hidden.exists()
    window.close()


def test_count_folder_contents_does_not_follow_directory_links(tmp_path):
    from sp.app.folder_navigator.window import Window

    folder = tmp_path / "folder"
    folder.mkdir()
    elsewhere = tmp_path / "outside"
    elsewhere.mkdir()
    (elsewhere / "external.txt").touch()
    (folder / ".hidden").touch()
    (folder / "nested").mkdir()
    (folder / "nested" / "file.txt").touch()
    try:
        (folder / "link").symlink_to(elsewhere, target_is_directory=True)
    except OSError:
        pytest.skip("Directory symlinks are unavailable")
    assert Window._count_folder_contents(folder) == (1, 3)


def test_regular_folder_dialog_button_navigation_preserves_text_input(tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLineEdit, QVBoxLayout
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    window = Window(tmp_path)
    window.show()
    dialog = QDialog(window)
    layout = QVBoxLayout(dialog)
    field = QLineEdit()
    layout.addWidget(field)
    buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel | QDialogButtonBox.Help)
    layout.addWidget(buttons)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    buttons.button(QDialogButtonBox.Help).setEnabled(False)
    dialog.show()
    QTest.qWait(50)
    field.setFocus()
    QTest.keyClicks(field, "jk")
    assert field.text() == "jk"
    ok = buttons.button(QDialogButtonBox.Ok)
    cancel = buttons.button(QDialogButtonBox.Cancel)
    ok.setFocus()
    QTest.keyClick(ok, Qt.Key_J)
    assert cancel.hasFocus()
    QTest.keyClick(cancel, Qt.Key_K)
    assert ok.hasFocus()
    QTest.keyClick(ok, Qt.Key_J)
    QTest.keyClick(cancel, Qt.Key_Return)
    assert not dialog.isVisible()
    assert dialog.result() == QDialog.Rejected
    window.close()


def test_folder_file_dialog_navigation_stays_with_open_and_cancel_buttons(tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QDialog, QDialogButtonBox, QFileDialog
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    window = Window(tmp_path)
    window.show()
    dialog = QFileDialog(window, "Open Folder", str(tmp_path))
    dialog.setOption(QFileDialog.DontUseNativeDialog, True)
    dialog.setFileMode(QFileDialog.Directory)
    dialog.show()
    QTest.qWait(50)
    buttons = dialog.findChild(QDialogButtonBox)
    cancel = buttons.button(QDialogButtonBox.Cancel)
    open_button = buttons.button(QDialogButtonBox.Open)
    assert open_button.isEnabled()
    cancel.setFocus()
    QTest.keyClick(cancel, Qt.Key_J)
    assert open_button.hasFocus()
    QTest.keyClick(open_button, Qt.Key_K)
    assert cancel.hasFocus()
    QTest.keyClick(cancel, Qt.Key_Return)
    assert dialog.result() == QDialog.Rejected
    assert not dialog.isVisible()
    window.close()


def test_folder_context_menu_moves_subtree_to_trash(tmp_path, monkeypatch, app):
    from PySide6.QtWidgets import QMessageBox
    from sp.app.folder_navigator.window import NavigatorConfirmationDialog, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / "root"
    folder = root / "project"
    nested = folder / "drafts"
    sibling = root / "project-archive"
    nested.mkdir(parents=True)
    sibling.mkdir()
    note = nested / "note.txt"
    other = sibling / "note.txt"
    note.write_text("draft", encoding="utf-8")
    other.write_text("archive", encoding="utf-8")

    window = Window(root)
    try:
        window.open_file(other, pinned=True)
        window.open_file(note, pinned=True)
        tab = window.active_tab()
        for path in (folder, note, other):
            window.toggle_bookmark(path)
        window.state["expanded"] = [str(folder), str(nested), str(sibling)]
        window.catalog_db.upsert_paths([note, other])
        window.catalog_db.record_skipped_directories([(folder, 20), (nested, 40), (sibling, 60)], 0)
        menu = window._create_tree_context_menu(window.model.index(str(folder)))
        action = next(action for action in menu.actions() if action.text() == "Move Folder to Trash…")

        questions = []
        answer = QMessageBox.No

        def confirm(parent, title, prompt, buttons, default):
            questions.append((prompt, default))
            return answer

        destination = tmp_path / "recycled"
        moved = []
        trash_available = False

        def trash(path):
            moved.append(path)
            if trash_available:
                path.rename(destination)
            return trash_available

        monkeypatch.setattr(NavigatorConfirmationDialog, "question", confirm)
        monkeypatch.setattr(window, "_move_file_to_trash", trash)

        tab.editor.insertPlainText("unsaved")
        action.trigger()
        assert questions == moved == []
        assert "unsaved" in window.statusBar().currentMessage()
        tab.editor.document().setModified(False)

        action.trigger()
        assert questions == [(
            'Are you sure you want to move "project" and the 2 items underneath it to Trash?\n\n1 folder and 1 file',
            QMessageBox.No,
        )]
        assert moved == []
        assert note.is_file()

        answer = QMessageBox.Yes
        action.trigger()
        assert moved == [folder]
        assert note.is_file()
        assert window.active_tab() is tab
        assert "Could not move" in window.statusBar().currentMessage()

        trash_available = True
        action.trigger()
        assert moved == [folder, folder]
        assert (destination / "drafts" / note.name).read_text(encoding="utf-8") == "draft"
        assert not folder.exists()
        assert [tab.path for tab in window.all_tabs()] == [other]
        assert window._bookmarks() == [str(other)]
        assert window.state["expanded"] == [str(sibling)]
        assert window.catalog_db.candidates("note", root) == [other]
        assert window.catalog_db.skipped_directories() == [(sibling, 60)]
    finally:
        for tab in window.all_tabs():
            tab.editor.document().setModified(False)
        window.close()


def test_multiselect_context_menu_deletes_selected_files_with_one_confirmation(
        tmp_path, monkeypatch, app):
    from PySide6.QtCore import QItemSelectionModel
    from PySide6.QtWidgets import QMessageBox
    from sp.app.folder_navigator.window import NavigatorConfirmationDialog, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    files = [tmp_path / "one.txt", tmp_path / "two.txt"]
    for path in files:
        path.write_text(path.stem, encoding="utf-8")
    window = Window(tmp_path)
    window.show()
    app.processEvents()

    selection = window.tree.selectionModel()
    for path in files:
        selection.select(
            window.model.index(str(path)),
            QItemSelectionModel.Select | QItemSelectionModel.Rows,
        )
    menu = window._create_tree_context_menu(window.model.index(str(files[0])))
    labels = [action.text() for action in menu.actions() if not action.isSeparator()]
    assert "Delete File(s)..." in labels
    assert "Delete File…" not in labels

    questions = []
    monkeypatch.setattr(
        NavigatorConfirmationDialog,
        "question",
        lambda parent, title, prompt, *args: questions.append((title, prompt))
        or QMessageBox.Yes,
    )
    moved = []
    monkeypatch.setattr(
        window,
        "_move_file_to_trash",
        lambda path: (moved.append(path), path.unlink(), True)[-1],
    )
    next(action for action in menu.actions()
         if action.text() == "Delete File(s)...").trigger()

    assert questions == [("Delete Files", "Are you sure you want to delete the 2 files?")]
    assert moved == files
    assert all(not path.exists() for path in files)
    menu.deleteLater()
    window.close()


def test_multiselect_delete_aborts_when_any_selected_file_is_unsaved(
        tmp_path, monkeypatch, app):
    from PySide6.QtWidgets import QMessageBox
    from sp.app.folder_navigator.window import NavigatorConfirmationDialog, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    files = [tmp_path / "one.txt", tmp_path / "two.txt"]
    for path in files:
        path.write_text(path.stem, encoding="utf-8")
    window = Window(tmp_path)
    window.open_file(files[1], pinned=True)
    window.active_tab().editor.insertPlainText("unsaved")
    questions = []
    monkeypatch.setattr(
        NavigatorConfirmationDialog,
        "question",
        lambda *args, **kwargs: questions.append(args) or QMessageBox.Yes,
    )
    moved = []
    monkeypatch.setattr(window, "_move_file_to_trash", lambda path: moved.append(path) or True)

    window._delete_files(files)

    assert questions == []
    assert moved == []
    assert all(path.exists() for path in files)
    assert "selected files" in window.statusBar().currentMessage()
    window.active_tab().editor.document().setModified(False)
    window.close()


@pytest.mark.parametrize(
    ("suffix", "editor"), [(".puml", "plantuml"), (".mmd", "mermaid")]
)
@pytest.mark.parametrize("platform", ["linux", "win32", "darwin"])
def test_specialized_editor_uses_distinct_process_identity_on_every_platform(
        tmp_path, monkeypatch, app, suffix, editor, platform):
    from sp.app import diagram_editor_process
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(sys, "platform", platform)
    diagram = tmp_path / f"diagram{suffix}"
    diagram.write_text("diagram", encoding="utf-8")

    class FakeProcess:
        def poll(self):
            return None

        def terminate(self):
            pass

    launched = []
    monkeypatch.setattr(
        diagram_editor_process,
        "launch_diagram_editor_process",
        lambda kind, path, **options: launched.append(
            (kind, Path(path), options)
        ) or FakeProcess(),
    )
    window = Window(tmp_path)
    window.state["specialized_editor_geometry"] = {suffix: "saved-geometry"}
    window._open_specialized_editor(diagram)

    assert launched[0][:2] == (editor, diagram)
    assert launched[0][2]["geometry_scope"] == f"folder-navigator:{tmp_path}"
    assert launched[0][2]["initial_geometry"] == "saved-geometry"
    assert len(window.excalidraw_processes) == 1
    window.excalidraw_processes.clear()
    window.close()


@pytest.mark.parametrize("suffix", [".puml", ".mmd"])
def test_folder_navigator_specialized_editors_remember_resized_geometry(
        tmp_path, monkeypatch, app, suffix):
    from PySide6.QtWidgets import QMainWindow
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    navigator = Window(tmp_path)
    monkeypatch.setattr(navigator, "_persist", lambda: None)

    first = QMainWindow()
    first.resize(320, 240)
    navigator._restore_and_track_specialized_editor_geometry(first, suffix)
    first.resize(777, 555)
    navigator._save_specialized_editor_geometry(first, suffix)

    saved = navigator.state["specialized_editor_geometry"][suffix]
    assert saved
    assert navigator.specialized_geometry_timer.isSingleShot()
    assert navigator.specialized_geometry_timer.interval() == 400

    second = QMainWindow()
    second.resize(320, 240)
    navigator._restore_and_track_specialized_editor_geometry(second, suffix)
    assert second.size().width() == 777
    assert second.size().height() == 555
    first.removeEventFilter(navigator)
    second.removeEventFilter(navigator)
    first.close()
    second.close()
    navigator.close()


def test_excalidraw_launcher_uses_isolated_webengine_process_and_revokes_grant(
        tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("SP_DISABLE_EXCALIDRAW_WEBENGINE", raising=False)
    drawing = tmp_path / "diagram.excalidraw"
    drawing.write_text('{"type":"excalidraw","elements":[]}', encoding="utf-8")
    window = Window(tmp_path)
    monkeypatch.setattr(
        window,
        "_excalidraw_editor_url",
        lambda path, include_grant=False: (
            "http://127.0.0.1:8765/excalidraw/edit?path=external%3Agrant",
            "grant",
        ),
    )
    revoked = []
    refreshed = []
    monkeypatch.setattr(window, "_revoke_excalidraw_grant", revoked.append)
    monkeypatch.setattr(window, "_specialized_file_saved", refreshed.append)

    class FakeProcess:
        returncode = None

        def poll(self):
            return self.returncode

        def terminate(self):
            self.returncode = -15

    launched = {}
    process = FakeProcess()

    def fake_popen(command, **kwargs):
        launched.update(command=command, kwargs=kwargs)
        return process

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    window._open_specialized_editor(drawing)

    assert launched["command"][1:3] == ["-m", "sp.app.excalidraw_webview_process"]
    assert launched["command"][-2:] == ["--title", "Excalidraw - diagram.excalidraw"]
    assert len(window.excalidraw_processes) == 1
    assert window.excalidraw_process_timer.isActive()

    process.returncode = 0
    window._poll_excalidraw_processes()
    assert window.excalidraw_processes == []
    assert revoked == ["grant"]
    assert refreshed == [str(drawing)]
    assert not window.excalidraw_process_timer.isActive()
    window.close()


def test_specialized_editor_save_refreshes_existing_source_tab(
        tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    diagram = tmp_path / "diagram.puml"
    diagram.write_text("@startuml\nA -> B\n@enduml\n", encoding="utf-8")
    window = Window(tmp_path)
    window.open_file(diagram, pinned=True, force_text=True)
    tab = window.active_tab()
    assert "A -> B" in tab.editor.toPlainText()

    diagram.write_text("@startuml\nA -> C\n@enduml\n", encoding="utf-8")
    window._specialized_file_saved(str(diagram))
    app.processEvents()

    assert "A -> C" in tab.editor.toPlainText()
    assert "File reloaded after an external change" in tab.notice.text()
    tab.editor.document().setModified(False)
    window.close()


def test_inline_new_file_creates_and_opens_editor(tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    folder = tmp_path / "notes"
    folder.mkdir()
    window = Window(tmp_path)
    window.show()
    window._begin_new_file(folder, window.model.index(str(folder)))
    edit = window.new_file_edit

    QTest.keyClicks(edit, "new-note.txt")
    QTest.keyClick(edit, Qt.Key_Return)
    app.processEvents()

    created = folder / "new-note.txt"
    assert created.is_file()
    assert window.new_file_edit is None
    assert window.active_tab().path == created
    assert window.active_tab().pinned
    assert window.active_tab().editor.hasFocus()
    window.active_tab().editor.document().setModified(False)
    window.close()


def test_inline_new_file_cancels_prior_selection_preview(tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    previous = tmp_path / "previous.txt"
    previous.write_text("old", encoding="utf-8")
    folder = tmp_path / "notes"
    folder.mkdir()
    window = Window(tmp_path)
    window.show()
    app.processEvents()
    previous_index = window.model.index(str(previous))
    window.tree.setCurrentIndex(previous_index)
    window._tree_selected(previous_index, previous_index)
    assert window.pending_tree_markdown_path == previous

    window._begin_new_file(folder, window.model.index(str(folder)))
    QTest.keyClicks(window.new_file_edit, "new-note.txt")
    QTest.keyClick(window.new_file_edit, Qt.Key_Return)
    QTest.qWait(window.tree_source_open_delay_ms + 50)
    app.processEvents()

    created = folder / "new-note.txt"
    assert created.is_file()
    assert window.active_tab().path == created
    window.active_tab().editor.document().setModified(False)
    window.close()


def test_make_file_copy_uses_available_copy_name_and_opens_it(
        tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    source = tmp_path / "notes.md"
    source.write_text("# Notes\n", encoding="utf-8")
    first_copy = tmp_path / "notes-Copy.md"
    first_copy.write_text("existing", encoding="utf-8")
    window = Window(tmp_path)
    window.show()

    menu = window._create_tree_context_menu(window.model.index(str(source)))
    copy_action = next(action for action in menu.actions() if action.text() == "Make a Copy")
    copy_action.trigger()
    app.processEvents()

    created = tmp_path / "notes-Copy-2.md"
    assert created.read_text(encoding="utf-8") == "# Notes\n"
    assert window.active_tab().path == created
    assert window.active_tab().pinned
    assert window.active_tab().editor.hasFocus()
    assert created in window.catalog_db.candidates("Copy-2", tmp_path)
    assert "Created and opened notes-Copy-2.md" in window.statusBar().currentMessage()
    menu.deleteLater()
    window.active_tab().editor.document().setModified(False)
    window.close()


def test_make_file_copy_requires_open_dirty_file_to_be_saved(
        tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    source = tmp_path / "notes.txt"
    source.write_text("saved", encoding="utf-8")
    window = Window(tmp_path)
    window.open_file(source, pinned=True)
    window.active_tab().editor.insertPlainText("dirty")

    window._make_file_copy(source)

    assert not (tmp_path / "notes-Copy.txt").exists()
    assert "Save changes before copying" in window.statusBar().currentMessage()
    window.active_tab().editor.document().setModified(False)
    window.close()


def test_created_and_copied_files_are_sorted_without_manual_refresh(
        tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    alpha = tmp_path / "alpha.txt"
    alpha.write_text("alpha", encoding="utf-8")
    (tmp_path / "zulu.txt").write_text("zulu", encoding="utf-8")
    window = Window(tmp_path)
    window.show()
    QTest.qWait(100)
    window.tree.sortByColumn(0, Qt.AscendingOrder)

    window._make_file_copy(alpha)
    QTest.qWait(180)
    app.processEvents()
    root_index = window.tree.rootIndex()
    assert window.active_tab().path == tmp_path / "alpha-Copy.txt"
    names_after_copy = [
        window.model.fileName(window.model.index(row, 0, root_index))
        for row in range(window.model.rowCount(root_index))
    ]
    assert abs(
        names_after_copy.index("alpha-Copy.txt") - names_after_copy.index("alpha.txt")
    ) == 1
    assert names_after_copy[-1] == "zulu.txt"

    window._begin_new_file(tmp_path, root_index)
    QTest.keyClicks(window.new_file_edit, "middle.txt")
    QTest.keyClick(window.new_file_edit, Qt.Key_Return)
    QTest.qWait(180)
    app.processEvents()
    names_after_create = [
        window.model.fileName(window.model.index(row, 0, root_index))
        for row in range(window.model.rowCount(root_index))
    ]
    assert names_after_create.index("middle.txt") < names_after_create.index("zulu.txt")
    assert names_after_create[-1] == "zulu.txt"
    window.active_tab().editor.document().setModified(False)
    window.close()


def test_inline_new_file_escape_cancels(tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    window = Window(tmp_path)
    window.show()
    window._begin_new_file(tmp_path, window.model.index(str(tmp_path)))
    edit = window.new_file_edit
    QTest.keyClicks(edit, "cancel.txt")
    QTest.keyClick(edit, Qt.Key_Escape)
    app.processEvents()

    assert window.new_file_edit is None
    assert not (tmp_path / "cancel.txt").exists()
    window.close()


def test_inline_new_folder_creates_directory(tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    parent = tmp_path / "notes"
    parent.mkdir()
    window = Window(tmp_path)
    window.show()
    window._begin_new_file(
        parent, window.model.index(str(parent)), create_folder=True
    )
    edit = window.new_file_edit

    QTest.keyClicks(edit, "projects")
    QTest.keyClick(edit, Qt.Key_Return)
    QTest.qWait(120)
    app.processEvents()

    assert (parent / "projects").is_dir()
    assert window.new_file_edit is None
    assert window.active_tab() is None
    assert window.tree.hasFocus()
    window.close()


@pytest.mark.parametrize("vi_enabled", [False, True])
def test_tree_keyboard_create_folder_then_file(tmp_path, monkeypatch, app, vi_enabled):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / "project"
    root.mkdir()
    window = Window(root)
    window.show()
    QTest.qWait(100)
    window.tree.vi_enabled = vi_enabled
    window.tree.setFocus()
    folder_key = (Qt.Key_A, Qt.ShiftModifier) if vi_enabled else (
        Qt.Key_N, Qt.ControlModifier | Qt.AltModifier)
    file_key = (Qt.Key_A, Qt.NoModifier) if vi_enabled else (Qt.Key_N, Qt.ControlModifier)
    QTest.keyClick(window.tree, *folder_key)
    app.processEvents()
    assert window.new_file_edit.hasFocus()
    QTest.keyClicks(window.new_file_edit, "notes")
    QTest.keyClick(window.new_file_edit, Qt.Key_Return)
    folder = root / "notes"
    assert folder.is_dir()
    assert window.tree.hasFocus()
    assert window.model.filePath(window.tree.currentIndex()) == str(folder)

    QTest.keyClick(window.tree, *file_key)
    app.processEvents()
    assert window.new_file_directory == folder
    QTest.keyClicks(window.new_file_edit, "example.txt")
    QTest.keyClick(window.new_file_edit, Qt.Key_Return)
    app.processEvents()
    assert (folder / "example.txt").is_file()
    assert window.active_tab().path == folder / "example.txt"
    assert window.active_tab().editor.hasFocus()

    window.reveal_tree(folder / "example.txt")
    QTest.keyClick(window.tree, *file_key)
    app.processEvents()
    assert window.new_file_directory == folder
    QTest.keyClick(window.new_file_edit, Qt.Key_Escape)
    assert window.new_file_edit is None
    assert window.tree.hasFocus()
    window.close()


@pytest.mark.parametrize("vi_enabled", [False, True])
@pytest.mark.parametrize("filtered", [False, True])
def test_tree_keyboard_create_at_view_root_with_folder_selected(
        tmp_path, monkeypatch, app, vi_enabled, filtered):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / "project"
    scope = root / "subfolder" if filtered else root
    nested = scope / "nested"
    nested.mkdir(parents=True)
    window = Window(root)
    window.show()
    QTest.qWait(100)
    window.tree.vi_enabled = vi_enabled
    if filtered:
        window.apply_filter(scope)
    window.reveal_tree(nested)
    key = Qt.Key_A if vi_enabled else Qt.Key_N
    QTest.keyClick(window.tree, key, Qt.AltModifier | Qt.ShiftModifier)
    app.processEvents()
    assert window.new_file_directory == scope
    assert window.new_file_is_folder
    QTest.keyClicks(window.new_file_edit, "sibling")
    QTest.keyClick(window.new_file_edit, Qt.Key_Return)
    sibling = scope / "sibling"
    assert sibling.is_dir()
    assert window.model.filePath(window.tree.currentIndex()) == str(sibling)

    QTest.keyClick(window.tree, key, Qt.AltModifier)
    app.processEvents()
    assert window.new_file_directory == scope
    assert not window.new_file_is_folder
    QTest.keyClicks(window.new_file_edit, "top.txt")
    QTest.keyClick(window.new_file_edit, Qt.Key_Return)
    assert (scope / "top.txt").is_file()
    assert window.active_tab().path == scope / "top.txt"
    assert window.scope == scope
    window.close()


def test_empty_tree_context_new_folder_targets_displayed_level(
        tmp_path, monkeypatch, app):
    from PySide6.QtCore import QPoint, Qt, QTimer
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QMenu
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    window = Window(tmp_path)
    window.show()

    def choose_new_folder():
        menu = QApplication.activePopupWidget()
        assert isinstance(menu, QMenu)
        new_menu = next(action.menu() for action in menu.actions() if action.text() == "New")
        action = next(action for action in new_menu.actions() if action.text() == "Folder")
        action.trigger()
        menu.close()

    QTimer.singleShot(0, choose_new_folder)
    window._tree_menu(QPoint(window.tree.viewport().width() - 1,
                             window.tree.viewport().height() - 1))
    assert window.new_file_directory == tmp_path
    assert window.new_file_is_folder

    QTest.keyClicks(window.new_file_edit, "created-here")
    QTest.keyClick(window.new_file_edit, Qt.Key_Return)
    QTest.qWait(120)
    app.processEvents()

    assert (tmp_path / "created-here").is_dir()
    window.close()


def test_right_click_targets_tree_item_without_previewing_it(
        tmp_path, monkeypatch, app):
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    first = tmp_path / "first.txt"
    second = tmp_path / "second.txt"
    first.write_text("first", encoding="utf-8")
    second.write_text("second", encoding="utf-8")
    window = Window(tmp_path)
    window.show()
    window.open_file(first)
    window.reveal_tree(first)
    app.processEvents()

    first_index = window.model.index(str(first))
    second_index = window.model.index(str(second))
    window.tree.scrollTo(second_index)
    app.processEvents()
    point = window.tree.visualRect(second_index).center()
    event = QMouseEvent(
        QEvent.MouseButtonPress,
        QPointF(point),
        QPointF(window.tree.viewport().mapToGlobal(point)),
        Qt.RightButton,
        Qt.RightButton,
        Qt.NoModifier,
    )
    window.tree.mousePressEvent(event)
    app.processEvents()

    assert window.tree.currentIndex() == first_index
    assert window.active_tab().path == first
    assert window._index_for(second) == -1
    window.close()


def test_recent_tab_switcher_waits_for_modifier_release(tmp_path, monkeypatch, app):
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from sp.app.folder_navigator.window import Window
    from sp.app.ui.keyboard_shortcuts import history_cycle_modifier_release_key

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    paths = [tmp_path / name for name in ("first.txt", "second.txt", "third.txt")]
    for path in paths:
        path.write_text(path.stem, encoding="utf-8")
    window = Window(tmp_path)
    window.show()
    for path in paths:
        window.open_file(path, pinned=True)

    assert window.active_tab().path == paths[2]
    window.reveal_tree(paths[2])
    app.processEvents()
    assert window.tree.hasFocus()
    assert window.active_tab().path == paths[2]
    window._cycle_tab_popup(False)
    assert window.tab_switcher.isVisible()
    assert window.tab_switcher_tabs[window.tab_switcher_index].path == paths[1]
    assert window.active_tab().path == paths[2]

    window._cycle_tab_popup(False)
    assert window.tab_switcher_tabs[window.tab_switcher_index].path == paths[0]
    assert window.active_tab().path == paths[2]

    release = QKeyEvent(
        QEvent.KeyRelease,
        history_cycle_modifier_release_key(),
        Qt.NoModifier,
    )
    assert window.eventFilter(window, release)
    assert window.active_tab().path == paths[0]
    assert window.active_tab().editor.hasFocus()
    assert not window.tab_switcher.isVisible()
    for tab in window.all_tabs():
        tab.editor.document().setModified(False)
    window.close()


def test_recent_tab_picker_is_wide_and_left_aligned_for_long_paths(tmp_path, monkeypatch, app):
    from PySide6.QtCore import QPoint
    from sp.app.folder_navigator.window import Window
    from sp.app.ui.screen_positioning import popup_available_geometry

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    folder = tmp_path / "long_parent_folder_for_project_documents"
    folder.mkdir()
    long_path = folder / "a_long_descriptive_filename_for_a_project_document.txt"
    other = tmp_path / "other.txt"
    for path in (long_path, other):
        path.write_text(path.stem, encoding="utf-8")
    window = Window(tmp_path)
    window.resize(900, 650)
    window.show()
    window.open_file(long_path, pinned=True)
    window.open_file(other, pinned=True)
    app.processEvents()
    window._cycle_tab_popup(False)
    popup = window.tab_switcher
    origin = window.tabs.mapToGlobal(QPoint(0, 0))
    bounds = popup_available_geometry(anchor=origin, parent=window.tabs)
    assert popup.width() >= min(640, bounds.width() - 16)
    assert popup.width() >= min(window.tab_switcher_list.sizeHintForColumn(0) + 48, bounds.width() - 16)
    assert popup.x() <= origin.x() + 8
    assert bounds.contains(popup.geometry())
    assert long_path.name in window.tab_switcher_list.currentItem().text()
    assert folder.name in window.tab_switcher_list.currentItem().text()
    window._activate_tab_switcher_selection()
    window.close()


def test_tab_overflow_button_appears_when_tabs_are_squished_and_picks_tab(
        tmp_path, monkeypatch, app):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from sp.app.folder_navigator.window import Window
    from sp.app.ui.screen_positioning import clamp_popup_top_left, popup_available_geometry

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    paths = [tmp_path / f"project_document_with_long_name_{index}.txt" for index in range(4)]
    for path in paths:
        path.write_text(path.stem, encoding="utf-8")
    window = Window(tmp_path)
    window.resize(2200, 700)
    window.show()
    window._set_folder_rail_visible(False)
    if window.chat_panel is not None:
        window._set_chat_panel_visible(False, focus=False, persist=False)
    for path in paths:
        window.open_file(path, pinned=True)
    QTest.qWait(100)
    bar = window.tabs.tabBar()
    button = window.tab_overflow_button
    assert not button.isVisible()
    natural_width = bar.sizeHint().width()
    side_width = window.width() - window.tabs.width()

    window.resize(natural_width + side_width - 10, window.height())
    QTest.qWait(100)
    assert any(bar.tabRect(index).width() < bar.tabSizeHint(index).width()
               for index in range(bar.count()))
    assert button.isVisible()
    assert window.tabs.cornerWidget(Qt.TopLeftCorner) is button
    assert button.geometry().right() < bar.geometry().left()
    window.tree.vi_enabled = True
    QTest.mouseClick(button, Qt.LeftButton)
    app.processEvents()
    popup = window.tab_switcher
    assert QApplication.activePopupWidget() is popup
    assert popup.isVisible()
    anchor = button.mapToGlobal(QPoint(0, button.height()))
    bounds = popup_available_geometry(anchor=anchor, parent=window.tabs)
    assert popup.pos() == clamp_popup_top_left(anchor, popup.size(), bounds, margin=8)
    listing = window.tab_switcher_list
    labels = [listing.item(index).text() for index in range(listing.count())]
    assert len(labels) == len(paths)
    assert labels[0].startswith(paths[-1].name)
    assert listing.currentRow() == 0
    assert listing.item(0).font().bold()
    QTest.keyClick(listing, Qt.Key_J)
    assert listing.currentRow() == 1
    QTest.keyClick(listing, Qt.Key_K)
    assert listing.currentRow() == 0
    QTest.keyClick(listing, Qt.Key_Escape)
    assert not popup.isVisible()
    assert window.active_tab().path == paths[-1]

    window._cycle_tab_popup(False)
    assert window.tab_switcher is popup
    assert [listing.item(index).text() for index in range(listing.count())] == labels
    assert listing.currentRow() == 1
    popup.hide()
    QTest.mouseClick(button, Qt.LeftButton)
    app.processEvents()
    assert QApplication.activePopupWidget() is popup
    chosen = next(listing.item(index) for index, label in enumerate(labels) if label.startswith(paths[0].name))
    QTest.mouseClick(listing.viewport(), Qt.LeftButton, pos=listing.visualItemRect(chosen).center())
    app.processEvents()
    assert not popup.isVisible()
    assert window.active_tab().path == paths[0]
    assert window.active_tab().editor.hasFocus()

    window.resize(2200, 700)
    QTest.qWait(100)
    assert not button.isVisible()
    window.resize(natural_width + side_width - 10, window.height())
    QTest.qWait(100)
    assert button.isVisible()
    window.close_tab(window._index_for(paths[-1]))
    QTest.qWait(100)
    assert not button.isVisible()
    window.open_file(paths[-1], pinned=True)
    QTest.qWait(100)
    assert button.isVisible()
    window.close()


def test_tab_switcher_defers_source_and_markdown_enhancements_until_settled(
        tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    source = tmp_path / "first.py"
    markdown = tmp_path / "second.md"
    source.write_text("print('first')\n", encoding="utf-8")
    markdown.write_text("# Second\n", encoding="utf-8")
    window = Window(tmp_path)
    window.open_file(source, pinned=True, defer_enhancements=True)
    source_tab = window.active_tab()
    window.open_file(markdown, pinned=True, defer_enhancements=True)
    markdown_tab = window.active_tab()

    assert window.pending_markdown_preview is markdown_tab
    assert window.markdown_preview_timer.isActive()
    window._cycle_tab_popup(False)

    assert window.pending_markdown_preview is None
    assert not window.markdown_preview_timer.isActive()
    window._activate_tab_switcher_selection()

    assert window.active_tab() is source_tab
    assert window.pending_markdown_preview is source_tab
    assert window.markdown_preview_timer.isActive()
    for tab in window.all_tabs():
        tab.editor.document().setModified(False)
    window.close()


def test_mouse_clicking_tab_focuses_its_editor(tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    paths = [tmp_path / name for name in ("first.txt", "second.txt")]
    for path in paths:
        path.write_text(path.stem, encoding="utf-8")
    window = Window(tmp_path)
    window.show()
    for path in paths:
        window.open_file(path, pinned=True)
    window.tree.setFocus()
    app.processEvents()

    tab_bar = window.tabs.tabBar()
    QTest.mouseClick(tab_bar, Qt.LeftButton, pos=tab_bar.tabRect(0).center())
    app.processEvents()

    assert window.active_tab().path == paths[0]
    assert window.active_tab().editor.hasFocus()
    for tab in window.all_tabs():
        tab.editor.document().setModified(False)
    window.close()


def test_opening_flyover_does_not_reserialize_existing_markdown_tabs(
        tmp_path, monkeypatch, app):
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    markdown_paths = [tmp_path / f"notes-{index}.md" for index in range(3)]
    target = tmp_path / "target.txt"
    for path in markdown_paths:
        path.write_text("# Heading\n" + ("body\n" * 200), encoding="utf-8")
    target.write_text("target", encoding="utf-8")
    window = Window(tmp_path)
    for path in markdown_paths:
        window.open_file(path, pinned=True)

    for tab in window.all_tabs():
        monkeypatch.setattr(
            tab,
            "text_for_save",
            lambda: pytest.fail("existing Markdown tab was reserialized"),
        )

    window.open_file(target, defer_enhancements=True)

    assert window.active_tab().path == target
    window.active_tab().editor.document().setModified(False)
    window.close()


def test_dirty_tab_uses_attention_color_until_clean(tmp_path, monkeypatch, app):
    from PySide6.QtGui import QColor, QPalette
    from sp.app.folder_navigator.window import Window
    from sp.app.ui.theme import theme_value

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    path = tmp_path / "notes.txt"
    path.write_text("clean", encoding="utf-8")
    window = Window(tmp_path)
    window.open_file(path, pinned=True)
    tab = window.active_tab()
    index = window.tabs.indexOf(tab)
    assert tab.editor_status.isAncestorOf(tab.dirty_status)
    assert tab.dirty_status.text() == "●"
    assert tab.dirty_status.toolTip() == "All changes saved"
    assert theme_value("main_window.badge.clean_bg", "#81c784") in tab.dirty_status.styleSheet()

    tab.editor.document().setModified(False)
    tab.editor.insertPlainText(" changed")
    app.processEvents()
    assert window.tabs.tabText(index).startswith("● ")
    assert window.tabs.tabBar().tabTextColor(index) == QColor(
        str(theme_value("main_window.badge.dirty_bg", "#e57373"))
    )
    assert tab.dirty_status.toolTip() == "Unsaved changes"
    assert theme_value("main_window.badge.dirty_bg", "#e57373") in tab.dirty_status.styleSheet()

    assert window.save_tab(tab)
    app.processEvents()
    assert window.tabs.tabText(index) == path.name
    assert window.tabs.tabBar().tabTextColor(index) == window.tabs.tabBar().palette().color(
        QPalette.WindowText
    )
    assert tab.dirty_status.toolTip() == "All changes saved"
    assert theme_value("main_window.badge.clean_bg", "#81c784") in tab.dirty_status.styleSheet()

    tab.editor.setReadOnly(True)
    assert tab.dirty_status.text() == "O/"
    assert theme_value("main_window.badge.readonly_bg", "#9e9e9e") in tab.dirty_status.styleSheet()
    assert tab.file_status.text().endswith("Read-only")
    tab.editor.setReadOnly(False)
    assert tab.dirty_status.text() == "●"
    assert tab.dirty_status.toolTip() == "All changes saved"
    window.close()


def test_markdown_dirty_tab_tracks_transformed_buffer_and_saved_baseline(
        tmp_path, monkeypatch, app):
    from PySide6.QtGui import QColor, QPalette
    from sp.app.folder_navigator.window import Window
    from sp.app.ui.theme import theme_value

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    path = tmp_path / "notes.md"
    path.write_text("# Clean\n", encoding="utf-8")
    window = Window(tmp_path)
    window.open_file(path, pinned=True)
    tab = window.active_tab()
    index = window.tabs.indexOf(tab)

    # Editing immediately also exercises Markdown's display-symbol rewrite,
    # which does not produce the same modificationChanged sequence as a plain
    # text editor.
    tab.editor.insertPlainText("x")
    app.processEvents()
    assert tab.dirty
    assert window.tabs.tabText(index).startswith("● ")
    assert window.tabs.tabBar().tabTextColor(index) == QColor(
        str(theme_value("main_window.badge.dirty_bg", "#e57373"))
    )
    assert tab.dirty_status.toolTip() == "Unsaved changes"

    assert window.save_tab(tab)
    app.processEvents()
    assert window.statusBar().currentMessage() == "Saved"
    assert tab.notice.isHidden()
    assert not tab.dirty
    assert window.tabs.tabText(index) == path.name
    assert window.tabs.tabBar().tabTextColor(index) == window.tabs.tabBar().palette().color(
        QPalette.WindowText
    )
    assert tab.dirty_status.toolTip() == "All changes saved"

    tab.editor.insertPlainText("y")
    app.processEvents()
    assert tab.dirty
    assert window.tabs.tabText(index).startswith("● ")
    assert tab.dirty_status.toolTip() == "Unsaved changes"
    tab.editor.document().setModified(False)
    window.close()


def test_rename_keeps_csv_text_editor(tmp_path, monkeypatch, app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    source = tmp_path / "data.csv"
    source.write_text("name,value\none,1\n", encoding="utf-8")
    window = Window(tmp_path)
    window.show()
    window.open_file(source, pinned=True, force_text=True)
    window._rename_file(source)
    edit = window.rename_file_edit
    edit.setText("renamed.csv")
    QTest.keyClick(edit, Qt.Key_Return)
    app.processEvents()
    tab = window.active_tab()
    assert tab.path == tmp_path / "renamed.csv"
    assert tab.editor is not None
    assert tab.editor.toPlainText() == "name,value\none,1\n"
    assert not tab.dirty
    window.close()


@pytest.mark.parametrize("folder", [False, True])
def test_tree_clipboard_copies_files_and_folders(tmp_path, monkeypatch, app, folder):
    from PySide6.QtWidgets import QApplication
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    source = tmp_path / ("source" if folder else "source.txt")
    if folder:
        source.mkdir()
        (source / "nested.txt").write_text("hello")
    else:
        source.write_text("hello")
    target = tmp_path / "destination"
    target.mkdir()
    window = Window(tmp_path)
    monkeypatch.setattr(window.executor, "submit", lambda job: job())
    window._copy_tree_path(source)
    window._paste_tree_paths(target)
    copied = target / source.name
    content = copied / "nested.txt" if folder else copied
    assert content.read_text() == "hello"
    content.write_text("keep")
    window._paste_tree_paths(target)
    assert content.read_text() == "keep"
    assert source.exists()
    QApplication.clipboard().clear()
    window.close()


def test_folder_markdown_context_menu_pastes_clipboard_image(tmp_path, monkeypatch, app):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtGui import QImage
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    path = tmp_path / "Page.md"
    path.write_text("# Page\n")
    window = Window(tmp_path)
    window.open_file(path, pinned=True)
    tab = window.active_tab()
    image = QImage(20, 10, QImage.Format_RGB32)
    image.fill(Qt.red)
    app.clipboard().setImage(image)
    menu = window._create_editor_context_menu(tab, QPoint())
    paste = next(action for action in menu.actions() if action.objectName() == "pasteImageAction")
    paste.trigger()
    assert len(list(tmp_path.rglob("*.png"))) == 1
    assert ".png" in tab.editor.to_markdown()
    tab.editor.document().setModified(False)
    window.close()
