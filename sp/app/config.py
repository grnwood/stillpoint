from __future__ import annotations

import json
import os
import platform
import shutil
import sqlite3
import re
import time
import uuid
from datetime import datetime, timezone
from collections import OrderedDict
from contextvars import ContextVar
from pathlib import Path
from threading import RLock, local
from typing import Any, Iterable, Literal, Optional, Sequence, TypedDict

from sp.server.adapters.files import PAGE_SUFFIX, PAGE_SUFFIXES, is_page_reference, strip_page_suffix
from sp.logging_flags import log_enabled

GLOBAL_CONFIG = Path.home() / ".stillpoint_config.json"
HOMEBASE_VAULT_METADATA_FILENAME = "homebase.json"
CLOUD_VAULT_METADATA_FILENAME = "cloud.json"

_ACTIVE_CONN: Optional[sqlite3.Connection] = None
_ACTIVE_ROOT: Optional[Path] = None
_ACTIVE_CONN_LOCK = RLock()
_STALE_ACTIVE_CONNS: list[sqlite3.Connection] = []
_THREAD_LOCAL = local()
_TASK_FETCH_CACHE: OrderedDict[tuple, list[dict]] = OrderedDict()

_TASK_FETCH_CACHE_SIZE = 32
_TASKS_FTS_ENABLED = False
_TASKS_FTS_THRESHOLD = 500
_TASK_INDEX_VERSION = 0
_TASK_INDEX_DB_STATE: tuple | None = None
_TASK_VERSION_LOCK = RLock()

_PAGE_CACHE_ROWS: list[dict] = []
_PAGE_RESULT_CACHE: OrderedDict[str, list[dict]] = OrderedDict()
_PAGE_RESULT_CACHE_LIMIT = 64
_PAGE_CACHE_ROOT: Optional[Path] = None
_LAST_DB_REPAIR_NOTICE: Optional[str] = None
_ACTIVE_ROOT_CONTEXT: ContextVar[Optional[Path]] = ContextVar("sp_config_active_root", default=None)
_GLOBAL_CONFIG_CACHE: Optional[dict[str, Any]] = None
_GLOBAL_CONFIG_CACHE_PATH: Optional[Path] = None
_GLOBAL_CONFIG_CACHE_SIGNATURE: Optional[tuple[int, int]] = None
_GLOBAL_CONFIG_CACHE_LOCK = RLock()


def _invalidate_page_cache() -> None:
    global _PAGE_CACHE_ROOT
    _PAGE_CACHE_ROWS.clear()
    _PAGE_RESULT_CACHE.clear()
    _PAGE_CACHE_ROOT = None


def _current_active_root() -> Optional[Path]:
    contextual = _ACTIVE_ROOT_CONTEXT.get()
    if contextual is not None:
        return contextual
    return _ACTIVE_ROOT


def _prime_page_cache() -> None:
    global _PAGE_CACHE_ROOT
    current_root = _current_active_root()
    conn = _get_conn()
    if not conn:
        _invalidate_page_cache()
        return
    try:
        rows = conn.execute(
            "SELECT path, title, path_ci, title_ci, COALESCE(updated, 0) FROM pages WHERE deleted = 0"
        ).fetchall()
    except sqlite3.OperationalError:
        _invalidate_page_cache()
        return
    _PAGE_CACHE_ROWS[:] = [
        {
            "path": row[0],
            "title": row[1] or "",
            "path_ci": (row[2] or row[0] or "").lower(),
            "title_ci": (row[3] or row[1] or "").lower(),
            "updated": float(row[4] or 0),
        }
        for row in rows
    ]
    _PAGE_RESULT_CACHE.clear()
    _PAGE_CACHE_ROOT = current_root


def _ensure_page_cache_loaded() -> None:
    if _PAGE_CACHE_ROWS and _PAGE_CACHE_ROOT == _current_active_root():
        return
    _prime_page_cache()


def _remember_page_search_result(term_lower: str, results: list[dict]) -> None:
    if term_lower == "":
        return
    if len(_PAGE_RESULT_CACHE) >= _PAGE_RESULT_CACHE_LIMIT:
        _PAGE_RESULT_CACHE.popitem(last=False)
    _PAGE_RESULT_CACHE[term_lower] = [dict(row) for row in results]


def _page_sort_key(row: dict, term_lower: str) -> tuple[int, float]:
    path_ci = row.get("path_ci", "").lower()
    title_ci = row.get("title_ci", "").lower()
    exact_path = f"/{term_lower}"
    child_prefix = f"{exact_path}/"
    priority = 4
    if path_ci == exact_path:
        priority = 0
    elif path_ci.startswith(child_prefix):
        priority = 1
    elif title_ci == term_lower:
        priority = 2
    elif term_lower and term_lower in title_ci:
        priority = 3
    return priority, -(row.get("updated") or 0.0)


def _filter_pages(candidates: list[dict], term_lower: str) -> list[dict]:
    matches = []
    for row in candidates:
        path_ci = row.get("path_ci", "")
        title_ci = row.get("title_ci", "")
        if term_lower and term_lower not in path_ci and term_lower not in title_ci:
            continue
        matches.append(row)
    return sorted(matches, key=lambda row: _page_sort_key(row, term_lower))


def _search_cached_pages(term_lower: str, limit: int) -> list[dict] | None:
    if not _PAGE_CACHE_ROWS:
        return None
    if term_lower in _PAGE_RESULT_CACHE:
        cached = _PAGE_RESULT_CACHE[term_lower]
        _PAGE_RESULT_CACHE.move_to_end(term_lower)
        return [
            {"path": row.get("path"), "title": row.get("title")}
            for row in cached[:limit]
        ]
    base_candidates: list[dict] = _PAGE_CACHE_ROWS
    for i in range(len(term_lower), 0, -1):
        prefix = term_lower[:i]
        if prefix in _PAGE_RESULT_CACHE:
            base_candidates = _PAGE_RESULT_CACHE[prefix]
            break
    results = _filter_pages(base_candidates, term_lower)
    _remember_page_search_result(term_lower, results)
    return [
        {"path": row.get("path"), "title": row.get("title")}
        for row in results[:limit]
    ]


def init_settings() -> None:
    GLOBAL_CONFIG.parent.mkdir(parents=True, exist_ok=True)


def _read_global_config() -> dict:
    """Return the parsed global config, or an empty dict on error/missing."""
    global _GLOBAL_CONFIG_CACHE
    global _GLOBAL_CONFIG_CACHE_PATH
    global _GLOBAL_CONFIG_CACHE_SIGNATURE
    path = GLOBAL_CONFIG
    try:
        stat = path.stat()
        signature: Optional[tuple[int, int]] = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        signature = None
    with _GLOBAL_CONFIG_CACHE_LOCK:
        if (
            _GLOBAL_CONFIG_CACHE is not None
            and _GLOBAL_CONFIG_CACHE_PATH == path
            and _GLOBAL_CONFIG_CACHE_SIGNATURE == signature
        ):
            return dict(_GLOBAL_CONFIG_CACHE)
        payload: dict[str, Any] = {}
        if signature is not None:
            try:
                parsed = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    payload = parsed
            except (json.JSONDecodeError, OSError):
                pass
        _GLOBAL_CONFIG_CACHE = payload
        _GLOBAL_CONFIG_CACHE_PATH = path
        _GLOBAL_CONFIG_CACHE_SIGNATURE = signature
        return dict(payload)


def _homebase_vault_metadata_path(vault_root: str | Path) -> Path:
    return Path(vault_root) / ".stillpoint" / HOMEBASE_VAULT_METADATA_FILENAME


def cloud_vault_metadata_path(vault_root: str | Path) -> Path:
    """Return the small synced marker used to identify a cloud-folder vault."""
    return Path(vault_root).expanduser().resolve() / ".stillpoint" / CLOUD_VAULT_METADATA_FILENAME


