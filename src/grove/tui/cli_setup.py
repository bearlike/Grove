"""``grove setup`` — from a fresh install to a running Grove, in one pass.

Flags first. Every question is an option with an environment twin, and the
wizard asks only about the ones left unset. ``--yes``, or a stdin that is not a
terminal, takes every default, so the same command is the unattended install.

Each step is isolated. A failure prints on its own line and the rest still run,
because a refused MCP registration is no reason to skip tab completion.
"""

from __future__ import annotations

import os
import shutil
import sys
from collections.abc import Callable, Sequence
from enum import StrEnum
from functools import partial
from pathlib import Path

import typer

from grove.core import paths
from grove.core.agents.onboarding import TOOLS, AgentToolName, OnboardAction
from grove.core.agents.registry import get_adapter
from grove.core.config import AgentRoster, import_agents, load_config
from grove.core.errors import GroveError
from grove.core.preflight import HostPreflight
from grove.core.service import run_command
from grove.tui.cli_complete import CompletionScript, current_shell
from grove.tui.cli_onboarding import run_onboarding
from grove.tui.cli_service import grove_command, host_services, start_services
from grove.tui.cli_workspace import clean_exit


class ServicesChoice(StrEnum):
    """How the daemon and dashboard run after setup."""

    local = "local"
    lan = "lan"
    off = "off"


_SERVICES_LABELS: dict[str, str] = {
    ServicesChoice.local: "Yes, and open the dashboard from this machine only",
    ServicesChoice.lan: "Yes, and from other devices on my network too",
    ServicesChoice.off: "No, I will start them myself",
}
_ONBOARD_LABELS: dict[OnboardAction, str] = {"skill": "skills", "mcp": "MCP server"}
# The installer that owns Grove's venv also owns editing a shell profile or the
# Windows user PATH, so setup hands that edit to it and never writes an rc file.
_PATH_FIXERS: dict[str, list[str]] = {
    "uv": ["uv", "tool", "update-shell"],
    "pipx": ["pipx", "ensurepath"],
}


def found_agents() -> dict[str, str]:
    """The built-in agent CLIs installed on this machine.

    Returns:
        Binary name to its path, in roster order. Empty when none is on PATH.
    """
    return {binary: path for binary in AgentRoster.builtin_clis() if (path := shutil.which(binary))}


def agent_summary(binary: str) -> str:
    """What an installed agent CLI says about itself.

    An agent that is already set up brings its own providers and models, so
    setup shows them rather than asking for anything Grove can read.

    Args:
        binary: A built-in agent CLI binary name found on PATH.

    Returns:
        Its version and how many models it offers, such as
        ``2.4.3, 26 models``. Empty when the tool reports neither.
    """
    adapter = get_adapter(AgentRoster.builtin_kind(binary))
    models = adapter.available_models(binary)
    facts = (adapter.tool_version(binary), f"{len(models)} models" if models else None)
    return ", ".join(fact for fact in facts if fact)


def parse_selection(text: str, keys: Sequence[str]) -> list[str] | None:
    """Read a multiple-choice answer.

    Args:
        text: ``all``, ``none``, or a comma list of names or 1-based numbers.
        keys: The choices on offer, in the order they were numbered.

    Returns:
        The chosen keys in menu order, or ``None`` when the answer names
        something that is not on offer.
    """
    answer = text.strip().lower()
    if answer == "all":
        return list(keys)
    if answer == "none":
        return []
    chosen: set[str] = set()
    for part in filter(None, (piece.strip() for piece in answer.split(","))):
        if part.isdigit() and 1 <= int(part) <= len(keys):
            chosen.add(keys[int(part) - 1])
        elif part in keys:
            chosen.add(part)
        else:
            return None
    return [key for key in keys if key in chosen]


def _menu(question: str, labels: dict[str, str]) -> list[str]:
    typer.echo(f"\n{question}")
    for number, label in enumerate(labels.values(), start=1):
        typer.echo(f"  {number}. {label}")
    return list(labels)


def ask_many(question: str, labels: dict[str, str]) -> list[str]:
    """Ask a multiple-choice question that defaults to every choice.

    Args:
        question: The question as the user reads it.
        labels: Choice key to its label, in menu order.

    Returns:
        The chosen keys. Empty when the user answered ``none``.
    """
    keys = _menu(question, labels)
    while True:
        answer = typer.prompt('Numbers separated by commas, "all" or "none"', default="all")
        chosen = parse_selection(answer, keys)
        if chosen is not None:
            return chosen
        typer.secho(f"Choose from 1 to {len(keys)}.", fg=typer.colors.YELLOW)


def ask_one(question: str, labels: dict[str, str], *, default: str) -> str:
    """Ask a single-choice question.

    Args:
        question: The question as the user reads it.
        labels: Choice key to its label, in menu order.
        default: The key taken when the user presses Enter.

    Returns:
        The chosen key.
    """
    keys = _menu(question, labels)
    while True:
        answer = typer.prompt("Choice", default=str(keys.index(default) + 1))
        chosen = parse_selection(answer, keys)
        if chosen and len(chosen) == 1:
            return chosen[0]
        typer.secho(f"Choose one number from 1 to {len(keys)}.", fg=typer.colors.YELLOW)


