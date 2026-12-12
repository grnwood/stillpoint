from __future__ import annotations

import os
from datetime import datetime, timedelta
from pathlib import Path

from sp.app import config, indexer
from sp.server import api, file_ops
from sp.server.adapters.files import list_files_activity_between


def _write_page(root: Path, rel: str) -> Path:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("# test\n", encoding="utf-8")
    return target


def test_list_files_activity_between_modes(tmp_path: Path) -> None:
    alpha = _write_page(tmp_path, "Alpha/Alpha.md")
    beta = _write_page(tmp_path, "Beta/Beta.md")
    now = datetime.now()
    created_times = {
        "/Alpha/Alpha.md": alpha.stat().st_mtime,
        "/Beta/Beta.md": beta.stat().st_mtime - 0.000001,
    }
    expected = {
        "edited": {("/Beta/Beta.md", "updated")},
        "created": {("/Alpha/Alpha.md", "created"), ("/Beta/Beta.md", "created")},
        "both": {("/Alpha/Alpha.md", "created"), ("/Beta/Beta.md", "created"), ("/Beta/Beta.md", "updated")},
    }
    for mode, events in expected.items():
        items = list_files_activity_between(tmp_path, now.date(), now.date(), mode=mode, created_times=created_times)
        assert {(item["path"], item["event"]) for item in items} == events
        assert all(item["event_time"] for item in items)


def test_activity_distinguishes_view_reindex_and_save(tmp_path: Path, monkeypatch) -> None:
    token = config.push_active_vault_context(str(tmp_path))
    monkeypatch.setattr(api.vault_state, "get_root", lambda: tmp_path)
    path = "/Example/Example.md"
    old = (datetime.now() - timedelta(days=7)).timestamp()
    today = datetime.now().date().isoformat()

    def activity(mode):
        return api.files_activity(api.ActivityRangePayload(start_date=today, end_date=today, mode=mode))["items"]

    try:
        target = _write_page(tmp_path, path.lstrip("/"))
        os.utime(target, (old, old))
        read = api.file_read(api.FileReadPayload(path=path))
        assert activity("viewed") == []

        api.file_read(api.FileReadPayload(path=path, viewed=True))
        api.file_read(api.FileReadPayload(path=path, viewed=True))
        assert [(item["path"], item["event"]) for item in activity("viewed")] == [(path, "viewed")]

        assert indexer.index_page(path, read["content"])
        config.set_page_hash(path, "stale")
        assert indexer.index_page(path, read["content"])
        assert activity("edited") == []
        assert activity("created") == []

        api.file_write(api.FileWritePayload(path=path, content=read["content"]), if_match=None)
        assert activity("edited") == []
        api.file_write(api.FileWritePayload(path=path, content="# A real edit\n"), if_match=None)
        assert [item["path"] for item in activity("edited")] == [path]

        new_path = "/New/New.md"
        api.file_write(api.FileWritePayload(path=new_path, content="# New\n"), if_match=None)
        assert [item["path"] for item in activity("created")] == [new_path]
        assert [item["path"] for item in activity("edited")] == [path]

        config.rebuild_index_from_disk(tmp_path)
        assert [item["path"] for item in activity("created")] == [new_path]
        assert [item["path"] for item in activity("edited")] == [path]
        assert [item["path"] for item in activity("viewed")] == [path]

        file_ops.rename_folder(tmp_path, "/Example", "/Renamed")
        assert [item["path"] for item in activity("edited")] == ["/Renamed/Renamed.md"]
        assert [item["path"] for item in activity("viewed")] == ["/Renamed/Renamed.md"]
    finally:
        config.reset_active_vault_context(token)
