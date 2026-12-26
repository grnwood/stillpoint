from __future__ import annotations

import json
import socket
import threading
import time
from pathlib import Path

import httpx
import pytest
from PySide6.QtCore import QTimer

from sp.app import config, indexer
from sp.app.ui import theme


def test_initial_page_can_load_hidden_with_explicit_path(main_window, monkeypatch) -> None:
    main_window.hide()
    monkeypatch.setattr(config, "load_last_file", lambda: "/PageA/PageA.md")

    main_window._auto_load_initial_file(preferred_path="/PageB/PageB.md")

    assert not main_window.isVisible()
    assert main_window.current_path == "/PageB/PageB.md"
    assert "Content for PageB" in main_window.editor.toPlainText()
    assert main_window.editor._post_load_paint_guard_until == 0
    assert main_window.editor._post_load_paint_guard_active()

    main_window._auto_load_initial_file()
    assert main_window.current_path == "/PageB/PageB.md"


@pytest.mark.parametrize("source", ["last_file", "home", "preferred"])
def test_startup_skips_existing_non_page_markdown(main_window, monkeypatch, source) -> None:
    path = "/.github/copilot-instructions.md"
    ordinary_file = Path(main_window.vault_root) / path.lstrip("/")
    ordinary_file.parent.mkdir()
    ordinary_file.write_text("# Copilot instructions\n", encoding="utf-8")
    monkeypatch.setattr(config, "load_last_file", lambda: path if source == "last_file" else None)
    monkeypatch.setattr(config, "get_home_page_path", lambda: path if source == "home" else "/PageB/PageB.md")
    requests = []
    post = main_window.http.post

    def track_post(endpoint, json=None):
        if endpoint == "/api/file/read":
            requests.append(json["path"])
        return post(endpoint, json=json)

    monkeypatch.setattr(main_window.http, "post", track_post)
    main_window._auto_load_initial_file(preferred_path=path if source == "preferred" else None)

    assert path not in requests
    assert main_window.current_path == ("/PageA/PageA.md" if source == "home" else "/PageB/PageB.md")
    assert ordinary_file.read_text(encoding="utf-8") == "# Copilot instructions\n"


def test_home_page_index_skips_stale_non_page_files(tmp_path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    token = config.push_active_vault_context(str(vault))
    try:
        config.ensure_page_entry("/.github/copilot-instructions.md")
        config.ensure_page_entry("/Home/Home.md")
        assert config.get_home_page_path() == "/Home/Home.md"
    finally:
        config.reset_active_vault_context(token)


def test_visible_page_hydration_waits_for_actual_paint(main_window, monkeypatch) -> None:
    path = "/PageA/PageA.md"
    main_window._open_file(path)
    editor = main_window.editor
    token = editor.current_load_token()
    generation = main_window._page_hydration_generation
    editor._post_load_repaint_token = token
    editor._last_painted_load_token = 0
    pending = []
    indexed = []
    monkeypatch.setattr(QTimer, "singleShot", lambda *args: pending.append(args[-1]))
    monkeypatch.setattr(indexer, "index_page", lambda loaded_path, _text: indexed.append(loaded_path) or False)

    main_window._hydrate_open_page(
        path, "# PageA", sync_calendar=False, tracer=None, generation=generation, load_token=token, attempts=0,
    )

    assert indexed == []
    assert len(pending) == 1
    editor._last_painted_load_token = token
    pending.pop()()
    assert indexed == [path]


def test_embedded_api_accepts_requests_before_startup_returns(tmp_path, monkeypatch) -> None:
    from sp.app import main
    from sp.server import api

    monkeypatch.setenv("SERVER_ADMIN_PASSWORD", "startup-test")
    monkeypatch.setenv("STILLPOINT_EMBEDDED_SERVER", "1")
    monkeypatch.setattr(api, "SERVER_ADMIN_PASSWORD", "startup-test")
    monkeypatch.setattr(api, "AUTH_ENABLED", True)
    monkeypatch.setattr(api, "_LOCAL_UI_TOKEN", None)
    monkeypatch.setattr(api, "_ensure_vaults_root", lambda: tmp_path)

    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        preferred_port = occupied.getsockname()[1]
        port, server, _password = main._start_api_server("127.0.0.1", preferred_port, local_ui_token="test-desktop")
        try:
            assert port != preferred_port
            assert server.servers[0].sockets[0].proto == socket.IPPROTO_TCP
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=2) as client:
                assert client.get("/api/health").json() == {"ok": True}
                assert client.get("/auth/me").status_code == 401
                user = client.get("/auth/me", headers={"x-local-ui-token": "test-desktop"})
                assert user.status_code == 200
                assert user.json()["is_admin"]
        finally:
            server.should_exit = True