def load_cloud_vault_metadata(vault_root: str | Path) -> Optional[dict[str, Any]]:
    """Load cloud-folder metadata without opening the device-local database."""
    try:
        payload = json.loads(cloud_vault_metadata_path(vault_root).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    vault_id = str(payload.get("vault_id") or "").strip()
    if payload.get("type") != "stillpoint-cloud-folder" or not vault_id:
        return None
    try:
        marker_version = int(payload.get("version") or 1)
    except (TypeError, ValueError):
        marker_version = 1
    return {
        "type": "stillpoint-cloud-folder",
        "version": marker_version,
        "vault_id": vault_id,
        "provider": str(payload.get("provider") or "OneDrive / Google Drive"),
        "keep_offline": bool(payload.get("keep_offline", True)),
    }


def _cloud_vault_state_root() -> Path:
    """Persistent per-device storage; deliberately not an OS temporary directory."""
    override = str(os.environ.get("SP_CLOUD_VAULT_STATE_ROOT") or "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return Path.home() / ".stillpoint" / "cloud-vaults"


def vault_state_dir(vault_root: str | Path) -> Path:
    """Return the runtime-state directory for a vault.

    Cloud-folder vault content is replicated by a third-party client, so SQLite,
    locks, indexes, and undo data remain device-local.
    """
    root = Path(vault_root).expanduser().resolve()
    marker = load_cloud_vault_metadata(root)
    if marker:
        return _cloud_vault_state_root() / str(marker["vault_id"])
    return root / ".stillpoint"


def vault_settings_db_path(vault_root: str | Path) -> Path:
    return vault_state_dir(vault_root) / "settings.db"


def _move_vault_state(source: Path, destination: Path, *, excluded: set[str]) -> None:
    """Move runtime state without discarding an existing destination entry.

    SQLite files need special handling on Windows because another StillPoint
    thread may still hold a shared handle after the UI connection is closed.
    SQLite's online backup produces a consistent destination while the legacy
    source can safely remain in place until the process releases it.
    """
    destination.mkdir(parents=True, exist_ok=True)
    if not source.exists():
        return
    timestamp = int(time.time())
    entries = sorted(source.iterdir(), key=lambda path: (path.suffix.lower() != ".db", path.name))
    for entry in entries:
        if entry.name in excluded:
            continue
        if entry.name.endswith((".db-wal", ".db-shm")):
            try:
                entry.unlink()
            except OSError:
                pass
            continue
        target = destination / entry.name
        if target.exists():
            backup = destination / f"{entry.name}.migration-{timestamp}-{uuid.uuid4().hex[:6]}"
            target.replace(backup)
        if entry.is_file() and entry.suffix.lower() == ".db":
            for suffix in ("-wal", "-shm"):
                sidecar = destination / f"{entry.name}{suffix}"
                if sidecar.exists():
                    sidecar.replace(
                        destination
                        / f"{sidecar.name}.migration-{timestamp}-{uuid.uuid4().hex[:6]}"
                    )
            source_conn: Optional[sqlite3.Connection] = None
            target_conn: Optional[sqlite3.Connection] = None
            try:
                source_conn = sqlite3.connect(entry, check_same_thread=False)
                source_conn.execute("PRAGMA busy_timeout = 5000")
                target_conn = sqlite3.connect(target, check_same_thread=False)
                source_conn.backup(target_conn)
                target_conn.commit()
            finally:
                if target_conn is not None:
                    target_conn.close()
                if source_conn is not None:
                    source_conn.close()
            try:
                entry.unlink()
            except OSError:
                # A frozen source DB is harmless after cloud.json redirects all
                # future StillPoint access to the device-local state directory.
                pass
            continue
        shutil.move(str(entry), str(target))


def _copy_vault_state_for_cloud(source: Path, destination: Path) -> None:
    """Create a complete device-local snapshot before activating Cloud Folder.

    The synced source is intentionally left untouched. Once cloud.json exists it
    becomes a frozen legacy snapshot and is no longer opened or written by
    StillPoint. This avoids partial migrations and Windows/OneDrive lock races.
    """
    destination.mkdir(parents=True, exist_ok=False)
    for entry in sorted(source.iterdir(), key=lambda path: (path.suffix.lower() != ".db", path.name)):
        if entry.name in {CLOUD_VAULT_METADATA_FILENAME, "stillpoint.lock"} or entry.name.endswith((".db-wal", ".db-shm")):
            continue
        target = destination / entry.name
        if entry.is_file() and entry.suffix.lower() == ".db":
            source_conn: Optional[sqlite3.Connection] = None
            target_conn: Optional[sqlite3.Connection] = None
            try:
                source_conn = sqlite3.connect(entry, check_same_thread=False)
                source_conn.execute("PRAGMA busy_timeout = 5000")
                target_conn = sqlite3.connect(target, check_same_thread=False)
                source_conn.backup(target_conn)
                target_conn.commit()
            finally:
                if target_conn is not None:
                    target_conn.close()
                if source_conn is not None:
                    source_conn.close()
        elif entry.is_dir() and not entry.is_symlink():
            shutil.copytree(entry, target)
        else:
            shutil.copy2(entry, target)


def transition_active_vault_remote_mode(mode: str) -> None:
    """Change mode and migrate cloud-unsafe runtime state when required."""
    cleaned = str(mode or "").strip().lower()
    if cleaned not in _VALID_REMOTE_MODES:
        cleaned = "none"
    root = _current_active_root()
    if root is None:
        return
    was_cloud = load_cloud_vault_metadata(root) is not None
    wants_cloud = cleaned == "cloud"
    if was_cloud == wants_cloud:
        save_vault_remote_mode(cleaned)
        return

    close_cached_vault_connections()
    synced_state = root / ".stillpoint"
    if wants_cloud:
        marker = {
            "type": "stillpoint-cloud-folder",
            "version": 1,
            "vault_id": str(uuid.uuid4()),
            "provider": "OneDrive / Google Drive",
            "keep_offline": True,
        }
        local_state = _cloud_vault_state_root() / marker["vault_id"]
        _copy_vault_state_for_cloud(synced_state, local_state)
        synced_state.mkdir(parents=True, exist_ok=True)
        cloud_vault_metadata_path(root).write_text(
            json.dumps(marker, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    else:
        local_state = vault_state_dir(root)
        synced_state.mkdir(parents=True, exist_ok=True)
        _move_vault_state(local_state, synced_state, excluded={"stillpoint.lock"})
        marker_path = cloud_vault_metadata_path(root)
        if marker_path.exists():
            marker_path.replace(synced_state / f"cloud-disabled-{int(time.time())}.json")
    _activate_root(root, persist_global=False)
    save_vault_remote_mode(cleaned)


def load_homebase_vault_metadata(vault_root: str | Path) -> Optional[dict[str, Any]]:
    """Load vault-local Homebase metadata without any secrets."""
    try:
        path = _homebase_vault_metadata_path(vault_root)
        if not path.exists():
            return None
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            return None
        server_url = str(payload.get("server_url") or "").strip().rstrip("/")
        vault_id = str(payload.get("vault_id") or "").strip()
        if not server_url or not vault_id:
            return None
        result: dict[str, Any] = {
            "mode": "connect",
            "server_url": server_url,
            "verify_ssl": bool(payload.get("verify_ssl", True)),
            "vault_id": vault_id,
            "vault_name": str(payload.get("vault_name") or "").strip(),
        }
        if "auto_sync" in payload:
            result["auto_sync"] = bool(payload.get("auto_sync"))
        if "sync_at_startup" in payload:
            result["sync_at_startup"] = bool(payload.get("sync_at_startup"))
        for key, default in (
            ("interval_seconds", 60),
            ("push_debounce_seconds", 3),
            ("max_parallel_transfers", 3),
        ):
            if key in payload:
                try:
                    result[key] = int(payload.get(key, default))
                except (TypeError, ValueError):
                    result[key] = default
        return result
    except Exception:
        return None


def save_homebase_vault_metadata(vault_root: str | Path, entry: dict[str, Any]) -> bool:
    """Persist vault-local Homebase metadata without passwords, tokens, or passphrases."""
    try:
        root = Path(vault_root)
        server_url = str(entry.get("server_url") or "").strip().rstrip("/")
        vault_id = str(entry.get("vault_id") or "").strip()
        if not server_url or not vault_id:
            return False
        path = _homebase_vault_metadata_path(root)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "type": "stillpoint-homebase-vault",
            "version": 1,
            "mode": "connect",
            "server_url": server_url,
            "verify_ssl": bool(entry.get("verify_ssl", True)),
            "vault_id": vault_id,
            "vault_name": str(entry.get("name") or entry.get("vault_name") or root.name).strip(),
        }
        for key in ("auto_sync", "sync_at_startup"):
            if key in entry:
                payload[key] = bool(entry.get(key))
        for key, default in (
            ("interval_seconds", 60),
            ("push_debounce_seconds", 3),
            ("max_parallel_transfers", 3),
        ):
            if key in entry:
                payload[key] = int(entry.get(key, default))
        path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return True
    except Exception:
        return False

def load_non_actionable_task_tags() -> str:
    """Load the configured non-actionable task tags as a space-separated string (default: '@wait @wt @someday')."""
    payload = _read_global_config()
    tags = payload.get("non_actionable_task_tags")
    if isinstance(tags, str) and tags.strip():
        return tags.strip()
    return "@wait @wt @someday"

def load_non_actionable_task_tags_list() -> list[str]:
    """Return configured non-actionable tags as lower-case names without leading @ symbols."""
    raw = load_non_actionable_task_tags()
    tags: list[str] = []
    for token in raw.replace(",", " ").split():
        cleaned = token.lstrip("@").strip()
        if cleaned:
            tags.append(cleaned.lower())
    return tags

def save_non_actionable_task_tags(tags: str) -> None:
    """Save the non-actionable task tags as a space-separated string."""
    _update_global_config({"non_actionable_task_tags": tags.strip()})


def load_task_boards_enabled() -> bool:
    return bool(_read_global_config().get("task_boards_enabled", False))


def save_task_boards_enabled(enabled: bool) -> None:
    _update_global_config({"task_boards_enabled": bool(enabled)})


def load_task_board_stages() -> list[str]:
    value = _read_global_config().get("task_board_stages")
    if isinstance(value, list) and value and all(isinstance(tag, str) for tag in value):
        return value
    return ["@stage_next", "@stage_doing", "@stage_blocked"]


def save_task_board_stages(stages: list[str]) -> None:
    _update_global_config({"task_board_stages": stages})


def load_task_board_new_task_page_mode() -> str:
    return "custom" if _read_global_config().get("task_board_new_task_page_mode") == "custom" else "today"


def save_task_board_new_task_page_mode(mode: str) -> None:
    _update_global_config({"task_board_new_task_page_mode": "custom" if mode == "custom" else "today"})


def load_task_board_new_task_custom_page() -> str:
    value = _read_global_config().get("task_board_new_task_custom_page")
    return value.strip() if isinstance(value, str) else ""


def save_task_board_new_task_custom_page(page: str) -> None:
    _update_global_config({"task_board_new_task_custom_page": page.strip()})


def load_task_board_filter() -> str:
    return _load_vault_kv("task_board_filter") or ""


def save_task_board_filter(value: str) -> None:
    _save_vault_kv("task_board_filter", value.strip())


def load_task_board_show_done() -> bool:
    return _load_vault_kv("task_board_show_done") == "1"


def save_task_board_show_done(show: bool) -> None:
    _save_vault_kv("task_board_show_done", "1" if show else "0")


TaskBoardDateField = Literal["start", "due"]


class TaskBoardFilterOptions(TypedDict, total=False):
    text: str
    start: str
    end: str
    date_preset: str
    column_dates: dict[str, TaskBoardDateField]


TaskBoardFilter = str | TaskBoardFilterOptions


def load_task_board_filter_presets() -> dict[str, TaskBoardFilter]:
    try:
        value = json.loads(_load_vault_kv("task_board_filter_presets") or "{}")
    except (TypeError, ValueError):
        return {}
    if not isinstance(value, dict):
        return {}
    presets: dict[str, TaskBoardFilter] = {}
    for name, expression in value.items():
        if not name.strip():
            continue
        if isinstance(expression, str) and expression.strip():
            presets[name] = expression
        if not isinstance(expression, dict):
            continue
        fields = ("text", "start", "end", "date_preset")
        if not all(isinstance(expression.get(field, ""), str) for field in fields):
            continue
        column_dates = expression.get("column_dates", {})
        if not isinstance(column_dates, dict) or not all(field in ("start", "due") for field in column_dates.values()):
            continue
        if column_dates or any(expression.get(field) for field in fields):
            presets[name] = expression
    return presets


def save_task_board_filter_presets(presets: dict[str, TaskBoardFilter]) -> None:
    _save_vault_kv("task_board_filter_presets", json.dumps(presets, ensure_ascii=False))


def load_task_board_order() -> list[str]:
    try:
        value = json.loads(_load_vault_kv("task_board_order") or "[]")
    except (TypeError, ValueError):
        return []
    return list(dict.fromkeys(value)) if isinstance(value, list) and all(isinstance(item, str) for item in value) else []


def save_task_board_order(task_ids: list[str]) -> None:
    _save_vault_kv("task_board_order", json.dumps(task_ids))

def load_last_vault() -> Optional[str]:
    payload = _read_global_config()
    last = payload.get("last_vault")
    return last if isinstance(last, str) else None


def save_last_vault(path: str) -> None:
    _update_global_config({"last_vault": path})


def load_theme_preference() -> str:
    payload = _read_global_config()
    theme_name = payload.get("theme_name")
    if not isinstance(theme_name, str) or not theme_name.strip():
        return "default"
    return theme_name.strip()


def save_theme_preference(theme_name: str) -> None:
    name = (theme_name or "").strip()
    _update_global_config({"theme_name": name or "default"})


def load_reading_view_use_theme_colors() -> bool:
    """Return whether Markdown Reading View should use the active theme palette."""
    value = _read_global_config().get("reading_view_use_theme_colors", False)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def save_reading_view_use_theme_colors(enabled: bool) -> None:
    """Persist the app-wide Markdown Reading View palette preference."""
    _update_global_config({"reading_view_use_theme_colors": bool(enabled)})


def load_reading_view_background() -> str:
    value = _read_global_config().get("reading_view_background")
    if value in {"theme", "white", "paper", "mist", "dusk"}:
        return value
    return "theme" if load_reading_view_use_theme_colors() else "white"


def save_reading_view_background(background: str) -> None:
    if background not in {"theme", "white", "paper", "mist", "dusk"}:
        raise ValueError("Unknown reading background")
    _update_global_config({"reading_view_background": background})


def load_mode_reading_preferences(mode: str) -> dict:
    payload = _read_global_config().get(f"{mode}_reading", {})
    payload = payload if isinstance(payload, dict) else {}
    background = payload.get("background", "theme")
    return {
        "background": background if background in {"theme", "white", "paper", "mist", "dusk"} else "theme",
        "options": normalize_reading_options(payload.get("options", {})),
    }


def save_mode_reading_preferences(mode: str, *, background=None, options=None) -> None:
    if mode not in {"focus", "audience", "page_editor", "map"}:
        raise ValueError("Unknown reading mode")
    preferences = load_mode_reading_preferences(mode)
    if background is not None:
        preferences["background"] = background
    if options is not None:
        preferences["options"] = normalize_reading_options(options)
    _update_global_config({f"{mode}_reading": preferences})


def load_page_editor_reading_view() -> bool:
    value = _read_global_config().get("page_editor_reading_view", False)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def save_page_editor_reading_view(enabled: bool) -> None:
    _update_global_config({"page_editor_reading_view": bool(enabled)})


def normalize_reading_options(value) -> dict:
    value = value if isinstance(value, dict) else {}
    width = value.get("width", "comfortable")
    spacing = value.get("spacing", "normal")
    try:
        size = max(60, min(200, int(value.get("size", 100))))
    except (ValueError, TypeError, OverflowError):
        size = 100
    return {
        "width": width if width in ("narrow", "comfortable", "wide", "full") else "comfortable",
        "size": size,
        "spacing": spacing if spacing in ("compact", "normal", "relaxed") else "normal",
        "stripe_tables": bool(value.get("stripe_tables", True)),
    }


def load_reading_options() -> dict:
    return normalize_reading_options(_read_global_config().get("reading_options"))


def save_reading_options(options: dict) -> None:
    _update_global_config({"reading_options": normalize_reading_options(options)})


def load_vault_theme_override() -> Optional[str]:
    """Return per-vault theme override, or None when unset."""
    value = (_load_vault_kv("vault_theme_override") or "").strip()
    return value or None


def save_vault_theme_override(theme_name: Optional[str]) -> None:
    """Persist per-vault theme override, or clear when None/empty."""
    value = str(theme_name or "").strip()
    _save_vault_kv("vault_theme_override", value or None)


def load_effective_theme_preference() -> str:
    """Return the active theme, preferring any per-vault override when available."""
    override = load_vault_theme_override()
    if override:
        return override
    return load_theme_preference()


def load_vault_accent_color() -> Optional[str]:
    """Return per-vault accent color (hex #RRGGBB), or None when unset."""
    conn = _get_conn()
    if not conn:
        return None
    try:
        row = conn.execute("SELECT value FROM kv WHERE key = 'vault_accent_color'").fetchone()
    except sqlite3.OperationalError:
        return None
    if not row or row[0] is None:
        return None
    value = str(row[0]).strip()
    if not re.match(r"^#[0-9a-fA-F]{6}$", value):
        return None
    return value


def save_vault_accent_color(color_hex: Optional[str]) -> None:
    """Persist per-vault accent color (#RRGGBB), or clear when None/empty."""
    conn = _get_conn()
    if not conn:
        return
    value = str(color_hex or "").strip()
    if value and not re.match(r"^#[0-9a-fA-F]{6}$", value):
        return
    try:
        if not value:
            conn.execute("DELETE FROM kv WHERE key = 'vault_accent_color'")
        else:
            conn.execute(
                "REPLACE INTO kv(key, value) VALUES(?, ?)",
                ("vault_accent_color", value),
            )
        conn.commit()
    except sqlite3.OperationalError:
        return


def _is_help_vault_path(path: str) -> bool:
    try:
        return Path(path).name.lower() == "help-vault"
    except Exception:
        return False


def load_known_vaults() -> list[dict[str, str]]:
    """Load previously used vaults with display names."""
    payload = _read_global_config()
    vaults = payload.get("vaults", [])
    result: list[dict[str, str]] = []
    if isinstance(vaults, list):
        for entry in vaults:
            if isinstance(entry, str):
                path = entry
                entry_name = None
                last_opened = None
            elif isinstance(entry, dict):
                path = entry.get("path")
                entry_name = entry.get("name")
                last_opened = entry.get("last_opened_at")
            else:
                continue
            if not path:
                continue
            if _is_help_vault_path(path):
                continue
            name = entry_name or Path(path).name
            row = {"name": str(name), "path": str(path)}
            if isinstance(last_opened, str) and last_opened.strip():
                row["last_opened_at"] = last_opened.strip()
            result.append(row)
    return result


def remember_vault(path: str, name: Optional[str] = None) -> None:
    """Add or move a vault to the top of the known vault list."""
    normalized_path = str(Path(path))
    if _is_help_vault_path(normalized_path):
        payload = _read_global_config()
        vaults = payload.get("vaults", [])
        if isinstance(vaults, list):
            filtered = [
                entry
                for entry in vaults
                if not _is_help_vault_path(str(entry.get("path", "")))
            ]
            if filtered != vaults:
                _update_global_config({"vaults": filtered})
        return
    display_name = name or Path(normalized_path).name
    vaults = [v for v in load_known_vaults() if v.get("path") != normalized_path]
    vaults.insert(
        0,
        {
            "name": display_name,
            "path": normalized_path,
            "last_opened_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    _update_global_config({"vaults": vaults})


def load_vault_last_opened(vault_key: str) -> Optional[str]:
    key = str(vault_key or "").strip()
    if not key:
        return None
    payload = _read_global_config()
    values = payload.get("vault_last_opened")
    if not isinstance(values, dict):
        return None
    value = values.get(key)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def mark_vault_last_opened(vault_key: str, when_iso: Optional[str] = None) -> None:
    key = str(vault_key or "").strip()
    if not key:
        return
    payload = _read_global_config()
    values = payload.get("vault_last_opened")
    if not isinstance(values, dict):
        values = {}
    values[key] = when_iso or datetime.now(timezone.utc).isoformat()
    _update_global_config({"vault_last_opened": values})


def delete_known_vault(path: str) -> None:
    """Remove a vault from the known list and clear default if it matched."""
    normalized_path = str(Path(path))
    payload = _read_global_config()
    vaults = payload.get("vaults", [])
    filtered: list[dict[str, str]] = []
    if isinstance(vaults, list):
        for entry in vaults:
            if not isinstance(entry, dict):
                continue
            if str(entry.get("path")) == normalized_path:
                continue
            path_val = entry.get("path")
            name_val = entry.get("name") or (Path(path_val).name if path_val else None)
            if path_val:
                filtered.append({"name": str(name_val), "path": str(path_val)})
    updates: dict = {"vaults": filtered}
    if payload.get("default_vault") == normalized_path:
        updates["default_vault"] = None
    _update_global_config(updates)


def load_remote_auth(server_key: str) -> dict[str, str]:
    """Return stored remote auth metadata for a server key."""
    payload = _read_global_config()
    auth_map = payload.get("remote_auth", {})
    if not isinstance(auth_map, dict):
        return {}
    entry = auth_map.get(server_key)
    return entry if isinstance(entry, dict) else {}


def save_remote_auth(server_key: str, refresh_token: Optional[str], username: Optional[str] = None) -> None:
    """Persist or clear the refresh token for a remote server."""
    payload = _read_global_config()
    auth_map = payload.get("remote_auth")
    if not isinstance(auth_map, dict):
        auth_map = {}
    if refresh_token:
        entry = {"refresh_token": refresh_token}
        if username:
            entry["username"] = username
        auth_map[server_key] = entry
    else:
        auth_map.pop(server_key, None)
    _update_global_config({"remote_auth": auth_map})


def load_remote_servers() -> list[dict[str, str]]:
    """Load configured remote servers."""
    payload = _read_global_config()
    servers = payload.get("remote_servers", [])
    result: list[dict[str, str]] = []
    if isinstance(servers, list):
        for entry in servers:
            if not isinstance(entry, dict):
                continue
            host = entry.get("host")
            port = entry.get("port")
            scheme = entry.get("scheme") or "http"
            verify_ssl = entry.get("verify_ssl", True)
            selected_vaults = entry.get("selected_vaults", [])
            if not host or not port:
                continue
            try:
                port_val = int(port)
            except (TypeError, ValueError):
                continue
            if not isinstance(selected_vaults, list):
                selected_vaults = []
            server_entry = {
                "host": str(host),
                "port": str(port_val),
                "scheme": str(scheme),
                "verify_ssl": bool(verify_ssl),
                "selected_vaults": [str(p) for p in selected_vaults if p],
            }
            connect_timeout = entry.get("connect_timeout_s")
            read_timeout = entry.get("read_timeout_s")
            try:
                parsed_connect = float(connect_timeout)
                if parsed_connect > 0:
                    server_entry["connect_timeout_s"] = parsed_connect
            except (TypeError, ValueError):
                pass
            try:
                parsed_read = float(read_timeout)
                if parsed_read > 0:
                    server_entry["read_timeout_s"] = parsed_read
            except (TypeError, ValueError):
                pass
            # Preserve server_password_hash if present
            if "server_password_hash" in entry:
                server_entry["server_password_hash"] = entry["server_password_hash"]
            result.append(server_entry)
    return result


def save_remote_servers(servers: list[dict[str, str]]) -> None:
    """Persist the configured remote servers list."""
    _update_global_config({"remote_servers": servers})


def add_remote_server(
    host: str,
    port: int,
    scheme: str = "http",
    verify_ssl: bool = True,
    selected_vaults: Optional[list[str]] = None,
    server_password_hash: Optional[str] = None,
    connect_timeout_s: Optional[float] = None,
    read_timeout_s: Optional[float] = None,
) -> None:
    """Add or update a remote server entry."""
    import os
    debug = log_enabled("remote_vaults")
    
    host = host.strip()
    scheme = scheme.strip() or "http"
    payload = _read_global_config()
    servers = payload.get("remote_servers", [])
    if not isinstance(servers, list):
        servers = []
    filtered: list[dict[str, str]] = []
    for entry in servers:
        if not isinstance(entry, dict):
            continue
        if (
            entry.get("host") == host
            and str(entry.get("port")) == str(port)
            and entry.get("scheme") == scheme
        ):
            if debug:
                print(f"[Config.add_remote_server] Removing existing entry for {scheme}://{host}:{port}")
            continue
        filtered.append(entry)
    new_entry = {
        "host": host,
        "port": str(port),
        "scheme": scheme,
        "verify_ssl": bool(verify_ssl),
        "selected_vaults": selected_vaults or [],
    }
    if connect_timeout_s is not None:
        try:
            parsed_connect = float(connect_timeout_s)
            if parsed_connect > 0:
                new_entry["connect_timeout_s"] = parsed_connect
        except (TypeError, ValueError):
            pass
    if read_timeout_s is not None:
        try:
            parsed_read = float(read_timeout_s)
            if parsed_read > 0:
                new_entry["read_timeout_s"] = parsed_read
        except (TypeError, ValueError):
            pass
    if server_password_hash:
        new_entry["server_password_hash"] = server_password_hash
        if debug:
            print(f"[Config.add_remote_server] Adding password hash to new entry")
    else:
        if debug:
            print(f"[Config.add_remote_server] NO password hash provided (value={repr(server_password_hash)})")
    
    if debug:
        print(f"[Config.add_remote_server] New entry keys: {list(new_entry.keys())}")
        print(f"[Config.add_remote_server] Has password: {'server_password_hash' in new_entry}")
    
    filtered.append(new_entry)
    _update_global_config({"remote_servers": filtered})
    
    if debug:
        print(f"[Config.add_remote_server] Config updated, verifying write...")
        # Verify it was written
        reread = _read_global_config()
        reread_servers = reread.get("remote_servers", [])
        for entry in reread_servers:
            if (
                entry.get("host") == host
                and str(entry.get("port")) == str(port)
                and entry.get("scheme") == scheme
            ):
                print(f"[Config.add_remote_server] Re-read entry keys: {list(entry.keys())}")
                print(f"[Config.add_remote_server] Re-read has password: {'server_password_hash' in entry}")
                if "server_password_hash" in entry:
                    print(f"[Config.add_remote_server] Re-read password value: {'<hash>' if entry['server_password_hash'] else 'None/Empty'}")


def delete_remote_server(host: str, port: int, scheme: str = "http") -> None:
    """Remove a remote server entry."""
    payload = _read_global_config()
    servers = payload.get("remote_servers", [])
    if not isinstance(servers, list):
        return
    filtered: list[dict[str, str]] = []
    for entry in servers:
        if not isinstance(entry, dict):
            continue
        if (
            entry.get("host") == host
            and str(entry.get("port")) == str(port)
            and entry.get("scheme") == scheme
        ):
            continue
        filtered.append(entry)
    _update_global_config({"remote_servers": filtered})


def get_server_password_hash(host: str, port: int, scheme: str = "http") -> Optional[str]:
    """Get stored server admin password hash for a remote server."""
    import os
    debug = log_enabled("remote_vaults")
    if debug:
        print(f"[Config] Looking up password: host={host} port={port} (type={type(port).__name__}) scheme={scheme}")
    for entry in load_remote_servers():
        entry_host = entry.get("host")
        entry_port = entry.get("port")
        entry_scheme = entry.get("scheme")
        if debug:
            print(f"[Config]   Checking entry: host={entry_host} port={entry_port} (type={type(entry_port).__name__}) scheme={entry_scheme}")
        if (
            entry.get("host") == host
            and str(entry.get("port")) == str(port)
            and entry.get("scheme") == scheme
        ):
            result = entry.get("server_password_hash")
            if debug:
                print(f"[Config]   MATCH! Found password hash: {bool(result)}")
            return result
    if debug:
        print(f"[Config]   No match found")
    return None


def load_default_vault() -> Optional[str]:
    payload = _read_global_config()
    default_path = payload.get("default_vault")
    return default_path if isinstance(default_path, str) else None


def save_default_vault(path: Optional[str]) -> None:
    # Keep a provenance marker so migrations can distinguish a user/default
    # selection from older code that accidentally promoted a vault.
    _update_global_config(
        {
            "default_vault": path,
            "default_vault_confirmation": path,
        }
    )


def load_default_vault_confirmation() -> Optional[str]:
    payload = _read_global_config()
    value = payload.get("default_vault_confirmation")
    return value if isinstance(value, str) and value.strip() else None


def load_quick_capture_vault() -> Optional[str]:
    payload = _read_global_config()
    value = payload.get("quick_capture_vault")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def save_quick_capture_vault(path: Optional[str]) -> None:
    value = path.strip() if isinstance(path, str) and path.strip() else None
    _update_global_config({"quick_capture_vault": value})


def load_quick_capture_page_mode() -> str:
    payload = _read_global_config()
    mode = payload.get("quick_capture_page_mode")
    return mode if mode in ("today", "custom") else "today"


def save_quick_capture_page_mode(mode: str) -> None:
    _update_global_config({"quick_capture_page_mode": "custom" if mode == "custom" else "today"})


def load_quick_capture_custom_page() -> Optional[str]:
    payload = _read_global_config()
    value = payload.get("quick_capture_custom_page")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def save_quick_capture_custom_page(value: Optional[str]) -> None:
    cleaned = value.strip() if isinstance(value, str) and value.strip() else None
    _update_global_config({"quick_capture_custom_page": cleaned})


def load_quick_capture_header() -> str:
    payload = _read_global_config()
    value = payload.get("quick_capture_header")
    if isinstance(value, str):
        cleaned = value.strip().lstrip("#").strip()
        if cleaned:
            return cleaned
    return "QuickCaptures"


def save_quick_capture_header(value: Optional[str]) -> None:
    cleaned = str(value or "").strip().lstrip("#").strip() or "QuickCaptures"
    _update_global_config({"quick_capture_header": cleaned})


def load_quick_capture_triage_enabled(default: bool = False) -> bool:
    payload = _read_global_config()
    value = payload.get("quick_capture_triage_enabled")
    return bool(value) if isinstance(value, bool) else bool(default)


def save_quick_capture_triage_enabled(enabled: bool) -> None:
    _update_global_config({"quick_capture_triage_enabled": bool(enabled)})


def load_quick_capture_history() -> list[dict]:
    """Return recent capture receipts used by the lightweight history UI."""
    payload = _read_global_config()
    value = payload.get("quick_capture_history")
    if not isinstance(value, list):
        return []
    return [dict(entry) for entry in value[:20] if isinstance(entry, dict)]


def add_quick_capture_history(entry: dict) -> None:
    """Record capture metadata without duplicating the full captured note."""
    cleaned = {
        "id": str(entry.get("id") or ""),
        "created": str(entry.get("created") or ""),
        "destination": str(entry.get("destination") or ""),
        "excerpt": str(entry.get("excerpt") or "")[:160],
        "path": str(entry.get("path") or ""),
        "vault_path": str(entry.get("vault_path") or ""),
        "kind": str(entry.get("kind") or ""),
        "server_url": str(entry.get("server_url") or ""),
        "page_mode": str(entry.get("page_mode") or "today"),
        "page_ref": str(entry.get("page_ref") or ""),
    }
    history = load_quick_capture_history()
    capture_id = cleaned["id"]
    if capture_id:
        history = [item for item in history if str(item.get("id") or "") != capture_id]
    _update_global_config({"quick_capture_history": [cleaned, *history][:20]})


def remove_quick_capture_history(capture_id: str) -> None:
    history = [
        item
        for item in load_quick_capture_history()
        if str(item.get("id") or "") != str(capture_id or "")
    ]
    _update_global_config({"quick_capture_history": history})


def load_quick_capture_last_vault() -> Optional[str]:
    value = _read_global_config().get("quick_capture_last_vault")
    return value if isinstance(value, str) and value else None


def save_quick_capture_last_vault(vault: str) -> None:
    _update_global_config({"quick_capture_last_vault": vault})


def load_quick_capture_app_hotkey() -> str:
    value = _read_global_config().get("quick_capture_app_hotkey")
    if isinstance(value, str):
        return value.strip()
    return "Meta+Alt+Space" if platform.system() == "Darwin" else "Ctrl+Alt+Space"


def save_quick_capture_app_hotkey(hotkey: str) -> None:
    value = hotkey.strip() if isinstance(hotkey, str) else ""
    _update_global_config({"quick_capture_app_hotkey": value})


def load_focus_stillpoint_hotkey() -> str:
    value = _read_global_config().get("focus_stillpoint_hotkey")
    if isinstance(value, str):
        return value.strip()
    # Qt.Meta is physical Control on macOS; Qt.Ctrl is Command there.
    return "Meta+Shift+~" if platform.system() == "Darwin" else "Ctrl+Shift+~"


def save_focus_stillpoint_hotkey(hotkey: str) -> None:
    value = hotkey.strip() if isinstance(hotkey, str) else ""
    _update_global_config({"focus_stillpoint_hotkey": value})


def load_tray_icon_enabled() -> bool:
    payload = _read_global_config()
    value = payload.get("tray_icon_enabled")
    if value is None:
        return True
    return bool(value)


def save_tray_icon_enabled(enabled: bool) -> None:
    _update_global_config({"tray_icon_enabled": bool(enabled)})


def load_minimize_to_tray_enabled() -> bool:
    payload = _read_global_config()
    value = payload.get("minimize_to_tray")
    if value is None:
        return True
    return bool(value)


def save_minimize_to_tray_enabled(enabled: bool) -> None:
    _update_global_config({"minimize_to_tray": bool(enabled)})


def load_print_auto_pop_browser() -> bool:
    payload = _read_global_config()
    value = payload.get("print_auto_pop_browser")
    if value is None:
        return True
    return bool(value)


def save_print_auto_pop_browser(enabled: bool) -> None:
    _update_global_config({"print_auto_pop_browser": bool(enabled)})


def load_map_note_panel_visible() -> bool:
    payload = _read_global_config()
    value = payload.get("map_note_panel_visible")
    if value is None:
        return True
    return bool(value)


def save_map_note_panel_visible(visible: bool) -> None:
    _update_global_config({"map_note_panel_visible": bool(visible)})


def load_map_note_font_size_offset() -> int:
    """Load the font size offset for map note previews. Defaults to 0."""
    payload = _read_global_config()
    value = payload.get("map_note_font_size_offset")
    if value is None:
        return 0
    return int(value)


def save_map_note_font_size_offset(offset: int) -> None:
    """Save the font size offset for map note previews."""
    _update_global_config({"map_note_font_size_offset": int(offset)})


def load_map_content_font_size(view: str, default: int = 12) -> int:
    if view not in {"read", "edit"}:
        raise ValueError("Unknown map content view")
    value = _read_global_config().get(f"map_{view}_font_size", default)
    try:
        return max(8, min(36, int(value)))
    except (TypeError, ValueError, OverflowError):
        return max(8, min(36, int(default)))


def save_map_content_font_size(view: str, size: int) -> None:
    if view not in {"read", "edit"}:
        raise ValueError("Unknown map content view")
    _update_global_config({f"map_{view}_font_size": max(8, min(36, int(size)))})


def load_map_popup_geometry(view: str) -> Optional[str]:
    value = _read_global_config().get(f"map_{view}_popup_geometry")
    return value if isinstance(value, str) else None


def load_map_popup_size(view: str) -> tuple[int, int] | None:
    value = _read_global_config().get(f"map_{view}_popup_size")
    if isinstance(value, list) and len(value) == 2 and all(type(side) is int and side > 0 for side in value):
        return value[0], value[1]
    return None


def save_map_popup_size(view: str, width: int, height: int) -> None:
    _update_global_config({f"map_{view}_popup_size": [width, height]})


def load_vi_cursor_style() -> str:
    """Load app-level preference for vi-mode cursor style: 'block' or 'line'."""
    if not GLOBAL_CONFIG.exists():
        return "block" if platform.system() == "Windows" else "line"
    try:
        payload = json.loads(GLOBAL_CONFIG.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return "block" if platform.system() == "Windows" else "line"
    style = str(payload.get("vi_cursor_style") or "").strip().lower()
    if style in {"block", "line"}:
        return style
    if "vi_block_cursor" in payload:
        return "block" if bool(payload["vi_block_cursor"]) else "line"
    return "block" if platform.system() == "Windows" else "line"


def save_vi_cursor_style(style: str) -> None:
    """Save app-level preference for vi-mode cursor style."""
    normalized = str(style or "").strip().lower()
    if normalized not in {"block", "line"}:
        normalized = "line"
    _update_global_config({"vi_cursor_style": normalized, "vi_block_cursor": normalized == "block"})


def load_vi_block_cursor_enabled() -> bool:
    """Backward-compatible wrapper for legacy vi-mode block cursor preference."""
    return load_vi_cursor_style() == "block"


def save_vi_block_cursor_enabled(enabled: bool) -> None:
    """Backward-compatible wrapper for legacy vi-mode block cursor preference."""
    save_vi_cursor_style("block" if enabled else "line")


def load_vi_mode_enabled() -> bool:
    """Return whether vi-mode navigation/editing is enabled globally (default: False)."""
    payload = _read_global_config()
    return bool(payload.get("enable_vi_mode", False))




def load_minimal_font_scan_enabled() -> bool:
    """Return whether minimal font scanning is enabled globally (default: True)."""
    payload = _read_global_config()
    val = payload.get("minimal_font_scan")
    if val is None:
        return True
    if isinstance(val, bool):
        return val
    return bool(val)


def load_rewrite_backlinks_on_move() -> bool:
    """Return whether to rewrite backlinks after page moves or renames (default: True)."""
    payload = _read_global_config()
    val = payload.get("rewrite_backlinks_on_move")
    if val is None:
        return True
    return bool(val)


def save_rewrite_backlinks_on_move(enabled: bool) -> None:
    """Persist the backlink rewrite preference for page moves and renames."""
    _update_global_config({"rewrite_backlinks_on_move": bool(enabled)})


def load_prefer_short_links() -> bool:
    """Return whether to prefer short link labels during link insertion (default: True)."""
    payload = _read_global_config()
    val = payload.get("prefer_short_links")
    if val is None:
        return True
    return bool(val)


def save_prefer_short_links(enabled: bool) -> None:
    """Persist preference for short link labels on insertion."""
    _update_global_config({"prefer_short_links": bool(enabled)})


_MOVE_TEXT_INSERT_LINK_CACHE: Optional[bool] = None


def load_move_text_insert_link_enabled() -> bool:
    """Return whether moving text should insert a link back to the destination (default: True)."""
    global _MOVE_TEXT_INSERT_LINK_CACHE
    if _MOVE_TEXT_INSERT_LINK_CACHE is not None:
        return _MOVE_TEXT_INSERT_LINK_CACHE
    payload = _read_global_config()
    val = payload.get("move_text_insert_link")
    if val is None:
        _MOVE_TEXT_INSERT_LINK_CACHE = True
        return True
    _MOVE_TEXT_INSERT_LINK_CACHE = bool(val)
    return _MOVE_TEXT_INSERT_LINK_CACHE


def save_move_text_insert_link_enabled(enabled: bool) -> None:
    """Persist preference for inserting a link when moving text."""
    global _MOVE_TEXT_INSERT_LINK_CACHE
    _MOVE_TEXT_INSERT_LINK_CACHE = bool(enabled)
    _update_global_config({"move_text_insert_link": bool(enabled)})


def save_minimal_font_scan_enabled(enabled: bool) -> None:
    """Persist preference for enabling minimal font scanning."""
    _update_global_config({"minimal_font_scan": bool(enabled)})


def load_application_font() -> Optional[str]:
    """Return preferred application font family (None for system default)."""
    payload = _read_global_config()
    font = payload.get("application_font")
    if isinstance(font, str) and font.strip():
        return font.strip()
    return None


def save_application_font(font: Optional[str]) -> None:
    """Persist preferred application font family."""
    value = font.strip() if isinstance(font, str) and font.strip() else None
    _update_global_config({"application_font": value})


def load_application_font_size() -> Optional[int]:
    """Return preferred application font size (None for system default)."""
    payload = _read_global_config()
    if "application_font_size" not in payload:
        return 11
    size = payload.get("application_font_size")
    if size is None:
        return None
    try:
        return max(6, int(size))
    except (TypeError, ValueError):
        return 11


def save_application_font_size(size: Optional[int]) -> None:
    """Persist preferred application font size (None to use system default)."""
    if size is None:
        _update_global_config({"application_font_size": None})
        return
    try:
        value = max(6, int(size))
    except (TypeError, ValueError):
        value = None
    _update_global_config({"application_font_size": value})


def load_default_markdown_font() -> Optional[str]:
    """Return preferred Markdown editor font family (None for default)."""
    payload = _read_global_config()
    font = payload.get("default_markdown_font")
    if isinstance(font, str) and font.strip():
        return font.strip()
    return None


def load_default_markdown_font_size(default: int = 12) -> int:
    """Return preferred Markdown editor font size."""
    payload = _read_global_config()
    size = payload.get("default_markdown_font_size")
    try:
        return max(6, int(size))
    except Exception:
        return max(6, int(default))


def save_default_markdown_font_size(size: int) -> None:
    """Persist preferred Markdown editor font size."""
    try:
        value = max(6, int(size))
    except Exception:
        value = 12
    _update_global_config({"default_markdown_font_size": value})


def save_default_markdown_font(font: Optional[str]) -> None:
    """Persist preferred Markdown editor font family."""
    value = font.strip() if isinstance(font, str) and font.strip() else None
    _update_global_config({"default_markdown_font": value})


def load_hr_line_height(default: float = 1.0) -> float:
    """Return preferred horizontal-rule line height in points."""
    payload = _read_global_config()
    raw = payload.get("hr_line_height")
    try:
        return max(0.5, min(float(raw), 8.0))
    except Exception:
        return max(0.5, min(float(default), 8.0))


def save_hr_line_height(height: float) -> None:
    """Persist preferred horizontal-rule line height in points."""
    try:
        value = max(0.5, min(float(height), 8.0))
    except Exception:
        value = 1.0
    _update_global_config({"hr_line_height": value})


def load_markdown_image_max_width(default: int = 900) -> int:
    """Return preferred max inline attachment image width for the Markdown editor."""
    payload = _read_global_config()
    value = payload.get("markdown_image_max_width")
    allowed = {300, 600, 900, 1200, 1500}
    try:
        parsed = int(value)
    except Exception:
        parsed = int(default)
    if parsed not in allowed:
        parsed = int(default)
    return parsed


def save_markdown_image_max_width(width: int) -> None:
    """Persist preferred max inline attachment image width for the Markdown editor."""
    allowed = {300, 600, 900, 1200, 1500}
    try:
        value = int(width)
    except Exception:
        value = 900
    if value not in allowed:
        value = 900
    _update_global_config({"markdown_image_max_width": value})


def save_vi_mode_enabled(enabled: bool) -> None:
    """Persist the vi-mode enablement flag to the global config."""
    _update_global_config({"enable_vi_mode": bool(enabled)})


def load_ai_chat_font_size(default: int = 13) -> int:
    """Load preferred font size for AI chat panel."""
    if not GLOBAL_CONFIG.exists():
        return default
    try:
        payload = json.loads(GLOBAL_CONFIG.read_text(encoding="utf-8"))
        val = int(payload.get("ai_chat_font_size", default))
        # Clamp to sensible range to avoid invalid values (<=0) causing Qt warnings
        return max(6, min(24, val))
    except Exception:
        return default


def save_ai_chat_font_size(size: int) -> None:
    """Persist preferred font size for AI chat panel."""
    try:
        val = int(size)
    except Exception:
        val = 13
    val = max(6, min(24, val))
    _update_global_config({"ai_chat_font_size": val})


def load_ai_chat_font_family() -> Optional[str]:
    """Load preferred font family for AI chat panel (global)."""
    payload = _read_global_config()
    font = payload.get("ai_chat_font_family")
    if isinstance(font, str) and font.strip():
        return font.strip()
    return None


def save_ai_chat_font_family(font: Optional[str]) -> None:
    """Persist preferred font family for AI chat panel (global)."""
    value = font.strip() if isinstance(font, str) and font.strip() else None
    _update_global_config({"ai_chat_font_family": value})


def load_one_shot_font_size(default: int = 12) -> int:
    """Load preferred font size for the One-Shot overlay (global)."""
    payload = _read_global_config()
    try:
        size = int(payload.get("one_shot_font_size", default))
        return max(6, min(24, size))
    except Exception:
        return default


def save_one_shot_font_size(size: int) -> None:
    """Persist preferred font size for the One-Shot overlay (global)."""
    try:
        val = int(size)
    except Exception:
        val = 12
    val = max(6, min(24, val))
    _update_global_config({"one_shot_font_size": val})


def load_global_enable_ai_chats() -> bool:
    """Load global preference for enabling AI Chats tab. Defaults to False."""
    if not GLOBAL_CONFIG.exists():
        return False
    try:
        payload = json.loads(GLOBAL_CONFIG.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return False
    return bool(payload.get("enable_ai_chats", False))


def load_enable_ai_chats() -> bool:
    """Load preference for enabling AI Chats tab (vault overrides global)."""
    override = load_vault_enable_ai_chats_override()
    if override is not None:
        return override
    return load_global_enable_ai_chats()

def load_pygments_style(default: str = "monokai") -> str:
    """Load preferred Pygments style for code fences (global, not per-vault)."""
    payload = _read_global_config()
    style = payload.get("pygments_style")
    if isinstance(style, str) and style.strip():
        return style.strip()
    return default


# PlantUML Configuration


def load_plantuml_enabled() -> bool:
    """Load PlantUML rendering enabled flag (default: True)."""
    payload = _read_global_config()
    return payload.get("plantuml_enabled", True)


def save_plantuml_enabled(enabled: bool) -> None:
    """Save PlantUML rendering enabled flag."""
    _update_global_config({"plantuml_enabled": bool(enabled)})


def load_plantuml_jar_path() -> Optional[str]:
    """Load configured PlantUML JAR path (if any)."""
    payload = _read_global_config()
    path = payload.get("plantuml_jar_path")
    return path if isinstance(path, str) and path.strip() else None


def save_plantuml_jar_path(jar_path: str) -> None:
    """Save configured PlantUML JAR path."""
    _update_global_config({"plantuml_jar_path": jar_path.strip() if jar_path else ""})


def load_plantuml_java_path() -> Optional[str]:
    """Load configured Java executable path (if any)."""
    payload = _read_global_config()
    path = payload.get("plantuml_java_path")
    return path if isinstance(path, str) and path.strip() else None


def save_plantuml_java_path(java_path: str) -> None:
    """Save configured Java executable path."""
    _update_global_config({"plantuml_java_path": java_path.strip() if java_path else ""})


def load_plantuml_render_format() -> str:
    """Load PlantUML render format (currently only 'svg' supported)."""
    payload = _read_global_config()
    fmt = payload.get("plantuml_render_format", "svg")
    return fmt if isinstance(fmt, str) else "svg"


def load_plantuml_render_debounce_ms() -> int:
    """Load PlantUML render debounce delay in milliseconds (default: 500)."""
    payload = _read_global_config()
    try:
        ms = int(payload.get("plantuml_render_debounce_ms", 500))
        return max(100, min(5000, ms))  # Clamp to reasonable range
    except (TypeError, ValueError):
        return 500


def save_plantuml_render_debounce_ms(ms: int) -> None:
    """Save PlantUML render debounce delay."""
    try:
        val = int(ms)
        val = max(100, min(5000, val))
    except (TypeError, ValueError):
        val = 500
    _update_global_config({"plantuml_render_debounce_ms": val})


# Mermaid Configuration


def load_mermaid_enabled() -> bool:
    """Load Mermaid rendering enabled flag (default: True)."""
    payload = _read_global_config()
    return payload.get("mermaid_enabled", True)


def save_mermaid_enabled(enabled: bool) -> None:
    """Save Mermaid rendering enabled flag."""
    _update_global_config({"mermaid_enabled": bool(enabled)})


def load_mermaid_mmdc_path() -> Optional[str]:
    """Load the configured Mermaid CLI executable path, if any."""
    payload = _read_global_config()
    path = payload.get("mermaid_mmdc_path")
    return path if isinstance(path, str) and path.strip() else None


def save_mermaid_mmdc_path(mmdc_path: str) -> None:
    """Save the configured Mermaid CLI executable path."""
    _update_global_config({"mermaid_mmdc_path": mmdc_path.strip() if mmdc_path else ""})


def load_mermaid_inline_web_preview() -> bool:
    """Load Mermaid inline web preview preference.

    Defaults to enabled. On Linux and macOS, Mermaid avoids embedding
    QtWebEngine in the main process unless explicitly opted in.
    """
    payload = _read_global_config()
    value = payload.get("mermaid_inline_web_preview")
    if value is None:
        return True
    return bool(value)


def save_mermaid_inline_web_preview(enabled: bool) -> None:
    """Persist Mermaid inline web preview preference."""
    _update_global_config({"mermaid_inline_web_preview": bool(enabled)})


def _merge_mode_settings(payload: dict, defaults: dict) -> dict:
    """Merge persisted mode settings with defaults, dropping unexpected keys."""
    merged = defaults.copy()
    if not isinstance(payload, dict):
        return merged
    for key, default_val in defaults.items():
        val = payload.get(key, default_val)
        if isinstance(default_val, bool):
            merged[key] = bool(val)
        else:
            try:
                merged[key] = type(default_val)(val)
            except Exception:
                merged[key] = default_val
    return merged


def load_focus_mode_settings() -> dict:
    """Return focus mode preferences merged with defaults."""
    defaults = {
        "center_column": True,
        "max_column_width_chars": 80,
        "typewriter_scrolling": False,
        "reading_view": False,
        "paragraph_focus": False,
        "font_size": load_default_markdown_font_size(),
        "font_scale": 1.0,
    }
    payload = _read_global_config()
    merged = _merge_mode_settings(payload.get("focus_mode", {}), defaults)
    try:
        merged["max_column_width_chars"] = max(40, min(999, int(merged.get("max_column_width_chars", defaults["max_column_width_chars"]))))
    except Exception:
        merged["max_column_width_chars"] = defaults["max_column_width_chars"]
    try:
        merged["font_size"] = max(6, int(merged.get("font_size", defaults["font_size"])))
    except Exception:
        merged["font_size"] = defaults["font_size"]
    try:
        merged["font_scale"] = max(0.5, min(2.5, float(merged.get("font_scale", defaults["font_scale"]))))
    except Exception:
        merged["font_scale"] = defaults["font_scale"]
    return merged


def save_focus_mode_settings(settings: dict) -> None:
    """Persist focus mode preferences."""
    defaults = load_focus_mode_settings()
    merged = _merge_mode_settings(settings or {}, defaults)
    _update_global_config({"focus_mode": merged})


def load_audience_mode_settings() -> dict:
    """Return audience mode preferences merged with defaults."""
    defaults = {
        "font_size": load_default_markdown_font_size(),
        "font_scale": 1.15,
        "line_height_scale": 1.15,
        "cursor_spotlight": True,
        "reading_view": False,
        "paragraph_highlight": True,
        "soft_autoscroll": True,
        "show_floating_tools": True,
        "center_column": False,
        "max_column_width_chars": 150,
    }
    payload = _read_global_config()
    settings = payload.get("audience_mode", {})
    merged = _merge_mode_settings(settings if isinstance(settings, dict) else {}, defaults)
    # Clamp reasonable ranges for numeric settings
    try:
        merged["font_size"] = max(6, int(merged.get("font_size", defaults["font_size"])))
    except Exception:
        merged["font_size"] = defaults["font_size"]
    try:
        merged["font_scale"] = max(1.0, min(2.5, float(merged.get("font_scale", defaults["font_scale"]))))
    except Exception:
        merged["font_scale"] = defaults["font_scale"]
    try:
        merged["line_height_scale"] = max(1.0, min(2.5, float(merged.get("line_height_scale", defaults["line_height_scale"]))))
    except Exception:
        merged["line_height_scale"] = defaults["line_height_scale"]
    try:
        merged["max_column_width_chars"] = max(40, min(999, int(merged.get("max_column_width_chars", defaults["max_column_width_chars"]))))
    except Exception:
        merged["max_column_width_chars"] = defaults["max_column_width_chars"]
    return merged


def save_audience_mode_settings(settings: dict) -> None:
    """Persist audience mode preferences."""
    defaults = load_audience_mode_settings()
    merged = _merge_mode_settings(settings or {}, defaults)
    _update_global_config({"audience_mode": merged})

def save_pygments_style(style: str) -> None:
    """Persist preferred Pygments style for code fences (global, not per-vault)."""
    _update_global_config({"pygments_style": style})


def save_enable_ai_chats(enabled: bool) -> None:
    """Save preference for enabling AI Chats tab."""
    _update_global_config({"enable_ai_chats": bool(enabled)})


def load_enable_folder_navigator_chat() -> bool:
    """Return whether external Folder Navigator windows may show AI chat."""
    return bool(_read_global_config().get("enable_folder_navigator_chat", False))


def save_enable_folder_navigator_chat(enabled: bool) -> None:
    _update_global_config({"enable_folder_navigator_chat": bool(enabled)})


def load_global_enable_ai_agents() -> bool:
    """Return global enablement for AI Agents (default False)."""
    payload = _read_global_config()
    return bool(payload.get("enable_ai_agents", False))


def save_enable_ai_agents(enabled: bool) -> None:
    """Save preference for enabling AI Agents."""
    _update_global_config({"enable_ai_agents": bool(enabled)})


def load_seed_agents_workspace(default: bool = True) -> bool:
    """Return whether opening a vault workspace terminal should seed AGENTS.md."""
    payload = _read_global_config()
    val = payload.get("seed_agents_workspace")
    if val is None:
        return default
    return bool(val)


def save_seed_agents_workspace(enabled: bool) -> None:
    """Persist whether opening a vault workspace terminal should seed AGENTS.md."""
    _update_global_config({"seed_agents_workspace": bool(enabled)})


def load_local_filesystem_quiet_seconds(default: int = 10) -> int:
    """Return the quiet-time debounce before local filesystem changes refresh the UI."""
    payload = _read_global_config()
    raw = payload.get("local_filesystem_quiet_seconds", default)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = int(default)
    return max(1, value)


def save_local_filesystem_quiet_seconds(seconds: int) -> None:
    """Persist the quiet-time debounce before local filesystem changes refresh the UI."""
    _update_global_config({"local_filesystem_quiet_seconds": max(1, int(seconds))})


def load_local_filesystem_scan_interval_seconds(default: int = 120) -> int:
    """Return cadence for coarse local-vault change scans."""
    payload = _read_global_config()
    raw = payload.get("local_filesystem_scan_interval_seconds", default)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = int(default)
    return max(15, value)


def save_local_filesystem_scan_interval_seconds(seconds: int) -> None:
    """Persist cadence for coarse local-vault change scans."""
    _update_global_config({"local_filesystem_scan_interval_seconds": max(15, int(seconds))})


def load_agent_tool_settings() -> dict:
    """Load agent tool configuration settings."""
    payload = _read_global_config()
    settings = payload.get("agent_tool_settings", {})
    return settings if isinstance(settings, dict) else {}


def save_agent_tool_settings(settings: dict) -> None:
    """Save agent tool configuration settings."""
    _update_global_config({"agent_tool_settings": settings or {}})


def load_agent_tool_approvals() -> dict:
    """Load per-vault agent tool approvals from global config."""
    payload = _read_global_config()
    approvals = payload.get("agent_tool_approvals", {})
    return approvals if isinstance(approvals, dict) else {}


def is_agent_tool_approved(vault_key: str) -> bool:
    """Return True if agent tools are approved for the given vault key."""
    if not vault_key:
        return False
    approvals = load_agent_tool_approvals()
    return bool(approvals.get(vault_key))


def approve_agent_tool_for_vault(vault_key: str) -> None:
    """Persist approval for agent tools for the given vault key."""
    if not vault_key:
        return
    approvals = load_agent_tool_approvals()
    approvals[vault_key] = True
    _update_global_config({"agent_tool_approvals": approvals})


def _load_vault_override_bool(key: str) -> Optional[bool]:
    """Return per-vault override bool for key, or None if unset."""
    conn = _get_conn()
    if not conn:
        return None
    try:
        cur = conn.execute("SELECT value FROM kv WHERE key = ?", (key,))
        row = cur.fetchone()
    except sqlite3.OperationalError:
        return None
    if not row:
        return None
    val = str(row[0]).strip().lower()
    if val in {"true", "1", "yes"}:
        return True
    if val in {"false", "0", "no"}:
        return False
    return None


def _save_vault_override_bool(key: str, value: Optional[bool]) -> None:
    """Persist per-vault override bool for key, or clear if None."""
    conn = _get_conn()
    if not conn:
        return
    try:
        if value is None:
            conn.execute("DELETE FROM kv WHERE key = ?", (key,))
        else:
            conn.execute(
                "REPLACE INTO kv(key, value) VALUES(?, ?)",
                (key, "true" if value else "false"),
            )
        conn.commit()
    except sqlite3.OperationalError:
        return


def _load_vault_kv(key: str) -> Optional[str]:
    """Return a raw per-vault kv value, or None if unset."""
    conn = _get_conn()
    if not conn:
        return None
    try:
        cur = conn.execute("SELECT value FROM kv WHERE key = ?", (key,))
        row = cur.fetchone()
    except sqlite3.OperationalError:
        return None
    if not row:
        return None
    value = row[0]
    return None if value is None else str(value)


def _save_vault_kv(key: str, value: Optional[str]) -> None:
    """Persist or clear a raw per-vault kv value."""
    conn = _get_conn()
    if not conn:
        return
    try:
        if value is None:
            conn.execute("DELETE FROM kv WHERE key = ?", (key,))
        else:
            conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", (key, str(value)))
        conn.commit()
    except sqlite3.OperationalError:
        return


def _load_vault_int(key: str, default: int) -> int:
    value = _load_vault_kv(key)
    if value is None:
        return int(default)
    try:
        return int(value)
    except (TypeError, ValueError):
        return int(default)


def _save_vault_int(key: str, value: int) -> None:
    _save_vault_kv(key, str(int(value)))


def load_vault_feature_tasks_override() -> Optional[bool]:
    """Return Tasks feature override for this vault."""
    return _load_vault_override_bool("override_feature_tasks_enabled")


def save_vault_feature_tasks_override(value: Optional[bool]) -> None:
    """Persist Tasks feature override for this vault."""
    _save_vault_override_bool("override_feature_tasks_enabled", value)


def load_vault_feature_calendar_override() -> Optional[bool]:
    """Return Calendar feature override for this vault."""
    return _load_vault_override_bool("override_feature_calendar_enabled")


def save_vault_feature_calendar_override(value: Optional[bool]) -> None:
    """Persist Calendar feature override for this vault."""
    _save_vault_override_bool("override_feature_calendar_enabled", value)


def load_vault_feature_link_navigator_override() -> Optional[bool]:
    """Return Link Navigator feature override for this vault."""
    return _load_vault_override_bool("override_feature_link_navigator_enabled")


def save_vault_feature_link_navigator_override(value: Optional[bool]) -> None:
    """Persist Link Navigator feature override for this vault."""
    _save_vault_override_bool("override_feature_link_navigator_enabled", value)


def load_vault_feature_tags_override() -> Optional[bool]:
    """Return Tags feature override for this vault."""
    return _load_vault_override_bool("override_feature_tags_enabled")


def save_vault_feature_tags_override(value: Optional[bool]) -> None:
    """Persist Tags feature override for this vault."""
    _save_vault_override_bool("override_feature_tags_enabled", value)


def load_vault_feature_remote_vaults_override() -> Optional[bool]:
    """Return the legacy remote-vault feature override for this vault."""
    return _load_vault_override_bool("override_feature_remote_vaults_enabled")


def save_vault_feature_remote_vaults_override(value: Optional[bool]) -> None:
    """Persist the legacy remote-vault feature override for this vault."""
    _save_vault_override_bool("override_feature_remote_vaults_enabled", value)


def load_vault_feature_remember_cursor_position_override() -> Optional[bool]:
    """Return remember/restore cursor position override for this vault."""
    return _load_vault_override_bool("override_feature_remember_cursor_position_enabled")


def save_vault_feature_remember_cursor_position_override(value: Optional[bool]) -> None:
    """Persist remember/restore cursor position override for this vault."""
    _save_vault_override_bool("override_feature_remember_cursor_position_enabled", value)


def load_vault_enable_ai_chats_override() -> Optional[bool]:
    """Return AI Chats override for this vault."""
    return _load_vault_override_bool("override_enable_ai_chats")


def save_vault_enable_ai_chats_override(value: Optional[bool]) -> None:
    """Persist AI Chats override for this vault."""
    _save_vault_override_bool("override_enable_ai_chats", value)




def load_global_feature_tasks_enabled(default: bool = True) -> bool:
    """Return whether the Tasks feature is enabled globally."""
    payload = _read_global_config()
    val = payload.get("feature_tasks_enabled")
    if val is None:
        return default
    return bool(val)


def load_feature_tasks_enabled(default: bool = True) -> bool:
    """Return whether the Tasks feature is enabled (vault overrides global)."""
    override = load_vault_feature_tasks_override()
    if override is not None:
        return override
    return load_global_feature_tasks_enabled(default=default)


def save_feature_tasks_enabled(enabled: bool) -> None:
    """Persist preference for enabling the Tasks feature."""
    _update_global_config({"feature_tasks_enabled": bool(enabled)})


def load_global_feature_calendar_enabled(default: bool = True) -> bool:
    """Return whether the Calendar feature is enabled globally."""
    payload = _read_global_config()
    val = payload.get("feature_calendar_enabled")
    if val is None:
        return default
    return bool(val)


def load_feature_calendar_enabled(default: bool = True) -> bool:
    """Return whether the Calendar feature is enabled (vault overrides global)."""
    override = load_vault_feature_calendar_override()
    if override is not None:
        return override
    return load_global_feature_calendar_enabled(default=default)


def save_feature_calendar_enabled(enabled: bool) -> None:
    """Persist preference for enabling the Calendar feature."""
    _update_global_config({"feature_calendar_enabled": bool(enabled)})


def load_global_feature_link_navigator_enabled(default: bool = True) -> bool:
    """Return whether the Link Navigator feature is enabled globally."""
    payload = _read_global_config()
    val = payload.get("feature_link_navigator_enabled")
    if val is None:
        return default
    return bool(val)


def load_feature_link_navigator_enabled(default: bool = True) -> bool:
    """Return whether the Link Navigator feature is enabled (vault overrides global)."""
    override = load_vault_feature_link_navigator_override()
    if override is not None:
        return override
    return load_global_feature_link_navigator_enabled(default=default)


def save_feature_link_navigator_enabled(enabled: bool) -> None:
    """Persist preference for enabling the Link Navigator feature."""
    _update_global_config({"feature_link_navigator_enabled": bool(enabled)})


def load_global_feature_map_enabled(default: bool = True) -> bool:
    """Return whether the Mind Map feature is enabled globally."""
    payload = _read_global_config()
    val = payload.get("feature_map_enabled")
    if val is None:
        return default
    return bool(val)


def load_feature_map_enabled(default: bool = True) -> bool:
    """Return whether the Mind Map feature is enabled."""
    return load_global_feature_map_enabled(default=default)


def save_feature_map_enabled(enabled: bool) -> None:
    """Persist preference for enabling the Mind Map feature."""
    _update_global_config({"feature_map_enabled": bool(enabled)})


def load_global_feature_tags_enabled(default: bool = True) -> bool:
    """Return whether the Tags feature is enabled globally."""
    payload = _read_global_config()
    val = payload.get("feature_tags_enabled")
    if val is None:
        return default
    return bool(val)


def load_feature_tags_enabled(default: bool = True) -> bool:
    """Return whether the Tags feature is enabled (vault overrides global)."""
    override = load_vault_feature_tags_override()
    if override is not None:
        return override
    return load_global_feature_tags_enabled(default=default)


def save_feature_tags_enabled(enabled: bool) -> None:
    """Persist preference for enabling the Tags feature."""
    _update_global_config({"feature_tags_enabled": bool(enabled)})


def load_global_feature_remote_vaults_enabled(default: bool = True) -> bool:
    """Return whether remote vaults are enabled globally."""
    payload = _read_global_config()
    val = payload.get("feature_remote_vaults_enabled")
    if val is None:
        return default
    return bool(val)


def load_feature_remote_vaults_enabled(default: bool = True) -> bool:
    """Return whether remote vaults are enabled (vault overrides global)."""
    override = load_vault_feature_remote_vaults_override()
    if override is not None:
        return override
    return load_global_feature_remote_vaults_enabled(default=default)


def save_feature_remote_vaults_enabled(enabled: bool) -> None:
    """Persist preference for enabling remote vaults."""
    _update_global_config({"feature_remote_vaults_enabled": bool(enabled)})


def load_global_feature_remember_cursor_position_enabled(default: bool = True) -> bool:
    """Return whether remembering/restoring cursor position is enabled globally."""
    payload = _read_global_config()
    val = payload.get("feature_remember_cursor_position_enabled")
    if val is None:
        return default
    return bool(val)


def load_feature_remember_cursor_position_enabled(default: bool = True) -> bool:
    """Return whether cursor position memory is enabled (vault overrides global)."""
    override = load_vault_feature_remember_cursor_position_override()
    if override is not None:
        return override
    return load_global_feature_remember_cursor_position_enabled(default=default)


def save_feature_remember_cursor_position_enabled(enabled: bool) -> None:
    """Persist preference for remembering/restoring cursor position."""
    _update_global_config({"feature_remember_cursor_position_enabled": bool(enabled)})


def load_global_feature_homebase_vaults_enabled(default: bool = True) -> bool:
    """Return whether Homebase vaults are enabled globally."""
    payload = _read_global_config()
    val = payload.get("feature_homebase_vaults_enabled")
    if val is None:
        return default
    return bool(val)


def load_feature_homebase_vaults_enabled(default: bool = True) -> bool:
    """Return whether Homebase vaults are enabled (vault overrides global)."""
    override = _load_vault_override_bool("override_feature_homebase_vaults_enabled")
    if override is not None:
        return override
    return load_global_feature_homebase_vaults_enabled(default=default)


def save_feature_homebase_vaults_enabled(enabled: bool) -> None:
    """Persist preference for enabling Homebase vaults."""
    _update_global_config({"feature_homebase_vaults_enabled": bool(enabled)})


def load_global_feature_keep_search_index_sync_enabled(default: bool = True) -> bool:
    """Return whether periodic search-index sync is enabled globally."""
    payload = _read_global_config()
    val = payload.get("feature_keep_search_index_sync_enabled")
    if val is None:
        return default
    return bool(val)


def save_feature_keep_search_index_sync_enabled(enabled: bool) -> None:
    """Persist preference for periodic search-index sync."""
    _update_global_config({"feature_keep_search_index_sync_enabled": bool(enabled)})


def load_homebase_vault_profiles() -> list[dict[str, Any]]:
    """Load saved Homebase vault connection profiles."""
    payload = _read_global_config()
    rows = payload.get("homebase_vaults", [])
    result: list[dict[str, Any]] = []
    if not isinstance(rows, list):
        return result
    for entry in rows:
        if not isinstance(entry, dict):
            continue
        profile = dict(entry)
        profile_id = str(profile.get("id") or "").strip()
        local_path = str(profile.get("path") or "").strip()
        remote_url = str(profile.get("server_url") or "").strip()
        vault_id = str(profile.get("vault_id") or "").strip()
        if not profile_id:
            profile_id = f"homebase::{remote_url}::{vault_id}::{local_path}"
            profile["id"] = profile_id
        if not local_path or not remote_url or not vault_id:
            continue
        profile["kind"] = "homebase"
        profile["path"] = local_path
        profile["server_url"] = remote_url
        profile["verify_ssl"] = bool(profile.get("verify_ssl", True))
        profile["vault_id"] = vault_id
        profile["name"] = str(profile.get("name") or Path(local_path).name)
        profile["username"] = str(profile.get("username") or "")
        profile["access_token"] = str(profile.get("access_token") or "")
        profile["refresh_token"] = str(profile.get("refresh_token") or "")
        profile["store_passphrase"] = bool(profile.get("store_passphrase", False))
        profile["auto_sync"] = bool(profile.get("auto_sync", True))
        profile["sync_at_startup"] = bool(profile.get("sync_at_startup", True))
        profile["interval_seconds"] = int(profile.get("interval_seconds", 60))
        profile["push_debounce_seconds"] = int(profile.get("push_debounce_seconds", 3))
        profile["max_parallel_transfers"] = int(profile.get("max_parallel_transfers", 3))
        result.append(profile)
    return result


def save_homebase_vault_profiles(entries: list[dict[str, Any]]) -> None:
    """Persist all Homebase vault connection profiles."""
    sanitized: list[dict[str, Any]] = []
    for raw in entries:
        if not isinstance(raw, dict):
            continue
        local_path = str(raw.get("path") or "").strip()
        remote_url = str(raw.get("server_url") or "").strip()
        vault_id = str(raw.get("vault_id") or "").strip()
        if not local_path or not remote_url or not vault_id:
            continue
        profile_id = str(raw.get("id") or f"homebase::{remote_url}::{vault_id}::{local_path}").strip()
        sanitized.append(
            {
                "id": profile_id,
                "kind": "homebase",
                "name": str(raw.get("name") or Path(local_path).name),
                "path": local_path,
                "server_url": remote_url,
                "verify_ssl": bool(raw.get("verify_ssl", True)),
                "vault_id": vault_id,
                "username": str(raw.get("username") or ""),
                "access_token": str(raw.get("access_token") or ""),
                "refresh_token": str(raw.get("refresh_token") or ""),
                "store_passphrase": bool(raw.get("store_passphrase", False)),
                "auto_sync": bool(raw.get("auto_sync", True)),
                "sync_at_startup": bool(raw.get("sync_at_startup", True)),
                "interval_seconds": int(raw.get("interval_seconds", 60)),
                "push_debounce_seconds": int(raw.get("push_debounce_seconds", 3)),
                "max_parallel_transfers": int(raw.get("max_parallel_transfers", 3)),
            }
        )
    _update_global_config({"homebase_vaults": sanitized})


def upsert_homebase_vault_profile(entry: dict[str, Any]) -> None:
    """Insert or update a Homebase vault profile by id."""
    profile_id = str(entry.get("id") or "").strip()
    if not profile_id:
        local_path = str(entry.get("path") or "").strip()
        remote_url = str(entry.get("server_url") or "").strip()
        vault_id = str(entry.get("vault_id") or "").strip()
        profile_id = f"homebase::{remote_url}::{vault_id}::{local_path}"
        entry = dict(entry)
        entry["id"] = profile_id
    current = load_homebase_vault_profiles()
    filtered = [row for row in current if str(row.get("id")) != profile_id]
    filtered.insert(0, dict(entry))
    save_homebase_vault_profiles(filtered)


def delete_homebase_vault_profile(profile_id: str) -> None:
    """Delete a Homebase vault profile by id."""
    pid = str(profile_id or "").strip()
    if not pid:
        return
    current = load_homebase_vault_profiles()
    filtered = [row for row in current if str(row.get("id")) != pid]
    save_homebase_vault_profiles(filtered)


_VALID_REMOTE_MODES = {"none", "plain_remote", "homebase_remote", "git", "cloud"}


def load_vault_remote_mode(default: str = "none") -> str:
    """Return selected remote mode for the active vault."""
    active_root = _current_active_root()
    if active_root is not None and load_cloud_vault_metadata(active_root):
        return "cloud"
    conn = _get_conn()
    if not conn:
        return default
    try:
        row = conn.execute("SELECT value FROM kv WHERE key = 'vault_remote_mode'").fetchone()
    except sqlite3.OperationalError:
        return default
    value = str(row[0]).strip().lower() if row and row[0] is not None else default
    return value if value in _VALID_REMOTE_MODES else default


def load_vault_remote_mode_for_path(
    vault_root: str | Path,
    default: str = "none",
) -> str:
    """Read a vault's persisted mode before making that vault active."""
    try:
        root = Path(vault_root).expanduser().resolve()
        if load_cloud_vault_metadata(root):
            return "cloud"
        db_path = vault_settings_db_path(root)
        if not db_path.is_file():
            return default
        connection = sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)
        try:
            connection.execute("PRAGMA busy_timeout = 1000")
            row = connection.execute(
                "SELECT value FROM kv WHERE key = 'vault_remote_mode'"
            ).fetchone()
        finally:
            connection.close()
    except (OSError, sqlite3.Error):
        return default
    value = str(row[0]).strip().lower() if row and row[0] is not None else default
    return value if value in _VALID_REMOTE_MODES else default


def save_vault_remote_mode(mode: str) -> None:
    """Persist selected remote mode for the active vault."""
    cleaned = str(mode or "").strip().lower()
    if cleaned not in _VALID_REMOTE_MODES:
        cleaned = "none"
    conn = _get_conn()
    if not conn:
        return
    try:
        conn.execute(
            "REPLACE INTO kv(key, value) VALUES(?, ?)",
            ("vault_remote_mode", cleaned),
        )
        conn.commit()
    except sqlite3.OperationalError:
        return


def load_git_publish_versions(default: bool = False) -> bool:
    """Return whether Save Version should publish after creating its local tag."""
    value = _load_vault_kv("git_publish_versions")
    if value is None:
        return bool(default)
    return value.strip().lower() in {"true", "1", "yes", "on"}


def save_git_publish_versions(enabled: bool) -> None:
    """Remember the per-vault Save Version publishing choice."""
    _save_vault_kv("git_publish_versions", "true" if enabled else "false")


def load_git_auto_backup_enabled(default: bool = False) -> bool:
    value = _load_vault_kv("git_auto_backup_enabled")
    return bool(default) if value is None else value.strip().lower() in {"true", "1", "yes", "on"}


def save_git_auto_backup_enabled(enabled: bool) -> None:
    _save_vault_kv("git_auto_backup_enabled", "true" if enabled else "false")


def load_git_auto_backup_interval_minutes(default: int = 15) -> int:
    value = _load_vault_kv("git_auto_backup_interval_minutes")
    try:
        parsed = int(value) if value is not None else int(default)
    except (TypeError, ValueError):
        parsed = int(default)
    return parsed if parsed in {15, 30, 60, 1440} else int(default)


def save_git_auto_backup_interval_minutes(minutes: int) -> None:
    try:
        parsed = int(minutes)
    except (TypeError, ValueError):
        parsed = 15
    cleaned = parsed if parsed in {15, 30, 60, 1440} else 15
    _save_vault_kv("git_auto_backup_interval_minutes", str(cleaned))


def load_git_auto_publish_enabled(default: bool = True) -> bool:
    value = _load_vault_kv("git_auto_publish_enabled")
    return bool(default) if value is None else value.strip().lower() in {"true", "1", "yes", "on"}


def save_git_auto_publish_enabled(enabled: bool) -> None:
    _save_vault_kv("git_auto_publish_enabled", "true" if enabled else "false")


def load_git_backup_on_close(default: bool = True) -> bool:
    value = _load_vault_kv("git_backup_on_close")
    return bool(default) if value is None else value.strip().lower() in {"true", "1", "yes", "on"}


def save_git_backup_on_close(enabled: bool) -> None:
    _save_vault_kv("git_backup_on_close", "true" if enabled else "false")


def load_git_backup_timestamp(key: str) -> Optional[str]:
    value = _load_vault_kv(f"git_{key}_timestamp")
    cleaned = str(value or "").strip()
    return cleaned or None


def save_git_backup_timestamp(key: str, value: str) -> None:
    if key in {"last_backup", "last_publish"}:
        _save_vault_kv(f"git_{key}_timestamp", str(value or "").strip())


def load_homebase_vault_id() -> Optional[str]:
    """Return Homebase vault id for the active vault."""
    conn = _get_conn()
    if not conn:
        return None
    try:
        row = conn.execute("SELECT value FROM kv WHERE key = 'homebase_vault_id'").fetchone()
    except sqlite3.OperationalError:
        return None
    if not row or row[0] is None:
        return None
    value = str(row[0]).strip()
    return value or None


def save_homebase_vault_id(vault_id: str) -> None:
    """Persist Homebase vault id for the active vault."""
    cleaned = str(vault_id or "").strip()
    if not cleaned:
        return
    conn = _get_conn()
    if not conn:
        return
    try:
        conn.execute(
            "REPLACE INTO kv(key, value) VALUES(?, ?)",
            ("homebase_vault_id", cleaned),
        )
        conn.commit()
    except sqlite3.OperationalError:
        return


def ensure_homebase_vault_id() -> str:
    """Return or create a stable Homebase vault id for the active vault."""
    existing = load_homebase_vault_id()
    if existing:
        return existing
    created = str(uuid.uuid4())
    conn = _get_conn()
    if conn:
        try:
            conn.execute(
                "REPLACE INTO kv(key, value) VALUES(?, ?)",
                ("homebase_vault_id", created),
            )
            conn.commit()
        except sqlite3.OperationalError:
            pass
    return created


def load_homebase_remote_url(default: str = "") -> str:
    """Return Homebase remote URL for the active vault."""
    conn = _get_conn()
    if not conn:
        return default
    try:
        row = conn.execute("SELECT value FROM kv WHERE key = 'homebase_remote_url'").fetchone()
    except sqlite3.OperationalError:
        return default
    value = str(row[0]).strip() if row and row[0] is not None else default
    return value


def save_homebase_remote_url(url: str) -> None:
    """Persist Homebase remote URL for the active vault."""
    conn = _get_conn()
    if not conn:
        return
    try:
        conn.execute(
            "REPLACE INTO kv(key, value) VALUES(?, ?)",
            ("homebase_remote_url", str(url or "").strip()),
        )
        conn.commit()
    except sqlite3.OperationalError:
        return


def load_homebase_verify_ssl(default: bool = True) -> bool:
    """Return whether Homebase remote TLS certificates should be verified."""
    conn = _get_conn()
    if not conn:
        return default
    try:
        row = conn.execute("SELECT value FROM kv WHERE key = 'homebase_verify_ssl'").fetchone()
    except sqlite3.OperationalError:
        return default
    if not row or row[0] is None:
        return default
    return str(row[0]).strip().lower() in {"1", "true", "yes", "on"}


def save_homebase_verify_ssl(verify_ssl: bool) -> None:
    """Persist whether Homebase remote TLS certificates should be verified."""
    conn = _get_conn()
    if not conn:
        return
    try:
        conn.execute(
            "REPLACE INTO kv(key, value) VALUES(?, ?)",
            ("homebase_verify_ssl", "true" if bool(verify_ssl) else "false"),
        )
        conn.commit()
    except sqlite3.OperationalError:
        return


def load_homebase_auth_token(default: str = "") -> str:
    """Return Homebase bearer token for the active vault."""
    conn = _get_conn()
    if not conn:
        return default
    try:
        row = conn.execute("SELECT value FROM kv WHERE key = 'homebase_auth_token'").fetchone()
    except sqlite3.OperationalError:
        return default
    value = str(row[0]) if row and row[0] is not None else default
    return value


def save_homebase_auth_token(token: str) -> None:
    """Persist Homebase bearer token for the active vault."""
    conn = _get_conn()
    if not conn:
        return
    try:
        conn.execute(
            "REPLACE INTO kv(key, value) VALUES(?, ?)",
            ("homebase_auth_token", str(token or "").strip()),
        )
        conn.commit()
    except sqlite3.OperationalError:
        return


def load_homebase_refresh_token(default: str = "") -> str:
    """Return Homebase refresh token for the active vault."""
    conn = _get_conn()
    if not conn:
        return default
    try:
        row = conn.execute("SELECT value FROM kv WHERE key = 'homebase_refresh_token'").fetchone()
    except sqlite3.OperationalError:
        return default
    value = str(row[0]) if row and row[0] is not None else default
    return value


def save_homebase_refresh_token(token: str) -> None:
    """Persist Homebase refresh token for the active vault."""
    conn = _get_conn()
    if not conn:
        return
    try:
        conn.execute(
            "REPLACE INTO kv(key, value) VALUES(?, ?)",
            ("homebase_refresh_token", str(token or "").strip()),
        )
        conn.commit()
    except sqlite3.OperationalError:
        return


def load_homebase_username(default: str = "") -> str:
    """Return Homebase username for the active vault."""
    conn = _get_conn()
    if not conn:
        return default
    try:
        row = conn.execute("SELECT value FROM kv WHERE key = 'homebase_username'").fetchone()
    except sqlite3.OperationalError:
        return default
    value = str(row[0]).strip() if row and row[0] is not None else default
    return value


def save_homebase_username(username: str) -> None:
    """Persist Homebase username for the active vault."""
    conn = _get_conn()
    if not conn:
        return
    try:
        conn.execute(
            "REPLACE INTO kv(key, value) VALUES(?, ?)",
            ("homebase_username", str(username or "").strip()),
        )
        conn.commit()
    except sqlite3.OperationalError:
        return


def load_homebase_passphrase(default: str = "") -> str:
    """Return Homebase encryption passphrase for the active vault."""
    conn = _get_conn()
    if not conn:
        return default
    try:
        row = conn.execute("SELECT value FROM kv WHERE key = 'homebase_passphrase'").fetchone()
    except sqlite3.OperationalError:
        return default
    value = str(row[0]) if row and row[0] is not None else default
    return value


def save_homebase_passphrase(passphrase: str) -> None:
    """Persist Homebase encryption passphrase for the active vault."""
    conn = _get_conn()
    if not conn:
        return
    try:
        conn.execute(
            "REPLACE INTO kv(key, value) VALUES(?, ?)",
            ("homebase_passphrase", str(passphrase or "")),
        )
        conn.commit()
    except sqlite3.OperationalError:
        return


def load_homebase_store_passphrase(default: bool = False) -> bool:
    """Return whether the Homebase passphrase is allowed to persist on this device."""
    conn = _get_conn()
    if not conn:
        return default
    try:
        row = conn.execute("SELECT value FROM kv WHERE key = 'homebase_store_passphrase'").fetchone()
    except sqlite3.OperationalError:
        return default
    if not row or row[0] is None:
        return default
    return str(row[0]).strip().lower() in {"1", "true", "yes", "on"}


def save_homebase_store_passphrase(enabled: bool) -> None:
    """Persist whether the Homebase passphrase may be stored on this device."""
    conn = _get_conn()
    if not conn:
        return
    try:
        conn.execute(
            "REPLACE INTO kv(key, value) VALUES(?, ?)",
            ("homebase_store_passphrase", "true" if bool(enabled) else "false"),
        )
        conn.commit()
    except sqlite3.OperationalError:
        return


def _load_vault_int_setting(key: str, default: int, minimum: int = 1) -> int:
    conn = _get_conn()
    if not conn:
        return default
    try:
        row = conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
    except sqlite3.OperationalError:
        return default
    try:
        value = int(row[0]) if row and row[0] is not None else default
    except (TypeError, ValueError):
        return default
    return max(minimum, value)


def _save_vault_int_setting(key: str, value: int) -> None:
    conn = _get_conn()
    if not conn:
        return
    try:
        conn.execute(
            "REPLACE INTO kv(key, value) VALUES(?, ?)",
            (key, str(int(value))),
        )
        conn.commit()
    except sqlite3.OperationalError:
        return


def load_calendar_task_tag_filter() -> tuple[set[str], bool]:
    """Return the calendar's tag selection for the active vault."""
    conn = _get_conn()
    if not conn:
        return set(), False
    try:
        row = conn.execute("SELECT value FROM kv WHERE key = 'calendar_task_tag_filter'").fetchone()
        state = json.loads(row[0]) if row else {}
        tags = state.get("tags", [])
        selected = {tag.strip().lstrip("@") for tag in tags
                    if isinstance(tag, str) and tag.strip().lstrip("@")} if isinstance(tags, list) else set()
        return selected, bool(state.get("untagged", False))
    except (sqlite3.OperationalError, ValueError, TypeError, AttributeError):
        return set(), False


def save_calendar_task_tag_filter(tags: Iterable[str], untagged: bool) -> None:
    """Persist calendar filters independently of the Tasks panel."""
    conn = _get_conn()
    if not conn:
        return
    state = {"tags": sorted({tag.strip().lstrip("@") for tag in tags if tag.strip().lstrip("@")}),
             "untagged": bool(untagged)}
    try:
        conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)",
                     ("calendar_task_tag_filter", json.dumps(state)))
        conn.commit()
    except sqlite3.OperationalError:
        return


def load_homebase_auto_sync(default: bool = True) -> bool:
    """Return Homebase auto-sync setting for the active vault."""
    conn = _get_conn()
    if not conn:
        return default
    try:
        row = conn.execute("SELECT value FROM kv WHERE key = 'homebase_auto_sync'").fetchone()
    except sqlite3.OperationalError:
        return default
    if not row or row[0] is None:
        return default
    return str(row[0]).strip().lower() in {"1", "true", "yes", "on"}


def save_homebase_auto_sync(enabled: bool) -> None:
    """Persist Homebase auto-sync setting for the active vault."""
    conn = _get_conn()
    if not conn:
        return
    try:
        conn.execute(
            "REPLACE INTO kv(key, value) VALUES(?, ?)",
            ("homebase_auto_sync", "true" if enabled else "false"),
        )
        conn.commit()
    except sqlite3.OperationalError:
        return


def load_homebase_sync_at_startup(default: bool = True) -> bool:
    """Return whether Homebase should sync when the vault opens."""
    conn = _get_conn()
    if not conn:
        return default
    try:
        row = conn.execute("SELECT value FROM kv WHERE key = 'homebase_sync_at_startup'").fetchone()
    except sqlite3.OperationalError:
        return default
    if not row or row[0] is None:
        return default
    return str(row[0]).strip().lower() in {"1", "true", "yes", "on"}


def save_homebase_sync_at_startup(enabled: bool) -> None:
    """Persist whether Homebase should sync when the vault opens."""
    conn = _get_conn()
    if not conn:
        return
    try:
        conn.execute(
            "REPLACE INTO kv(key, value) VALUES(?, ?)",
            ("homebase_sync_at_startup", "true" if enabled else "false"),
        )
        conn.commit()
    except sqlite3.OperationalError:
        return


def load_homebase_interval_seconds(default: int = 60) -> int:
    """Return Homebase interval sync cadence in seconds."""
    return _load_vault_int_setting("homebase_interval_seconds", default=default, minimum=5)


def save_homebase_interval_seconds(seconds: int) -> None:
    """Persist Homebase interval sync cadence in seconds."""
    _save_vault_int_setting("homebase_interval_seconds", max(5, int(seconds)))


def load_homebase_push_debounce_seconds(default: int = 3) -> int:
    """Return Homebase push debounce window in seconds."""
    return _load_vault_int_setting("homebase_push_debounce_seconds", default=default, minimum=1)


def save_homebase_push_debounce_seconds(seconds: int) -> None:
    """Persist Homebase push debounce window in seconds."""
    _save_vault_int_setting("homebase_push_debounce_seconds", max(1, int(seconds)))


def load_homebase_max_parallel_transfers(default: int = 3) -> int:
    """Return Homebase transfer concurrency limit."""
    return _load_vault_int_setting("homebase_max_parallel_transfers", default=default, minimum=1)


def save_homebase_max_parallel_transfers(value: int) -> None:
    """Persist Homebase transfer concurrency limit."""
    _save_vault_int_setting("homebase_max_parallel_transfers", max(1, int(value)))


def load_homebase_max_upload_mib() -> int:
    """Get the vault's upload limit in MiB, with zero meaning unlimited."""
    return _load_vault_int_setting("homebase_max_upload_mib", default=0, minimum=0)


def save_homebase_max_upload_mib(value: int) -> None:
    _save_vault_int_setting("homebase_max_upload_mib", max(0, int(value)))


def load_homebase_recovery_enabled(default: bool = True) -> bool:
    conn = _get_conn()
    if not conn:
        return default
    try:
        row = conn.execute("SELECT value FROM kv WHERE key = ?", ("homebase_recovery_enabled",)).fetchone()
    except sqlite3.OperationalError:
        return default
    return default if row is None else str(row[0]).strip().lower() in {"1", "true", "yes", "on"}


def save_homebase_recovery_enabled(enabled: bool) -> None:
    _save_vault_int_setting("homebase_recovery_enabled", int(bool(enabled)))


def load_homebase_recovery_quota_mib(default: int = 2048) -> int:
    return _load_vault_int_setting("homebase_recovery_quota_mib", default=default, minimum=1)


def save_homebase_recovery_quota_mib(value: int) -> None:
    _save_vault_int_setting("homebase_recovery_quota_mib", max(1, int(value)))


def load_homebase_recovery_versions(default: int = 3) -> int:
    return _load_vault_int_setting("homebase_recovery_versions", default=default, minimum=1)


def save_homebase_recovery_versions(value: int) -> None:
    _save_vault_int_setting("homebase_recovery_versions", max(1, int(value)))


def load_homebase_recovery_days(default: int = 7) -> int:
    return _load_vault_int_setting("homebase_recovery_days", default=default, minimum=0)


def save_homebase_recovery_days(value: int) -> None:
    _save_vault_int_setting("homebase_recovery_days", max(0, int(value)))


def load_homebase_device_id() -> str:
    """Return stable client device id used by Homebase sync."""
    payload = _read_global_config()
    existing = payload.get("homebase_device_id")
    if isinstance(existing, str) and existing.strip():
        return existing.strip()
    created = f"dev-{uuid.uuid4().hex[:12]}"
    _update_global_config({"homebase_device_id": created})
    return created


def load_audio_settings() -> dict:
    """Machine-wide audio defaults; device IDs are Qt byte IDs encoded as hex."""
    payload = _read_global_config().get("audio", {})
    if not isinstance(payload, dict):
        payload = {}
    settings = {key: str(payload.get(key) or "").strip() for key in (
        "microphone_id", "microphone_name", "transcription_server", "transcription_model")}
    settings["recording_format"] = payload.get("recording_format") if payload.get("recording_format") in (".wav", ".m4a") else ".m4a"
    recording_hotkey = payload.get("recording_hotkey")
    default_hotkey = "Meta+Alt+Shift+A" if platform.system() == "Darwin" else "Ctrl+Alt+Shift+A"
    settings["recording_hotkey"] = recording_hotkey.strip() if isinstance(recording_hotkey, str) else default_hotkey
    settings["transcription_path"] = str(payload.get("transcription_path") or "/v1/audio/transcriptions").strip()
    try:
        settings["playback_volume"] = max(0, min(100, int(payload.get("playback_volume", 75))))
    except (ValueError, TypeError):
        settings["playback_volume"] = 75
    return settings


def save_audio_settings(settings: dict) -> None:
    """Merge audio changes so choosing a microphone preserves other defaults."""
    _update_global_config({"audio": {**load_audio_settings(), **settings}})


def load_default_ai_server() -> Optional[str]:
    """Load preferred default AI server for new chats."""
    payload = _read_global_config()
    server = payload.get("default_ai_server")
    return str(server) if server else None


def save_default_ai_server(name: Optional[str]) -> None:
    """Persist preferred default AI server for new chats."""
    _update_global_config({"default_ai_server": name})


def load_default_ai_model() -> Optional[str]:
    """Load preferred default AI model for new chats."""
    payload = _read_global_config()
    model = payload.get("default_ai_model")
    return str(model) if model else None


def load_default_ai_operations_model() -> Optional[str]:
    """Load the preferred model for bounded StillPoint AI operations."""
    payload = _read_global_config()
    model = payload.get("default_ai_operations_model")
    return str(model) if model else None


def load_enable_main_soft_scroll(default: bool = True) -> bool:
    """Return whether main editor soft auto-scroll is enabled."""
    payload = _read_global_config()
    val = payload.get("enable_main_soft_scroll")
    if val is None:
        return default
    return bool(val)


def save_enable_main_soft_scroll(enabled: bool) -> None:
    """Persist preference for main editor soft auto-scroll."""
    _update_global_config({"enable_main_soft_scroll": bool(enabled)})


def load_main_soft_scroll_lines(default: int = 5) -> int:
    """Return how many lines to scroll when soft auto-scroll triggers."""
    payload = _read_global_config()
    try:
        val = int(payload.get("main_soft_scroll_lines", default))
        return max(1, min(50, val))
    except Exception:
        return default


def save_main_soft_scroll_lines(lines: int) -> None:
    """Persist soft auto-scroll threshold (lines from edge)."""
    try:
        val = max(1, min(50, int(lines)))
    except Exception:
        val = 5
    _update_global_config({"main_soft_scroll_lines": val})


def save_default_ai_model(model: Optional[str]) -> None:
    """Persist preferred default AI model for new chats."""
    _update_global_config({"default_ai_model": model})


def save_default_ai_operations_model(model: Optional[str]) -> None:
    """Persist the preferred model for bounded StillPoint AI operations."""
    _update_global_config({"default_ai_operations_model": model})


def load_ai_chat_connect_timeout(default: float = 5.0) -> float:
    """Load AI chat connect timeout in seconds."""
    payload = _read_global_config()
    raw = payload.get("ai_chat_connect_timeout", default)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return float(default)
    if value <= 0:
        return float(default)
    return value


def save_ai_chat_connect_timeout(value: float) -> None:
    """Persist AI chat connect timeout in seconds."""
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        parsed = 5.0
    if parsed <= 0:
        parsed = 5.0
    _update_global_config({"ai_chat_connect_timeout": parsed})


def load_ai_chat_read_timeout(default: float = 15.0) -> float:
    """Load AI chat read timeout in seconds."""
    payload = _read_global_config()
    raw = payload.get("ai_chat_read_timeout", default)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return float(default)
    if value <= 0:
        return float(default)
    return value


def save_ai_chat_read_timeout(value: float) -> None:
    """Persist AI chat read timeout in seconds."""
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        parsed = 15.0
    if parsed <= 0:
        parsed = 15.0
    _update_global_config({"ai_chat_read_timeout": parsed})


def load_remote_connect_timeout(default: float = 3.0) -> float:
    """Load remote vault connect timeout in seconds."""
    payload = _read_global_config()
    raw = payload.get("remote_connect_timeout_s", default)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return float(default)
    if value <= 0:
        return float(default)
    return value


def save_remote_connect_timeout(value: float) -> None:
    """Persist remote vault connect timeout in seconds."""
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        parsed = 3.0
    if parsed <= 0:
        parsed = 3.0
    _update_global_config({"remote_connect_timeout_s": parsed})


def load_remote_read_timeout(default: float = 10.0) -> float:
    """Load remote vault read timeout in seconds."""
    payload = _read_global_config()
    raw = payload.get("remote_read_timeout_s", default)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return float(default)
    if value <= 0:
        return float(default)
    return value


def save_remote_read_timeout(value: float) -> None:
    """Persist remote vault read timeout in seconds."""
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        parsed = 10.0
    if parsed <= 0:
        parsed = 10.0
    _update_global_config({"remote_read_timeout_s": parsed})


def load_toc_collapsed() -> bool:
    """Return whether the table-of-contents panel should start collapsed."""
    if not GLOBAL_CONFIG.exists():
        return False
    try:
        payload = json.loads(GLOBAL_CONFIG.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return False
    return bool(payload.get("toc_collapsed", False))


def save_toc_collapsed(collapsed: bool) -> None:
    """Persist the collapsed state of the table-of-contents panel."""
    _update_global_config({"toc_collapsed": bool(collapsed)})


def load_page_editor_toc_collapsed() -> bool:
    """Return the detached page editors' saved TOC folded state."""
    return bool(_read_global_config().get("page_editor_toc_collapsed", False))


def save_page_editor_toc_collapsed(collapsed: bool) -> None:
    _update_global_config({"page_editor_toc_collapsed": bool(collapsed)})


def load_toc_widget_enabled() -> bool:
    """Return whether the TOC widget should be enabled."""
    if not GLOBAL_CONFIG.exists():
        return True  # Default to enabled
    try:
        payload = json.loads(GLOBAL_CONFIG.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return True
    return bool(payload.get("toc_widget_enabled", True))


def save_toc_widget_enabled(enabled: bool) -> None:
    """Persist the TOC widget enabled state."""
    _update_global_config({"toc_widget_enabled": bool(enabled)})


def load_page_editor_toc_widget_enabled() -> bool:
    """Return whether detached page editors show the floating TOC."""
    return bool(_read_global_config().get("page_editor_toc_widget_enabled", True))


def save_page_editor_toc_widget_enabled(enabled: bool) -> None:
    _update_global_config({"page_editor_toc_widget_enabled": bool(enabled)})


def get_page_hash(path: str) -> Optional[str]:
    """Return last stored content hash for a page path, or None."""
    conn = _get_conn()
    if not conn:
        return None
    try:
        cur = conn.execute("SELECT value FROM kv WHERE key = ?", (f"hash:{path}",))
        row = cur.fetchone()
        return str(row[0]) if row else None
    except sqlite3.Error:
        return None


def set_page_hash(path: str, digest: str) -> None:
    """Persist content hash for a page path in kv."""
    conn = _get_conn()
    if not conn:
        return
    try:
        conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", (f"hash:{path}", digest))
        conn.commit()
    except sqlite3.Error:
        return


def clear_page_hashes() -> None:
    """Remove cached page hashes so a rebuild reindexes every page."""
    conn = _get_conn()
    if not conn:
        return
    try:
        conn.execute("DELETE FROM kv WHERE key LIKE 'hash:/%'")
        conn.commit()
    except sqlite3.Error:
        return


def load_bookmarks() -> list[str]:
    """Load bookmarked page paths. Returns list of paths."""
    conn = _get_conn()
    if not conn:
        return []
    try:
        cur = conn.execute("SELECT path FROM bookmarks ORDER BY position")
        return [row[0] for row in cur.fetchall()]
    except sqlite3.OperationalError:
        # Table doesn't exist yet
        return []


def save_bookmarks(paths: list[str]) -> None:
    """Save bookmarked page paths with their order."""
    conn = _get_conn()
    if not conn:
        return
    with conn:
        conn.execute("DELETE FROM bookmarks")
        conn.executemany(
            "INSERT INTO bookmarks(path, position) VALUES(?, ?)",
            ((path, idx) for idx, path in enumerate(paths))
        )


def load_folder_bookmarks() -> list[str]:
    """Load vault-scoped Folder Navigator roots in display order."""
    conn = _get_conn()
    if not conn:
        return []
    try:
        cur = conn.execute("SELECT path FROM folder_bookmarks ORDER BY position")
        return [row[0] for row in cur.fetchall()]
    except sqlite3.OperationalError:
        return []


def save_folder_bookmarks(paths: list[str]) -> None:
    """Persist vault-scoped Folder Navigator roots in display order."""
    conn = _get_conn()
    if not conn:
        return
    normalized: list[str] = []
    seen: set[str] = set()
    for path in paths:
        try:
            value = str(Path(path).expanduser().resolve())
        except (OSError, RuntimeError):
            value = str(Path(path).expanduser().absolute())
        if value in seen:
            continue
        seen.add(value)
        normalized.append(value)
    with conn:
        conn.execute("DELETE FROM folder_bookmarks")
        conn.executemany(
            "INSERT INTO folder_bookmarks(path, position) VALUES(?, ?)",
            ((path, idx) for idx, path in enumerate(normalized)),
        )


def load_journal_calendar_enabled() -> bool:
    """Show the compact journal calendar in the vault navigator by default."""
    conn = _get_conn()
    if not conn:
        return True
    row = conn.execute("SELECT value FROM kv WHERE key = ?", ("journal_calendar_enabled",)).fetchone()
    return row is None or str(row[0]).lower() == "true"


def save_journal_calendar_enabled(enabled: bool) -> None:
    conn = _get_conn()
    if not conn:
        return
    conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", ("journal_calendar_enabled", "true" if enabled else "false"))
    conn.commit()


def load_show_journal() -> bool:
    """Show the original journal folders, alongside the compact journal dock.

    The old show_journal preference expanded the entire date hierarchy. Start
    the new navigator compact; browsing original folders is an explicit choice.
    """
    conn = _get_conn()
    if not conn:
        return False
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("journal_folders_in_nav",))
    row = cur.fetchone()
    if not row:
        return False
    return str(row[0]).lower() == "true"


def save_show_journal(show: bool) -> None:
    """Persist the explicit choice to browse original journal folders."""
    conn = _get_conn()
    if not conn:
        return
    conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", ("journal_folders_in_nav", "true" if show else "false"))
    conn.commit()


def load_nav_filter_path() -> Optional[str]:
    """Load persisted navigation filter path for this vault."""
    conn = _get_conn()
    if not conn:
        return None
    try:
        cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("nav_filter_path",))
        row = cur.fetchone()
    except sqlite3.OperationalError:
        return None
    return str(row[0]) if row and row[0] else None


def save_nav_filter_path(path: Optional[str]) -> None:
    """Persist navigation filter path for this vault, or clear if None."""
    conn = _get_conn()
    if not conn:
        return
    try:
        if not path or path == "/":
            conn.execute("DELETE FROM kv WHERE key = ?", ("nav_filter_path",))
        else:
            conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", ("nav_filter_path", path))
        conn.commit()
    except sqlite3.OperationalError:
        return


def load_popup_editor_geometry() -> Optional[str]:
    """Return the saved geometry for popup editors, if any."""
    conn = _get_conn()
    if not conn:
        return None
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("popup_editor_geometry",))
    row = cur.fetchone()
    return str(row[0]) if row else None


def save_popup_editor_geometry(geometry: str) -> None:
    """Persist geometry for popup editors (base64 of QByteArray)."""
    conn = _get_conn()
    if not conn:
        return
    conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", ("popup_editor_geometry", geometry))
    conn.commit()


def load_popup_font_size(default: int = 14) -> int:
    """Load preferred font size for popup editors."""
    conn = _get_conn()
    if not conn:
        return default
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("popup_font_size",))
    row = cur.fetchone()
    if not row:
        return default
    try:
        return max(8, int(row[0]))
    except ValueError:
        return default


def save_popup_font_size(size: int) -> None:
    """Persist preferred font size for popup editors."""
    conn = _get_conn()
    if not conn:
        return
    conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", ("popup_font_size", str(int(size))))
    conn.commit()


def load_vault_force_read_only() -> bool:
    """Return True if this vault should be opened in read-only mode by default."""
    conn = _get_conn()
    if not conn:
        return False
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("force_read_only",))
    row = cur.fetchone()
    if not row:
        return False
    return str(row[0]).lower() == "true"


def save_vault_force_read_only(force: bool) -> None:
    """Persist the per-vault read-only preference."""
    conn = _get_conn()
    if not conn:
        return
    conn.execute(
        "REPLACE INTO kv(key, value) VALUES(?, ?)",
        ("force_read_only", "true" if force else "false"),
    )
    conn.commit()


def load_show_future_tasks() -> bool:
    """Load preference for showing tasks that start in the future."""
    conn = _get_conn()
    if not conn:
        return False
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("show_future_tasks",))
    row = cur.fetchone()
    if not row:
        return False
    return str(row[0]).lower() == "true"


