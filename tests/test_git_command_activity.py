"""Quiet Git subprocesses must still show activity until they finish."""
import sys
import time

import pytest
from PySide6.QtCore import QProcess
from PySide6.QtTest import QTest

from sp.app.folder_navigator.window import GitCommandDialog


def wait_for(predicate):
    deadline = time.monotonic() + 3
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(10)
    assert predicate()


@pytest.fixture
def dialogs(qtbot, monkeypatch, tmp_path):
    commands = []
    created = []
    script = ("import sys; line=sys.stdin.readline(); "
              "sys.stderr.write('Writing objects: 50%\\r'); sys.stderr.flush(); "
              "sys.stdin.read(); sys.exit(1 if line.strip() == 'fail' else 0)")
    def command(*args):
        commands.append(args)
        return [sys.executable, "-u", "-c", script]
    monkeypatch.setattr("sp.app.folder_navigator.window._git_command", command)
    def create(arguments=("push",)):
        dialog = GitCommandDialog(tmp_path, list(arguments), "Git")
        created.append(dialog)
        qtbot.addWidget(dialog)
        wait_for(lambda: dialog.process.state() == QProcess.Running)
        return dialog
    try:
        yield create, commands
    finally:
        for dialog in created:
            dialog.process.kill()
            dialog.process.waitForFinished(2000)
            dialog._activity_timer.stop()


def test_quiet_push_shows_elapsed_time_and_waiting_hint(dialogs):
    create, _ = dialogs
    dialog = create()
    assert "is running" in dialog.activity_label.text()
    assert "waiting for Git output" in dialog.activity_label.text()
    assert not dialog.ok_button.isEnabled()
    assert dialog.busy_indicator.isVisible()
    assert dialog._activity_timer.isActive()
    dialog._started_at -= 15
    dialog._last_output_at -= 12
    dialog._update_activity()
    assert "00:15 elapsed" in dialog.activity_label.text()
    assert "waiting for Git output (12s)" in dialog.activity_label.text()
    assert dialog.waiting_hint.isVisible()
    assert "authenticating" in dialog.waiting_hint.text()
    assert "00:15 elapsed" not in dialog.output.toPlainText()


@pytest.mark.parametrize("failed", [False, True])
def test_progress_resets_quiet_status_and_finish_stops_activity(dialogs, failed):
    create, _ = dialogs
    dialog = create()
    dialog._last_output_at -= 10
    dialog._update_activity()
    assert dialog.waiting_hint.isVisible()
    dialog.process.write(b"fail\n" if failed else b"progress\n")
    wait_for(lambda: dialog._has_git_output)
    assert "Writing objects: 50%" in dialog.output.toPlainText()
    assert "receiving output" in dialog.activity_label.text()
    assert not dialog.waiting_hint.isVisible()
    dialog.process.closeWriteChannel()
    wait_for(dialog.ok_button.isEnabled)
    assert ("Git failed" if failed else "Git completed") in dialog.activity_label.text()
    assert not dialog._activity_timer.isActive()
    assert not dialog.busy_indicator.isVisible()
    assert not dialog.waiting_hint.isVisible()


@pytest.mark.parametrize("arguments,progress", [
    (["push"], True), (["pull"], True), (["fetch", "origin"], True),
    (["clone", "remote", "folder"], True), (["push", "--progress"], True),
    (["push", "--quiet"], False), (["push", "--no-progress"], False),
    (["status"], False),
])
def test_network_commands_request_progress_without_overriding_flags(dialogs, arguments, progress):
    create, commands = dialogs
    create(arguments)
    assert ("--progress" in commands[-1]) == progress
    assert commands[-1].count("--progress") <= 1


def test_failed_start_stops_busy_indicator(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr("sp.app.folder_navigator.window._git_command",
                        lambda *args: [str(tmp_path / "no-such-git")])
    dialog = GitCommandDialog(tmp_path, ["push"], "Git")
    qtbot.addWidget(dialog)
    wait_for(dialog.ok_button.isEnabled)
    assert "Git could not start" in dialog.activity_label.text()
    assert not dialog._activity_timer.isActive()
    assert not dialog.busy_indicator.isVisible()
