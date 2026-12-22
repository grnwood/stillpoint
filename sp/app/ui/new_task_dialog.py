"""Shared new-task dialog for boards, task lists, and page editors."""
from pathlib import Path

from PySide6.QtWidgets import QDialog, QMessageBox

from sp.app import config
from sp.app.task_creation import (
    append_new_task, configured_new_task_page_path, initial_new_task_page_content,
    new_task_page_content, task_append_prefix,
)
from .task_quick_editor import TaskQuickEditor


def _creation_error(exc):
    response = getattr(exc, "response", None)
    if response is not None:
        try:
            return str(response.json().get("detail") or exc)
        except Exception:
            pass
    return str(exc)


def open_new_task_dialog(parent, *, root=None, tags=(), status="todo", known_tags=(),
                         vi_mode=None, vault_accent_color=None, prepare=None,
                         api_get=None, api_post=None):
    """Return a creation result on Save; leave the destination untouched on Cancel."""
    try:
        path = configured_new_task_page_path()
        if prepare is not None and prepare(path) is False:
            return None
        if api_get is not None:
            response = api_get("/api/file/raw", params={"path": path})
            if response.status_code == 404:
                content = initial_new_task_page_content(path)
            else:
                response.raise_for_status()
                content = response.content.decode("utf-8")
        else:
            if not root:
                raise ValueError("Open a vault before creating a task.")
            content = new_task_page_content(Path(root), path)
    except Exception as exc:
        QMessageBox.warning(parent, "Could not create task", _creation_error(exc))
        return None
    draft = dict(text="", notes="", priority=0, status=status, tags=list(tags), path=path,
                 line=task_append_prefix(content).count("\n") + 1)
    dialog = TaskQuickEditor(draft, parent, new_task=True, focus_field="text",
        vi_mode=config.load_vi_mode_enabled() if vi_mode is None else vi_mode,
        vault_accent_color=vault_accent_color, known_tags=sorted(set(known_tags) | set(tags)))
    while dialog.exec() == QDialog.Accepted:
        try:
            values = dialog.values()
            for field in ("destination", "action", "expected_notes"):
                values.pop(field, None)
            if prepare is not None and prepare(path) is False:
                continue
            if api_post is not None:
                response = api_post("/api/tasks/create", {"path": path, **values})
                response.raise_for_status()
                return response.json()
            return append_new_task(Path(root), path, **values)
        except Exception as exc:
            QMessageBox.warning(parent, "Could not create task", _creation_error(exc))
    return None