def save_show_future_tasks(show: bool) -> None:
    """Persist preference for showing future tasks."""
    conn = _get_conn()
    if not conn:
        return
    conn.execute(
        "REPLACE INTO kv(key, value) VALUES(?, ?)",
        ("show_future_tasks", "true" if show else "false"),
    )
    conn.commit()


def load_show_task_start_date() -> bool:
    """Load preference for showing Start date in task lists."""
    conn = _get_conn()
    if not conn:
        return False
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("show_task_start_date",))
    row = cur.fetchone()
    if not row:
        return False
    return str(row[0]).lower() == "true"


def save_show_task_start_date(show: bool) -> None:
    """Persist preference for showing Start date in task lists."""
    conn = _get_conn()
    if not conn:
        return
    conn.execute(
        "REPLACE INTO kv(key, value) VALUES(?, ?)",
        ("show_task_start_date", "true" if show else "false"),
    )
    conn.commit()


def load_show_task_page() -> bool:
    """Load preference for showing Page/Path in task lists."""
    conn = _get_conn()
    if not conn:
        return False
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("show_task_page",))
    row = cur.fetchone()
    if not row:
        return False
    return str(row[0]).lower() == "true"


def save_show_task_page(show: bool) -> None:
    """Persist preference for showing Page/Path in task lists."""
    conn = _get_conn()
    if not conn:
        return
    conn.execute(
        "REPLACE INTO kv(key, value) VALUES(?, ?)",
        ("show_task_page", "true" if show else "false"),
    )
    conn.commit()