def _report_host() -> list[str]:
    """Print what setup found and return what still has to be installed.

    Returns:
        One instruction per missing prerequisite. Empty when git and tmux are present.
    """
    preflight = HostPreflight(load_config(None))
    missing: list[str] = []
    typer.secho("\nFound on this machine", bold=True)
    for check in preflight.host_launch_checks():
        _line("✓" if check.ok else "✗", check.name, check.detail)
        if not check.ok:
            missing.append(check.hint or f"install {check.name}")
    installed = found_agents()
    for binary in AgentRoster.builtin_clis():
        if binary not in installed:
            _line("-", binary, "not installed")
            continue
        summary = agent_summary(binary)
        _line("✓", binary, f"{installed[binary]} ({summary})" if summary else installed[binary])
    blocker = next((check for check in preflight.container_ready() if not check.ok), None)
    if blocker is None:
        _line("✓", "containers", "ready, for workspaces you choose to isolate")
    else:
        _line("-", "containers", f"unavailable ({blocker.name}), using this machine")
    return missing


def _line(mark: str, name: str, detail: str) -> None:
    color = {"✓": typer.colors.GREEN, "✗": typer.colors.RED, "!": typer.colors.YELLOW}.get(mark)
    typer.echo(f"  {typer.style(mark, fg=color)} {name:<18}{detail}")


def _step(name: str, action: Callable[[], str], *, fatal: bool = True) -> bool:
    """Run one setup step and print its outcome on one line.

    Args:
        name: What the step sets up.
        action: Does the work and returns what it did.
        fatal: Whether a refusal counts against setup's exit code. An agent
            tool refusing a registration it already holds does not.

    Returns:
        ``False`` only when a fatal step was refused.
    """
    try:
        _line("✓", name, action())
    except GroveError as exc:
        _line("✗" if fatal else "!", name, str(exc))
        return not fatal
    return True


def _resolve_agents(flag: str | None, installed: dict[str, str], *, interactive: bool) -> list[str]:
    if flag is not None:
        chosen = parse_selection(flag, list(installed))
        if chosen is None:
            on_offer = ", ".join(installed) or "none installed"
            raise typer.BadParameter(
                f"takes all, none, or a comma list of installed agents ({on_offer})",
                param_hint="--agents",
            )
        return chosen
    if not installed or not interactive:
        return list(installed)
    clis = AgentRoster.builtin_clis()
    return ask_many(
        "Which agents should Grove offer?",
        {binary: f"{clis[binary]} ({binary})" for binary in installed},
    )


def _resolve_services(flag: ServicesChoice | None, *, interactive: bool) -> ServicesChoice:
    if flag is not None:
        return flag
    if host_services() is None:
        return ServicesChoice.off
    if not interactive:
        return ServicesChoice.local
    question = "Run Grove in the background, starting at login?"
    return ServicesChoice(ask_one(question, _SERVICES_LABELS, default=ServicesChoice.local))


def _confirm(flag: bool | None, question: str, *, interactive: bool) -> bool:
    if flag is not None:
        return flag
    return typer.confirm(f"\n{question}", default=True) if interactive else True


def _onboard(tool: AgentToolName, action: OnboardAction) -> str:
    outcome = run_onboarding(actions=[action], targets=["user"], agents=[tool], repo_root=None)[0]
    # An agent tool may print several lines. The first one says what happened.
    detail = outcome.detail.splitlines()[0] if outcome.detail else outcome.status
    if outcome.status != "ok":
        raise GroveError(detail)
    return detail


def _on_shell_path() -> bool:
    """Whether a new shell would find ``grove``.

    ``uvx`` and an activated virtualenv put the environment's own bin directory
    first on PATH for this process alone, so that entry is not evidence about
    the user's shell and is left out of the search.
    """
    entries = [entry for entry in os.environ.get("PATH", "").split(os.pathsep) if entry]
    if sys.prefix != sys.base_prefix:
        own = Path(sys.prefix, "Scripts" if os.name == "nt" else "bin")
        entries = [entry for entry in entries if Path(entry) != own]
    return shutil.which("grove", path=os.pathsep.join(entries)) is not None


def _put_on_path() -> str:
    """Make ``grove`` reachable from a new shell.

    Returns:
        What was done, or that nothing was needed.

    Raises:
        GroveError: Neither uv nor pipx owns this install, or its own command
            failed. Says what to do by hand.
    """
    if _on_shell_path():
        return "grove is on your PATH"
    installed_under = Path(sys.prefix).parts
    fixer = next((argv for owner, argv in _PATH_FIXERS.items() if owner in installed_under), None)
    if fixer is None or shutil.which(fixer[0]) is None:
        raise GroveError(f"add {Path(grove_command()).parent} to your PATH, then open a new shell")
    command = " ".join(fixer)
    if run_command(fixer).returncode != 0:
        raise GroveError(f"`{command}` failed, run it yourself to see why")
    return f"`{command}` put grove on your PATH, open a new shell to use it"


