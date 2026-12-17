"""Per-workspace operator notes: CRUD order, persistence, scoping, files, auth."""

from __future__ import annotations

import base64
from pathlib import Path

from fastapi.testclient import TestClient

from grove.core.config import GroveConfig
from grove.core.notes import NoteStore
from grove.core.store import JsonWorkspaceStore
from grove.daemon import build_app
from tests.daemon.conftest import daemon_test_config

_WS_A = "a" * 32
_WS_B = "b" * 32
_ID = "c" * 32


def _client(tmp_path: Path, cfg: GroveConfig | None = None) -> TestClient:
    """Build a test client backed by isolated state and notes files.

    Args:
        tmp_path: Temporary directory holding the test state and database files.
        cfg: Optional daemon config override; defaults to auth-disabled test config.

    Returns:
        FastAPI test client bound to the constructed daemon app.
    """
    app = build_app(
        cfg=cfg or daemon_test_config(),
        store=JsonWorkspaceStore(path=tmp_path / "state.json"),
        note_store=NoteStore(path=tmp_path / "notes.sqlite3"),
    )
    return TestClient(app)


def test_note_crud_order_and_edit_keeps_position(tmp_path: Path) -> None:
    """Create, list, edit, and delete preserve newest-created-first ordering."""
    with _client(tmp_path) as client:
        assert client.get(f"/notes/{_WS_A}").json() == []
        first_list = client.post(f"/notes/{_WS_A}", json={"body": "first"}).json()
        second_list = client.post(f"/notes/{_WS_A}", json={"body": "second"}).json()
        first_id = first_list[0]["id"]
        second_id = second_list[0]["id"]
        assert [n["body"] for n in second_list] == ["second", "first"]

        edited = client.put(f"/notes/{_WS_A}/{first_id}", json={"body": "first edited"}).json()
        assert [(n["id"], n["body"]) for n in edited] == [
            (second_id, "second"),
            (first_id, "first edited"),
        ]
        # An edit moves when the note last changed, never when it was written.
        assert edited[1]["created_at"] == first_list[0]["created_at"]
        assert edited[1]["updated_at"] > edited[1]["created_at"]

        remaining = client.delete(f"/notes/{_WS_A}/{second_id}").json()
        assert [n["id"] for n in remaining] == [first_id]
        # Deleting an already-removed note is idempotent.
        assert [n["id"] for n in client.delete(f"/notes/{_WS_A}/{second_id}").json()] == [first_id]


def test_notes_survive_restart_and_db_mode_is_private(tmp_path: Path) -> None:
    """Notes persist across app instances and the SQLite file has mode 0600."""
    with _client(tmp_path) as client:
        created = client.post(f"/notes/{_WS_A}", json={"body": "keep me"}).json()
        note_id = created[0]["id"]

    db_path = tmp_path / "notes.sqlite3"
    assert (db_path.stat().st_mode & 0o777) == 0o600

    with _client(tmp_path) as client:
        listed = client.get(f"/notes/{_WS_A}").json()
        assert [(n["id"], n["body"]) for n in listed] == [(note_id, "keep me")]


def test_edit_under_different_workspace_returns_not_found(tmp_path: Path) -> None:
    """A note id owned by one workspace is 404 note_not_found under another."""
    with _client(tmp_path) as client:
        note_id = client.post(f"/notes/{_WS_A}", json={"body": "mine"}).json()[0]["id"]
        response = client.put(f"/notes/{_WS_B}/{note_id}", json={"body": "hijack"})
        assert response.status_code == 404
        assert response.json()["detail"]["error"] == "note_not_found"
        assert client.get(f"/notes/{_WS_A}").json()[0]["body"] == "mine"


def test_file_upload_download_and_cascade_delete(tmp_path: Path) -> None:
    """Attached files round-trip bytes with safe headers and disappear with their note."""
    payload = b"\x89PNG\r\n\x1a\nhello note"
    encoded = base64.b64encode(payload).decode("ascii")
    with _client(tmp_path) as client:
        note_id = client.post(f"/notes/{_WS_A}", json={"body": "with file"}).json()[0]["id"]
        bad = client.post(
            f"/notes/{_WS_A}/{note_id}/files",
            json={"name": "bad.bin", "content_base64": "!!!not-base64!!!"},
        )
        assert bad.status_code == 422
        assert bad.json()["detail"]["error"] == "invalid_note_file"

        updated = client.post(
            f"/notes/{_WS_A}/{note_id}/files",
            json={"name": "clip.png", "content_base64": encoded},
        ).json()
        file_meta = updated[0]["files"][0]
        assert file_meta["name"] == "clip.png"
        assert file_meta["size"] == len(payload)

        file_id = file_meta["id"]
        download = client.get(f"/notes/{_WS_A}/{note_id}/files/{file_id}")
        assert download.status_code == 200
        assert download.content == payload
        assert download.headers["content-type"] == "application/octet-stream"
        assert download.headers["x-content-type-options"] == "nosniff"
        assert download.headers["cache-control"] == "no-store"
        assert "clip.png" in download.headers["content-disposition"]

        assert client.delete(f"/notes/{_WS_A}/{note_id}").json() == []
        after = client.get(f"/notes/{_WS_A}/{note_id}/files/{file_id}")
        assert after.status_code == 404
        assert after.json()["detail"]["error"] == "note_not_found"


def test_routes_require_auth(tmp_path: Path) -> None:
    """Every notes route rejects unauthenticated requests when auth is enabled."""
    with _client(tmp_path, cfg=GroveConfig()) as client:
        assert client.get(f"/notes/{_WS_A}").status_code == 401
        assert client.post(f"/notes/{_WS_A}", json={"body": "x"}).status_code == 401
        assert client.put(f"/notes/{_WS_A}/{_ID}", json={"body": "x"}).status_code == 401
        assert client.delete(f"/notes/{_WS_A}/{_ID}").status_code == 401
        assert (
            client.post(
                f"/notes/{_WS_A}/{_ID}/files",
                json={"name": "a.txt", "content_base64": "YQ=="},
            ).status_code
            == 401
        )
        assert client.get(f"/notes/{_WS_A}/{_ID}/files/{_ID}").status_code == 401
        assert client.delete(f"/notes/{_WS_A}/{_ID}/files/{_ID}").status_code == 401