def load_link_navigator_mode(default: str = "graph") -> str:
    """Load preferred Link Navigator view mode (graph|raw) for the active vault."""
    conn = _get_conn()
    if not conn:
        return default
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("link_navigator_mode",))
    row = cur.fetchone()
    if not row:
        return default
    mode = str(row[0]).strip().lower()
    return mode if mode in {"graph", "raw"} else default


def save_link_navigator_mode(mode: str) -> None:
    """Persist Link Navigator view mode (graph|raw) for the active vault."""
    conn = _get_conn()
    if not conn:
        return
    normalized = (mode or "").strip().lower()
    if normalized not in {"graph", "raw"}:
        normalized = "graph"
    conn.execute(
        "REPLACE INTO kv(key, value) VALUES(?, ?)",
        ("link_navigator_mode", normalized),
    )
    conn.commit()

def load_link_navigator_layout(default: str = "default") -> str:
    """Load preferred Link Navigator layout (default|layered|treemap|physics) for the active vault."""
    conn = _get_conn()
    if not conn:
        return default
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("link_navigator_layout",))
    row = cur.fetchone()
    if not row:
        return default
    layout = str(row[0]).strip().lower()
    return layout if layout in {"default", "layered", "treemap", "physics"} else default


def save_link_navigator_layout(layout: str) -> None:
    """Persist Link Navigator layout (default|layered|treemap|physics) for the active vault."""
    conn = _get_conn()
    if not conn:
        return
    normalized = (layout or "").strip().lower()
    if normalized not in {"default", "layered", "treemap", "physics"}:
        normalized = "default"
    conn.execute(
        "REPLACE INTO kv(key, value) VALUES(?, ?)",
        ("link_navigator_layout", normalized),
    )
    conn.commit()


