from pathlib import Path
import pytest

from PySide6.QtCore import QDate, Qt
from PySide6.QtTest import QTest

from sp.app.ui.journal_picker import JournalPagePicker
from sp.app.ui.main_window import OPEN_ROLE


def double_click_date(picker, date):
    from PySide6.QtWidgets import QTableView
    calendar = picker.journal.calendar
    calendar.setSelectedDate(date)
    view = calendar.findChild(QTableView, "qt_calendar_calendarview")
    selected = view.currentIndex()
    assert selected.data() == date.day()
    target = view.visualRect(selected).center()
    QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=target)
    assert picker.isVisible()
    QTest.mouseDClick(view.viewport(), Qt.LeftButton, pos=target)


def wait_for(predicate):
    for _ in range(300):
        if predicate():
            return
        QTest.qWait(10)
    assert predicate()


def prepare(window, monkeypatch):
    paths = [
        "/Journal/2026/12/05/05.md", "/Journal/2026/12/06/06.md",
        "/Journal/2026/12/05/Alpha/Alpha.md", "/Journal/2026/12/05/Group/Beta/Beta.md",
    ]
    for path in paths:
        file = Path(window.vault_root) / path.lstrip("/")
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("# Journal\n")

    def node(path, children=()):
        name = path.rsplit("/", 1)[-1]
        return dict(name=name, path=path, open_path=f"{path}/{name}.md", children=list(children))

    root = "/Journal/2026/12"
    tree = [node("/Journal", [node("/Journal/2026", [node(root, [
        node(root + "/05", [node(root + "/05/Alpha"), node(root + "/05/Group", [node(root + "/05/Group/Beta")])]),
        node(root + "/06"),
    ])])])]
    original_get = window.http.get
    requests = []

    def get(path, params=None):
        requests.append((path, params))
        if path == "/api/vault/tree" and params.get("path") == "/Journal":
            from tests.conftest import _TestHttpResponse
            return _TestHttpResponse(payload={"tree": tree}, url="http://localhost" + path)
        return original_get(path, params=params)

    monkeypatch.setattr(window.http, "get", get)
    monkeypatch.setattr(window, "_resolve_template_path", lambda *args, **kwargs: Path(window.vault_root) / "missing-template.md")
    window._journal_calendar_enabled = True
    window._show_journal_in_nav = False
    window.editor.set_vi_mode_enabled(True)
    window._open_file(paths[0])
    return paths, requests


def key(picker, key, modifiers=Qt.NoModifier):
    QTest.keyClick(picker.windowHandle(), key, modifiers)
    QTest.qWait(20)


def test_journal_popup_keyboard_navigation_and_opening(main_window, monkeypatch):
    paths, requests = prepare(main_window, monkeypatch)
    main_window._set_reading_view_enabled(True)
    main_window.reading_view.set_vi_enabled(True)
    main_window.reading_view.focus_reader()
    before = set(Path(main_window.vault_root).rglob("*"))
    QTest.keyClick(main_window.reading_view.browser, Qt.Key_V)
    picker = main_window._quick_vault_picker
    assert isinstance(picker, JournalPagePicker)
    wait_for(lambda: picker.journal.pages.count() == 2)
    assert picker.isVisible()
    assert picker.journal.calendar.selectedDate() == QDate(2026, 12, 5)
    assert picker.tree.model() is None
    assert not any(path == "/api/vault/tree" and params.get("path") == "/Journal" for path, params in requests)
    key(picker, Qt.Key_J)
    assert picker.journal.calendar.selectedDate() == QDate(2026, 12, 12)
    assert main_window.current_path == paths[0]
    key(picker, Qt.Key_K)
    key(picker, Qt.Key_Right)
    assert picker.journal.calendar.selectedDate() == QDate(2026, 12, 6)
    key(picker, Qt.Key_Left)
    key(picker, Qt.Key_BracketRight)
    assert picker.journal.calendar.selectedDate() == QDate(2027, 1, 5)
    key(picker, Qt.Key_PageUp)
    assert picker.journal.calendar.selectedDate() == QDate(2026, 12, 5)
    wait_for(lambda: picker.journal.pages.count() == 2)
    key(picker, Qt.Key_J, Qt.ControlModifier | Qt.ShiftModifier)
    assert picker.journal.calendar.selectedDate() == QDate(2026, 12, 5)
    assert picker.journal.pages.currentItem().data(Qt.UserRole) == paths[2]
    key(picker, Qt.Key_J, Qt.MetaModifier | Qt.ShiftModifier)
    assert picker.journal.pages.currentItem().data(Qt.UserRole) == paths[3]
    key(picker, Qt.Key_K, Qt.ControlModifier | Qt.ShiftModifier)
    assert picker.journal.pages.currentItem().data(Qt.UserRole) == paths[2]
    key(picker, Qt.Key_V)
    assert picker.tree.currentIndex().data(OPEN_ROLE) == paths[2]
    key(picker, Qt.Key_V)
    assert picker._target_pane == "child"
    assert picker.journal.pages.currentItem().data(Qt.UserRole) == paths[2]
    assert main_window.current_path == paths[0]
    assert set(Path(main_window.vault_root).rglob("*")) == before
    key(picker, Qt.Key_Return, Qt.ShiftModifier)
    wait_for(lambda: picker.isVisible() and picker.journal.pages.hasFocus())
    assert main_window.current_path == paths[2]
    assert main_window._reading_view_enabled
    key(picker, Qt.Key_Tab)
    assert picker._target_pane == "date"
    key(picker, Qt.Key_Tab, Qt.ShiftModifier)
    assert picker._target_pane == "child"
    key(picker, Qt.Key_J, Qt.ControlModifier | Qt.ShiftModifier)
    key(picker, Qt.Key_Return)
    wait_for(lambda: main_window.reading_view.browser.hasFocus())
    assert not picker.isVisible()
    assert main_window.current_path == paths[3]
    assert main_window._reading_view_enabled


