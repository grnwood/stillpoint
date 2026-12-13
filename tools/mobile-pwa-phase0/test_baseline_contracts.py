"""Read-only characterization of current desktop/parser and local test API.
These tests intentionally document legacy gaps, not the required future behavior.
Replace the gap assertions with desired behavior when the production contracts change.
"""
import hashlib
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from sp.app import indexer
from sp.app.capture_triage import capture_header, parse_triage_items
from sp.app.task_mutations import rewrite_task_line
from sp.app.ui.path_utils import colon_to_path
from sp.server.adapters.files import ensure_journal_date
from sp.server.homebase_api import register_homebase_routes
from datetime import date


def test_baseline_stale_publishers_both_accepted(tmp_path):
    app = FastAPI()
    register_homebase_routes(app, ensure_vaults_root=lambda: tmp_path,
                             admin_dependency=lambda: {"username": "admin"})
    with TestClient(app) as client:
        created = client.post("/v1/homebase/bootstrap/create",
                              json={"username": "phase0", "password": "synthetic-test-password",
                                    "vault_name": "Fixture"})
        assert created.status_code == 200
        vault = created.json()["vault_id"]
        auth = {"Authorization": "Bearer " + created.json()["access_token"]}
        base = f"/v1/homebase/{vault}"
        heads = []
        for device in ("base", "desktop", "mobile"):
            payload = json.dumps({"schema_version": 1, "vault_id": vault,
                                  "device_id": device, "entries": {}}, sort_keys=True).encode()
            oid = hashlib.sha256(payload).hexdigest()
            assert client.put(f"{base}/manifests/{oid}", headers=auth, content=payload).status_code == 200
            heads.append(oid)
        assert client.put(f"{base}/latest", headers=auth, json={"checkpoint_id": heads[0]}).status_code == 200
        # Two independent actors observe the same head; the second publishes stale base.
        desktop_base = client.get(f"{base}/latest", headers=auth).json()["checkpoint_id"]
        mobile_base = client.get(f"{base}/latest", headers=auth).json()["checkpoint_id"]
        assert desktop_base == mobile_base == heads[0]
        for head, previous in [(heads[1], desktop_base), (heads[2], mobile_base)]:
            response = client.put(f"{base}/latest", headers=auth,
                                  json={"checkpoint_id": head, "expected_previous_checkpoint_id": previous})
            assert response.status_code == 200  # Known gap: stale write should be rejected in Phase 2.
        assert client.get(f"{base}/latest", headers=auth).json()["checkpoint_id"] == heads[2]


def test_baseline_identity_changes_and_marker_is_not_recognized():
    page = "/Fixture/Fixture.md"
    original = "- [ ] Repair tile !! @home <2026-12-19"
    first = indexer.extract_tasks(page, original)[0]
    shifted = indexer.extract_tasks(page, "\n" + original)[0]
    moved = indexer.extract_tasks("/Other/Other.md", original)[0]
    assert len({first["id"], shifted["id"], moved["id"]}) == 3
    marker = "<!-- sp:task:550e8400-e29b-41d4-a716-446655440000 -->"
    marked = indexer.extract_tasks(page, original + " " + marker)[0]
    assert marked["id"] == first["id"]
    assert "sp:task:550e8400" in marked["text"]  # Known display/parser gap.
    assert marker not in rewrite_task_line(original + " " + marker, text="Repair floor")  # Known mutation gap.


def test_markdown_hierarchy_and_capture_and_paths(tmp_path):
    tasks = indexer.extract_tasks("/Home/Home.md",
                                 "☐ Repair !! @home <2026-12-19\n\t- [ ] Buy tile\n\t- [x] Inspect")
    parent, child, completed = tasks
    assert parent["priority"] == child["priority"] == 2
    assert child["due"] == parent["due"] == "2026-12-19"
    assert child["tags"] == parent["tags"] == ["home"]
    assert child["parent"] == parent["id"] and child["actionable"] and not parent["actionable"]
    assert completed["status"] == "done"
    journal, created = ensure_journal_date(tmp_path, date(2026, 12, 13))
    assert created and journal.relative_to(tmp_path).as_posix() == "Journal/2026/12/13/13.md"
    header = capture_header("10:42 am", capture_id="fixture-1", inbox=True)
    items = parse_triage_items("# Day\n\n## QuickCaptures\n" + header + "\n  An idea\n", "/" + journal.relative_to(tmp_path).as_posix())
    assert len(items) == 1 and items[0].id == "fixture-1"
    assert colon_to_path(":Home:Kitchen") == "/Home/Kitchen/Kitchen.md"