def load_last_file() -> Optional[str]:
    """Load the last opened file path. Returns None if no file was previously opened."""
    conn = _get_conn()
    if not conn:
        return None
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("last_file",))
    row = cur.fetchone()
    return str(row[0]) if row else None


def save_last_file(path: str) -> None:
    """Save the last opened file path."""
    conn = _get_conn()
    if not conn:
        return
    conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", ("last_file", path))
    conn.commit()


def load_recent_history() -> list[str]:
    """Load recent page history."""
    conn = _get_conn()
    if not conn:
        return []
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("recent_history",))
    row = cur.fetchone()
    if not row:
        return []
    try:
        data = json.loads(row[0])
        if isinstance(data, list):
            return [str(p) for p in data if isinstance(p, str)]
    except Exception:
        pass
    return []


def save_recent_history(history: list[str]) -> None:
    """Persist recent page history (limited to last 50 entries)."""
    conn = _get_conn()
    if not conn:
        return
    try:
        payload = json.dumps(history[:50])
    except Exception:
        return
    conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", ("recent_history", payload))
    conn.commit()


def load_recent_history_positions() -> dict[str, int]:
    """Load saved cursor positions for recent history."""
    conn = _get_conn()
    if not conn:
        return {}
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("recent_history_positions",))
    row = cur.fetchone()
    if not row:
        return {}
    try:
        data = json.loads(row[0])
        if isinstance(data, dict):
            return {str(k): int(v) for k, v in data.items() if isinstance(k, str) and isinstance(v, int)}
    except Exception:
        pass
    return {}


def save_recent_history_positions(positions: dict[str, int]) -> None:
    """Persist cursor positions for recent history."""
    conn = _get_conn()
    if not conn:
        return
    try:
        payload = json.dumps(positions)
    except Exception:
        return
    conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", ("recent_history_positions", payload))
    conn.commit()


def load_window_geometry() -> Optional[str]:
    """Load the saved window geometry (base64 encoded QByteArray)."""
    conn = _get_conn()
    if not conn:
        return None
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("window_geometry",))
    row = cur.fetchone()
    return str(row[0]) if row else None


def save_window_geometry(geometry: str) -> None:
    """Save the window geometry (base64 encoded QByteArray)."""
    conn = _get_conn()
    if not conn:
        return
    conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", ("window_geometry", geometry))
    conn.commit()


def load_window_full_screen() -> Optional[bool]:
    conn = _get_conn()
    if not conn:
        return None
    row = conn.execute("SELECT value FROM kv WHERE key = 'window_full_screen'").fetchone()
    return row[0] == "1" if row else None


def save_window_full_screen(enabled: bool) -> None:
    conn = _get_conn()
    if conn:
        with conn:
            conn.execute("REPLACE INTO kv(key, value) VALUES ('window_full_screen', ?)", ("1" if enabled else "0",))


def load_splitter_state() -> Optional[str]:
    """Load the saved main splitter state (base64 encoded QByteArray)."""
    conn = _get_conn()
    if not conn:
        return None
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("splitter_state",))
    row = cur.fetchone()
    return str(row[0]) if row else None


def save_splitter_state(state: str) -> None:
    """Save the main splitter state (base64 encoded QByteArray)."""
    conn = _get_conn()
    if not conn:
        return
    conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", ("splitter_state", state))
    conn.commit()


def load_editor_splitter_state() -> Optional[str]:
    """Load the saved editor splitter state (base64 encoded QByteArray)."""
    conn = _get_conn()
    if not conn:
        return None
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("editor_splitter_state",))
    row = cur.fetchone()
    return str(row[0]) if row else None


def save_editor_splitter_state(state: str) -> None:
    """Save the editor splitter state (base64 encoded QByteArray)."""
    conn = _get_conn()
    if not conn:
        return
    conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", ("editor_splitter_state", state))
    conn.commit()

# --- PlantUML Editor window prefs -------------------------------------------

def load_puml_window_geometry() -> Optional[str]:
    """Load saved geometry for PlantUML editor window (base64 QByteArray)."""
    conn = _get_conn()
    if not conn:
        return None
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("puml_window_geometry",))
    row = cur.fetchone()
    return str(row[0]) if row else None


def save_puml_window_geometry(geometry: str) -> None:
    """Persist geometry for PlantUML editor window (base64 QByteArray)."""
    conn = _get_conn()
    if not conn:
        return
    conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", ("puml_window_geometry", geometry))
    conn.commit()


def load_puml_hsplit_state() -> Optional[str]:
    """Load horizontal split state (editor|preview) for PlantUML editor (base64 QByteArray)."""
    conn = _get_conn()
    if not conn:
        return None
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("puml_hsplit_state",))
    row = cur.fetchone()
    return str(row[0]) if row else None


def save_puml_hsplit_state(state: str) -> None:
    """Persist horizontal splitter state for PlantUML editor (base64 QByteArray)."""
    conn = _get_conn()
    if not conn:
        return
    conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", ("puml_hsplit_state", state))
    conn.commit()


def load_puml_vsplit_state() -> Optional[str]:
    """Load vertical split state (top|chat) for PlantUML editor (base64 QByteArray)."""
    conn = _get_conn()
    if not conn:
        return None
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("puml_vsplit_state",))
    row = cur.fetchone()
    return str(row[0]) if row else None


def save_puml_vsplit_state(state: str) -> None:
    """Persist vertical splitter state for PlantUML editor (base64 QByteArray)."""
    conn = _get_conn()
    if not conn:
        return
    conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", ("puml_vsplit_state", state))
    conn.commit()


def load_puml_editor_zoom(default: int = 0) -> int:
    """Load saved editor zoom level delta for PlantUML editor (int, relative to 11pt)."""
    conn = _get_conn()
    if not conn:
        return default
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("puml_editor_zoom",))
    row = cur.fetchone()
    if not row:
        return default
    try:
        return int(row[0])
    except Exception:
        return default


def save_puml_editor_zoom(level: int) -> None:
    conn = _get_conn()
    if not conn:
        return
    conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", ("puml_editor_zoom", str(int(level))))
    conn.commit()


def load_puml_preview_zoom(default: int = 0) -> int:
    """Load saved preview zoom level delta for PlantUML editor (int increments of 10%)."""
    conn = _get_conn()
    if not conn:
        return default
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("puml_preview_zoom",))
    row = cur.fetchone()
    if not row:
        return default
    try:
        return int(row[0])
    except Exception:
        return default


def save_puml_preview_zoom(level: int) -> None:
    conn = _get_conn()
    if not conn:
        return
    conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", ("puml_preview_zoom", str(int(level))))
    conn.commit()


def load_puml_auto_render(default: bool = False) -> bool:
    """Load PlantUML auto-render setting (default: False)."""
    conn = _get_conn()
    if not conn:
        return default
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("puml_auto_render",))
    row = cur.fetchone()
    if not row:
        return default
    try:
        return row[0].lower() in ("1", "true", "yes")
    except Exception:
        return default


def save_puml_auto_render(enabled: bool) -> None:
    """Save PlantUML auto-render setting."""
    conn = _get_conn()
    if not conn:
        return
    conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", ("puml_auto_render", "1" if enabled else "0"))
    conn.commit()


def load_puml_editor_font() -> Optional[str]:
    """Load PlantUML editor font family (None for default monospace)."""
    conn = _get_conn()
    if not conn:
        return None
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("puml_editor_font",))
    row = cur.fetchone()
    if row and row[0]:
        return row[0]
    return None


def save_puml_editor_font(font: Optional[str]) -> None:
    """Save PlantUML editor font family."""
    conn = _get_conn()
    if not conn:
        return
    value = font.strip() if font else None
    if value:
        conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", ("puml_editor_font", value))
    else:
        conn.execute("DELETE FROM kv WHERE key = ?", ("puml_editor_font",))
    conn.commit()


def load_puml_editor_font_size() -> int:
    """Load PlantUML editor font size (default: 11)."""
    conn = _get_conn()
    if not conn:
        return 11
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("puml_editor_font_size",))
    row = cur.fetchone()
    if row:
        try:
            return max(6, int(row[0]))
        except (ValueError, TypeError):
            return 11
    return 11


def save_puml_editor_font_size(size: int) -> None:
    """Save PlantUML editor font size."""
    conn = _get_conn()
    if not conn:
        return
    value = max(6, int(size))
    conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", ("puml_editor_font_size", str(value)))
    conn.commit()


# --- Mermaid Editor window prefs -------------------------------------------


def load_mermaid_window_geometry() -> Optional[str]:
    """Load saved geometry for Mermaid editor window (base64 QByteArray)."""
    conn = _get_conn()
    if not conn:
        return None
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("mermaid_window_geometry",))
    row = cur.fetchone()
    return str(row[0]) if row else None


def save_mermaid_window_geometry(geometry: str) -> None:
    """Persist geometry for Mermaid editor window (base64 QByteArray)."""
    conn = _get_conn()
    if not conn:
        return
    conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", ("mermaid_window_geometry", geometry))
    conn.commit()


def load_mermaid_hsplit_state() -> Optional[str]:
    """Load horizontal split state (editor|preview) for Mermaid editor (base64 QByteArray)."""
    conn = _get_conn()
    if not conn:
        return None
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("mermaid_hsplit_state",))
    row = cur.fetchone()
    return str(row[0]) if row else None


def save_mermaid_hsplit_state(state: str) -> None:
    """Persist horizontal splitter state for Mermaid editor (base64 QByteArray)."""
    conn = _get_conn()
    if not conn:
        return
    conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", ("mermaid_hsplit_state", state))
    conn.commit()


def load_mermaid_vsplit_state() -> Optional[str]:
    """Load vertical split state (preview|chat) for Mermaid editor (base64 QByteArray)."""
    conn = _get_conn()
    if not conn:
        return None
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("mermaid_vsplit_state",))
    row = cur.fetchone()
    return str(row[0]) if row else None


def save_mermaid_vsplit_state(state: str) -> None:
    """Persist vertical splitter state for Mermaid editor (base64 QByteArray)."""
    conn = _get_conn()
    if not conn:
        return
    conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", ("mermaid_vsplit_state", state))
    conn.commit()


def load_mermaid_editor_zoom(default: int = 0) -> int:
    """Load saved editor zoom level delta for Mermaid editor (int, relative to 11pt)."""
    conn = _get_conn()
    if not conn:
        return default
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("mermaid_editor_zoom",))
    row = cur.fetchone()
    if not row:
        return default
    try:
        return int(row[0])
    except Exception:
        return default


def save_mermaid_editor_zoom(level: int) -> None:
    conn = _get_conn()
    if not conn:
        return
    conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", ("mermaid_editor_zoom", str(int(level))))
    conn.commit()


def load_mermaid_preview_zoom(default: int = 0) -> int:
    """Load saved preview zoom level delta for Mermaid editor (int increments of 10%)."""
    conn = _get_conn()
    if not conn:
        return default
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("mermaid_preview_zoom",))
    row = cur.fetchone()
    if not row:
        return default
    try:
        return int(row[0])
    except Exception:
        return default


def save_mermaid_preview_zoom(level: int) -> None:
    conn = _get_conn()
    if not conn:
        return
    conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", ("mermaid_preview_zoom", str(int(level))))
    conn.commit()


def load_mermaid_auto_render(default: bool = False) -> bool:
    """Load Mermaid auto-render setting (default: False)."""
    conn = _get_conn()
    if not conn:
        return default
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("mermaid_auto_render",))
    row = cur.fetchone()
    if not row:
        return default
    try:
        return row[0].lower() in ("1", "true", "yes")
    except Exception:
        return default


def save_mermaid_auto_render(enabled: bool) -> None:
    """Save Mermaid auto-render setting."""
    conn = _get_conn()
    if not conn:
        return
    conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", ("mermaid_auto_render", "1" if enabled else "0"))
    conn.commit()


def load_mermaid_render_theme(default: str = "default") -> str:
    """Load Mermaid render theme for web preview."""
    allowed = {"default", "neutral", "forest", "dark", "base"}
    conn = _get_conn()
    if not conn:
        return default if default in allowed else "default"
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("mermaid_render_theme",))
    row = cur.fetchone()
    if not row or not row[0]:
        return default if default in allowed else "default"
    value = str(row[0]).strip().lower()
    return value if value in allowed else (default if default in allowed else "default")


def save_mermaid_render_theme(theme: str) -> None:
    """Persist Mermaid render theme for web preview."""
    allowed = {"default", "neutral", "forest", "dark", "base"}
    value = (theme or "").strip().lower()
    if value not in allowed:
        value = "default"
    conn = _get_conn()
    if not conn:
        return
    conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", ("mermaid_render_theme", value))
    conn.commit()


def load_mermaid_editor_font() -> Optional[str]:
    """Load Mermaid editor font family (None for default monospace)."""
    conn = _get_conn()
    if not conn:
        return None
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("mermaid_editor_font",))
    row = cur.fetchone()
    if row and row[0]:
        return row[0]
    return None


def save_mermaid_editor_font(font: Optional[str]) -> None:
    """Save Mermaid editor font family."""
    conn = _get_conn()
    if not conn:
        return
    value = font.strip() if font else None
    if value:
        conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", ("mermaid_editor_font", value))
    else:
        conn.execute("DELETE FROM kv WHERE key = ?", ("mermaid_editor_font",))
    conn.commit()


def load_mermaid_editor_font_size() -> int:
    """Load Mermaid editor font size (default: 11)."""
    conn = _get_conn()
    if not conn:
        return 11
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("mermaid_editor_font_size",))
    row = cur.fetchone()
    if row:
        try:
            return max(6, int(row[0]))
        except (ValueError, TypeError):
            return 11
    return 11


def save_mermaid_editor_font_size(size: int) -> None:
    """Save Mermaid editor font size."""
    conn = _get_conn()
    if not conn:
        return
    value = max(6, int(size))
    conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", ("mermaid_editor_font_size", str(value)))
    conn.commit()


def load_panel_visibility() -> dict:
    """Load persisted panel visibility states for main/left/right rails."""
    conn = _get_conn()
    if not conn:
        return {}
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("panel_visibility",))
    row = cur.fetchone()
    if not row:
        return {}
    try:
        return json.loads(row[0]) if row[0] else {}
    except Exception:
        return {}

def save_panel_visibility(left_visible: bool, right_visible: bool) -> None:
    """Persist panel visibility for the left (tree) and right (tabs) rails."""
    conn = _get_conn()
    if not conn:
        return
    payload = json.dumps({"left": bool(left_visible), "right": bool(right_visible)})
    conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", ("panel_visibility", payload))
    conn.commit()

def load_default_page_template() -> str:
    """Load preferred template name (stem) for new pages."""
    conn = _get_conn()
    if not conn:
        return "Default"
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("default_page_template",))
    row = cur.fetchone()
    return (row[0] or "Default") if row else "Default"

