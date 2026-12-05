from pathlib import Path
from types import SimpleNamespace
import threading

import httpx
import pytest
from PySide6.QtCore import QDate, Qt
from PySide6.QtTest import QTest

from sp.app import config
from sp.app.ui.journal_navigator import JournalNavigator, journal_date, load_journal_navigation


def page(root, path):
    target = root / path.lstrip("/")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("# Notes\n", encoding="utf-8")
    return target


def wait_for(predicate):
    for _ in range(200):
        if predicate():
            break
        QTest.qWait(10)
    assert predicate()


def test_local_journal_data_is_bounded_and_does_not_create_files(tmp_path):
    page(tmp_path, "/Journal/2026/12/05/05.md")
    page(tmp_path, "/Journal/2026/12/04/04.txt")
    page(tmp_path, "/Journal/2026/12/05/Planning/Planning.md")
    page(tmp_path, "/Journal/2026/12/05/Planning/Planning.txt")
    page(tmp_path, "/Journal/2026/12/05/Planning/Next Steps/Next Steps.md")
    page(tmp_path, "/Journal/2026/12/05/.private/hidden.md")
    before = set(tmp_path.rglob("*"))
    days, children = load_journal_navigation(tmp_path, None, False, 2026, 12, (2026, 12, 5))
    assert set(days) == {4, 5}
    assert children == [
        ("Planning", "/Journal/2026/12/05/Planning/Planning.md"),
        ("Planning:Next_Steps", "/Journal/2026/12/05/Planning/Next Steps/Next Steps.md"),
    ]
    assert set(tmp_path.rglob("*")) == before
    assert load_journal_navigation(tmp_path, None, False, 2027, 1, (2027, 1, 1)) == ({}, [])


def test_remote_journal_data_uses_month_and_selected_day_only():
    requests = []
    def respond(request):
        requests.append(dict(request.url.params))
        folder = request.url.params["path"]
        child_path = "/Journal/2026/12/05" if folder.endswith("/12") else folder + "/Meeting"
        return httpx.Response(200, json={"tree": [{"path": folder, "children": [
            {"name": "05" if folder.endswith("/12") else "Meeting", "path": child_path,
             "open_path": child_path + ("/05.md" if folder.endswith("/12") else "/Meeting.md")}
        ]}]})
    with httpx.Client(base_url="https://example.test", transport=httpx.MockTransport(respond)) as client:
        days, children = load_journal_navigation("/server/vault", client, True, 2026, 12, (2026, 12, 5))
    assert days == {5: "/Journal/2026/12/05/05.md"}
    assert children == [("Meeting", "/Journal/2026/12/05/Meeting/Meeting.md")]
    assert [request["path"] for request in requests] == ["/Journal/2026/12", "/Journal/2026/12/05"]


def test_dock_syncs_date_without_opening_or_expanding_other_pages(qtbot, tmp_path):
    dock = JournalNavigator()
    qtbot.addWidget(dock)
    dock.set_context(tmp_path)
    activated = []
    dock.dateActivated.connect(lambda *date: activated.append(date))
    dock.set_current_page("/Journal/2026/12/05/Meeting/Meeting.md")
    assert dock.toggle.isChecked()
    assert dock.calendar.selectedDate() == QDate(2026, 12, 5)
    assert (dock.calendar.yearShown(), dock.calendar.monthShown()) == (2026, 12)
    assert activated == []
    dock.calendar.showNextMonth()
    assert activated == []
    dock.set_current_page("/Projects/Alpha/Alpha.md")
    assert not dock.toggle.isChecked()
    dock.toggle.click()
    dock.set_current_page("/Projects/Beta/Beta.md")
    assert dock.toggle.isChecked()
    assert not (tmp_path / "Journal").exists()


def test_dock_loads_child_pages_and_preserves_keyboard_activation(qtbot, tmp_path):
    page(tmp_path, "/Journal/2026/12/05/05.md")
    child = "/Journal/2026/12/05/Meeting/Meeting.md"
    page(tmp_path, child)
    dock = JournalNavigator()
    qtbot.addWidget(dock)
    dock.set_context(tmp_path)
    dock.set_current_page(child)
    wait_for(lambda: dock.pages.count() == 1)
    assert dock._days == {5: "/Journal/2026/12/05/05.md"}
    assert dock.pages.currentItem().data(Qt.UserRole) == child
    opened = []
    dock.pageActivated.connect(opened.append)
    dock.pages.itemClicked.emit(dock.pages.item(0))
    assert opened == [child]
    sources = []
    dock.dateActivated.connect(lambda *date: sources.append((date, dock.consume_activation_source())))
    QTest.keyClick(dock.calendar, Qt.Key_Return, Qt.ShiftModifier)
    assert sources == [((2026, 12, 5), "keyboard_keep_panel")]


