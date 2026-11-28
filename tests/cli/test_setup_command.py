"""``grove setup`` and ``grove service``: what each answer does, with no host touched.

The collaborators are patched at the names ``cli_setup`` / ``cli_service`` import,
and the service manager is ``None`` by the suite-wide autouse fixture unless a
test supplies one.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from grove.core import paths
from grove.core.agents.onboarding import OnboardOutcome
from grove.core.errors import GroveError, OnboardError
from grove.core.service import LaunchdServices, ServiceSettings
from grove.tui import cli_service, cli_setup
from grove.tui.cli import app
from grove.tui.cli_setup import ask_many, ask_one, parse_selection

runner = CliRunner()


class Host:
    """What setup did, recorded in place of the real side effects."""

    def __init__(self) -> None:
        self.onboarded: list[tuple[str, str]] = []
        self.completed: list[str] = []
        self.started: list[bool] = []


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch, tmp_state_dir: Path, tmp_path: Path) -> Host:
    """A machine with Claude Code and Codex installed, and every side effect recorded."""
    del tmp_state_dir
    seen = Host()

    def onboard(
        *, actions: list[str], targets: list[str], agents: list[str], repo_root: Path | None
    ) -> list[OnboardOutcome]:
        del repo_root
        seen.onboarded.append((agents[0], actions[0]))
        return [OnboardOutcome(agents[0], targets[0], actions[0], "ok", "done\nsecond line")]

    def install(shell: str) -> Path:
        seen.completed.append(shell)
        return tmp_path / "_grove"

    monkeypatch.setattr(
        cli_setup, "found_agents", lambda: {"claude": "/bin/claude", "codex": "/bin/codex"}
    )
    # An agent's version and catalog come from running its CLI; keep that offline.
    monkeypatch.setattr(cli_setup, "agent_summary", lambda binary: f"{binary} 1.0, 2 models")
    monkeypatch.setattr(cli_setup, "run_onboarding", onboard)
    monkeypatch.setattr(cli_setup, "current_shell", lambda: "bash")
    monkeypatch.setattr(cli_setup.CompletionScript, "install", staticmethod(install))
    # `grove` resolves on PATH here, so the PATH step has nothing to do by default.
    _executable(tmp_path / "bin" / "grove")
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    return seen


def _executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def _roster() -> list[str]:
    raw = json.loads(paths.user_config_path().read_text(encoding="utf-8"))
    return [entry["name"] for entry in raw["agents"]]


def test_yes_does_everything_this_machine_supports(host: Host) -> None:
    result = runner.invoke(app, ["setup", "--yes"])

    assert result.exit_code == 0, result.output
    assert _roster() == ["claude", "claude-terminal", "codex", "codex-terminal", "shell"]
    assert host.onboarded == [
        ("claude", "skill"),
        ("claude", "mcp"),
        ("codex", "skill"),
        ("codex", "mcp"),
    ]
    assert host.completed == ["bash"]
    assert "grove is on your PATH" in result.output
    # No service manager here (the autouse fixture), so setup says how to start by hand.
    assert host.started == []
    assert "grove daemon serve" in result.output
    assert "second line" not in result.output


def test_an_installed_opencode_is_shown_with_its_own_setup_offered_and_taught(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Someone who already runs OpenCode brings providers and models with it.

    Setup shows what the CLI reports about itself, puts the native agent and
    its terminal twin on the roster, and teaches OpenCode Grove's skills and
    MCP server like the other two.
    """
    del host
    monkeypatch.setattr(cli_setup, "found_agents", lambda: {"opencode": "/bin/opencode"})

    result = runner.invoke(app, ["setup", "--yes"])

    assert result.exit_code == 0, result.output
    assert "/bin/opencode (opencode 1.0, 2 models)" in result.output
    assert _roster() == ["opencode", "opencode-terminal", "shell"]
    assert "opencode skills" in result.output and "opencode MCP server" in result.output


def test_a_run_without_a_terminal_never_prompts(host: Host) -> None:
    result = runner.invoke(app, ["setup"], input="")

    assert result.exit_code == 0, result.output
    assert "[all]" not in result.output
    assert host.completed == ["bash"]


