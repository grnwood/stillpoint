"""Sync JSON writes must not force collection of unrelated desktop Qt objects."""
from __future__ import annotations

import gc
import json
from pathlib import Path
import threading
from unittest.mock import patch

import httpx

from sp.sync.engine import _write_json


def test_write_json_produces_correct_file(tmp_path: Path) -> None:
    """_write_json writes valid, pretty-printed JSON to disk atomically."""
    dest = tmp_path / "state.json"
    payload = {
        "schema_version": 1,
        "vault_id": "vault-abc",
        "homebase": {
            "last_error": None,
            "error_count": 0,
            "backoff_until": None,
        },
    }

    _write_json(dest, payload)

    assert dest.exists()
    written = json.loads(dest.read_text(encoding="utf-8"))
    assert written == payload


def test_worker_write_does_not_force_process_wide_collection(tmp_path: Path) -> None:
    """A sync worker must not collect GUI dialog cycles before JSON encoding."""
    dest = tmp_path / "state.json"
    payload = {"key": "value"}

    with patch.object(gc, "collect") as collect:
        worker = threading.Thread(target=_write_json, args=(dest, payload))
        worker.start()
        worker.join(5)
        assert not worker.is_alive()
        collect.assert_not_called()
    assert json.loads(dest.read_text()) == payload


def test_write_json_from_active_exception_handler(tmp_path: Path) -> None:
    """_write_json works correctly when called inside an active except block.

    A failed sync can persist its error while the exception and traceback are
    still alive. This must work without forcing collection of unrelated GUI
    objects on the calling thread.
    """
    dest = tmp_path / "local_state.json"
    state: dict = {
        "schema_version": 1,
        "vault_id": "vault-xyz",
        "device_id": "device-1",
        "homebase": {},
    }

    # Simulate the error-handler path from _sync_once.
    try:
        raise httpx.ConnectError("connection refused")
    except httpx.ConnectError as exc:
        hb = state["homebase"]
        hb["last_error"] = str(exc)
        hb["error_count"] = 1
        hb["backoff_until"] = "2099-01-01T00:00:00Z"
        # Encoding inside an exception handler must preserve the error state.
        _write_json(dest, state)

    assert dest.exists()
    saved = json.loads(dest.read_text(encoding="utf-8"))
    assert saved["homebase"]["last_error"] == "connection refused"
    assert saved["homebase"]["error_count"] == 1


def test_write_json_overwrites_atomically(tmp_path: Path) -> None:
    """_write_json replaces the destination file atomically via a .tmp file."""
    dest = tmp_path / "data.json"
    dest.write_text('{"old": true}', encoding="utf-8")

    _write_json(dest, {"new": True})

    # No stale .tmp file left behind.
    assert not dest.with_suffix(".json.tmp").exists()
    saved = json.loads(dest.read_text(encoding="utf-8"))
    assert saved == {"new": True}