def save_default_page_template(name: str) -> None:
    """Persist preferred template name (stem) for new pages."""
    conn = _get_conn()
    if not conn:
        return
    conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", ("default_page_template", name or "Default"))
    conn.commit()

def load_default_journal_template() -> str:
    """Load preferred template name (stem) for new journal entries."""
    conn = _get_conn()
    if not conn:
        return "JournalDay"
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("default_journal_template",))
    row = cur.fetchone()
    return (row[0] or "JournalDay") if row else "JournalDay"

def save_default_journal_template(name: str) -> None:
    """Persist preferred template name (stem) for new journal entries."""
    conn = _get_conn()
    if not conn:
        return
    conn.execute(
        "REPLACE INTO kv(key, value) VALUES(?, ?)",
        ("default_journal_template", name or "JournalDay"),
    )
    conn.commit()


def load_dialog_geometry(dialog_name: str) -> Optional[str]:
    """Load the saved dialog geometry (base64 encoded QByteArray)."""
    conn = _get_conn()
    if not conn:
        return None
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", (f"{dialog_name}_geometry",))
    row = cur.fetchone()
    return str(row[0]) if row else None


def save_dialog_geometry(dialog_name: str, geometry: str) -> None:
    """Save the dialog geometry (base64 encoded QByteArray)."""
    conn = _get_conn()
    if not conn:
        return
    conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", (f"{dialog_name}_geometry", geometry))
    conn.commit()


def _update_global_config(updates: dict) -> None:
    """Merge updates into global config file."""
    global _GLOBAL_CONFIG_CACHE
    global _GLOBAL_CONFIG_CACHE_PATH
    global _GLOBAL_CONFIG_CACHE_SIGNATURE
    with _GLOBAL_CONFIG_CACHE_LOCK:
        existing = _read_global_config()
        existing.update(updates)
        try:
            GLOBAL_CONFIG.parent.mkdir(parents=True, exist_ok=True)
            GLOBAL_CONFIG.write_text(json.dumps(existing, indent=2), encoding="utf-8")
            stat = GLOBAL_CONFIG.stat()
        except OSError:
            # Read-only environments (e.g., tests/sandboxes) should not crash callers.
            return
        _GLOBAL_CONFIG_CACHE = existing
        _GLOBAL_CONFIG_CACHE_PATH = GLOBAL_CONFIG
        _GLOBAL_CONFIG_CACHE_SIGNATURE = (stat.st_mtime_ns, stat.st_size)


def load_font_size(default: int = 14) -> int:
    conn = _get_conn()
    if not conn:
        return default
    cur = conn.execute("SELECT value FROM kv WHERE key = ?", ("font_size",))
    row = cur.fetchone()
    if not row:
        return default
    try:
        return max(8, int(row[0]))
    except ValueError:
        return default


def save_font_size(size: int) -> None:
    conn = _get_conn()
    if not conn:
        return
    conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", ("font_size", str(size)))
    conn.commit()


# --- Global (application-level) panel/editor font sizes ----------------------

def load_panel_font_size(key: str, default: int = 12) -> int:
    """Load a panel font size from the global config JSON (not vault)."""
    payload = _read_global_config()
    try:
        size = int(payload.get(key, default))
        return max(6, min(32, size))
    except Exception:
        return default


def save_panel_font_size(key: str, size: int) -> None:
    """Persist a panel font size to the global config JSON (not vault)."""
    try:
        clamped = max(6, min(32, int(size)))
    except Exception:
        return
    _update_global_config({key: clamped})


def has_global_config_key(key: str) -> bool:
    """Return True if the global config JSON has a stored value for the key."""
    payload = _read_global_config()
    return key in payload


def load_global_editor_font_size(default: int = 12) -> int:
    """Load the main editor font size from the global config JSON."""
    return load_panel_font_size("editor_font_size", default)


def save_global_editor_font_size(size: int) -> None:
    """Persist the main editor font size to the global config JSON."""
    save_panel_font_size("editor_font_size", size)


# --- Global splitter sizes ---------------------------------------------------

def load_splitter_sizes(key: str) -> list[int] | None:
    """Load splitter sizes (list of ints) from the global config JSON."""
    payload = _read_global_config()
    sizes = payload.get(key)
    if isinstance(sizes, list) and all(isinstance(v, (int, float)) for v in sizes):
        return [int(v) for v in sizes]
    return None


def save_splitter_sizes(key: str, sizes: list[int]) -> None:
    """Persist splitter sizes to the global config JSON."""
    try:
        clean = [int(v) for v in sizes]
    except Exception:
        return
    _update_global_config({key: clean})


# --- Global header states (column order/width) -------------------------------

def load_header_state(key: str) -> Optional[str]:
    """Load a saved header state (base64 string) from global config."""
    payload = _read_global_config()
    state = payload.get(key)
    return str(state) if isinstance(state, str) and state else None


def save_header_state(key: str, state: str) -> None:
    """Persist a header state (base64 string) to global config."""
    if not isinstance(state, str) or not state:
        return
    _update_global_config({key: state})


def load_sort_state(key: str) -> Optional[dict[str, int]]:
    """Load a saved sort state from global config."""
    payload = _read_global_config()
    state = payload.get(key)
    if not isinstance(state, dict):
        return None
    try:
        return {
            "column": int(state.get("column")),
            "order": int(state.get("order")),
        }
    except Exception:
        return None


def save_sort_state(key: str, column: int, order: int) -> None:
    """Persist a sort state to global config."""
    try:
        payload = {"column": int(column), "order": int(order)}
    except Exception:
        return
    _update_global_config({key: payload})


def save_cursor_position(path: str, position: int) -> None:
    conn = _get_conn()
    if not conn:
        return
    conn.execute("REPLACE INTO cursor_positions(path, position) VALUES(?, ?)", (path, position))
    conn.commit()


def load_cursor_position(path: str) -> Optional[int]:
    conn = _get_conn()
    if not conn:
        return None
    cur = conn.execute("SELECT position FROM cursor_positions WHERE path = ?", (path,))
    row = cur.fetchone()
    return int(row[0]) if row else None


def _next_display_order(conn: sqlite3.Connection, parent_path: str) -> int:
    """Return the next display order slot for a parent folder."""
    try:
        cur = conn.execute("SELECT MAX(display_order) FROM pages WHERE parent_path = ?", (parent_path,))
        current = cur.fetchone()[0]
        return (current or 0) + 1
    except sqlite3.OperationalError:
        return 0


def update_page_index(
    path: str,
    title: str,
    tags: Iterable[str],
    links: Iterable[str],
    tasks: Sequence[dict],
    display_order: int | None = None,
    updated: float | None = None,
    created_at: float | None = None,
) -> None:
    conn = _get_conn()
    if not conn:
        return
    _invalidate_task_cache()
    now = time.time()
    modified_ts = updated if updated is not None else now
    parent_path = _parent_folder_for_page(path)
    existing_order = None
    try:
        row = conn.execute("SELECT display_order FROM pages WHERE path = ?", (path,)).fetchone()
        if row:
            existing_order = row[0]
    except sqlite3.OperationalError:
        existing_order = None
    if display_order is None:
        if existing_order is not None:
            display_order = existing_order
        else:
            display_order = _next_display_order(conn, parent_path)
    with conn:
        unique_tags = list(dict.fromkeys(tags))
        unique_links = list(dict.fromkeys(links))
        
        # Check if page exists and get current rev
        row = conn.execute("SELECT rev, page_id FROM pages WHERE path = ?", (path,)).fetchone()
        current_rev = row[0] if row and row[0] is not None else 0
        current_page_id = row[1] if row and row[1] else None
        new_rev = current_rev + 1
        
        # Generate page_id if creating new page
        if not current_page_id:
            import uuid
            current_page_id = str(uuid.uuid4())
        
        conn.execute(
            """
            INSERT INTO pages(path, title, updated, created_at, parent_path, display_order, path_ci, title_ci, page_id, rev)
            VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(path) DO UPDATE SET
                title = excluded.title,
                updated = excluded.updated,
                parent_path = excluded.parent_path,
                display_order = COALESCE(excluded.display_order, pages.display_order),
                path_ci = excluded.path_ci,
                title_ci = excluded.title_ci,
                rev = excluded.rev
            """,
            (
                path,
                title,
                modified_ts,
                created_at if created_at is not None else modified_ts,
                parent_path,
                display_order,
                path.lower(),
                (title or "").lower(),
                current_page_id,
                new_rev,
            ),
        )
        
        # Bump global sync revision
        bump_sync_revision()
        
        conn.execute("DELETE FROM page_tags WHERE page = ?", (path,))
        conn.executemany(
            "INSERT INTO page_tags(page, tag) VALUES(?, ?)",
            ((path, tag) for tag in unique_tags),
        )
        conn.execute("DELETE FROM links WHERE from_path = ?", (path,))
        conn.executemany(
            "INSERT INTO links(from_path, to_path) VALUES(?, ?)",
            ((path, link) for link in unique_links),
        )
        conn.execute("DELETE FROM tasks WHERE path = ?", (path,))
        conn.execute("DELETE FROM task_tags WHERE task_id LIKE ?", (f"{path}:%",))
        if _TASKS_FTS_ENABLED:
            conn.execute("DELETE FROM tasks_fts WHERE task_id LIKE ?", (f"{path}:%",))
        conn.executemany(
            """
            INSERT INTO tasks(task_id, path, line, text, status, priority, due, starts, parent_id, level, actionable)
            VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                (
                    task["id"],
                    path,
                    task.get("line"),
                    task.get("text"),
                    task.get("status"),
                    task.get("priority"),
                    task.get("due"),
                    task.get("start"),
                    task.get("parent"),
                    task.get("level"),
                    1
                    if task.get("actionable", task.get("status") != "done")
                    else 0,
                )
                for task in tasks
            ),
        )
        all_tags = []
        for task in tasks:
            for tag in task.get("tags", []):
                all_tags.append((task["id"], tag))
        if all_tags:
            conn.executemany("INSERT INTO task_tags(task_id, tag) VALUES(?, ?)", all_tags)
        if _TASKS_FTS_ENABLED and tasks:
            conn.executemany(
                "INSERT INTO tasks_fts(task_id, text) VALUES(?, ?)",
                ((task["id"], task.get("text") or "") for task in tasks),
            )
    _invalidate_page_cache()
    bump_task_index_version()


_TASK_SOURCE_CHECK: tuple | None = None


def prune_task_sources(root: Path, *, force: bool = False) -> int:
    """Remove derived task rows for missing or unsupported page sources only.

    Never modifies source files or page metadata. Unavailable vaults and paths
    that cannot be checked are retained rather than treated as deletions.
    """
    global _TASK_SOURCE_CHECK
    from sp.server.adapters import files
    from stat import S_ISREG

    root = Path(root).resolve()
    if _current_active_root() is None or Path(_current_active_root()).resolve() != root or not root.is_dir():
        return 0
    key = (str(root), get_task_index_version())
    now = time.monotonic()
    if not force and _TASK_SOURCE_CHECK and _TASK_SOURCE_CHECK[:2] == key and now - _TASK_SOURCE_CHECK[2] < 5:
        return 0
    conn = _get_conn()
    if conn is None:
        return 0
    stale = []
    preferred_pages = {}
    for (path,) in conn.execute("SELECT DISTINCT path FROM tasks").fetchall():
        try:
            target = (root / path.lstrip("/")).resolve()
            if not files.is_indexable_page(root, target):
                stale.append(path)
                continue
            # A legacy index entry must not compete with the preferred Markdown page.
            if target.suffix.lower() == files.LEGACY_SUFFIX and target.with_suffix(files.PAGE_SUFFIX).is_file():
                preferred = target.with_suffix(files.PAGE_SUFFIX)
                preferred_pages[f"/{preferred.relative_to(root).as_posix()}"] = preferred.read_text(encoding="utf-8")
                stale.append(path)
                continue
            actual = files._resolve_page_for_read(target)
            if not S_ISREG(actual.stat().st_mode):
                stale.append(path)
        except FileNotFoundError:
            stale.append(path)
        except (OSError, ValueError):
            continue
    removed = 0
    if stale:
        with conn:
            for path in stale:
                ids = [row[0] for row in conn.execute("SELECT task_id FROM tasks WHERE path = ?", (path,))]
                removed += len(ids)
                conn.executemany("DELETE FROM task_tags WHERE task_id = ?", ((task_id,) for task_id in ids))
                if _tasks_fts_exists(conn):
                    conn.executemany("DELETE FROM tasks_fts WHERE task_id = ?", ((task_id,) for task_id in ids))
                conn.execute("DELETE FROM tasks WHERE path = ?", (path,))
                conn.execute("DELETE FROM kv WHERE key = ?", (f"hash:{path}",))
        _invalidate_task_cache()
        bump_task_index_version()
        # Legacy page writes migrate to .md. Replace those task IDs with the
        # preferred page's current content, instead of dropping legitimate tasks.
        if preferred_pages:
            from sp.app.indexer import index_page
            for path, content in preferred_pages.items():
                set_page_hash(path, "")
                index_page(path, content)
    _TASK_SOURCE_CHECK = (str(root), get_task_index_version(), now)
    return removed


def delete_page_index(path: str) -> None:
    """Delete a single page from the index."""
    conn = _get_conn()
    if not conn:
        return
    _invalidate_task_cache()
    like = f"{path}:%"
    with conn:
        conn.execute("DELETE FROM pages WHERE path = ?", (path,))
        conn.execute("DELETE FROM page_views WHERE path = ?", (path,))
        conn.execute("DELETE FROM page_creation WHERE path = ?", (path,))
        conn.execute("DELETE FROM page_tags WHERE page = ?", (path,))
        conn.execute("DELETE FROM links WHERE from_path = ? OR to_path = ?", (path, path))
        conn.execute("DELETE FROM tasks WHERE path = ?", (path,))
        conn.execute("DELETE FROM task_tags WHERE task_id LIKE ?", (like,))
        if _TASKS_FTS_ENABLED:
            conn.execute("DELETE FROM tasks_fts WHERE task_id LIKE ?", (like,))
    _invalidate_page_cache()
    bump_task_index_version()


def delete_folder_index(folder_path: str) -> None:
    """Delete all pages under a folder path (recursive) from the index.
    
    Args:
        folder_path: Folder path like /PageA/PageB (without .md)
    """
    conn = _get_conn()
    if not conn:
        return

    folder_prefix = _normalize_folder_prefix(folder_path)
    _delete_index_for_prefix(conn, folder_prefix)


def delete_tree_index(folder_path: str) -> None:
    """Thread-safe deletion helper for API callers."""
    conn = _connect_to_vault_db()
    try:
        prefix = _normalize_folder_prefix(folder_path)
        _delete_index_for_prefix(conn, prefix)
    finally:
        conn.close()


def _normalize_folder_prefix(folder_path: str) -> str:
    """Normalize folder path to a leading-slash prefix with no trailing slash (except root)."""
    cleaned = folder_path.strip().replace("\\", "/").rstrip("/")
    if not cleaned:
        return "/"
    if not cleaned.startswith("/"):
        cleaned = f"/{cleaned}"
    return cleaned


def _delete_index_for_prefix(conn: sqlite3.Connection, folder_prefix: str) -> None:
    """Mark pages as deleted (soft delete) and remove related data."""
    _invalidate_task_cache()
    like_pattern = f"{folder_prefix}/%"
    
    with conn:
        # Soft delete pages: mark as deleted and bump revision
        rows = conn.execute("SELECT path, rev FROM pages WHERE path LIKE ?", (like_pattern,)).fetchall()
        for path, current_rev in rows:
            new_rev = (current_rev or 0) + 1
            conn.execute(
                "UPDATE pages SET deleted = 1, rev = ? WHERE path = ?",
                (new_rev, path)
            )
        
        # Bump global sync revision for each deleted page (use same connection to avoid locks)
        if rows:
            _bump_sync_revision_in_conn(conn, count=len(rows))
        
        # Remove related data (tags, links, tasks, etc.) - these can be hard deleted
        conn.execute("DELETE FROM page_tags WHERE page LIKE ?", (like_pattern,))
        conn.execute("DELETE FROM links WHERE from_path LIKE ? OR to_path LIKE ?", (like_pattern, like_pattern))
        conn.execute("DELETE FROM tasks WHERE path LIKE ?", (like_pattern,))
        conn.execute("DELETE FROM task_tags WHERE task_id LIKE ?", (f"{folder_prefix}/%:%",))
        if _TASKS_FTS_ENABLED:
            conn.execute("DELETE FROM tasks_fts WHERE task_id LIKE ?", (f"{folder_prefix}/%:%",))
        conn.execute("DELETE FROM bookmarks WHERE path LIKE ?", (like_pattern,))
        conn.execute("DELETE FROM cursor_positions WHERE path LIKE ?", (like_pattern,))
        activity_prefix = folder_prefix + "/"
        conn.execute("DELETE FROM page_views WHERE substr(path, 1, ?) = ?", (len(activity_prefix), activity_prefix))
        conn.execute("DELETE FROM page_creation WHERE substr(path, 1, ?) = ?", (len(activity_prefix), activity_prefix))
        conn.execute("DELETE FROM attachments WHERE page_path LIKE ?", (like_pattern,))
        conn.execute("DELETE FROM attachments WHERE attachment_path LIKE ?", (like_pattern,))
        conn.execute("DELETE FROM kv WHERE key LIKE ?", (f"hash:{folder_prefix}/%",))
    
    _invalidate_page_cache()
    bump_task_index_version()


def _rebase_page_path(page_path: str, old_folder: str, new_folder: str) -> str:
    """Rebase a page path (with .md) from one folder prefix to another."""
    cleaned_old = old_folder.strip().lstrip("/")
    cleaned_new = new_folder.strip().lstrip("/")
    page_obj = Path(page_path.lstrip("/"))
    page_folder = page_obj.parent
    old_path = Path(cleaned_old)
    try:
        relative = page_folder.relative_to(old_path)
    except ValueError:
        old_parts = old_path.parts
        page_parts = page_folder.parts
        if len(old_parts) > len(page_parts):
            raise
        for idx, part in enumerate(old_parts):
            if page_parts[idx].lower() != part.lower():
                raise
        relative = Path(*page_parts[len(old_parts):])
    new_base = Path(cleaned_new) / relative
    # If this is the root page for the folder, rename the file to match the new folder leaf
    if page_folder == Path(cleaned_old):
        rebased = new_base / f"{new_base.name}{PAGE_SUFFIX}"
    else:
        rebased = new_base / page_obj.name
    return f"/{rebased.as_posix()}"


def _move_page_activity(conn: sqlite3.Connection, old_folder: str, new_folder: str) -> None:
    prefix = old_folder + "/"
    paths = conn.execute(
        """
        SELECT path FROM page_views WHERE substr(path, 1, ?) = ?
        UNION
        SELECT path FROM page_creation WHERE substr(path, 1, ?) = ?
        """,
        (len(prefix), prefix, len(prefix), prefix),
    ).fetchall()
    for (path,) in paths:
        new_path = _rebase_page_path(path, old_folder, new_folder)
        conn.execute("UPDATE OR REPLACE page_views SET path = ? WHERE path = ?", (new_path, path))
        conn.execute("UPDATE OR REPLACE page_creation SET path = ? WHERE path = ?", (new_path, path))


def _collapse_duplicate_leaf_path(page_path: str) -> str:
    """If a path ends with .../Leaf/Leaf.md, collapse to .../Leaf.md."""
    cleaned = (page_path or "").strip().lstrip("/")
    if not cleaned:
        return page_path
    p = Path(cleaned)
    if p.suffix.lower() not in PAGE_SUFFIXES:
        return page_path
    if len(p.parts) >= 2 and p.stem == p.parent.name:
        collapsed = p.parent.parent / f"{p.stem}{PAGE_SUFFIX}"
        return f"/{collapsed.as_posix()}"
    return page_path


def validate_move_tree_index(old_folder_path: str, new_folder_path: str) -> None:
    """Validate that a tree move would not create conflicts. Raises RuntimeError if invalid."""
    conn = _connect_to_vault_db()
    try:
        old_prefix = _normalize_folder_prefix(old_folder_path)
        new_prefix = _normalize_folder_prefix(new_folder_path)
        if old_prefix == "/":
            raise RuntimeError("Cannot move the vault root")
        old_page_path = folder_to_page_path(old_prefix)
        like_pattern = f"{old_prefix}/%"
        rows = conn.execute(
            "SELECT path FROM pages WHERE deleted = 0 AND (path = ? OR path LIKE ?)",
            (old_page_path, like_pattern),
        ).fetchall()
        if not rows:
            return  # Nothing to move, no conflicts
        
        # Build the path map to check for duplicates
        path_map: dict[str, str] = {}
        for (old_path,) in rows:
            new_path = _rebase_page_path(old_path, old_prefix, new_prefix)
            path_map[old_path] = new_path
        
        new_paths = list(path_map.values())
        # Check for duplicate new paths
        if len(new_paths) != len(set(new_paths)):
            dupes = sorted({p for p in new_paths if new_paths.count(p) > 1})
            raise RuntimeError(f"Move would create duplicate page paths: {', '.join(dupes)}")
        
        # Check for conflicts with existing pages (that aren't being moved)
        placeholders = ",".join("?" for _ in new_paths)
        if placeholders:
            existing = {
                row[0]
                for row in conn.execute(
                    f"SELECT path FROM pages WHERE deleted = 0 AND path IN ({placeholders})",
                    new_paths,
                ).fetchall()
            }
            allowed = set(path_map.keys())
            conflicts = [p for p in existing if p not in allowed]
            if conflicts:
                raise RuntimeError(f"Destination already contains page(s): {', '.join(sorted(conflicts))}")
    finally:
        conn.close()


def move_tree_index(old_folder_path: str, new_folder_path: str, root: Path, *, set_new_parent_order: bool = False) -> dict[str, dict]:
    """Move all indexed paths from old_folder_path to new_folder_path.

    Returns a dict with path_map (old->new) and orders (new_path->display_order).
    """
    conn = _connect_to_vault_db()
    try:
        now = time.time()
        old_prefix = _normalize_folder_prefix(old_folder_path)
        new_prefix = _normalize_folder_prefix(new_folder_path)
        if old_prefix == "/":
            raise RuntimeError("Cannot move the vault root")
        old_page_path = folder_to_page_path(old_prefix)
        like_pattern = f"{old_prefix}/%"
        rows = conn.execute(
            "SELECT path, display_order FROM pages WHERE deleted = 0 AND (path = ? OR path LIKE ?)",
            (old_page_path, like_pattern),
        ).fetchall()
        if not rows:
            with conn:
                _move_page_activity(conn, old_prefix, new_prefix)
            return {"path_map": {}, "orders": {}}
        _invalidate_task_cache()
        path_map: dict[str, str] = {}
        orders: dict[str, int] = {}
        old_parent = _parent_folder_for_page(old_page_path)
        new_parent = _parent_folder_for_page(folder_to_page_path(new_prefix))
        parent_changed = old_parent != new_parent
        root_new_order = None
        if parent_changed and set_new_parent_order:
            root_new_order = _next_display_order(conn, new_parent)
        for old_path, existing_order in rows:
            new_path = _rebase_page_path(old_path, old_prefix, new_prefix)
            parent_path = _parent_folder_for_page(new_path)
            order = existing_order
            if order is None:
                order = _next_display_order(conn, parent_path)
            if old_path == old_page_path and parent_changed and set_new_parent_order and root_new_order is not None:
                order = root_new_order
            path_map[old_path] = new_path
            orders[new_path] = order
        new_paths = list(path_map.values())
        if len(new_paths) != len(set(new_paths)):
            dupes = sorted({p for p in new_paths if new_paths.count(p) > 1})
            raise RuntimeError(f"Move would create duplicate page paths: {', '.join(dupes)}")
        placeholders = ",".join("?" for _ in new_paths)
        if placeholders:
            existing = {
                row[0]
                for row in conn.execute(
                    f"SELECT path FROM pages WHERE deleted = 0 AND path IN ({placeholders})",
                    new_paths,
                ).fetchall()
            }
            allowed = set(path_map.keys())
            conflicts = [p for p in existing if p not in allowed]
            if conflicts:
                raise RuntimeError(f"Destination already contains page(s): {', '.join(sorted(conflicts))}")
        with conn:
            conn.executemany(
                """
                UPDATE pages
                SET path = ?,
                    parent_path = ?,
                    display_order = ?,
                    updated = ?,
                    path_ci = ?,
                    title_ci = lower(COALESCE(title, ''))
                WHERE path = ?
                """,
                (
                    (
                        new_path,
                        _parent_folder_for_page(new_path),
                        orders[new_path],
                        now,
                        new_path.lower(),
                        old_path,
                    )
                    for old_path, new_path in path_map.items()
                ),
            )
            for old_path, new_path in path_map.items():
                conn.execute("UPDATE page_tags SET page = ? WHERE page = ?", (new_path, old_path))
                conn.execute("UPDATE links SET from_path = ? WHERE from_path = ?", (new_path, old_path))
                conn.execute("UPDATE links SET to_path = ? WHERE to_path = ?", (new_path, old_path))
                try:
                    conn.execute("UPDATE pages_search_index SET path = ? WHERE path = ?", (new_path, old_path))
                except sqlite3.OperationalError:
                    pass
                conn.execute(
                    "UPDATE tasks SET path = ?, task_id = REPLACE(task_id, ?, ?) WHERE path = ?",
                    (new_path, f"{old_path}:", f"{new_path}:", old_path),
                )
                conn.execute(
                    "UPDATE task_tags SET task_id = REPLACE(task_id, ?, ?) WHERE task_id LIKE ?",
                    (f"{old_path}:", f"{new_path}:", f"{old_path}:%"),
                )
                if _TASKS_FTS_ENABLED:
                    conn.execute(
                        "UPDATE tasks_fts SET task_id = REPLACE(task_id, ?, ?) WHERE task_id LIKE ?",
                        (f"{old_path}:", f"{new_path}:", f"{old_path}:%"),
                    )
                conn.execute("UPDATE bookmarks SET path = ? WHERE path = ?", (new_path, old_path))
                conn.execute("UPDATE cursor_positions SET path = ? WHERE path = ?", (new_path, old_path))
                conn.execute("UPDATE attachments SET page_path = ? WHERE page_path = ?", (new_path, old_path))
            _move_page_activity(conn, old_prefix, new_prefix)
            old_abs_prefix = str((root / old_prefix.lstrip("/")).resolve())
            new_abs_prefix = str((root / new_prefix.lstrip("/")).resolve())
            if not old_abs_prefix.endswith(os.sep):
                old_abs_prefix += os.sep
            if not new_abs_prefix.endswith(os.sep):
                new_abs_prefix += os.sep
            conn.execute(
                "UPDATE attachments SET attachment_path = REPLACE(attachment_path, ?, ?) WHERE attachment_path LIKE ?",
                (f"{old_prefix}/", f"{new_prefix}/", f"{old_prefix}/%"),
            )
            conn.execute(
                "UPDATE attachments SET stored_path = REPLACE(stored_path, ?, ?) WHERE stored_path LIKE ?",
                (old_abs_prefix, new_abs_prefix, f"{old_abs_prefix}%"),
            )
            conn.execute(
                "UPDATE kv SET key = REPLACE(key, ?, ?) WHERE key LIKE ?",
                (f"hash:{old_prefix}", f"hash:{new_prefix}", f"hash:{old_prefix}/%"),
            )
        _invalidate_page_cache()
        return {"path_map": path_map, "orders": orders}
    finally:
        conn.close()


def update_link_paths(path_map: dict[str, str]) -> None:
    """Rewrite link rows to point at new paths after a move/rename."""
    if not path_map:
        return
    conn = _connect_to_vault_db()
    try:
        with conn:
            for old_path, new_path in path_map.items():
                old_norm = _collapse_duplicate_leaf_path(old_path)
                new_norm = _collapse_duplicate_leaf_path(new_path)
                conn.execute("UPDATE links SET from_path = ? WHERE from_path = ?", (new_norm, old_norm))
                conn.execute("UPDATE links SET to_path = ? WHERE to_path = ?", (new_norm, old_norm))
                print(f"\033[94m[API] Link index path updated: {old_norm} -> {new_norm}\033[0m")
    finally:
        conn.close()


def rebuild_index_from_disk(root: Path, keep_tables: Optional[set[str]] = None) -> None:
    """Drop and recreate vault index tables, preserving selected tables.

    Keeps page/folder bookmarks, kv, the full-text page-search index, and any
    ai* tables by default. Search is maintained independently from the derived
    vault metadata index and must remain usable after an ordinary vault rebuild.
    """
    keep: set[str] = {t.lower() for t in (keep_tables or set())}
    keep.update({"bookmarks", "folder_bookmarks", "kv", "pages_search_index", "page_views", "page_creation"})
    conn = _connect_to_vault_db()
    try:
        tables = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
        # Preserve the FTS5 virtual table together with all of its SQLite-managed
        # shadow tables (pages_search_fts_data, _idx, _content, and so on).
        for name in tables:
            normalized_name = name.lower()
            if (
                normalized_name.startswith("ai")
                or normalized_name == "pages_search_fts"
                or normalized_name.startswith("pages_search_fts_")
            ):
                keep.add(normalized_name)
        to_drop = [name for name in tables if name.lower() not in keep]
        with conn:
            if "pages" in to_drop:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO page_creation(path, created_at)
                    SELECT path, created_at FROM pages WHERE deleted = 0 AND created_at IS NOT NULL
                    """
                )
            for name in to_drop:
                conn.execute(f"DROP TABLE IF EXISTS {name}")
        _ensure_schema(conn)
    finally:
        conn.close()
        _invalidate_page_cache()
        _invalidate_task_cache()
        bump_task_index_version()


