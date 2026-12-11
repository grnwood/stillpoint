import pytest
from PySide6.QtCore import QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from sp.app.ui.save_changes_dialog import SaveChangesDialog
from sp.app.ui.task_quick_editor import TaskQuickEditor


@pytest.fixture(autouse=True)
def dialog_watchdog(qapp):
    timer = QTimer()
    def dismiss():
        for box in qapp.topLevelWidgets():
            if isinstance(box, SaveChangesDialog) and box.isVisible():
                box.done(QMessageBox.Cancel)
    timer.timeout.connect(dismiss)
    timer.start(5000)
    yield
    timer.stop()


def prompt(qtbot):
    box = SaveChangesDialog()
    box.setText("Save changes?")
    box.setStandardButtons(QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
    box.setDefaultButton(QMessageBox.Save)
    qtbot.addWidget(box)
    return box


@pytest.mark.parametrize("key,direction", [
    (Qt.Key_Left, -1), (Qt.Key_H, -1), (Qt.Key_K, -1),
    (Qt.Key_Right, 1), (Qt.Key_J, 1), (Qt.Key_L, 1),
])
def test_choices_follow_visual_button_order_and_enter_activates_focus(qtbot, key, direction):
    box = prompt(qtbot)
    choices = box._choices()
    middle = choices[1]
    middle.setFocus()
    QTest.keyClick(middle, key)
    target = choices[(1 + direction) % len(choices)]
    assert target.hasFocus()
    assert box.defaultButton() is target
    QTest.keyClick(target, Qt.Key_Return)
    assert box.clickedButton() is target
    assert not box.isVisible()


def test_escape_still_cancels_after_navigation_and_tab_works(qtbot):
    box = prompt(qtbot)
    QTest.keyClick(box.defaultButton(), Qt.Key_J)
    focused = QApplication.focusWidget()
    QTest.keyClick(focused, Qt.Key_Tab)
    assert QApplication.focusWidget() in box._choices()
    QTest.keyClick(QApplication.focusWidget(), Qt.Key_Escape)
    assert box.result() == QMessageBox.Cancel


def test_custom_save_all_discard_and_cancel_buttons_work(qtbot):
    box = SaveChangesDialog()
    save = box.addButton("Save All", QMessageBox.AcceptRole)
    box.addButton("Discard", QMessageBox.DestructiveRole)
    cancel = box.addButton("Cancel", QMessageBox.RejectRole)
    box.setDefaultButton(cancel)
    qtbot.addWidget(box)
    for _ in range(len(box.buttons())):
        if save.hasFocus():
            break
        QTest.keyClick(QApplication.focusWidget(), Qt.Key_J)
    QTest.keyClick(save, Qt.Key_Return)
    assert box.clickedButton() is save


def test_closing_the_confirmation_is_cancel(qapp):
    QTimer.singleShot(20, lambda: QApplication.activeModalWidget().close())
    result = SaveChangesDialog.question(None, "Save changes?", "Save changes to this file?",
                                        QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
                                        QMessageBox.Save)
    assert result == QMessageBox.Cancel


@pytest.mark.parametrize("choice", [QMessageBox.Save, QMessageBox.Discard, QMessageBox.Cancel])
def test_unsaved_task_prompt_supports_keyboard_choices(qtbot, choice):
    editor = TaskQuickEditor({"text": "Original"})
    qtbot.addWidget(editor)
    editor.text_edit.setPlainText("Changed")
    errors = []
    def choose():
        box = QApplication.activeModalWidget()
        try:
            assert isinstance(box, SaveChangesDialog)
            QTest.qWait(20)
            assert box.testOption(QMessageBox.DontUseNativeDialog)
            target = box.button(choice)
            for _ in range(len(box.buttons())):
                if target.hasFocus():
                    break
                QTest.keyClick(QApplication.focusWidget(), Qt.Key_J)
            assert target.hasFocus()
            QTest.keyClick(target, Qt.Key_Return)
        except BaseException as exc:
            errors.append(exc)
            if box:
                box.done(QMessageBox.Cancel)
    QTimer.singleShot(0, choose)
    editor.reject()
    if errors:
        editor.accept()
        raise errors[0]
    if choice == QMessageBox.Cancel:
        assert editor.isVisible()
    else:
        assert not editor.isVisible()
        assert editor.result() == (QDialog.Accepted if choice == QMessageBox.Save else QDialog.Rejected)
    editor.accept()
