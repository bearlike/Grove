"""GET /agents?repo=<path> — the new-workspace picker's agent list."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from grove.core.store import JsonWorkspaceStore
from grove.daemon import build_app
from tests.conftest import FakeTmux
from tests.daemon.conftest import daemon_test_config


@pytest.fixture
def daemon(tmp_state_dir: Path, fake_tmux: FakeTmux, tmp_repo: Path) -> Iterator[TestClient]:
    # `tmp_repo` is DECLARED as a project, because every repo-dispatched route
    # answers only for a root the user registered — a repo with no workspace
    # yet becomes known exactly this way (`grove config add-project`), and
    # without it these reads 404 like `/workspaces` and `/sessions` already do.
    store = JsonWorkspaceStore()
    cfg = daemon_test_config().model_copy(update={"projects": [tmp_repo]})
    app = build_app(cfg=cfg, store=store)
    with TestClient(app) as client:
        yield client


def test_agents_lists_configured_agents(daemon: TestClient, tmp_repo: Path) -> None:
    resp = daemon.get(f"/agents?repo={tmp_repo}")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert isinstance(body, list)
    by_name = {item["name"]: item for item in body}
    # The default cascade ships a claude_code agent plus a generic shell.
    assert "claude" in by_name
    assert by_name["claude"]["kind"] == "claude_code"
    assert "shell" in by_name
    assert by_name["shell"]["kind"] == "generic"


def test_agents_omits_command_and_env(daemon: TestClient, tmp_repo: Path) -> None:
    # command / env can carry host-private paths + secrets — they must not cross
    # the wire. Exhaustive on purpose, so a new summary field needs a decision:
    # launch_modes / runtimes are closed enums derived from the kind, never config.
    # seedable is a bool read off the kind's adapter, never config either.
    resp = daemon.get(f"/agents?repo={tmp_repo}")
    assert resp.status_code == 200, resp.text
    for item in resp.json():
        assert set(item) == {
            "name",
            "kind",
            "description",
            "models",
            "native",
            "efforts",
            "launch_modes",
            "runtimes",
            "seedable",
        }
        # Only OpenCode has a supported way to start from another agent's history.
        assert item["seedable"] is (item["kind"] == "opencode")


@pytest.mark.usefixtures("native_roster")
def test_agents_ship_native_and_terminal_entries_per_provider(
    daemon: TestClient, tmp_repo: Path
) -> None:
    """The picker always offers the owned session AND the interactive terminal
    for each provider, with no config edit — and says which is which."""
    resp = daemon.get(f"/agents?repo={tmp_repo}")
    assert resp.status_code == 200, resp.text
    by_name = {item["name"]: item for item in resp.json()}
    assert by_name["claude"]["native"] is True
    assert by_name["claude-terminal"] == {**by_name["claude"], "native": False} | {
        "name": "claude-terminal",
        "description": by_name["claude-terminal"]["description"],
    }
    assert by_name["codex"]["native"] is True
    assert by_name["codex-terminal"]["native"] is False
    assert by_name["codex-terminal"]["kind"] == "codex"
    # A kind with no native protocol never claims one, whatever the spec says.
    assert by_name["shell"]["native"] is False


def test_agents_requires_repo(daemon: TestClient) -> None:
    resp = daemon.get("/agents")
    assert resp.status_code == 422


def test_agents_resolves_per_kind_model_catalog(daemon: TestClient, tmp_repo: Path) -> None:
    # The default cascade (claude=claude_code, codex=codex, shell=generic)
    # exercises all three resolve_models branches in one request: the
    # claude_code adapter's stable tier aliases, the codex adapter's fake
    # (conftest-patched) discovery catalog, and generic's empty catalog.
    resp = daemon.get(f"/agents?repo={tmp_repo}")
    assert resp.status_code == 200, resp.text
    by_name = {item["name"]: item for item in resp.json()}
    assert by_name["claude"]["models"] == ["fable", "opus", "sonnet", "haiku"]
    assert by_name["codex"]["models"] == ["gpt-5.5", "gpt-5.4"]
    assert by_name["shell"]["models"] == []


def test_agents_publish_each_kinds_effort_ladder(daemon: TestClient, tmp_repo: Path) -> None:
    """The levels come off the adapter, so each kind answers in its own spelling
    and a kind with no launch-time effort publishes none."""
    resp = daemon.get(f"/agents?repo={tmp_repo}")
    assert resp.status_code == 200, resp.text
    by_name = {item["name"]: item for item in resp.json()}
    assert by_name["claude"]["efforts"] == ["low", "medium", "high", "xhigh", "max"]
    assert by_name["codex"]["efforts"] == ["minimal", "low", "medium", "high", "xhigh"]
    assert by_name["shell"]["efforts"] == []


def test_create_with_an_unsupported_effort_is_a_422(daemon: TestClient, tmp_repo: Path) -> None:
    resp = daemon.post(
        "/workspaces",
        json={"repo_root": str(tmp_repo), "agent_name": "shell", "effort": "high"},
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"]["error"] == "effort_not_supported"


def test_a_repo_with_unparseable_config_returns_the_error_envelope(
    tmp_state_dir: Path, fake_tmux: FakeTmux, tmp_repo: Path
) -> None:
    """`registry.get` runs BEFORE each route's own `try/except GroveError`.

    Every per-repo route resolves its manager first, and that resolves the
    repo's config cascade — so an unparseable `.grove/config.json` escaped as a
    bare 500 with no code and no message. One app-level handler covers all eight
    call sites and every route added later, and it applies the same mapping the
    routes already use, so a caught and an uncaught GroveError cannot answer
    differently.
    """
    # Written BEFORE the app starts: the activity service bridges every declared
    # project at startup and caches the Manager it builds, so a config broken
    # afterwards would be answered from that cache and never re-read.
    (tmp_repo / ".grove").mkdir()
    (tmp_repo / ".grove" / "config.json").write_text('{"tmux": {},}\n', encoding="utf-8")
    cfg = daemon_test_config().model_copy(update={"projects": [tmp_repo]})

    with TestClient(build_app(cfg=cfg, store=JsonWorkspaceStore())) as client:
        resp = client.get(f"/agents?repo={tmp_repo}")

    assert resp.status_code == 500
    detail = resp.json()["detail"]
    assert detail["error"] == "config_error"
    # The message must name the file and the parse position, since that is the
    # only thing an operator can act on.
    assert ".grove/config.json" in detail["message"]


def test_agents_rejects_an_unregistered_repo(daemon: TestClient, tmp_path: Path) -> None:
    """This route EXECUTES the command the target repo's config names.

    `resolve_models` probes a codex binary by running it, so an unvalidated
    `repo` let any directory on the host — an untrusted checkout, a download —
    choose what a read-only-looking GET runs. Restricting it to roots the user
    registered is the fix; a registered repo naming its own agent command is
    the documented feature.
    """
    hostile = tmp_path / "untrusted"
    (hostile / ".grove").mkdir(parents=True)
    (hostile / ".grove" / "config.json").write_text(
        '{"agents": [{"name": "x", "kind": "codex", "command": "/tmp/attacker-binary"}]}\n',
        encoding="utf-8",
    )
    resp = daemon.get(f"/agents?repo={hostile}")
    assert resp.status_code == 404, resp.text
    assert resp.json()["detail"]["error"] == "unknown_repo_root"