def test_every_question_can_be_answered_off_by_a_flag(host: Host) -> None:
    result = runner.invoke(
        app,
        ["setup", "--agents", "none", "--services", "off", "--no-skills", "--no-shell"],
    )

    assert result.exit_code == 0, result.output
    assert "nothing selected" in result.output
    assert (host.onboarded, host.completed) == ([], [])
    assert not paths.user_config_path().exists()


def test_environment_twins_answer_like_flags(host: Host) -> None:
    env = {"GROVE_SETUP_AGENTS": "codex", "GROVE_SETUP_SKILLS": "0", "GROVE_SETUP_SHELL": "0"}

    result = runner.invoke(app, ["setup", "--yes"], env=env)

    assert result.exit_code == 0, result.output
    assert _roster() == ["codex", "codex-terminal", "shell"]
    assert (host.onboarded, host.completed) == ([], [])


def test_naming_an_agent_that_is_not_installed_is_refused(host: Host) -> None:
    result = runner.invoke(app, ["setup", "--yes", "--agents", "claude,opencode"])

    assert result.exit_code == 2
    assert "installed" in result.output
    assert not paths.user_config_path().exists()


@pytest.mark.parametrize(("choice", "lan"), [("local", False), ("lan", True)])
def test_services_start_and_the_dashboard_address_is_printed(
    host: Host, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, choice: str, lan: bool
) -> None:
    manager = LaunchdServices(ServiceSettings(grove_bin="/g", home=tmp_path))

    def start(*, lan: bool) -> tuple[LaunchdServices, list[str]]:
        host.started.append(lan)
        return manager, ["daemon", "webapp"]

    monkeypatch.setattr(cli_setup, "start_services", start)

    result = runner.invoke(app, ["setup", "--yes", "--services", choice])

    assert result.exit_code == 0, result.output
    assert host.started == [lan]
    assert "com.grove.daemon, com.grove.webapp running" in result.output
    assert "http://127.0.0.1:3000" in result.output
    assert "grove auth approve" in result.output


def test_a_failed_step_is_reported_and_the_rest_still_run(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    def start(*, lan: bool) -> None:
        raise GroveError("launchctl bootstrap failed: refused")

    monkeypatch.setattr(cli_setup, "start_services", start)

    result = runner.invoke(app, ["setup", "--yes", "--services", "local"])

    assert result.exit_code == 1
    assert "launchctl bootstrap failed: refused" in result.output
    assert "Finished with errors" in result.output
    assert host.completed == ["bash"], "a refused service must not skip tab completion"


def test_an_agent_refusing_its_registration_is_a_warning_not_a_failure(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    def onboard(**_: object) -> list[OnboardOutcome]:
        raise OnboardError("MCP server grove already exists in user config")

    monkeypatch.setattr(cli_setup, "run_onboarding", onboard)

    result = runner.invoke(app, ["setup", "--yes"])

    assert result.exit_code == 0, result.output
    assert "already exists" in result.output
    assert "Done." in result.output
    assert "✗" not in result.output, "a refused registration is marked as a warning"


def test_a_machine_with_no_agent_cli_is_told_what_to_install(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_setup, "found_agents", dict)

    result = runner.invoke(app, ["setup", "--yes"])

    assert result.exit_code == 0, result.output
    assert "Still needed: an agent CLI" in result.output
    assert host.onboarded == []
    assert not paths.user_config_path().exists()


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("all", ["a", "b", "c"]),
        ("none", []),
        ("3, 1", ["a", "c"]),
        ("b", ["b"]),
        ("", []),
        ("4", None),
        ("a,nope", None),
    ],
)
def test_parse_selection(answer: str, expected: list[str] | None) -> None:
    assert parse_selection(answer, ["a", "b", "c"]) == expected


def test_the_menus_reprompt_until_the_answer_is_on_offer() -> None:
    probe = typer.Typer()

    @probe.command()
    def ask() -> None:
        many = ask_many("Which?", {"a": "Alpha", "b": "Beta"})
        one = ask_one("Where?", {"x": "Here", "y": "There"}, default="x")
        typer.echo(f"many={many} one={one}")

    result = runner.invoke(probe, input="9\n2\n1,2\n\n")

    assert "Choose from 1 to 2." in result.output
    assert "Choose one number from 1 to 2." in result.output
    assert "many=['b'] one=x" in result.output


# ─── the shell step ──────────────────────────────────────────────────────────


