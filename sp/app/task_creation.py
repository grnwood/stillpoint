"""Resolve new board task destinations and append tasks to Markdown pages."""
from __future__ import annotations

from datetime import date
from pathlib import Path

from sp.app import config, indexer
from sp.app.task_mutations import rewrite_task_line
from sp.app.task_notes import flat_note_text
from sp.server.adapters import files


def new_task_page_path(page_ref: str = "", *, today: date | None = None) -> str:
    """An empty reference follows today's journal; other references name a page."""
    if not page_ref.strip():
        day = today or date.today()
        return f"/Journal/{day:%Y/%m/%d}/{day:%d}.md"
    raw = page_ref.strip().replace("\\", "/")
    if "#" in raw or "\n" in raw or "\r" in raw:
        raise ValueError("Choose a page name or :Colon:Path without a heading.")
    if ":" in raw and "/" in raw:
        raise ValueError("Use a page name, :Colon:Path, or vault-relative page path.")
    if "/" not in raw:
        parts = [part.strip().replace("_", " ") for part in raw.lstrip(":").split(":")]
    else:
        parts = raw.lstrip("/").split("/")
    if not parts or any(not part or part in (".", "..") for part in parts):
        raise ValueError("Choose a valid page inside the vault.")
    if Path(parts[-1]).suffix.lower() in files.PAGE_SUFFIXES:
        if len(parts) < 2 or files.strip_page_suffix(parts[-1]) != parts[-2]:
            raise ValueError("Page files must share the same name as their parent folder.")
        parts[-1] = files.strip_page_suffix(parts[-1]) + files.PAGE_SUFFIX
    else:
        parts.append(parts[-1] + files.PAGE_SUFFIX)
    return "/" + "/".join(parts)


def configured_new_task_page_path() -> str:
    custom = config.load_task_board_new_task_page_mode() == "custom"
    page_ref = config.load_task_board_new_task_custom_page() if custom else ""
    if custom and not page_ref:
        raise ValueError("Choose a page for new tasks under Preferences → Tasks.")
    return new_task_page_path(page_ref)


def initial_new_task_page_content(path: str, *, today: date | None = None) -> str:
    day = today or date.today()
    title = day.strftime("%A, %B %d, %Y") if path == new_task_page_path(today=day) else Path(path).parent.name
    return f"# {title}\n\n"


def new_task_page_content(root: Path, path: str, *, today: date | None = None) -> str:
    """Read the destination without creating it when opening or cancelling an editor."""
    target = root / path.lstrip("/")
    if not files.is_indexable_page(root, target):
        raise ValueError("Choose a task page inside this vault's page folders.")
    try:
        return files.read_file(root, path, create_missing=False)
    except FileNotFoundError:
        return initial_new_task_page_content(path, today=today)


def task_append_prefix(content: str) -> str:
    """Keep the page intact and separate a new top-level task from its last block."""
    if content and not content.endswith("\n"):
        content += "\n"
    if content and not content.endswith("\n\n"):
        content += "\n"
    return content


def append_new_task(root: Path, path: str, *, text: str, status="todo", priority=0,
                    tags=None, start="", due="", notes="") -> dict:
    """Append using the latest page content, with an ordinary task mutation receipt."""
    if not text.strip() or len(text.splitlines()) != 1:
        raise ValueError("Enter a task on a single title line.")
    for value in (start, due):
        if value:
            date.fromisoformat(value)
    task_line = rewrite_task_line("☐ New task\n", text=text, status=status,
                                  priority=priority, tags=tags or [], start=start, due=due)
    note_lines = flat_note_text(notes).splitlines()
    task_block = task_line + "".join("\t" + line + "\n" if line.strip() else "\n" for line in note_lines)
    with files.file_content_lock(root / path.lstrip("/")):
        before = new_task_page_content(root, path)
        prefix = task_append_prefix(before)
        line = prefix.count("\n") + 1
        after = prefix + task_block
        task = next((task for task in indexer.extract_tasks(path, after) if task["line"] == line), None)
        if task is None:
            raise ValueError("The new task cannot be read at the end of this page. Check the page's Markdown first.")
        task = dict(task, path=path)
        files.write_file(root, path, after)
        try:
            indexer.index_page(path, after)
        except Exception:
            pass  # Match existing task mutations; the vault watcher also indexes saved pages.
    return {"ok": True, "paths": [path], "before": {path: before}, "after": {path: after}, "task": task}
