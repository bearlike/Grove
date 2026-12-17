"""A workspace on a federation node, reached from the hub's command line.

The CLI runs the engine in process against this host's store. These pin the
other half: a ref no local record matches is looked up among the hub's nodes,
and the verb is sent to the hub daemon instead of run here. The daemon is the
I/O boundary, so it is the one thing faked.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from grove.core import GroveError
from grove.core.config import FederationConfig
from grove.core.contracts.activity import DashboardSnapshotView
from grove.core.contracts.phase import PhaseView
from grove.core.contracts.views import WorkspacePeekView, WorkspaceStateView
from grove.core.manager import WorkspaceManager
from grove.tui import cli_hub, cli_workspace
from grove.tui.cli import app
from grove.tui.cli_hub import NodeWorkspaces
from tests.conftest import FakeTmux

NODE = "edge-1"
WS = "feedbeef" + "0" * 24
NOW = "2026-12-03T00:00:00Z"
STATE = {
    "id": WS,
    "title": "on the node",
    "repo_root": "/node/repo",
    "branch": "grove/x",
    "base_branch": "main",
    "worktree_path": "/node/repo/.worktrees/x",
    "tmux_session": "grove-x",
    "agent_name": "claude",
    "status": "running",
    "created_at": NOW,
    "updated_at": NOW,
}
ROW = {
    "state": STATE,
    "sessions": [],
    "base_ahead": 2,
    "base_behind": 0,
    "diff_added": 5,
    "diff_removed": 1,
    "dirty_files": 0,
    "pane_target": None,
    "needs_attention": True,
    "recent_commits": [],
    "observed_at": NOW,
    "node": NODE,
}
FLEET = DashboardSnapshotView.model_validate(
    {
        "projects": [
            {
                "repo_root": "/node/repo",
                "repo_name": "repo",
                "cwd": "/node/repo",
                "workspaces": [ROW],
                "node": NODE,
            }
        ],
        "generated_at": NOW,
        "total_workspaces": 1,
        "needs_attention": 1,
    }
)
VIEW = WorkspaceStateView.model_validate(STATE)
PEEK = WorkspacePeekView.model_validate(
    {
        **{key: ROW[key] for key in ROW if key.startswith(("base_", "diff_", "dirty"))},
        "state": STATE,
        "recent_commits": [],
        "agent_snapshot": None,
        "snapshot_taken_at": None,
    }
)
PHASE = PhaseView.model_validate({"phase": "verify", "updated_at": NOW, "index": 3})


class _Daemon:
    """The hub daemon: lists one node workspace and records every verb sent to it."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self.answers: dict[str, Any] = {
            "get_activity": FLEET,
            "create_workspace": VIEW,
            "update_workspace": VIEW,
            "get_phase": None,
            "peek": PEEK,
            "set_phase": PHASE,
            "workspace_activity": FLEET.projects[0].workspaces[0],
        }

    def __getattr__(self, name: str) -> Any:
        async def call(*args: Any, **kwargs: Any) -> Any:
            self.calls.append((name, args, kwargs))
            return self.answers.get(name)

        return call

    def sent(self, name: str) -> list[tuple[tuple[Any, ...], dict[str, Any]]]:
        return [(args, kwargs) for verb, args, kwargs in self.calls if verb == name]


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


@pytest.fixture
def hub(
    monkeypatch: pytest.MonkeyPatch, tmp_state_dir: Path, tmp_repo: Path, fake_tmux: FakeTmux
) -> _Daemon:
    """This host as a hub that runs its own workspaces, with one node behind it."""
    del tmp_state_dir, fake_tmux
    monkeypatch.chdir(tmp_repo)
    daemon = _Daemon()
    federation = FederationConfig.model_validate(
        {"enabled": True, "node": {"role": "hub", "name": "hub", "runs_workspaces": True}}
    )
    monkeypatch.setattr(NodeWorkspaces, "federation", staticmethod(lambda: federation))
    monkeypatch.setattr(cli_hub, "daemon_request", lambda op: asyncio.run(op(daemon)))
    return daemon


