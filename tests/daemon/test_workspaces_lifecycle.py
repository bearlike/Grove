"""GET /workspaces/{id}, POST pause/resume/respawn/fork/kill."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from grove.core.agents.claude_code import _ClaudeHome
from grove.core.agents.model import SessionSeed
from grove.core.agents.opencode import OpencodeAdapter
from grove.core.errors import SessionSeedError
from grove.core.store import JsonWorkspaceStore
from grove.daemon import build_app
from tests.conftest import FakeTmux
from tests.daemon.conftest import daemon_test_config


@pytest.fixture
def daemon(
    tmp_state_dir: Path,
    tmp_repo: Path,
    fake_tmux: FakeTmux,
) -> Iterator[TestClient]:
    store = JsonWorkspaceStore()
    app = build_app(cfg=daemon_test_config(), store=store)
    with TestClient(app) as client:
        yield client


@pytest.fixture
def created_ws(daemon: TestClient, tmp_repo: Path) -> str:
    body = daemon.post(
        "/workspaces",
        json={
            "agent_name": "claude",
            "title": "lifecycle test",
            "repo_root": str(tmp_repo),
            "branch_plan": {"kind": "auto"},
        },
    ).json()
    return body["id"]


def test_get_returns_state_view(daemon: TestClient, created_ws: str) -> None:
    resp = daemon.get(f"/workspaces/{created_ws}")
    assert resp.status_code == 200
    assert resp.json()["id"] == created_ws


def test_get_unknown_returns_404(daemon: TestClient) -> None:
    resp = daemon.get("/workspaces/does-not-exist")
    assert resp.status_code == 404
    assert resp.json()["detail"]["error"] == "workspace_not_found"


def test_pause(daemon: TestClient, created_ws: str) -> None:
    resp = daemon.post(f"/workspaces/{created_ws}/pause", json={"force": False})
    assert resp.status_code == 200
    assert resp.json()["status"] == "paused"


def test_resume_after_pause(daemon: TestClient, created_ws: str) -> None:
    daemon.post(f"/workspaces/{created_ws}/pause", json={"force": False})
    resp = daemon.post(f"/workspaces/{created_ws}/resume")
    assert resp.status_code == 200
    assert resp.json()["status"] in {"running", "active", "idle"}


def test_kill_returns_204(daemon: TestClient, created_ws: str) -> None:
    resp = daemon.post(f"/workspaces/{created_ws}/kill", json={"delete_branch": True})
    assert resp.status_code == 204
    assert resp.content == b""


def test_kill_then_get_returns_404(daemon: TestClient, created_ws: str) -> None:
    daemon.post(f"/workspaces/{created_ws}/kill", json={})
    resp = daemon.get(f"/workspaces/{created_ws}")
    assert resp.status_code == 404


def test_respawn_offline_workspace(
    daemon: TestClient, created_ws: str, fake_tmux: FakeTmux
) -> None:
    # Simulate the tmux session vanishing externally.
    fake_tmux.sessions.clear()
    # Force-list so the reconciler promotes the persisted RUNNING intent to
    # OFFLINE — which is the only state from which respawn() is permitted.
    daemon.get("/workspaces")
    resp = daemon.post(f"/workspaces/{created_ws}/respawn")
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] in {"running", "active", "idle"}


def test_fork_returns_the_new_workspace(
    daemon: TestClient, created_ws: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "claude"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    source = JsonWorkspaceStore().get(created_ws)
    assert source.agent_session_id is not None
    folder = home / "projects" / _ClaudeHome.encode_cwd(source.agent_cwd)
    folder.mkdir(parents=True)
    (folder / f"{source.agent_session_id}.jsonl").write_text(
        f'{{"type":"user","cwd":"{source.agent_cwd}"}}\n', encoding="utf-8"
    )

    resp = daemon.post(f"/workspaces/{created_ws}/fork")

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["id"] != created_ws
    assert body["title"] == "lifecycle test (fork)"


def _claude_reply(home: Path, cwd: Path | str, session_id: str) -> None:
    """A Claude transcript holding one prompt, which is a conversation to move."""
    folder = home / "projects" / _ClaudeHome.encode_cwd(Path(cwd))
    folder.mkdir(parents=True)
    record = {
        "type": "user",
        "uuid": "u1",
        "parentUuid": None,
        "sessionId": session_id,
        "cwd": str(cwd),
        "timestamp": "2026-04-28T20:00:00.000Z",
        "message": {"role": "user", "content": "Remember PELICAN."},
    }
    (folder / f"{session_id}.jsonl").write_text(json.dumps(record) + "\n", encoding="utf-8")


def test_fork_onto_another_agent_moves_the_conversation(
    daemon: TestClient, created_ws: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "claude"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    source = JsonWorkspaceStore().get(created_ws)
    assert source.agent_session_id is not None
    _claude_reply(home, source.agent_cwd, source.agent_session_id)
    seeds: list[SessionSeed] = []
    monkeypatch.setattr(
        OpencodeAdapter, "seed_session", lambda _self, seed, *, command: seeds.append(seed)
    )

    resp = daemon.post(f"/workspaces/{created_ws}/fork", json={"agent_name": "opencode"})

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["agent_name"] == "opencode"
    moved = JsonWorkspaceStore().get(body["id"])
    assert [seed.session_id for seed in seeds] == [moved.agent_session_id]
    assert seeds[0].source_kind == "claude_code"


def test_a_move_the_target_tool_refuses_is_502(
    daemon: TestClient, created_ws: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "claude"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    source = JsonWorkspaceStore().get(created_ws)
    assert source.agent_session_id is not None
    _claude_reply(home, source.agent_cwd, source.agent_session_id)

    def refuse(_self: OpencodeAdapter, seed: SessionSeed, *, command: str) -> None:
        raise SessionSeedError("OpenCode did not import the conversation: Bad Request")

    monkeypatch.setattr(OpencodeAdapter, "seed_session", refuse)

    resp = daemon.post(f"/workspaces/{created_ws}/fork", json={"agent_name": "opencode"})

    assert resp.status_code == 502
    assert "session_seed_failed" in resp.text
    assert len(daemon.get("/workspaces").json()) == 1


def test_fork_of_a_sessionless_workspace_is_404(daemon: TestClient, tmp_repo: Path) -> None:
    shell = daemon.post(
        "/workspaces",
        json={"agent_name": "shell", "title": "plain", "repo_root": str(tmp_repo)},
    ).json()["id"]
    resp = daemon.post(f"/workspaces/{shell}/fork")
    assert resp.status_code == 404
    assert "no agent session to fork" in resp.text
