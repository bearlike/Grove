"""Forking a conversation: a new workspace launched from a copy of another session.

Pins the launch each provider receives (Claude's `--resume <src> --fork-session`
beside the minted `--session-id`, Codex's `fork <src>`), the refusals that run
before any side effect, and `WorkspaceManager.fork`'s choice of source session.

A fork onto an agent of another kind is a migration: the new session is seeded
from the source's message spine between the id mint and the launch.
"""

from __future__ import annotations

import json
from dataclasses import replace
from itertools import pairwise
from pathlib import Path

import pytest
from pydantic import ValidationError

from grove.core.agents.claude_code import _ClaudeHome
from grove.core.agents.model import SessionSeed
from grove.core.agents.native_codex import CodexNativeOwner
from grove.core.agents.opencode import OpencodeAdapter
from grove.core.config import GroveConfig
from grove.core.contracts.requests import CreateWorkspaceRequest
from grove.core.errors import AgentSessionNotFound, ResumeNotSupported, SessionSeedError
from grove.core.manager import WorkspaceManager
from grove.core.native_worker import NativeWorker, NativeWorkerConfig
from grove.core.runtime import RuntimeDecision
from grove.core.store import JsonWorkspaceStore
from grove.core.workspace import Runtime, WorkspaceStatus
from tests.conftest import FakeTmux

pytestmark = pytest.mark.usefixtures("native_roster")

SOURCE = "11111111-2222-3333-4444-555555555555"


@pytest.fixture
def homes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """Point Claude and Codex at empty config roots under the test's tmpdir."""
    claude, codex = tmp_path / "claude", tmp_path / "codex"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude))
    monkeypatch.setenv("CODEX_HOME", str(codex))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    return claude, codex


@pytest.fixture
def manager(tmp_repo: Path, fake_tmux: FakeTmux, tmp_path: Path) -> WorkspaceManager:
    del fake_tmux
    cfg = GroveConfig.model_validate(
        {
            "worktree": {"root_template": str(tmp_path / "trees"), "branch_prefix": "test/"},
            "tmux": {"session_prefix": "test-"},
            "hooks": {"enabled": False},
            "brief": {"enabled": False},
        }
    )
    return WorkspaceManager(
        repo_root=tmp_repo, cfg=cfg, store=JsonWorkspaceStore(path=tmp_path / "state.json")
    )


class _Explorer:
    """A session explorer that resolves every ref to one session of ``kind``."""

    def __init__(self, kind: str) -> None:
        self.kind = kind

    def resolve(self, ref: str) -> object:
        summary = type("Summary", (), {"adapter_kind": self.kind, "session_id": ref})()
        return type("Listing", (), {"summary": summary})()


def _claude_transcript(home: Path, cwd: Path | str, session_id: str) -> None:
    folder = home / "projects" / _ClaudeHome.encode_cwd(Path(cwd))
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{session_id}.jsonl").write_text(
        f'{{"type":"user","cwd":"{cwd}"}}\n', encoding="utf-8"
    )


def _codex_rollout(home: Path, cwd: Path, session_id: str) -> None:
    folder = home / "sessions" / "2026" / "04" / "28"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"rollout-2026-04-28T13-43-44-{session_id}.jsonl").write_text(
        '{"timestamp":"2026-04-28T20:00:00.000Z","type":"session_meta",'
        '"payload":{"id":"' + session_id + '","cwd":"' + str(cwd) + '"}}\n',
        encoding="utf-8",
    )


def _launch(fake: FakeTmux, session: str) -> list[str]:
    """The last argv Grove appended for ``session``."""
    for name, decoration in reversed(fake.launch_decorations):
        if name == session:
            return decoration
    raise AssertionError(f"no launch recorded for {session}")


def _worker_command(fake: FakeTmux, session: str) -> list[str]:
    """The provider argv a native launch wrote into its worker config."""
    config = json.loads(Path(_launch(fake, session)[1]).read_text(encoding="utf-8"))
    return list(config["command"])


def test_a_fork_needs_a_session_to_copy() -> None:
    with pytest.raises(ValidationError, match="fork_session requires resume_session_id"):
        CreateWorkspaceRequest(fork_session=True)