@pytest.mark.parametrize(
    ("argv", "verb", "args", "kwargs"),
    [
        (["message", WS[:8], "hi"], "send_message", (WS, "hi"), {}),
        (["pause", WS[:8], "--force"], "pause", (WS,), {"force": True}),
        (["resume", WS[:8]], "resume", (WS,), {}),
        (["kill", WS[:8], "-y", "--keep-branch"], "kill", (WS,), {"delete_branch": False}),
        (["phase", WS[:8], "verify"], "set_phase", (WS, "verify", None), {}),
        (["tickets", "attach", "#7", "-w", WS[:8]], "attach_ticket_by_ref", (WS, "#7"), {}),
        (["control", "run", "compact", "-w", WS[:8]], "invoke_control", (WS, "compact"), {}),
        (["sessions", "remap", WS[:8], "cafe"], "remap_session", (WS, "cafe"), {}),
    ],
)
def test_a_verb_naming_a_node_workspace_is_sent_to_the_hub_daemon(
    runner: CliRunner,
    hub: _Daemon,
    argv: list[str],
    verb: str,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> None:
    if verb in {"pause", "resume", "attach_ticket_by_ref", "remap_session"}:
        hub.answers[verb] = VIEW
    result = runner.invoke(app, argv)
    assert result.exit_code == 0, result.output
    ((sent_args, sent_kwargs),) = hub.sent(verb)
    assert sent_args == args
    assert {key: sent_kwargs[key] for key in kwargs} == kwargs


def test_show_and_edit_read_a_node_workspace_through_the_hub(
    runner: CliRunner, hub: _Daemon
) -> None:
    shown = runner.invoke(app, ["show", WS[:8]])
    assert shown.exit_code == 0, shown.output
    assert "on the node" in shown.output
    assert "ahead 2" in shown.output

    edited = runner.invoke(app, ["edit", WS[:8], "--title", "renamed", "--json"])
    assert edited.exit_code == 0, edited.output
    assert json.loads(edited.output)["id"] == WS
    assert hub.sent("update_workspace")[0][1]["title"] == "renamed"


def test_a_terminal_verb_refuses_a_node_workspace_and_names_the_node(
    runner: CliRunner, hub: _Daemon
) -> None:
    result = runner.invoke(app, ["attach", WS[:8]])
    assert result.exit_code == 1
    assert f"runs on node {NODE}" in result.output
    assert not hub.sent("get_attach")


def test_an_unknown_ref_is_still_a_miss_on_a_hub(runner: CliRunner, hub: _Daemon) -> None:
    result = runner.invoke(app, ["kill", "nope", "-y"])
    assert result.exit_code == 1
    assert "no workspace matches 'nope'" in result.output
    assert not hub.sent("kill")


def test_fleet_lists_node_workspaces_beside_this_hosts(runner: CliRunner, hub: _Daemon) -> None:
    del hub
    result = runner.invoke(app, ["fleet"])
    assert result.exit_code == 0, result.output
    fleet = DashboardSnapshotView.model_validate_json(result.stdout)
    assert [group.node for group in fleet.projects] == [NODE]
    assert (fleet.total_workspaces, fleet.needs_attention) == (1, 1)


def test_create_on_a_named_node_goes_through_the_daemon_and_never_builds_here(
    runner: CliRunner, hub: _Daemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The incident: `--node` built a local worktree, because the engine ignores it."""
    built: list[object] = []
    monkeypatch.setattr(WorkspaceManager, "create", lambda self, request: built.append(request))
    result = runner.invoke(app, ["create", "t", "--agent", "claude", "--node", NODE])
    assert result.exit_code == 0, result.output
    assert not built
    ((request,), _) = hub.sent("create_workspace")[0]
    assert request.node == NODE
    assert request.repo_root == Path.cwd()
    assert f"on node {NODE}" in result.output


@pytest.mark.parametrize(
    ("node", "runs_workspaces", "placed"),
    [
        (None, True, False),
        ("hub", True, False),
        (NODE, True, True),
        (None, False, True),
    ],
)
def test_a_hub_keeps_a_create_only_when_it_runs_workspaces_and_is_the_target(
    monkeypatch: pytest.MonkeyPatch, node: str | None, runs_workspaces: bool, placed: bool
) -> None:
    federation = FederationConfig.model_validate(
        {
            "enabled": True,
            "node": {"role": "hub", "name": "hub", "runs_workspaces": runs_workspaces},
        }
    )
    monkeypatch.setattr(NodeWorkspaces, "federation", staticmethod(lambda: federation))
    assert NodeWorkspaces.places(node) is placed


def test_naming_a_node_off_a_hub_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(NodeWorkspaces, "federation", staticmethod(FederationConfig))
    assert NodeWorkspaces.places(None) is False
    with pytest.raises(GroveError, match="--node needs a federation hub"):
        NodeWorkspaces.places(NODE)


def test_an_ambiguous_local_ref_never_falls_through_to_a_node(
    hub: _Daemon, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ref that matched too much here must not resolve to a stranger on a node."""

    class _Ambiguous:
        def resolve_workspace(self, ref: str) -> None:
            raise GroveError(f"workspace ref {ref!r} is ambiguous: a, b")

    monkeypatch.setattr(cli_workspace, "host_registry", _Ambiguous)
    with pytest.raises(GroveError, match="ambiguous"):
        cli_workspace.reach_workspace(WS[:8])
    assert not hub.calls
