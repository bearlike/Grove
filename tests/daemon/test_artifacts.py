"""Artifact HTTP routes: attach, the content read and its headers, detach, error mapping.

The engine's validation is covered in ``tests/core/test_artifacts.py``; this
pins the wiring. The workspace is PAUSED so reconcile is trivial, and files
live under the repo root, which is always an allowed directory. "Outside" is
``/etc/hosts``: it exists on every CI host and is under neither the repo nor
the default ``/tmp`` root.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from grove.core.store import JsonWorkspaceStore
from grove.daemon import build_app
from tests.daemon.conftest import daemon_test_config
from tests.daemon.test_tickets import _state


@pytest.fixture
def daemon(tmp_state_dir: Path) -> Iterator[tuple[TestClient, Path]]:
    repo_root = tmp_state_dir / "repo-a"
    repo_root.mkdir()
    store = JsonWorkspaceStore()
    store.save(_state("ws1", str(repo_root)))
    with TestClient(build_app(cfg=daemon_test_config(), store=store)) as client:
        yield client, repo_root


def test_attach_read_and_detach_a_file(daemon: tuple[TestClient, Path]) -> None:
    client, repo_root = daemon
    page = repo_root / "report.html"
    page.write_text("<script>alert(1)</script>", encoding="utf-8")

    attached = client.post(
        "/workspaces/ws1/artifacts", json={"target": str(page), "title": "Report"}
    )
    assert attached.status_code == 200, attached.text
    (ref,) = attached.json()["artifact_refs"]
    assert (ref["kind"], ref["target"], ref["title"]) == ("file", str(page), "Report")

    content = client.get(f"/workspaces/ws1/artifacts/{ref['id']}/content")
    assert content.status_code == 200
    assert content.content == b"<script>alert(1)</script>"
    # An agent-written HTML file must download, never render on this origin.
    assert content.headers["content-type"] == "application/octet-stream"
    assert content.headers["x-content-type-options"] == "nosniff"
    assert "report.html" in content.headers["content-disposition"]

    detached = client.delete("/workspaces/ws1/artifacts", params={"ref": str(page)})
    assert detached.json()["artifact_refs"] == []
    gone = client.get(f"/workspaces/ws1/artifacts/{ref['id']}/content")
    assert gone.status_code == 404
    assert gone.json()["detail"]["error"] == "artifact_unavailable"


def test_an_unchanged_file_answers_304_and_delete_file_removes_it(
    daemon: tuple[TestClient, Path],
) -> None:
    client, repo_root = daemon
    plan = repo_root / "plan.md"
    plan.write_text("v1", encoding="utf-8")
    (ref,) = client.post("/workspaces/ws1/artifacts", json={"target": str(plan)}).json()[
        "artifact_refs"
    ]
    url = f"/workspaces/ws1/artifacts/{ref['id']}/content"

    (listed,) = client.get("/workspaces/ws1/artifacts").json()
    assert (listed["id"], listed["modified_at"] is not None) == (ref["id"], True)

    pin = f"/workspaces/ws1/artifacts/{ref['id']}/pin"
    assert client.put(pin).json()["artifact_pins"] == [ref["id"]]
    assert client.delete(pin).json()["artifact_pins"] == []
    assert client.put("/workspaces/ws1/artifacts/000000000000/pin").status_code == 404

    etag = client.get(url).headers["etag"]
    unchanged = client.get(url, headers={"If-None-Match": etag})
    assert (unchanged.status_code, unchanged.content) == (304, b"")

    plan.write_text("version two", encoding="utf-8")
    changed = client.get(url, headers={"If-None-Match": etag})
    assert (changed.status_code, changed.content) == (200, b"version two")
    assert changed.headers["etag"] != etag

    gone = client.delete(
        "/workspaces/ws1/artifacts", params={"ref": ref["id"], "delete_file": True}
    )
    assert gone.json()["artifact_refs"] == []
    assert not plan.exists()


def test_a_link_attaches_and_has_no_content(daemon: tuple[TestClient, Path]) -> None:
    client, _repo_root = daemon
    attached = client.post("/workspaces/ws1/artifacts", json={"target": "https://example.com/d"})
    (ref,) = attached.json()["artifact_refs"]
    assert ref["kind"] == "link"
    refused = client.get(f"/workspaces/ws1/artifacts/{ref['id']}/content")
    assert refused.status_code == 422


@pytest.mark.parametrize("target", ["/etc/hosts", "javascript://x", "missing.md"])
def test_a_refused_target_is_a_typed_422(daemon: tuple[TestClient, Path], target: str) -> None:
    client, _repo_root = daemon
    refused = client.post("/workspaces/ws1/artifacts", json={"target": target})
    assert refused.status_code == 422
    assert refused.json()["detail"]["error"] == "artifact_invalid"


def test_an_unknown_workspace_is_404(daemon: tuple[TestClient, Path]) -> None:
    client, _repo_root = daemon
    assert (
        client.post("/workspaces/nope/artifacts", json={"target": "https://e.com"}).status_code
        == 404
    )


def test_a_message_attachment_reads_back_by_id_and_never_by_path(
    daemon: tuple[TestClient, Path],
) -> None:
    """The transcript opens a sent file through this route. The id is the only
    address, a symlink planted under the root is refused, and the bytes always
    download rather than render."""
    client, _repo_root = daemon
    root = Path(JsonWorkspaceStore().get("ws1").worktree_path) / ".grove" / "attachments"
    (root / "0123456789ab").mkdir(parents=True)
    (root / "0123456789ab" / "shot.svg").write_bytes(b"<svg onload=alert(1)/>")

    content = client.get("/workspaces/ws1/attachments/0123456789ab/content")
    assert content.status_code == 200
    assert content.content == b"<svg onload=alert(1)/>"
    assert content.headers["content-type"] == "application/octet-stream"
    assert content.headers["x-content-type-options"] == "nosniff"
    assert "shot.svg" in content.headers["content-disposition"]

    (root / "ba9876543210").mkdir()
    (root / "ba9876543210" / "hosts").symlink_to("/etc/hosts")
    for ref in ("ba9876543210", "ffffffffffff", "..%2F..%2Fetc"):
        refused = client.get(f"/workspaces/ws1/attachments/{ref}/content")
        assert refused.status_code == 404, ref