def ensure_page_entry(page_path: str, title: Optional[str] = None) -> None:
    """Ensure a page row exists with parent/display order set."""
    conn = _connect_to_vault_db()
    try:
        parent_path = _parent_folder_for_page(page_path)
        now = time.time()
        existing_order = None
        try:
            row = conn.execute("SELECT display_order FROM pages WHERE path = ?", (page_path,)).fetchone()
            if row:
                existing_order = row[0]
        except sqlite3.OperationalError:
            existing_order = None
        order = existing_order if existing_order is not None else _next_display_order(conn, parent_path)
        page_title = title or Path(page_path.lstrip("/")).stem
        
        # Check if page exists and get current rev and page_id
        row = conn.execute("SELECT rev, page_id FROM pages WHERE path = ?", (page_path,)).fetchone()
        current_rev = row[0] if row and row[0] is not None else 0
        current_page_id = row[1] if row and row[1] else None
        new_rev = current_rev + 1
        
        # Generate page_id if creating new page
        if not current_page_id:
            import uuid
            current_page_id = str(uuid.uuid4())
        
        with conn:
            conn.execute(
                """
                INSERT INTO pages(path, title, updated, created_at, parent_path, display_order, path_ci, title_ci, page_id, rev)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    parent_path = excluded.parent_path,
                    updated = excluded.updated,
                    display_order = COALESCE(pages.display_order, excluded.display_order),
                    path_ci = excluded.path_ci,
                    title_ci = lower(COALESCE(pages.title, excluded.title)),
                    rev = excluded.rev
                """,
            (
                page_path,
                page_title,
                now,
                now,
                parent_path,
                order,
                page_path.lower(),
                (page_title or "").lower(),
                current_page_id,
                new_rev,
            ),
        )
        
        # Bump global sync revision
        bump_sync_revision()
        
        _invalidate_page_cache()
    finally:
        conn.close()


def get_tree_version() -> int:
    """Get the current monotonic tree version from the vault kv store."""
    conn = _get_conn()
    if not conn:
        return 0
    try:
        row = conn.execute("SELECT value FROM kv WHERE key = 'tree_version'").fetchone()
        if row:
            return int(row[0])
    except Exception:
        pass
    return 0


def bump_tree_version() -> int:
    """Increment and return the new tree version."""
    conn = _get_conn()
    if not conn:
        return 0
    try:
        row = conn.execute("SELECT value FROM kv WHERE key = 'tree_version'").fetchone()
        current = int(row[0]) if row else 0
    except Exception:
        current = 0
    new_val = current + 1
    try:
        conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", ("tree_version", str(new_val)))
        conn.commit()
    except Exception:
        pass
    return new_val


def get_sync_revision() -> int:
    """Get the current global sync revision counter."""
    conn = _get_conn()
    if not conn:
        return 0
    try:
        row = conn.execute("SELECT value FROM kv WHERE key = 'sync_revision'").fetchone()
        if row:
            return int(row[0])
    except Exception:
        pass
    return 0


def bump_sync_revision() -> int:
    """Increment and return the new global sync revision."""
    conn = _get_conn()
    if not conn:
        return 0
    try:
        row = conn.execute("SELECT value FROM kv WHERE key = 'sync_revision'").fetchone()
        current = int(row[0]) if row else 0
    except Exception:
        current = 0
    new_val = current + 1
    try:
        conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", ("sync_revision", str(new_val)))
        conn.commit()
    except Exception:
        pass
    return new_val


def _bump_sync_revision_in_conn(conn: sqlite3.Connection, count: int = 1) -> int:
    """Increment sync_revision using an existing connection."""
    if count <= 0:
        return get_sync_revision()
    try:
        row = conn.execute("SELECT value FROM kv WHERE key = 'sync_revision'").fetchone()
        current = int(row[0]) if row else 0
    except Exception:
        current = 0
    new_val = current + count
    try:
        conn.execute("REPLACE INTO kv(key, value) VALUES(?, ?)", ("sync_revision", str(new_val)))
    except Exception:
        pass
    return new_val


_DISPLAY_ORDER_CACHE: dict[str, object] = {}   # {"version": int, "map": dict}


def fetch_display_order_map() -> dict[str, int]:
    """Return mapping of page path -> display_order for tree sorting.

    The result is cached per tree-version so repeated calls within the same
    version (e.g. multiple ``/api/vault/tree`` fetches before a mutation)
    avoid redundant full-table scans.
    """
    version = get_tree_version()
    cached = _DISPLAY_ORDER_CACHE
    if cached.get("version") == version and isinstance(cached.get("map"), dict):
        return cached["map"]
    try:
        conn = _connect_to_vault_db()
    except Exception:
        return {}
    try:
        cur = conn.execute("SELECT path, display_order FROM pages")
        result = {row[0]: row[1] for row in cur.fetchall() if row[1] is not None}
        _DISPLAY_ORDER_CACHE.update({"version": version, "map": result})
        return result
    except sqlite3.OperationalError:
        return {}
    finally:
        conn.close()


def invalidate_display_order_cache() -> None:
    """Clear the display-order cache (called after mutations)."""
    _DISPLAY_ORDER_CACHE.clear()


def get_home_page_path() -> Optional[str]:
    """Return the page path with the lowest display_order at the vault root."""
    conn = _get_conn()
    if not conn:
        return None
    try:
        rows = conn.execute(
            "SELECT path FROM pages WHERE parent_path = ? AND deleted = 0 "
            "ORDER BY display_order IS NULL, display_order, path",
            ("/",),
        )
        return next((path for (path,) in rows if is_page_reference(path)), None)
    except sqlite3.OperationalError:
        return None


def page_exists(path: str) -> bool:
    """Return True if the given page path exists in the current vault index."""
    conn = _get_conn()
    if not conn:
        return False
    try:
        row = conn.execute("SELECT 1 FROM pages WHERE path = ? LIMIT 1", (path,)).fetchone()
        return row is not None
    except sqlite3.OperationalError:
        return False


def count_folders() -> int:
    """Count the total number of folder pages in the vault.
    
    A folder is identified by having a page file with the same name as its directory.
    Example: /Joe/Joe.md is a folder, /Joe/SubPage.md is not.
    
    Uses a SQL query with the parent_path column to avoid loading all paths
    into Python.  For each page the stem (path minus extension) is split into
    the part donated by *parent_path* and a remainder.  The remainder of a
    folder page has the shape ``<name>/<name>`` (exactly one ``/`` with
    identical halves).
    """
    try:
        conn = _connect_to_vault_db()
    except Exception:
        return 0
    try:
        cur = conn.execute("""
            WITH rs AS (
                SELECT
                    CASE
                        WHEN parent_path = '/' THEN
                            SUBSTR(
                                CASE WHEN path LIKE '%.md' THEN SUBSTR(path, 1, LENGTH(path) - 3)
                                     ELSE SUBSTR(path, 1, LENGTH(path) - 4)
                                END,
                                2
                            )
                        ELSE
                            SUBSTR(
                                CASE WHEN path LIKE '%.md' THEN SUBSTR(path, 1, LENGTH(path) - 3)
                                     ELSE SUBSTR(path, 1, LENGTH(path) - 4)
                                END,
                                LENGTH(parent_path) + 2
                            )
                    END AS remainder
                FROM pages
                WHERE parent_path IS NOT NULL
                  AND (path LIKE '%.md' OR path LIKE '%.txt')
            )
            SELECT COUNT(*) FROM rs
            WHERE LENGTH(remainder) - LENGTH(REPLACE(remainder, '/', '')) = 1
              AND SUBSTR(remainder, 1, INSTR(remainder, '/') - 1)
                  = SUBSTR(remainder, INSTR(remainder, '/') + 1)
        """)
        row = cur.fetchone()
        return row[0] if row else 0
    except sqlite3.OperationalError:
        return 0
    finally:
        conn.close()


def reorder_pages(parent_path: str, page_order: list[str]) -> None:
    """Update display_order for pages under a parent to match the given order.
    
    Args:
        parent_path: The parent folder path (or "/" for root)
        page_order: List of page paths in desired display order
    """
    conn = _get_conn()
    if not conn:
        return
    
    print(f"[DB] Reordering {len(page_order)} pages under {parent_path}")
    
    # First pass: ensure all pages exist in database
    root = _current_active_root()
    if root:
        root = Path(root)
        for page_path in page_order:
            # Check if page exists in database
            existing = conn.execute("SELECT path FROM pages WHERE path = ?", (page_path,)).fetchone()
            if not existing:
                # Page metadata can lag behind a filesystem move.  Create the
                # canonical row before assigning its display order; the normal
                # content indexer will fill in tags, links, and tasks.
                print(f"[DB] Adding missing page metadata: {page_path}")
                try:
                    file_path = root / page_path.lstrip("/")
                    if file_path.exists():
                        ensure_page_entry(page_path)
                except Exception as e:
                    print(f"[DB] Failed to add {page_path}: {e}")
    
    with conn:
        # Update display_order for each page to match its position in the list
        for idx, page_path in enumerate(page_order):
            print(f"[DB]   {idx}: {page_path}")
            conn.execute(
                "UPDATE pages SET display_order = ? WHERE path = ?",
                (idx, page_path)
            )
    conn.commit()
    invalidate_display_order_cache()
    print(f"[DB] Reorder committed")


def search_pages(term: str, limit: int = 50) -> list[dict]:
    conn = _get_conn()
    if not conn:
        return []
    # Navigation dialogs can be overwhelmed by auto-generated Journal day pages.
    # Filter out bare day pages that have no subpages (e.g. :Journal:2026:01:14),
    # while keeping day pages that *do* have subpages (and keeping the subpages).
    def is_bare_journal_day_page(page_path: str) -> bool:
        try:
            cleaned = (page_path or "").strip()
            if not cleaned.startswith("/"):
                return False
            parts = Path(cleaned.lstrip("/")).parts
            if len(parts) != 5:
                return False
            if parts[0].lower() != "journal":
                return False
            year, month, day, filename = parts[1], parts[2], parts[3], parts[4]
            if not (year.isdigit() and len(year) == 4):
                return False
            if not (month.isdigit() and 1 <= len(month) <= 2):
                return False
            if not (day.isdigit() and 1 <= len(day) <= 2):
                return False
            if Path(filename).suffix.lower() not in PAGE_SUFFIXES:
                return False
            return Path(filename).stem == day
        except Exception:
            return False

    def filter_bare_journal_days_without_children(rows: list[dict]) -> list[dict]:
        day_folders_by_path: dict[str, str] = {}
        for row in rows:
            page_path = row.get("path") if isinstance(row, dict) else None
            if not isinstance(page_path, str) or not is_bare_journal_day_page(page_path):
                continue
            day_folders_by_path[page_path] = _folder_path_for_page(page_path)
        if not day_folders_by_path:
            return rows

        # A "subpage" may be nested at any depth under the day folder (e.g.
        # /Journal/YYYY/MM/DD/Topic/Topic.md). Detect descendants by path prefix,
        # not just direct children.
        folders_with_children: set[str] = set()
        try:
            for day_page_path, folder in day_folders_by_path.items():
                prefix = (folder.rstrip("/") + "/") if folder != "/" else "/"
                cur = conn.execute(
                    "SELECT 1 FROM pages WHERE deleted = 0 AND path LIKE ? AND path <> ? LIMIT 1",
                    (prefix + "%", day_page_path),
                )
                if cur.fetchone():
                    folders_with_children.add(folder)
        except sqlite3.OperationalError:
            return rows

        filtered: list[dict] = []
        for row in rows:
            page_path = row.get("path") if isinstance(row, dict) else None
            if isinstance(page_path, str) and page_path in day_folders_by_path:
                if day_folders_by_path[page_path] not in folders_with_children:
                    continue
            filtered.append(row)
        return filtered

    term_lower = term.lower()
    prefetch_limit = max(limit, min(limit * 5, 250))
    _ensure_page_cache_loaded()
    cached = _search_cached_pages(term_lower, prefetch_limit)
    if cached is not None:
        return filter_bare_journal_days_without_children(cached)[:limit]
    like = f"%{term_lower}%"
    exact_path = f"/{term_lower}"
    starts_path = f"{exact_path}/%"
    cur = conn.execute(
        """
        SELECT path, title, path_ci, title_ci, COALESCE(updated, 0)
        FROM pages
        WHERE deleted = 0 AND (path_ci LIKE ? OR title_ci LIKE ?)
        ORDER BY
            CASE
                WHEN path_ci = ? THEN 0
                WHEN path_ci LIKE ? THEN 1
                WHEN title_ci = ? THEN 2
                WHEN title_ci LIKE ? THEN 3
                ELSE 4
            END,
            updated DESC
        LIMIT ?
        """,
        (like, like, exact_path, starts_path, term_lower, like, prefetch_limit),
    )
    rows = cur.fetchall()
    results = [
        {
            "path": row[0],
            "title": row[1],
            "path_ci": (row[2] or row[0] or "").lower(),
            "title_ci": (row[3] or row[1] or "").lower(),
            "updated": float(row[4] or 0),
        }
        for row in rows
    ]
    results = filter_bare_journal_days_without_children(results)
    _remember_page_search_result(term_lower, results)
    return [{"path": row["path"], "title": row.get("title")} for row in results[:limit]]


def fetch_tag_summary() -> list[tuple[str, int]]:
    conn = _get_conn()
    if not conn:
        return []
    cur = conn.execute("SELECT tag, COUNT(DISTINCT page) FROM page_tags GROUP BY tag ORDER BY tag")
    return [(row[0], row[1]) for row in cur.fetchall()]


def fetch_task_tags() -> list[tuple[str, int]]:
    conn = _get_conn()
    if not conn:
        return []
    cur = conn.execute("SELECT tag, COUNT(DISTINCT task_id) FROM task_tags GROUP BY tag ORDER BY tag")
    return [(row[0], row[1]) for row in cur.fetchall()]


def load_task_ai_summary() -> Optional[str]:
    """Load the last AI summary for tasks from the active vault."""
    conn = _get_conn()
    if not conn:
        return None
    try:
        row = conn.execute("SELECT content FROM task_ai_summary WHERE id = 1").fetchone()
    except sqlite3.OperationalError:
        return None
    return row[0] if row else None


def save_task_ai_summary(content: str) -> None:
    """Persist the last AI summary for tasks to the active vault."""
    conn = _get_conn()
    if not conn:
        return
    try:
        conn.execute(
            """
            INSERT INTO task_ai_summary (id, content, updated)
            VALUES (1, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                content = excluded.content,
                updated = excluded.updated
            """,
            (content, time.time()),
        )
        conn.commit()
    except sqlite3.OperationalError:
        return


def delete_task_ai_summary() -> None:
    """Remove the stored task AI summary for the active vault."""
    conn = _get_conn()
    if not conn:
        return
    try:
        conn.execute("DELETE FROM task_ai_summary WHERE id = 1")
        conn.commit()
    except sqlite3.OperationalError:
        return


def bump_task_index_version() -> int:
    """Publish task-index changes to other desktop/API processes as well."""
    global _TASK_INDEX_VERSION
    with _TASK_VERSION_LOCK:
        _TASK_INDEX_VERSION += 1
        _invalidate_task_cache()
        conn = _get_conn()
        if conn is not None:
            try:
                with conn:
                    conn.execute(
                        "INSERT INTO kv(key, value) VALUES('task_index_revision', '1') "
                        "ON CONFLICT(key) DO UPDATE SET value = CAST(value AS INTEGER) + 1"
                    )
                return int(conn.execute("SELECT value FROM kv WHERE key = 'task_index_revision'").fetchone()[0])
            except sqlite3.Error:
                pass
        return _TASK_INDEX_VERSION


def get_task_index_version() -> int:
    """Observe task-index changes made by another process using this vault."""
    global _TASK_INDEX_DB_STATE
    with _TASK_VERSION_LOCK:
        conn = _get_conn()
        if conn is not None:
            try:
                row = conn.execute("SELECT value FROM kv WHERE key = 'task_index_revision'").fetchone()
                version = int(row[0]) if row else 0
                state = (str(_current_active_root()), version)
                if state != _TASK_INDEX_DB_STATE:
                    _invalidate_task_cache()
                    _TASK_INDEX_DB_STATE = state
                return version
            except (sqlite3.Error, ValueError):
                pass
        return _TASK_INDEX_VERSION


def fetch_tasks(
    query: str = "",
    tags: Sequence[str] = (),
    include_done: bool = False,
    include_ancestors: bool = False,
    actionable_only: bool = False,
    *,
    use_cache: bool = True,
) -> list[dict]:
    conn = _get_conn()
    if not conn:
        return []
    get_task_index_version()
    non_actionable_tags_list = load_non_actionable_task_tags_list()
    non_actionable_tags = set(non_actionable_tags_list)
    cache_key = _task_cache_key(
        query,
        tags,
        include_done,
        include_ancestors,
        actionable_only,
        non_actionable_tags_list,
    )
    cached = _TASK_FETCH_CACHE.get(cache_key) if use_cache else None
    if cached is not None:
        _TASK_FETCH_CACHE.move_to_end(cache_key)
        return _clone_cached_tasks(cached)
    select_cols = """
        SELECT
            t.task_id,
            t.path,
            t.line,
            t.text,
            t.status,
            t.priority,
            t.due,
            t.starts,
            t.parent_id,
            t.level,
            COALESCE(t.actionable, CASE WHEN t.status = 'done' THEN 0 ELSE 1 END) AS actionable
    """
    base = f"{select_cols} FROM tasks t LEFT JOIN task_tags tt ON tt.task_id = t.task_id"
    conditions = []
    params: list = []
    having_clause = ""
    total_tasks = None
    use_fts = False
    if query:
        try:
            total_tasks = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        except sqlite3.OperationalError:
            total_tasks = None
        fts_query = _normalize_fts_query(query)
        use_fts = bool(fts_query) and _should_use_task_fts(conn, total_tasks)
        if use_fts:
            conditions.append(
                "t.task_id IN (SELECT task_id FROM tasks_fts WHERE tasks_fts MATCH ?)"
            )
            params.append(fts_query)
        else:
            conditions.append("lower(t.text) LIKE ?")
            params.append(f"%{query.lower()}%")
    if tags:
        placeholders = ",".join("?" for _ in tags)
        conditions.append(f"tt.tag IN ({placeholders})")
        params.extend(tags)
        # Require that all selected tags are present on the task (AND semantics)
        having_clause = f"HAVING COUNT(DISTINCT tt.tag) = {len(tags)}"
    if not include_done:
        conditions.append("t.status != 'done'")
    if actionable_only:
        conditions.append("COALESCE(t.actionable, CASE WHEN t.status = 'done' THEN 0 ELSE 1 END) = 1")
    where = ""
    if conditions:
        where = "WHERE " + " AND ".join(conditions)
    sql = (
        f"{base} {where} GROUP BY t.task_id "
        f"{having_clause} "
        "ORDER BY t.path, COALESCE(t.line, 0), COALESCE(t.level, 0)"
    )
    cur = conn.execute(sql, params)
    rows = cur.fetchall()

    def _row_to_task(row: tuple) -> dict:
        (
            task_id,
            path,
            line,
            text,
            status,
            priority,
            due,
            starts,
            parent_id,
            level,
            actionable,
        ) = row
        return {
            "id": task_id,
            "path": path,
            "line": line,
            "text": text,
            "status": status,
            "priority": priority or 0,
            "due": due,
            "starts": starts,
            "parent": parent_id,
            "level": level or 0,
            "actionable": bool(actionable),
            "tags": [],
        }

    tasks: dict[str, dict] = {}
    for row in rows:
        task = _row_to_task(row)
        tasks[task["id"]] = task

    if include_ancestors:
        missing_parents = {task["parent"] for task in tasks.values() if task.get("parent")}
        ancestor_sql_template = f"{select_cols} FROM tasks t WHERE t.task_id IN {{}}"
        while missing_parents:
            fetch_ids = [pid for pid in missing_parents if pid and pid not in tasks]
            if not fetch_ids:
                break
            placeholders = ",".join("?" for _ in fetch_ids)
            ancestor_sql = ancestor_sql_template.format(f"({placeholders})")
            ancestor_rows = conn.execute(ancestor_sql, fetch_ids).fetchall()
            for row in ancestor_rows:
                task = _row_to_task(row)
                tasks[task["id"]] = task
                if task.get("parent"):
                    missing_parents.add(task["parent"])
            missing_parents = {pid for pid in missing_parents if pid not in tasks}

    if tasks:
        all_ids = list(tasks.keys())
        placeholders = ",".join("?" for _ in all_ids)
        tag_rows = conn.execute(
            f"SELECT task_id, tag FROM task_tags WHERE task_id IN ({placeholders})", all_ids
        ).fetchall()
        for task_id, tag in tag_rows:
            if task_id in tasks:
                tasks[task_id]["tags"].append(tag)

    if non_actionable_tags:
        for task in tasks.values():
            tag_set = {t.lower() for t in task.get("tags", [])}
            if tag_set & non_actionable_tags:
                task["actionable"] = False

    if actionable_only and tasks:
        actionable_ids = {task_id for task_id, task in tasks.items() if task.get("actionable")}
        if include_ancestors and actionable_ids:
            keep_ids = set(actionable_ids)
            for task_id in list(actionable_ids):
                current = tasks.get(task_id, {}).get("parent")
                while current and current not in keep_ids:
                    keep_ids.add(current)
                    current = tasks.get(current, {}).get("parent")
        else:
            keep_ids = actionable_ids
        tasks = {task_id: task for task_id, task in tasks.items() if task_id in keep_ids}

    result = sorted(
        tasks.values(),
        key=lambda t: (t.get("path") or "", t.get("line") or 0, t.get("level") or 0),
    )
    if use_cache:
        _save_task_cache(cache_key, result)
    return result


def fetch_link_relations(path: str) -> dict[str, list[str]]:
    """Return incoming and outgoing links for a page path."""
    conn = _get_conn()
    if not conn or not path:
        return {"incoming": [], "outgoing": []}
    outgoing = [
        row[0]
        for row in conn.execute("SELECT to_path FROM links WHERE from_path = ?", (path,)).fetchall()
    ]
    incoming = [
        row[0]
        for row in conn.execute("SELECT from_path FROM links WHERE to_path = ?", (path,)).fetchall()
    ]
    return {"incoming": incoming, "outgoing": outgoing}

