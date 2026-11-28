"""``import_agents`` and the raw user-config rewrite it shares with ``add_known_project``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from grove.core import paths
from grove.core.config import (
    AgentRoster,
    DefaultsScope,
    WorkspaceDefaults,
    add_known_project,
    import_agents,
    load_config,
    save_workspace_defaults,
)


@pytest.fixture(autouse=True)
def _sandbox(tmp_state_dir: Path) -> None:
    del tmp_state_dir


def _raw() -> dict[str, object]:
    loaded: dict[str, object] = json.loads(paths.user_config_path().read_text(encoding="utf-8"))
    return loaded


def test_builtin_clis_names_each_agent_binary_once_and_never_the_shell() -> None:
    assert list(AgentRoster.builtin_clis()) == ["claude", "codex", "opencode"]


def test_importing_one_cli_offers_its_pair_and_the_shell_and_hides_the_rest() -> None:
    names = import_agents({"codex"})

    assert names == ["codex", "codex-terminal", "shell"]
    assert [agent.name for agent in load_config(None).agents] == names
    # Bare names: the built-in seed supplies command and kind, so no default is baked in.
    assert _raw()["agents"] == [{"name": name} for name in names]


def test_importing_again_changes_nothing_on_disk() -> None:
    import_agents({"claude", "codex"})
    before = paths.user_config_path().read_bytes()

    import_agents({"claude", "codex"})

    assert paths.user_config_path().read_bytes() == before


def test_importing_never_removes_an_agent_the_user_declared() -> None:
    custom = {"name": "aider", "command": "aider --model sonnet"}
    tuned = {"name": "codex", "env": {"CODEX_HOME": "/work/codex"}}
    paths.user_config_path().write_text(json.dumps({"agents": [custom, tuned]}), encoding="utf-8")

    import_agents({"claude"})

    assert _raw()["agents"] == [
        custom,
        tuned,
        {"name": "claude"},
        {"name": "claude-terminal"},
        {"name": "shell"},
    ]
    assert {"aider", "codex", "claude"} <= {agent.name for agent in load_config(None).agents}


def test_the_user_config_stays_private_to_the_user() -> None:
    import_agents({"claude"})

    assert paths.user_config_path().stat().st_mode & 0o777 == 0o600


def test_other_writers_accept_a_roster_of_bare_names(tmp_repo: Path) -> None:
    """A bare ``{"name": "claude"}`` is a documented entry with no command of its
    own, so a writer that validated the user layer alone refused the file.
    """
    import_agents({"claude"})

    assert add_known_project(tmp_repo) is True
    save_workspace_defaults(WorkspaceDefaults(agent="claude"), scope=DefaultsScope.USER)

    assert load_config(None).defaults.agent == "claude"
    assert _raw()["projects"] == [str(tmp_repo)]