def test_a_native_claude_fork_mints_its_own_id_and_copies_the_source(
    manager: WorkspaceManager, fake_tmux: FakeTmux, homes: tuple[Path, Path]
) -> None:
    """Native create refuses a plain resume; a fork is a new session, so it launches."""
    _claude_transcript(homes[0], manager.repo_root, SOURCE)
    state = manager.create(
        CreateWorkspaceRequest(
            agent_name="claude", title="fork", resume_session_id=SOURCE, fork_session=True
        )
    )
    assert state.native is True
    assert state.agent_session_id not in (None, SOURCE)
    assert _worker_command(fake_tmux, state.tmux_session)[-5:] == [
        "--session-id",
        state.agent_session_id,
        "--resume",
        SOURCE,
        "--fork-session",
    ]
    config = json.loads(Path(_launch(fake_tmux, state.tmux_session)[1]).read_text())
    # Booted like a fresh session, so the copy is written straight away.
    assert config["resume"] is False


def test_a_terminal_claude_fork_carries_both_ids(
    manager: WorkspaceManager, fake_tmux: FakeTmux, homes: tuple[Path, Path]
) -> None:
    _claude_transcript(homes[0], manager.repo_root, SOURCE)
    state = manager.create(
        CreateWorkspaceRequest(
            agent_name="claude",
            title="fork",
            native=False,
            resume_session_id=SOURCE,
            fork_session=True,
        )
    )
    assert _launch(fake_tmux, state.tmux_session) == [
        "--session-id",
        state.agent_session_id,
        "--resume",
        SOURCE,
        "--fork-session",
    ]


@pytest.mark.parametrize("native", [True, False])
def test_a_codex_fork_rides_the_fork_subcommand(
    manager: WorkspaceManager, fake_tmux: FakeTmux, homes: tuple[Path, Path], native: bool
) -> None:
    """Codex mints the new thread, so Grove pins nothing and discovers it later."""
    _codex_rollout(homes[1], manager.repo_root, SOURCE)
    state = manager.create(
        CreateWorkspaceRequest(
            agent_name="codex",
            title="fork",
            native=native,
            resume_session_id=SOURCE,
            fork_session=True,
        )
    )
    assert state.agent_session_id is None
    if native:
        command = _worker_command(fake_tmux, state.tmux_session)
        assert ("fork", SOURCE) in list(pairwise(command))
    else:
        assert _launch(fake_tmux, state.tmux_session) == ["fork", SOURCE]