def test_global_config_read_is_cached_until_file_changes(monkeypatch, tmp_path) -> None:
    config_path = tmp_path / "stillpoint-config.json"
    config_path.write_text(json.dumps({"theme_name": "default"}), encoding="utf-8")
    monkeypatch.setattr(config, "GLOBAL_CONFIG", config_path)
    json_loads = config.json.loads
    parse_count = 0

    def counting_loads(value: str) -> object:
        nonlocal parse_count
        parse_count += 1
        return json_loads(value)

    monkeypatch.setattr(config.json, "loads", counting_loads)

    first = config._read_global_config()
    cached = config._read_global_config()
    config_path.write_text(json.dumps({"theme_name": "custom-theme.json"}), encoding="utf-8")
    second = config._read_global_config()

    assert first["theme_name"] == "default"
    assert cached == first
    assert second["theme_name"] == "custom-theme.json"
    assert parse_count == 2


def test_global_config_write_refreshes_cache(monkeypatch, tmp_path) -> None:
    config_path = tmp_path / "stillpoint-config.json"
    monkeypatch.setattr(config, "GLOBAL_CONFIG", config_path)

    config._update_global_config({"theme_name": "light-theme.json"})

    assert config._read_global_config()["theme_name"] == "light-theme.json"


def test_theme_load_resolves_effective_preference_once(monkeypatch) -> None:
    calls = 0

    def load_preference() -> str:
        nonlocal calls
        calls += 1
        return "default"

    monkeypatch.setattr(theme.config, "load_effective_theme_preference", load_preference)
    theme.reload_theme()

    theme._load_theme()

    assert calls == 1


def test_theme_snapshot_reuses_preference_until_visual_refresh_finishes(monkeypatch) -> None:
    calls = 0
    preferred = "default"

    def load_preference() -> str:
        nonlocal calls
        calls += 1
        return preferred

    monkeypatch.delenv("SP_FOLDER_NAVIGATOR_THEME_OVERRIDE", raising=False)
    monkeypatch.setattr(theme.config, "load_effective_theme_preference", load_preference)
    with theme.theme_snapshot(refresh=True):
        original = theme.theme_value("markdown_editor.base.bg")
        preferred = "light-theme.json"
        assert theme.theme_value("markdown_editor.base.bg") == original
        assert calls == 1

    assert theme.theme_value("markdown_editor.base.bg") != original
    assert calls == 2


def test_regular_app_ignores_legacy_folder_navigator_theme_override(monkeypatch) -> None:
    monkeypatch.setenv("SP_THEME_OVERRIDE", "midnight-blue.json")
    monkeypatch.delenv("SP_FOLDER_NAVIGATOR_THEME_OVERRIDE", raising=False)
    monkeypatch.setattr(
        theme.config,
        "load_effective_theme_preference",
        lambda: "ember-rose.json",
    )
    resolved = []
    monkeypatch.setattr(
        theme,
        "_resolve_theme_path",
        lambda theme_name=None: resolved.append(theme_name) or theme.default_theme_path(),
    )

    theme.reload_theme()
    theme._load_theme()

    assert resolved == ["ember-rose.json"]


def test_homebase_user_info_refresh_is_non_blocking(main_window, monkeypatch, qapp) -> None:
    request_started = threading.Event()
    allow_response = threading.Event()
    applied: list[tuple[bool, bool]] = []

    class Response:
        status_code = 200

        @staticmethod
        def json() -> dict:
            return {"role": "admin", "can_write": True}

    def request(_method: str, _path: str, **_kwargs) -> Response:
        request_started.set()
        allow_response.wait(timeout=2.0)
        return Response()

    monkeypatch.setattr(main_window, "_is_homebase_mode_enabled", lambda: True)
    monkeypatch.setattr(main_window, "_homebase_request", request)
    monkeypatch.setattr(
        main_window,
        "_apply_homebase_user_permissions",
        lambda *, can_write, is_admin: applied.append((can_write, is_admin)),
    )

    started_at = time.perf_counter()
    main_window._refresh_homebase_user_info()
    elapsed = time.perf_counter() - started_at

    assert elapsed < 0.2
    assert request_started.wait(timeout=1.0)
    allow_response.set()
    deadline = time.monotonic() + 2.0
    while not applied and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)
    assert main_window._homebase_user_info_loaded is True
    assert applied == [(True, True)]