def _complete(shell: str) -> str:
    if shell != "zsh" and shell not in CompletionScript.CONVENTIONAL_DIRS:
        raise GroveError(f"no tab completion for {shell}, Grove completes zsh, bash and fish")
    path = CompletionScript.install(shell)
    if shell == "zsh" and CompletionScript.zsh_completes() is False:
        return f"{path} (zsh does not load it yet, `grove completions install` says why)"
    return f"{path} (start a new shell to use it)"


# A module-level singleton: ruff's B008 exempts Typer's call only for primitive types.
_SERVICES_OPTION = typer.Option(
    None,
    "--services",
    envvar="GROVE_SETUP_SERVICES",
    help="Run the daemon and dashboard at login: local, lan (reachable from your network) or off.",
)


def setup(
    yes: bool = typer.Option(
        False, "--yes", "-y", help="Take the default for every question not answered by a flag."
    ),
    agents: str | None = typer.Option(
        None,
        "--agents",
        envvar="GROVE_SETUP_AGENTS",
        help="Agent CLIs to offer: all, none, or a comma list such as claude,opencode.",
    ),
    services: ServicesChoice | None = _SERVICES_OPTION,
    skills: bool | None = typer.Option(
        None,
        "--skills/--no-skills",
        envvar="GROVE_SETUP_SKILLS",
        help="Install Grove's skills and MCP server into the chosen agents.",
    ),
    shell_setup: bool | None = typer.Option(
        None,
        "--shell/--no-shell",
        envvar="GROVE_SETUP_SHELL",
        help="Put grove on your shell's PATH and install tab completion.",
    ),
) -> None:
    """Set Grove up on this machine: agents, background services, skills, your shell.

    Asks up to four questions and does everything by default. Pass `--yes` to
    run unattended, or answer any question with its flag. Safe to run again.
    """
    interactive = not yes and sys.stdin.isatty()
    shell = current_shell()
    typer.secho("Grove setup", bold=True)
    with clean_exit():
        missing = _report_host()
        chosen = _resolve_agents(agents, found_agents(), interactive=interactive)
        mode = _resolve_services(services, interactive=interactive)
        tools: list[AgentToolName] = [tool for tool in TOOLS if tool in chosen]
        teach = bool(tools) and _confirm(
            skills,
            f"Teach {' and '.join(tools)} to use Grove (skills and an MCP server)?",
            interactive=interactive,
        )
        tune_shell = _confirm(
            shell_setup,
            f"Set up {shell}: put grove on your PATH and install tab completion?",
            interactive=interactive,
        )

    typer.secho("\nSetting up", bold=True)
    if not (chosen or teach or tune_shell or mode is not ServicesChoice.off):
        typer.echo("  nothing selected")
    ok = True
    dashboard: str | None = None
    if chosen:
        ok &= _step(
            "agents",
            lambda: f"{', '.join(import_agents(chosen))} in {paths.user_config_path()}",
        )
    if mode is not ServicesChoice.off:

        def start() -> str:
            nonlocal dashboard
            manager, names = start_services(lan=mode is ServicesChoice.lan)
            if "webapp" in names:
                dashboard = manager.settings.dashboard_url
            return f"{', '.join(manager.unit_name(name) for name in names)} running"

        ok &= _step("services", start)
    if teach:
        for tool in tools:
            for action, label in _ONBOARD_LABELS.items():
                _step(f"{tool} {label}", partial(_onboard, tool, action), fatal=False)
    if tune_shell:
        # Both are advice when they cannot be done: neither stops Grove from working.
        _step("PATH", _put_on_path, fatal=False)
        _step("completion", lambda: _complete(shell), fatal=False)

    typer.secho("\nDone." if ok else "\nFinished with errors, see the lines marked ✗.", bold=True)
    if dashboard:
        typer.echo(f"  Dashboard  {dashboard}")
        typer.echo("             The first visit asks to pair. Approve it here with")
        typer.echo("             `grove auth pending` and `grove auth approve <id>`.")
    else:
        typer.echo("  Dashboard  grove daemon serve   and, in a second terminal,   grove web")
    typer.echo("  Terminal   cd your-repo && grove")
    for instruction in missing:
        typer.secho(f"  Still needed: {instruction}", fg=typer.colors.YELLOW)
    if not found_agents():
        typer.secho(
            "  Still needed: an agent CLI (Claude Code, Codex or OpenCode), "
            "then run `grove setup` again",
            fg=typer.colors.YELLOW,
        )
    raise typer.Exit(code=0 if ok else 1)


def register(app: typer.Typer) -> None:
    """Graft ``grove setup`` onto the top-level app, flat like the other verbs."""
    app.command("setup")(setup)


__all__ = [
    "ServicesChoice",
    "agent_summary",
    "found_agents",
    "parse_selection",
    "register",
    "setup",
]