def test_a_terminal_opencode_fork_is_refused_before_any_side_effect(
    manager: WorkspaceManager,
    fake_tmux: FakeTmux,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenCode's TUI has no fork flag, so only an owned session can fork."""
    # Resolution is not under test: every ref resolves to an opencode session.
    monkeypatch.setattr(manager, "_session_explorer", lambda: _Explorer("opencode"))
    before = set(fake_tmux.sessions)
    with pytest.raises(ResumeNotSupported, match="not implemented for 'opencode'"):
        manager.create(
            CreateWorkspaceRequest(
                agent_name="opencode",
                title="fork",
                native=False,
                resume_session_id=SOURCE,
                fork_session=True,
            )
        )
    assert set(fake_tmux.sessions) == before


def test_a_native_opencode_fork_hands_the_source_to_the_owner(
    manager: WorkspaceManager, fake_tmux: FakeTmux, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner forks over the API and moves the copy; OpenCode mints its id."""
    monkeypatch.setattr(manager, "_session_explorer", lambda: _Explorer("opencode"))
    state = manager.create(
        CreateWorkspaceRequest(
            agent_name="opencode",
            title="fork",
            native=True,
            resume_session_id=SOURCE,
            fork_session=True,
        )
    )
    assert state.agent_session_id is None
    assert ("--fork", SOURCE) in list(pairwise(_worker_command(fake_tmux, state.tmux_session)))


def test_the_codex_worker_turns_the_fork_subcommand_into_the_owners_source() -> None:
    """The app server takes no `fork` argv; the owner forks over JSON-RPC instead."""
    worker = NativeWorker(
        NativeWorkerConfig(
            workspace_id="a" * 32, provider="codex", command=["codex", "fork", SOURCE, "-m", "x"]
        )
    )
    owner = worker.transport()
    assert isinstance(owner, CodexNativeOwner)
    assert owner.fork_from == SOURCE
    assert owner.command[:3] == ("codex", "-m", "x")


def test_fork_copies_the_source_session_into_its_own_worktree(
    manager: WorkspaceManager, fake_tmux: FakeTmux, homes: tuple[Path, Path]
) -> None:
    source = manager.create(CreateWorkspaceRequest(agent_name="claude", title="origin"))
    assert source.agent_session_id is not None
    _claude_transcript(homes[0], source.agent_cwd, source.agent_session_id)

    forked = manager.fork(source.id)

    assert forked.id != source.id
    assert forked.worktree_path != source.worktree_path
    assert forked.base_branch == source.branch
    assert forked.title == "origin (fork)"
    assert forked.native is True
    assert _worker_command(fake_tmux, forked.tmux_session)[-3:] == [
        "--resume",
        source.agent_session_id,
        "--fork-session",
    ]
    # The source is only read.
    kept = manager.store.get(source.id)
    assert kept.agent_session_id == source.agent_session_id
    assert kept.status is WorkspaceStatus.RUNNING


def test_fork_finds_a_session_whose_transcript_stayed_under_a_removed_worktree(
    manager: WorkspaceManager, fake_tmux: FakeTmux, homes: tuple[Path, Path]
) -> None:
    """Claude keeps a resumed session's file in the folder of the worktree it began in.

    Measured on a real host: the workspace ran in one worktree while its
    transcript sat under another that had since been removed, so no directory
    the project scans held it and the fork answered "no session matches".
    """
    source = manager.create(CreateWorkspaceRequest(agent_name="claude", title="origin"))
    assert source.agent_session_id is not None
    _claude_conversation(homes[0], "/repos/gone/.worktrees/first", source.agent_session_id)

    forked = manager.fork(source.id)

    assert _worker_command(fake_tmux, forked.tmux_session)[-3:] == [
        "--resume",
        source.agent_session_id,
        "--fork-session",
    ]


def test_fork_refuses_a_workspace_with_no_session(manager: WorkspaceManager) -> None:
    source = manager.create(CreateWorkspaceRequest(agent_name="shell", title="plain"))
    with pytest.raises(AgentSessionNotFound, match="no agent session to fork"):
        manager.fork(source.id)


def test_fork_refuses_a_workspace_off_this_host(manager: WorkspaceManager) -> None:
    source = manager.create(CreateWorkspaceRequest(agent_name="claude", title="origin"))
    manager.store.save(replace(source, runtime=Runtime.CONTAINER))
    with pytest.raises(ResumeNotSupported, match="only a host workspace"):
        manager.fork(source.id)


# ── a fork onto another kind of agent ────────────────────────────────────────


def _claude_conversation(home: Path, cwd: Path | str, session_id: str) -> None:
    """A Claude transcript holding one prompt and one reply."""
    folder = home / "projects" / _ClaudeHome.encode_cwd(Path(cwd))
    folder.mkdir(parents=True, exist_ok=True)
    common = {"sessionId": session_id, "cwd": str(cwd), "timestamp": "2026-04-28T20:00:00.000Z"}
    records = [
        {
            **common,
            "type": "user",
            "uuid": "u1",
            "parentUuid": None,
            "message": {"role": "user", "content": "Remember PELICAN."},
        },
        {
            **common,
            "type": "assistant",
            "uuid": "a1",
            "parentUuid": "u1",
            "requestId": "r1",
            "message": {
                "id": "msg_1",
                "role": "assistant",
                "model": "claude-sonnet",
                "content": [{"type": "text", "text": "Noted."}],
            },
        },
    ]
    (folder / f"{session_id}.jsonl").write_text(
        "".join(json.dumps(record) + "\n" for record in records), encoding="utf-8"
    )


class _Seeding:
    """Stands in for OpenCode's import: records each seed and what existed then."""

    def __init__(self, fake_tmux: FakeTmux, *, error: SessionSeedError | None = None) -> None:
        self.fake_tmux = fake_tmux
        self.error = error
        self.calls: list[tuple[SessionSeed, str, set[str]]] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        recorder = self

        def seed_session(_adapter: OpencodeAdapter, seed: SessionSeed, *, command: str) -> None:
            recorder.calls.append((seed, command, set(recorder.fake_tmux.sessions)))
            if recorder.error is not None:
                raise recorder.error

        monkeypatch.setattr(OpencodeAdapter, "seed_session", seed_session)


class _Decided:
    """A runtime resolver that answers every create with one decision."""

    def __init__(self, decision: RuntimeDecision) -> None:
        self.decision = decision

    def resolve(self, **_request: object) -> RuntimeDecision:
        return self.decision


def test_a_fork_onto_another_kind_seeds_the_new_session_before_it_launches(
    manager: WorkspaceManager,
    fake_tmux: FakeTmux,
    homes: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = manager.create(CreateWorkspaceRequest(agent_name="claude", title="origin"))
    assert source.agent_session_id is not None
    _claude_conversation(homes[0], source.agent_cwd, source.agent_session_id)
    seeding = _Seeding(fake_tmux)
    seeding.install(monkeypatch)

    moved = manager.fork(source.id, agent_name="opencode")

    ((seed, command, live_at_seed),) = seeding.calls
    assert moved.agent_name == "opencode"
    assert moved.title == "origin (fork)"
    assert seed.session_id == moved.agent_session_id
    assert seed.session_id.startswith("ses_")
    assert seed.cwd == Path(moved.agent_cwd)
    assert seed.source_kind == "claude_code"
    # The session is named after the workspace, so it can be found in OpenCode.
    assert seed.title == "origin (fork)"
    assert [message.text() for message in seed.messages] == ["Remember PELICAN.", "Noted."]
    assert command == "opencode"
    # The session exists in OpenCode before anything is launched into it.
    assert moved.tmux_session not in live_at_seed
    launched = _worker_command(fake_tmux, moved.tmux_session)
    assert ("--session", seed.session_id) in list(pairwise(launched))
    assert "--fork" not in launched
    # The source is only read.
    assert manager.store.get(source.id).agent_session_id == source.agent_session_id


def test_a_move_into_a_tool_with_no_way_in_is_refused_before_any_side_effect(
    manager: WorkspaceManager, fake_tmux: FakeTmux, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only an adapter that can be seeded takes another kind's conversation."""
    monkeypatch.setattr(manager, "_session_explorer", lambda: _Explorer("opencode"))
    before = set(fake_tmux.sessions)
    with pytest.raises(ResumeNotSupported, match="moving a opencode conversation into a 'claude"):
        manager.create(
            CreateWorkspaceRequest(
                agent_name="claude", title="move", resume_session_id=SOURCE, fork_session=True
            )
        )
    assert set(fake_tmux.sessions) == before


def test_a_move_is_refused_off_this_host_before_any_side_effect(
    manager: WorkspaceManager, fake_tmux: FakeTmux, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The seed is written to this host's store, which a container does not read."""
    monkeypatch.setattr(manager, "_session_explorer", lambda: _Explorer("claude_code"))
    decided = _Decided(RuntimeDecision(runtime=Runtime.CONTAINER))
    monkeypatch.setattr(manager, "_resolver", lambda: decided)
    seeding = _Seeding(fake_tmux)
    seeding.install(monkeypatch)
    before = set(fake_tmux.sessions)
    with pytest.raises(ResumeNotSupported, match="only be moved into a host workspace"):
        manager.create(
            CreateWorkspaceRequest(
                agent_name="opencode", title="move", resume_session_id=SOURCE, fork_session=True
            )
        )
    assert seeding.calls == []
    assert set(fake_tmux.sessions) == before


def test_a_failed_seed_leaves_no_workspace_behind(
    manager: WorkspaceManager,
    fake_tmux: FakeTmux,
    homes: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = manager.create(CreateWorkspaceRequest(agent_name="claude", title="origin"))
    assert source.agent_session_id is not None
    _claude_conversation(homes[0], source.agent_cwd, source.agent_session_id)
    _Seeding(fake_tmux, error=SessionSeedError("OpenCode kept 2 of the 4 messages")).install(
        monkeypatch
    )
    before = set(fake_tmux.sessions)

    with pytest.raises(SessionSeedError, match="kept 2 of the 4"):
        manager.fork(source.id, agent_name="opencode")

    assert [state.id for state in manager.list()] == [source.id]
    assert set(fake_tmux.sessions) == before


def test_a_source_with_no_conversation_is_not_moved(
    manager: WorkspaceManager,
    fake_tmux: FakeTmux,
    homes: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = manager.create(CreateWorkspaceRequest(agent_name="claude", title="origin"))
    assert source.agent_session_id is not None
    _claude_transcript(homes[0], source.agent_cwd, source.agent_session_id)
    seeding = _Seeding(fake_tmux)
    seeding.install(monkeypatch)

    with pytest.raises(SessionSeedError, match="no conversation that can be moved"):
        manager.fork(source.id, agent_name="opencode")

    assert seeding.calls == []
    assert [state.id for state in manager.list()] == [source.id]
