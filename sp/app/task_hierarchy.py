"""Small hierarchy summaries for task cards and inspectors."""
from collections import Counter, defaultdict

from sp.app import indexer
from sp.server.adapters.files import FileAccessError


def _ancestors(task, tasks):
    ancestors, seen = [], {task.get("id")}
    parent_id = task.get("parent")
    while parent_id and parent_id not in seen:
        seen.add(parent_id)
        parent = tasks.get(parent_id)
        if parent is None:
            return list(reversed(ancestors)), False
        ancestors.append({"id": parent_id, "text": parent["text"],
                          "path": parent.get("path") or task["path"], "line": parent["line"]})
        parent_id = parent.get("parent")
    return list(reversed(ancestors)), True


def _source_tasks(content, path, through_line):
    prefix = "\n".join(content.splitlines()[:through_line])
    return {task["id"]: task for task in indexer.extract_tasks(path, prefix)}


def task_ancestors_from_content(content, task):
    path = str(task.get("path") or "")
    line = int(task.get("line") or 1)
    tasks = _source_tasks(content, path, line)
    source = tasks.get(f"{path}:{line}")
    if source is None:
        return []
    return _ancestors(dict(source, path=path), tasks)[0]


def add_task_hierarchy(tasks, *, source_loader=None):
    """Use loaded tasks for counts, reading only missing ancestor context on demand."""
    by_id = {task["id"]: task for task in tasks}
    counts = Counter(task.get("parent") for task in tasks if task.get("status") != "done")
    missing = defaultdict(list)
    for task in tasks:
        task["open_subtasks"] = counts[task["id"]]
        task["ancestors"], complete = _ancestors(task, by_id)
        if not complete and source_loader is not None:
            missing[task["path"]].append(task)
    for path, children in missing.items():
        try:
            source = _source_tasks(source_loader(path), path, max(task["line"] for task in children))
        except (OSError, ValueError, FileAccessError):
            continue
        for task in children:
            current = source.get(task["id"])
            if current is not None:
                task["ancestors"] = _ancestors(dict(current, path=path), source)[0]