def test_dock_refreshes_saved_entries_and_clears_previous_days_children(qtbot, tmp_path):
    dock = JournalNavigator()
    qtbot.addWidget(dock)
    dock.set_context(tmp_path)
    dock.set_current_page("/Journal/2026/12/05/05.md")
    wait_for(lambda: dock._applied_key == dock._key())
    assert dock._days == {}
    height = dock.height()
    page(tmp_path, "/Journal/2026/12/05/05.md")
    page(tmp_path, "/Journal/2026/12/05/Meeting/Meeting.md")
    dock.refresh(force=True)
    wait_for(lambda: dock.pages.count() == 1)
    assert set(dock._days) == {5}
    assert dock.height() == height
    for index in range(20):
        page(tmp_path, f"/Journal/2026/12/05/Page{index}/Page{index}.md")
    dock.refresh(force=True)
    wait_for(lambda: dock.pages.count() == 21)
    wait_for(lambda: dock.pages.verticalScrollBar().maximum() > 0)
    assert dock.height() == height
    dock.calendar.setSelectedDate(QDate(2026, 12, 6))
    assert dock.pages.count() == 0
    assert not dock.pages.isHidden()
    wait_for(lambda: dock._applied_key == dock._key())
    assert dock.height() == height


@pytest.mark.parametrize("existing,remote", [(True, True), (False, True), (True, False)])
def test_journal_date_open_resolves_remote_pages_and_legacy_files(tmp_path, existing, remote):
    from sp.app.ui.main_window import MainWindow
    opened, virtual = [], []
    path = "/Journal/2026/12/05/05.md"
    if not remote:
        path = path.replace(".md", ".txt")
        page(tmp_path, path)
    with httpx.Client(base_url="https://example.test", transport=httpx.MockTransport(
        lambda request: httpx.Response(200 if existing else 404, json={"content": "# Day"})
    )) as client:
        dummy = SimpleNamespace(
            vault_root=str(tmp_path), _remote_mode=remote, http=client,
            focusWidget=lambda: None, sender=lambda: None,
            _open_file=lambda target, **kwargs: opened.append(target),
            _open_virtual_journal_page=lambda target, *_: virtual.append(target),
            editor=SimpleNamespace(setFocus=lambda: None),
            _exit_vi_insert_on_activate=lambda: None, _apply_focus_borders=lambda: None,
            _alert_api_error=lambda *args: pytest.fail("unexpected API error"),
        )
        MainWindow._open_journal_date(dummy, 2026, 12, 5)
    assert opened == ([path] if existing else [])
    assert virtual == ([] if existing else [path])


def test_old_vault_results_are_discarded(qtbot, tmp_path):
    dock = JournalNavigator()
    qtbot.addWidget(dock)
    dock.set_context(tmp_path)
    old_key = dock._key()
    dock.set_context(tmp_path / "other")
    dock._results.put((old_key, ({5: "old.md"}, [("Old page", "old.md")]), None))
    dock._poll()
    assert dock.pages.count() == 0
    assert dock._days == {}


def test_journal_lookup_does_not_block_widget(qtbot, tmp_path, monkeypatch):
    from sp.app.ui import journal_navigator as module
    started, release = threading.Event(), threading.Event()
    def slow_lookup(*args):
        started.set()
        release.wait(2)
        return {}, []
    monkeypatch.setattr(module, "load_journal_navigation", slow_lookup)
    dock = JournalNavigator()
    qtbot.addWidget(dock)
    dock.set_context(tmp_path)
    dock.set_current_page("/Journal/2026/12/05/05.md")
    try:
        wait_for(started.is_set)
        dock.toggle.click()
        assert not dock.toggle.isChecked()
    finally:
        release.set()
        wait_for(lambda: not dock._running)