def fetch_link_edges(from_paths: Iterable[str] = (), to_paths: Iterable[str] = ()) -> list[tuple[str, str]]:
    """Return link edges for the provided from/to path sets."""
    conn = _get_conn()
    if not conn:
        return []
    edges: list[tuple[str, str]] = []
    from_list = [p for p in set(from_paths) if p]
    if from_list:
        placeholders = ",".join("?" for _ in from_list)
        rows = conn.execute(
            f"SELECT from_path, to_path FROM links WHERE from_path IN ({placeholders})",
            from_list,
        ).fetchall()
        edges.extend((row[0], row[1]) for row in rows)
    to_list = [p for p in set(to_paths) if p]
    if to_list:
        placeholders = ",".join("?" for _ in to_list)
        rows = conn.execute(
            f"SELECT from_path, to_path FROM links WHERE to_path IN ({placeholders})",
            to_list,
        ).fetchall()
        edges.extend((row[0], row[1]) for row in rows)
    return edges


def fetch_page_tags(paths: Iterable[str]) -> dict[str, list[str]]:
    """Return a mapping of page path -> list of tags for the provided paths."""
    conn = _get_conn()
    if not conn:
        return {}
    unique = [p for p in set(paths) if p]
    if not unique:
        return {}
    placeholders = ",".join("?" for _ in unique)
    rows = conn.execute(
        f"SELECT page, tag FROM page_tags WHERE page IN ({placeholders})",
        unique,
    ).fetchall()
    tags: dict[str, list[str]] = {path: [] for path in unique}
    for page, tag in rows:
        if page not in tags:
            tags[page] = []
        tags[page].append(tag)
    return tags


def fetch_link_degrees(paths: Iterable[str]) -> dict[str, int]:
    """Return total link degree (incoming + outgoing) for provided paths."""
    conn = _get_conn()
    if not conn:
        return {}
    unique = [p for p in set(paths) if p]
    if not unique:
        return {}
    placeholders = ",".join("?" for _ in unique)
    degrees: dict[str, int] = {path: 0 for path in unique}
    rows = conn.execute(
        f"SELECT from_path, COUNT(*) FROM links WHERE from_path IN ({placeholders}) GROUP BY from_path",
        unique,
    ).fetchall()
    for path, count in rows:
        degrees[path] = degrees.get(path, 0) + int(count or 0)
    rows = conn.execute(
        f"SELECT to_path, COUNT(*) FROM links WHERE to_path IN ({placeholders}) GROUP BY to_path",
        unique,
    ).fetchall()
    for path, count in rows:
        degrees[path] = degrees.get(path, 0) + int(count or 0)
    return degrees


def fetch_page_titles(paths: Iterable[str]) -> dict[str, str]:
    """Return a mapping of page path -> title for the provided paths."""
    conn = _get_conn()
    if not conn:
        return {}
    unique = [p for p in set(paths) if p]
    if not unique:
        return {}
    placeholders = ",".join("?" for _ in unique)
    cur = conn.execute(
        f"SELECT path, title FROM pages WHERE path IN ({placeholders})",
        unique,
    )
    return {row[0]: row[1] for row in cur.fetchall()}


def _activate_root(root_path: Optional[Path], *, persist_global: bool) -> None:
    global _ACTIVE_CONN, _ACTIVE_ROOT, _TASKS_FTS_ENABLED, _LAST_DB_REPAIR_NOTICE
    with _ACTIVE_CONN_LOCK:
        _LAST_DB_REPAIR_NOTICE = None
        old_conn = getattr(_THREAD_LOCAL, "conn", None)
        _ACTIVE_CONN = None
        _TASKS_FTS_ENABLED = False
        _invalidate_task_cache()
        _invalidate_page_cache()
        if persist_global:
            _ACTIVE_ROOT = root_path
        if root_path is None:
            if old_conn:
                try:
                    old_conn.close()
                except Exception:
                    _STALE_ACTIVE_CONNS.append(old_conn)
            _THREAD_LOCAL.conn = None
            _THREAD_LOCAL.db_path = None
            return
        db_dir = vault_state_dir(root_path)
        db_dir.mkdir(parents=True, exist_ok=True)
        db_path = db_dir / "settings.db"
        setup_conn: Optional[sqlite3.Connection] = None
        try:
            setup_conn = sqlite3.connect(db_path, check_same_thread=False)
            row = setup_conn.execute("PRAGMA quick_check").fetchone()
            if row and str(row[0]).strip().lower() != "ok":
                raise sqlite3.DatabaseError(f"quick_check failed: {row[0]}")
            _ensure_schema(setup_conn)
        except sqlite3.DatabaseError:
            if setup_conn is not None:
                try:
                    setup_conn.close()
                except Exception:
                    pass
            timestamp = int(time.time())
            backup_path = db_dir / f"settings-corrupt-{timestamp}.db"
            try:
                if db_path.exists():
                    db_path.replace(backup_path)
            except Exception:
                try:
                    db_path.unlink(missing_ok=True)
                except Exception:
                    pass
            setup_conn = sqlite3.connect(db_path, check_same_thread=False)
            _ensure_schema(setup_conn)
            _LAST_DB_REPAIR_NOTICE = f"Local cache DB was repaired (backup: {backup_path.name})"
        finally:
            if setup_conn is not None:
                try:
                    setup_conn.close()
                except Exception:
                    pass
        if old_conn:
            try:
                old_conn.close()
            except Exception:
                _STALE_ACTIVE_CONNS.append(old_conn)
        _THREAD_LOCAL.conn = None
        _THREAD_LOCAL.db_path = None
        _prime_page_cache()


def set_active_vault(root: Optional[str]) -> None:
    root_path = Path(root).expanduser().resolve() if root else None
    _activate_root(root_path, persist_global=True)


def close_cached_vault_connections() -> None:
    """Best-effort close for cached sqlite handles held by this process."""
    global _ACTIVE_CONN
    with _ACTIVE_CONN_LOCK:
        _ACTIVE_CONN = None
        conn = getattr(_THREAD_LOCAL, "conn", None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        _THREAD_LOCAL.conn = None
        _THREAD_LOCAL.db_path = None
        stale = list(_STALE_ACTIVE_CONNS)
        _STALE_ACTIVE_CONNS.clear()
        for conn in stale:
            try:
                conn.close()
            except Exception:
                pass


def close_context_vault_connection(expected_root: Optional[Path] = None) -> None:
    """Close the current thread's contextual sqlite handle for a request-scoped vault."""
    with _ACTIVE_CONN_LOCK:
        conn = getattr(_THREAD_LOCAL, "conn", None)
        db_path = getattr(_THREAD_LOCAL, "db_path", None)
        if conn is None:
            _THREAD_LOCAL.conn = None
            _THREAD_LOCAL.db_path = None
            return
        if expected_root is not None:
            expected_db_path = str(vault_settings_db_path(expected_root))
            if db_path != expected_db_path:
                return
        try:
            conn.close()
        except Exception:
            pass
        _THREAD_LOCAL.conn = None
        _THREAD_LOCAL.db_path = None


def push_active_vault_context(root: Optional[str]):
    root_path = Path(root).expanduser().resolve() if root else None
    token = _ACTIVE_ROOT_CONTEXT.set(root_path)
    _activate_root(root_path, persist_global=False)
    return token


def reset_active_vault_context(token) -> None:
    contextual_root = _ACTIVE_ROOT_CONTEXT.get()
    close_context_vault_connection(contextual_root)
    try:
        _ACTIVE_ROOT_CONTEXT.reset(token)
    except Exception:
        pass



def get_active_vault() -> Optional[str]:
    active_root = _current_active_root()
    return str(active_root) if active_root else None


def has_active_vault() -> bool:
    return _current_active_root() is not None


def pop_last_db_repair_notice() -> Optional[str]:
    """Return and clear one-time DB repair notice from the latest vault activation."""
    global _LAST_DB_REPAIR_NOTICE
    notice = _LAST_DB_REPAIR_NOTICE
    _LAST_DB_REPAIR_NOTICE = None
    return notice


def is_vault_index_empty() -> bool:
    """Check if the vault index is empty (no pages indexed)."""
    conn = _get_conn()
    if not conn:
        return True
    try:
        cur = conn.execute("SELECT COUNT(*) FROM pages")
        count = cur.fetchone()[0]
        return count == 0
    except sqlite3.OperationalError:
        return True


def _get_conn() -> Optional[sqlite3.Connection]:
    with _ACTIVE_CONN_LOCK:
        active_root = _current_active_root()
        if active_root is None:
            return None
        db_path = str(vault_settings_db_path(active_root))
        conn = getattr(_THREAD_LOCAL, "conn", None)
        conn_db_path = getattr(_THREAD_LOCAL, "db_path", None)
        if conn is not None and conn_db_path == db_path:
            return conn
        if conn is not None:
            try:
                conn.close()
            except Exception:
                _STALE_ACTIVE_CONNS.append(conn)
        conn = sqlite3.connect(db_path, check_same_thread=False)
        conn.execute("PRAGMA busy_timeout = 5000")
        _THREAD_LOCAL.conn = conn
        _THREAD_LOCAL.db_path = db_path
        return conn


def _vault_db_path() -> Optional[Path]:
    active_root = _current_active_root()
    if active_root is None:
        return None
    return vault_settings_db_path(active_root)


def _connect_to_vault_db() -> sqlite3.Connection:
    db_path = _vault_db_path()
    if not db_path or not db_path.exists():
        raise RuntimeError("Vault database is not initialized.")
    return sqlite3.connect(db_path, check_same_thread=False)


def _invalidate_task_cache() -> None:
    _TASK_FETCH_CACHE.clear()


def _clone_cached_tasks(tasks: list[dict]) -> list[dict]:
    return [
        {
            **task,
            "tags": list(task.get("tags", [])),
        }
        for task in tasks
    ]


def _task_cache_key(
    query: str,
    tags: Sequence[str],
    include_done: bool,
    include_ancestors: bool,
    actionable_only: bool,
    non_actionable_tags: Sequence[str],
) -> tuple:
    normalized_query = (query or "").strip().lower()
    normalized_tags = tuple(sorted({t.lower() for t in tags}))
    normalized_non_actionable = tuple(sorted({t.lower() for t in non_actionable_tags}))
    return (
        normalized_query,
        normalized_tags,
        bool(include_done),
        bool(include_ancestors),
        bool(actionable_only),
        normalized_non_actionable,
    )


def _save_task_cache(key: tuple, tasks: list[dict]) -> None:
    if not tasks:
        _TASK_FETCH_CACHE[key] = []
    else:
        _TASK_FETCH_CACHE[key] = _clone_cached_tasks(tasks)
    _TASK_FETCH_CACHE.move_to_end(key)
    while len(_TASK_FETCH_CACHE) > _TASK_FETCH_CACHE_SIZE:
        _TASK_FETCH_CACHE.popitem(last=False)


def _tasks_fts_exists(conn: sqlite3.Connection) -> bool:
    try:
        row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='tasks_fts'"
        ).fetchone()
        return bool(row)
    except sqlite3.OperationalError:
        return False


def _maybe_backfill_tasks_fts(conn: sqlite3.Connection) -> None:
    global _TASKS_FTS_ENABLED
    if not _TASKS_FTS_ENABLED:
        return
    try:
        cur = conn.execute("SELECT COUNT(*) FROM tasks_fts")
        current = cur.fetchone()[0]
        if current:
            return
        rows = [(task_id, text or "") for task_id, text in conn.execute("SELECT task_id, text FROM tasks").fetchall()]
        if rows:
            conn.executemany("INSERT INTO tasks_fts(task_id, text) VALUES(?, ?)", rows)
            conn.commit()
    except sqlite3.OperationalError:
        _TASKS_FTS_ENABLED = False


def _ensure_tasks_fts(conn: sqlite3.Connection) -> None:
    global _TASKS_FTS_ENABLED
    preexisting = _tasks_fts_exists(conn)
    try:
        # Try with UNINDEXED first (requires SQLite 3.35.0+)
        conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS tasks_fts USING fts5(task_id UNINDEXED, text)")
        _TASKS_FTS_ENABLED = True
        _maybe_backfill_tasks_fts(conn)
    except sqlite3.OperationalError as e:
        # If UNINDEXED fails, try without it (fallback for older SQLite)
        try:
            conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS tasks_fts USING fts5(task_id, text)")
            _TASKS_FTS_ENABLED = True
            _maybe_backfill_tasks_fts(conn)
        except sqlite3.OperationalError as e2:
            # FTS5 not available or other error - disable FTS
            print(f"[Index] FTS5 not available: {e2}")
            _TASKS_FTS_ENABLED = preexisting and _tasks_fts_exists(conn)


def _ensure_pages_search_fts(conn: sqlite3.Connection) -> None:
    """Create the pages_search_fts FTS5 virtual table for full-text search."""
    try:
        conn.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS pages_search_fts USING fts5(content, content_rowid='id')"
        )
    except sqlite3.OperationalError as e:
        print(f"[Index] FTS5 for pages search not available: {e}")


def _should_use_task_fts(conn: sqlite3.Connection, total_tasks: Optional[int] = None) -> bool:
    if not _TASKS_FTS_ENABLED:
        return False
    try:
        count = total_tasks
        if count is None:
            count = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        return (count or 0) >= _TASKS_FTS_THRESHOLD
    except sqlite3.OperationalError:
        return False


def _normalize_fts_query(query: str) -> str:
    tokens = [tok.strip() for tok in (query or "").split() if tok.strip()]
    if not tokens:
        return ""
    safe = []
    for tok in tokens:
        # FTS MATCH is picky; bail out to LIKE if the token has special chars (e.g., "@")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:+-]*", tok):
            return ""
        safe.append(f"{tok}*")
    return " ".join(safe)


def _ensure_task_columns(conn: sqlite3.Connection) -> None:
    """Add newly introduced task columns for existing vault databases."""
    existing = {row[1] for row in conn.execute("PRAGMA table_info(tasks)").fetchall()}
    if "parent_id" not in existing:
        conn.execute("ALTER TABLE tasks ADD COLUMN parent_id TEXT")
    if "level" not in existing:
        conn.execute("ALTER TABLE tasks ADD COLUMN level INTEGER")
    if "actionable" not in existing:
        conn.execute("ALTER TABLE tasks ADD COLUMN actionable INTEGER")


def _ensure_task_indexes(conn: sqlite3.Connection) -> None:
    try:
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_actionable ON tasks(actionable)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_path ON tasks(path)")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_task_tags_task_id_tag ON task_tags(task_id, tag)"
        )
    except sqlite3.OperationalError:
        # Index creation is best-effort for partially upgraded schemas.
        pass


def _parent_folder_for_page(page_path: str) -> str:
    """Return parent folder path (leading slash) for a page path like /Foo/Bar/Bar.md."""
    cleaned = page_path.strip().lstrip("/")
    if not cleaned:
        return "/"
    path_obj = Path(cleaned)
    parent_folder = path_obj.parent.parent
    if parent_folder.as_posix() in ("", "."):
        return "/"
    return "/" + parent_folder.as_posix().rstrip("/")


def _folder_path_for_page(page_path: str) -> str:
    """Return the folder path (leading slash) containing this page file."""
    cleaned = page_path.strip().lstrip("/")
    if not cleaned:
        return "/"
    parent_dir = Path(cleaned).parent
    if parent_dir.as_posix() in ("", "."):
        return "/"
    return "/" + parent_dir.as_posix().rstrip("/")


def folder_to_page_path(folder_path: str) -> str:
    """Convert a folder path (/Foo/Bar) to the expected page file path (/Foo/Bar/Bar.md)."""
    cleaned = folder_path.strip().replace("\\", "/").strip("/")
    if not cleaned:
        return "/"
    rel = Path(cleaned)
    page = rel / f"{rel.name}{PAGE_SUFFIX}"
    return f"/{page.as_posix()}"


def _ensure_page_columns(conn: sqlite3.Connection) -> None:
    """Add newly introduced page columns and backfill defaults."""
    existing = {row[1] for row in conn.execute("PRAGMA table_info(pages)").fetchall()}
    added = False
    hierarchy_added = False
    normalized_added = False
    
    # Original columns
    if "parent_path" not in existing:
        conn.execute("ALTER TABLE pages ADD COLUMN parent_path TEXT")
        added = True
        hierarchy_added = True
    if "display_order" not in existing:
        conn.execute("ALTER TABLE pages ADD COLUMN display_order INTEGER")
        added = True
        hierarchy_added = True
    if "created_at" not in existing:
        conn.execute("ALTER TABLE pages ADD COLUMN created_at REAL")
        added = True
    if "path_ci" not in existing:
        conn.execute("ALTER TABLE pages ADD COLUMN path_ci TEXT")
        normalized_added = True
    if "title_ci" not in existing:
        conn.execute("ALTER TABLE pages ADD COLUMN title_ci TEXT")
        normalized_added = True
    
    # Web sync columns
    if "page_id" not in existing:
        conn.execute("ALTER TABLE pages ADD COLUMN page_id TEXT")
        # Generate UUIDs for existing pages
        import uuid
        rows = conn.execute("SELECT path FROM pages WHERE page_id IS NULL").fetchall()
        for (path,) in rows:
            page_id = str(uuid.uuid4())
            conn.execute("UPDATE pages SET page_id = ? WHERE path = ?", (page_id, path))
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_pages_page_id ON pages(page_id)")
    
    if "rev" not in existing:
        conn.execute("ALTER TABLE pages ADD COLUMN rev INTEGER DEFAULT 0")
    
    if "deleted" not in existing:
        conn.execute("ALTER TABLE pages ADD COLUMN deleted INTEGER DEFAULT 0")
    
    if "pinned" not in existing:
        conn.execute("ALTER TABLE pages ADD COLUMN pinned INTEGER DEFAULT 0")
        normalized_added = True
    if added and hierarchy_added:
        _backfill_page_hierarchy(conn)
    try:
        # Canonicalize creation timestamps: never later than updated.
        # This also corrects older backfills that used "now" for created_at.
        conn.execute(
            "UPDATE pages SET created_at = updated "
            "WHERE updated IS NOT NULL AND (created_at IS NULL OR created_at > updated)"
        )
        try:
            conn.execute("UPDATE pages SET updated = created_at WHERE updated IS NULL AND created_at IS NOT NULL")
        except Exception:
            pass
    except Exception:
        pass
    if normalized_added or ("path_ci" in existing and "title_ci" in existing):
        _backfill_page_normalized_columns(conn)
    try:
        conn.execute("CREATE INDEX IF NOT EXISTS idx_pages_parent_order ON pages(parent_path, display_order)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_pages_path_ci ON pages(path_ci)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_pages_title_ci ON pages(title_ci)")
    except sqlite3.OperationalError:
        # Older SQLite versions or partial schemas might cause this to fail; safe to skip.
        pass


def _backfill_page_hierarchy(conn: sqlite3.Connection) -> None:
    """Populate parent_path/display_order for existing pages."""
    rows = conn.execute("SELECT path FROM pages").fetchall()
    grouped: dict[str, list[str]] = {}
    for (path,) in rows:
        parent = _parent_folder_for_page(path)
        grouped.setdefault(parent, []).append(path)
    updates: list[tuple[str, int, str]] = []
    now = time.time()
    for parent, paths in grouped.items():
        for idx, path in enumerate(sorted(paths)):
            updates.append((parent, idx, now, path))
    if updates:
        conn.executemany(
            "UPDATE pages SET parent_path = ?, display_order = ?, updated = COALESCE(updated, ?) WHERE path = ?",
            updates,
        )
        conn.commit()


def _backfill_page_normalized_columns(conn: sqlite3.Connection) -> None:
    """Populate case-insensitive helper columns for existing rows."""
    try:
        conn.execute("UPDATE pages SET path_ci = lower(path) WHERE path_ci IS NULL OR path_ci = ''")
        conn.execute("UPDATE pages SET title_ci = lower(COALESCE(title, '')) WHERE title_ci IS NULL")
    except sqlite3.OperationalError:
        pass


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS kv (
            key TEXT PRIMARY KEY,
            value TEXT
        );
        CREATE TABLE IF NOT EXISTS cursor_positions (
            path TEXT PRIMARY KEY,
            position INTEGER
        );
        CREATE TABLE IF NOT EXISTS pages (
            path TEXT PRIMARY KEY,
            title TEXT,
            updated REAL,
            created_at REAL,
            parent_path TEXT,
            display_order INTEGER,
            path_ci TEXT,
            title_ci TEXT
        );
        CREATE TABLE IF NOT EXISTS page_tags (
            page TEXT,
            tag TEXT
        );
        CREATE TABLE IF NOT EXISTS page_views (
            day TEXT NOT NULL,
            path TEXT NOT NULL,
            viewed_at REAL NOT NULL,
            PRIMARY KEY (day, path)
        );
        CREATE INDEX IF NOT EXISTS idx_page_views_path ON page_views(path);
        CREATE TABLE IF NOT EXISTS page_creation (
            path TEXT PRIMARY KEY,
            created_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_page_tags_tag ON page_tags(tag);
        CREATE TABLE IF NOT EXISTS links (
            from_path TEXT,
            to_path TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_links_to ON links(to_path);
        CREATE INDEX IF NOT EXISTS idx_links_from ON links(from_path, to_path);
        CREATE TABLE IF NOT EXISTS tasks (
            task_id TEXT PRIMARY KEY,
            path TEXT,
            line INTEGER,
            text TEXT,
            status TEXT,
            priority INTEGER,
            due TEXT,
            starts TEXT,
            parent_id TEXT,
            level INTEGER,
            actionable INTEGER
        );
        CREATE TABLE IF NOT EXISTS task_tags (
            task_id TEXT,
            tag TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_task_tags_tag ON task_tags(tag);
        CREATE TABLE IF NOT EXISTS bookmarks (
            path TEXT PRIMARY KEY,
            position INTEGER
        );
        CREATE TABLE IF NOT EXISTS folder_bookmarks (
            path TEXT PRIMARY KEY,
            position INTEGER
        );
        CREATE TABLE IF NOT EXISTS attachments (
            attachment_path TEXT PRIMARY KEY,
            page_path TEXT NOT NULL,
            stored_path TEXT NOT NULL,
            updated REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_attachments_page ON attachments(page_path);
        CREATE TABLE IF NOT EXISTS pages_search_index (
            id INTEGER PRIMARY KEY,
            path TEXT NOT NULL UNIQUE,
            mtime INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_pages_search_path ON pages_search_index(path);
        CREATE TABLE IF NOT EXISTS task_ai_summary (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            content TEXT,
            updated REAL
        );
        """
    )
    _ensure_task_columns(conn)
    _ensure_task_indexes(conn)
    _ensure_page_columns(conn)
    _ensure_tasks_fts(conn)
    _ensure_pages_search_fts(conn)
    conn.commit()


def _normalize_vault_relative_path(path: str) -> str:
    """Return a vault-relative path with a leading slash."""
    cleaned = path.strip().replace("\\", "/")
    cleaned = cleaned.lstrip("/")
    return f"/{cleaned}" if cleaned else "/"


def list_page_attachments(page_path: str) -> list[dict]:
    """Return index rows for attachments belonging to a page."""
    return list_attachments_for_pages([page_path]).get(page_path, [])


def list_attachments_for_pages(page_paths: Iterable[str]) -> dict[str, list[dict]]:
    """Read attachments for a graph neighborhood using one database connection."""
    page_keys = {path: _normalize_vault_relative_path(path) for path in page_paths}
    db_path = _vault_db_path()
    if not page_keys or not db_path:
        return {}
    keys = sorted(set(page_keys.values()))
    grouped: dict[str, list[dict]] = {}
    conn = sqlite3.connect(db_path, check_same_thread=False)
    try:
        # Leave room below the variable limit on older SQLite builds.
        for offset in range(0, len(keys), 500):
            batch = keys[offset:offset + 500]
            placeholders = ",".join("?" for _ in batch)
            rows = conn.execute(
                "SELECT page_path, attachment_path, stored_path, updated FROM attachments "
                f"WHERE page_path IN ({placeholders}) ORDER BY page_path, attachment_path",
                batch,
            )
            for key, attachment, stored, updated in rows:
                grouped.setdefault(key, []).append({
                    "attachment_path": attachment, "stored_path": stored, "updated": updated,
                })
    finally:
        conn.close()
    return {path: grouped[key] for path, key in page_keys.items() if key in grouped}


def upsert_attachment_entry(page_path: str, attachment_path: str, stored_path: str, updated: float | None = None) -> None:
    """Insert or update an attachment index entry."""
    conn = _connect_to_vault_db()
    page_key = _normalize_vault_relative_path(page_path)
    attachment_key = _normalize_vault_relative_path(attachment_path)
    timestamp = updated if updated is not None else time.time()
    try:
        conn.execute(
            """
            INSERT INTO attachments (attachment_path, page_path, stored_path, updated)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(attachment_path) DO UPDATE SET
                page_path = excluded.page_path,
                stored_path = excluded.stored_path,
                updated = excluded.updated
            """,
            (attachment_key, page_key, stored_path, timestamp),
        )
        conn.commit()
    finally:
        conn.close()


def delete_attachment_entry(attachment_path: str) -> Optional[str]:
    """Remove an attachment entry from the index and return its page path."""
    conn = _connect_to_vault_db()
    try:
        attachment_key = _normalize_vault_relative_path(attachment_path)
        row = conn.execute("SELECT page_path FROM attachments WHERE attachment_path = ?", (attachment_key,)).fetchone()
        if not row:
            return None
        page_path = str(row[0])
        conn.execute("DELETE FROM attachments WHERE attachment_path = ?", (attachment_key,))
        conn.commit()
        return page_path
    finally:
        conn.close()
