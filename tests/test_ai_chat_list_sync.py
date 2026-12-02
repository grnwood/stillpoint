from PySide6.QtCore import Qt
from PySide6.QtWidgets import QTreeWidgetItemIterator

from sp.app.ui.ai_chat_panel import AIChatPanel, AIChatStore


def items(panel):
    result = {}
    iterator = QTreeWidgetItemIterator(panel.chat_tree)
    while iterator.value() is not None:
        item = iterator.value()
        result[(item.data(0, Qt.UserRole) or {})["id"]] = item
        iterator += 1
    return result


def test_chat_lists_sync_both_directions_without_replacing_active_chat(qtbot, tmp_path):
    first = AIChatPanel(store=AIChatStore(vault_root=str(tmp_path)))
    second = AIChatPanel(store=AIChatStore(vault_root=str(tmp_path)))
    qtbot.addWidget(first)
    qtbot.addWidget(second)
    first.chatListChanged.connect(second.refresh_chat_list)
    second.chatListChanged.connect(first.refresh_chat_list)
    first_id = first.current_session_id
    first.input_edit.setPlainText("Draft in the first window")
    first.messages = [("user", "Keep this conversation")]
    root = next(item for item in items(first).values()
                if (item.data(0, Qt.UserRole) or {}).get("path") == "/")
    root.setExpanded(True)
    second.open_chat_for_page(None)
    new_id = second.current_session_id
    assert new_id in items(first)
    assert first.current_session_id == first_id
    assert first.input_edit.toPlainText() == "Draft in the first window"
    assert first.messages == [("user", "Keep this conversation")]
    assert next(item for item in items(first).values()
                if (item.data(0, Qt.UserRole) or {}).get("path") == "/").isExpanded()
    first.store.rename_session(new_id, "Renamed in panel", manual=True)
    first._load_chat_tree()
    assert items(second)[new_id].text(0) == "Renamed in panel"
    first.store.delete_session(new_id)
    first._load_chat_tree()
    assert new_id not in items(second)


def test_chat_list_refresh_ignores_other_vault(qtbot, tmp_path):
    panel = AIChatPanel(store=AIChatStore(vault_root=str(tmp_path / "one")))
    qtbot.addWidget(panel)
    before = set(items(panel))
    other = AIChatStore(vault_root=str(tmp_path / "two"))
    other.create_named_chat("/", "Other vault")
    panel.refresh_chat_list(str(other.db_path.resolve()))
    assert set(items(panel)) == before