@pytest.fixture
def off_path(host: Host, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """An install whose ``grove`` script exists but is on no PATH entry."""
    del host
    script = _executable(tmp_path / "tools" / "bin" / "grove")
    tools = tmp_path / "path"
    tools.mkdir()
    monkeypatch.setenv("PATH", str(tools))
    monkeypatch.setattr(cli_setup, "grove_command", lambda: str(script))
    return tools


@pytest.mark.parametrize(
    ("prefix", "tool", "command"),
    [
        ("/h/.local/share/uv/tools/grove-factory", "uv", "uv tool update-shell"),
        ("/h/.local/pipx/venvs/grove-factory", "pipx", "pipx ensurepath"),
    ],
)
def test_the_installer_that_owns_the_venv_is_asked_to_fix_the_path(
    off_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    prefix: str,
    tool: str,
    command: str,
) -> None:
    ran: list[list[str]] = []

    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        ran.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    _executable(off_path / tool)
    # The incident's own shape: `uvx` puts the tool venv's bin first on PATH for
    # this process, so `grove` resolves here and in no shell the user opens.
    venv = tmp_path / prefix.lstrip("/")
    _executable(venv / "bin" / "grove")
    monkeypatch.setenv("PATH", f"{venv / 'bin'}{os.pathsep}{off_path}")
    monkeypatch.setattr(sys, "prefix", str(venv))
    monkeypatch.setattr(cli_setup, "run_command", run)

    result = runner.invoke(
        app, ["setup", "--yes", "--agents", "none", "--services", "off", "--no-skills"]
    )

    assert result.exit_code == 0, result.output
    assert ran == [command.split()]
    assert f"`{command}` put grove on your PATH" in result.output.replace("\n", "")


def test_an_install_no_tool_owns_is_told_which_directory_to_add(
    off_path: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(sys, "prefix", "/usr/local")

    result = runner.invoke(
        app, ["setup", "--yes", "--agents", "none", "--services", "off", "--no-skills"]
    )

    assert result.exit_code == 0, result.output
    flat = result.output.replace("\n", "")
    assert f"add {tmp_path / 'tools' / 'bin'} to your PATH" in flat
    assert "Done." in result.output


def test_a_shell_grove_cannot_complete_is_named_and_setup_still_succeeds(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_setup, "current_shell", lambda: "powershell")

    result = runner.invoke(app, ["setup", "--yes"])

    assert result.exit_code == 0, result.output
    assert "no tab completion for powershell" in result.output
    assert host.completed == []


def test_grove_command_finds_the_script_beside_the_process_when_path_does_not(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    script = _executable(tmp_path / "venv" / "bin" / "grove")
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.setattr(sys, "argv", [str(script), "setup"])

    assert cli_service.grove_command() == str(script)


# ─── grove service ───────────────────────────────────────────────────────────


def test_service_install_without_a_manager_says_what_to_run_instead(host: Host) -> None:
    result = runner.invoke(app, ["service", "install"])

    assert result.exit_code == 1
    assert "grove daemon serve" in result.output


def test_service_uninstall_with_nothing_installed_is_quiet(host: Host) -> None:
    result = runner.invoke(app, ["service", "uninstall"])

    assert result.exit_code == 0, result.output
    assert "no Grove service is installed" in result.output


def test_a_daemon_that_never_answers_fails_the_install_and_names_its_log(
    host: Host, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 1 if "print" in argv else 0, "", "")

    manager = LaunchdServices(
        ServiceSettings(grove_bin="/g", home=tmp_path), unit_dir=tmp_path / "agents", run=run
    )
    monkeypatch.setattr(cli_service, "host_services", lambda *, lan=False: manager)
    monkeypatch.setattr(cli_service, "service_names", lambda: ["daemon"])
    monkeypatch.setattr(cli_service, "daemon_healthy", lambda url: False)

    result = runner.invoke(app, ["service", "install"])

    assert result.exit_code == 1
    assert "did not answer" in result.output
    assert "daemon.log" in result.output.replace("\n", "")
    assert (tmp_path / "agents" / "com.grove.daemon.plist").is_file()


def test_an_install_without_a_dashboard_runs_the_daemon_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def missing(self: object) -> Path:
        raise GroveError("no bundled web dashboard")

    monkeypatch.setattr(cli_service.WebappLauncher, "server_script", missing)

    assert cli_service.service_names() == ["daemon"]
