"""Optional instrumentation must never block local vault requests."""
from fastapi.testclient import TestClient
from opentelemetry import _logs

from sp.app import config
from sp.server import api


def test_vault_startup_does_not_depend_on_otel_logger_signature(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "GLOBAL_CONFIG", tmp_path / "preferences.json")
    monkeypatch.setattr(api, "AUTH_ENABLED", False)
    monkeypatch.setattr(api, "SERVER_ADMIN_PASSWORD", "test-admin")
    monkeypatch.setattr(api, "_VAULTS_ROOT", str(tmp_path / "managed-vaults"))
    monkeypatch.setattr(api, "_start_reindex_job", lambda *args, **kwargs: "test-index")
    # Reproduce the global provider and incompatible logger factory seen in the
    # frozen Windows build, even if the host has no telemetry provider enabled.
    monkeypatch.setattr(_logs, "get_logger_provider", lambda: object())

    def incompatible_get_logger(name, *, version=None, **kwargs):
        raise AssertionError("Optional telemetry must not run for StillPoint API requests")

    monkeypatch.setattr(_logs, "get_logger", incompatible_get_logger)
    vault = tmp_path / "Fresh Vault"
    page = vault / "Home" / "Home.md"
    page.parent.mkdir(parents=True)
    page.write_text("# Home\n\nReady to edit.\n", encoding="utf-8")
    try:
        with TestClient(api.app, raise_server_exceptions=True) as client:
            selected = client.post("/api/vault/select", json={"path": str(vault)})
            assert selected.status_code == 200, selected.text
            loaded = client.post("/api/file/read", json={"path": "/Home/Home.md"})
            assert loaded.status_code == 200, loaded.text
            assert "Ready to edit." in loaded.json()["content"]
    finally:
        config.set_active_vault(None)