@pytest.mark.parametrize("reading", [False, True])
@pytest.mark.parametrize("day", [6, 7])
def test_day_double_click_opens_page_and_closes_picker(main_window, monkeypatch, reading, day):
    prepare(main_window, monkeypatch)
    main_window._set_reading_view_enabled(reading)
    if reading:
        main_window.reading_view.set_vi_enabled(True)
    main_window._show_quick_vault_picker()
    picker = main_window._quick_vault_picker
    assert isinstance(picker, JournalPagePicker)
    double_click_date(picker, QDate(2026, 12, day))
    target = f"/Journal/2026/12/{day:02d}/{day:02d}.md"
    wait_for(lambda: main_window.current_path == target and not picker.isVisible())
    surface = main_window.reading_view.browser if reading else main_window.editor
    wait_for(surface.hasFocus)
    assert main_window._reading_view_enabled == reading
    if day == 7:
        assert target in main_window.virtual_pages
        assert not (Path(main_window.vault_root) / target.lstrip("/")).exists()


def test_canceled_double_click_keeps_journal_picker_and_page(main_window, monkeypatch):
    paths, _ = prepare(main_window, monkeypatch)
    main_window._show_quick_vault_picker()
    picker = main_window._quick_vault_picker
    monkeypatch.setattr(main_window, "_save_before_page_transition", lambda *_: False)
    double_click_date(picker, QDate(2026, 12, 6))
    wait_for(lambda: picker.isVisible() and picker.journal.calendar.hasFocus())
    assert main_window.current_path == paths[0]


def test_journal_popup_folder_fallback_and_non_vi_shortcut(main_window, monkeypatch):
    paths, _ = prepare(main_window, monkeypatch)
    main_window._show_quick_vault_picker()
    picker = main_window._quick_vault_picker
    key(picker, Qt.Key_L)
    assert picker.journal.calendar.selectedDate() == QDate(2026, 12, 6)
    key(picker, Qt.Key_V)
    assert picker.stack.currentIndex() == 1
    assert picker.tree.currentIndex().data(OPEN_ROLE) == paths[1]
    assert not main_window._show_journal_in_nav
    key(picker, Qt.Key_V)
    assert picker.stack.currentIndex() == 0
    assert picker.journal.calendar.selectedDate() == QDate(2026, 12, 6)
    main_window.editor.set_vi_mode_enabled(False)
    key(picker, Qt.Key_V)
    assert picker.stack.currentIndex() == 0
    key(picker, Qt.Key_V, Qt.ControlModifier | Qt.AltModifier)
    assert picker.stack.currentIndex() == 1
    key(picker, Qt.Key_Return, Qt.ShiftModifier)
    wait_for(lambda: picker.isVisible() and picker.tree.hasFocus())
    assert main_window.current_path == paths[1]
    key(picker, Qt.Key_V, Qt.ControlModifier | Qt.AltModifier)
    assert picker.stack.currentIndex() == 0
    key(picker, Qt.Key_Left)
    key(picker, Qt.Key_Tab)
    wait_for(lambda: picker.journal.pages.count() == 2)
    key(picker, Qt.Key_Down)
    assert picker.journal.calendar.selectedDate() == QDate(2026, 12, 5)
    key(picker, Qt.Key_Escape)
    wait_for(lambda: main_window.editor.hasFocus())
    assert main_window.current_path == paths[1]
    assert not picker.isVisible()


def test_journal_popup_opens_virtual_dates_and_preserves_canceled_navigation(main_window, monkeypatch):
    paths, _ = prepare(main_window, monkeypatch)
    main_window._show_quick_vault_picker()
    picker = main_window._quick_vault_picker
    key(picker, Qt.Key_L)
    key(picker, Qt.Key_L)
    assert picker.journal.calendar.selectedDate() == QDate(2026, 12, 7)
    assert not (Path(main_window.vault_root) / "Journal/2026/12/07").exists()
    monkeypatch.setattr(main_window, "_save_before_page_transition", lambda *_: False)
    key(picker, Qt.Key_Return)
    wait_for(lambda: picker.isVisible() and picker.journal.calendar.hasFocus())
    assert main_window.current_path == paths[0]
    monkeypatch.setattr(main_window, "_save_before_page_transition", lambda *_: True)
    key(picker, Qt.Key_Return, Qt.ShiftModifier)
    wait_for(lambda: picker.isVisible() and picker.journal.calendar.hasFocus())
    assert main_window.current_path == "/Journal/2026/12/07/07.md"
    assert main_window.current_path in main_window.virtual_pages
    assert not (Path(main_window.vault_root) / "Journal/2026/12/07").exists()
    content = main_window.editor.toPlainText()
    key(picker, Qt.Key_Return)
    wait_for(lambda: main_window.editor.hasFocus())
    assert not picker.isVisible()
    assert main_window.editor.toPlainText() == content