@pytest.mark.parametrize("path", ["/Journal/2026/02/30/30.md", "/Journal/2026/99/05/05.md", "/Projects/2026/12/05/05.md"])
def test_non_dates_do_not_activate_journal(path):
    assert not journal_date(path).isValid()


def test_compact_journal_preference_does_not_reuse_old_expansion_flag(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "GLOBAL_CONFIG", tmp_path / "prefs.json")
    config.set_active_vault(str(tmp_path))
    try:
        conn = config._get_conn()
        conn.execute("REPLACE INTO kv(key, value) VALUES('show_journal', 'true')")
        conn.commit()
        assert not config.load_show_journal()
        assert config.load_journal_calendar_enabled()
        config.save_journal_calendar_enabled(False)
        assert not config.load_journal_calendar_enabled()
        config.set_active_vault(str(tmp_path / "another-vault"))
        assert config.load_journal_calendar_enabled()
        config.set_active_vault(str(tmp_path))
        assert not config.load_journal_calendar_enabled()
        config.save_show_journal(True)
        assert config.load_show_journal()
    finally:
        config.set_active_vault(None)


def test_main_journal_sync_keeps_tree_selection_and_scroll(main_window, monkeypatch):
    main_window._show_journal_in_nav = False
    main_window._select_tree_path("/PageA/PageA.md")
    selected = main_window.tree_view.currentIndex()
    main_window.current_path = "/Journal/2026/12/05/05.md"
    monkeypatch.setattr(main_window, "_populate_vault_tree", lambda: pytest.fail("journal navigation rebuilt tree"))
    main_window._sync_nav_tree_to_active_page()
    assert main_window.tree_view.currentIndex() == selected
    assert main_window.journal_navigator.calendar.selectedDate() == QDate(2026, 12, 5)
    assert main_window.journal_navigator.toggle.isChecked()
    assert not main_window._show_journal_in_nav
    main_window._deferred_select_tree_path(main_window.current_path)
    assert main_window.tree_view.currentIndex() == selected
    active_tab = main_window.right_panel.tabs.currentWidget()
    monkeypatch.setattr(main_window, "_resolve_template_path", lambda *args, **kwargs: Path(main_window.vault_root) / "missing-template.md")
    main_window.journal_navigator.dateActivated.emit(2026, 12, 6)
    assert main_window.current_path == "/Journal/2026/12/06/06.md"
    assert main_window.current_path in main_window.virtual_pages
    assert not (Path(main_window.vault_root) / "Journal/2026/12/06/06.md").exists()
    assert main_window.tree_view.currentIndex() == selected
    assert main_window.right_panel.tabs.currentWidget() is active_tab
    main_window.editor.setPlainText("Keep my unsaved journal notes")
    main_window.journal_navigator.dateActivated.emit(2026, 12, 6)
    assert main_window.editor.toPlainText() == "Keep my unsaved journal notes"
    monkeypatch.setattr(main_window, "_save_before_page_transition", lambda *_: False)
    main_window.journal_navigator.calendar.setSelectedDate(QDate(2026, 12, 7))
    main_window.journal_navigator.dateActivated.emit(2026, 12, 7)
    assert main_window.current_path == "/Journal/2026/12/06/06.md"
    assert main_window.journal_navigator.calendar.selectedDate() == QDate(2026, 12, 6)
    assert main_window.editor.toPlainText() == "Keep my unsaved journal notes"


def test_clicking_journal_child_focuses_editor(main_window, qapp):
    main_window.vault_tree_font_size = 20
    main_window._apply_vault_tree_font_size()
    assert main_window.journal_navigator.pages.font().pointSizeF() == pytest.approx(18)
    child = "/Journal/2026/12/05/Meeting/Meeting.md"
    page(Path(main_window.vault_root), child)
    dock = main_window.journal_navigator
    dock.set_context(main_window.vault_root, main_window.http)
    dock.set_current_page("/Journal/2026/12/05/05.md")
    wait_for(lambda: dock.pages.count() == 1)
    main_window.activateWindow()
    for _ in range(2):
        dock.pages.setFocus()
        QTest.mouseClick(dock.pages.viewport(), Qt.LeftButton,
                         pos=dock.pages.visualItemRect(dock.pages.item(0)).center())
        qapp.processEvents()
        assert main_window.current_path == child
        assert main_window.editor.hasFocus()
