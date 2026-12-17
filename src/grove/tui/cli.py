"""Typer CLI for Grove. Default command runs the TUI; subcommands surface
read-only views from the engine without launching Textual."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from uuid import UUID

import typer
from loguru import logger

from grove import __version__
from grove._truststore import CA_PATH_ENV, TrustStoreError, use_system_trust_store
from grove.core import GroveError, build, load_config, paths
from grove.core.agents.hook import run_hook_from_stdin
from grove.core.config import add_known_project, dump_config_json, dump_schema_json, write_schema
from grove.core.git import detect_root
from grove.tui.cli_agent import register as register_agent_commands
from grove.tui.cli_code import register as register_code_commands
from grove.tui.cli_complete import Complete
from grove.tui.cli_complete import register as register_completion_commands
from grove.tui.cli_control import register as register_control_commands
from grove.tui.cli_diagram import register as register_diagram_commands
from grove.tui.cli_doctor import doctor_app
from grove.tui.cli_federation import federation_app
from grove.tui.cli_login import register as register_login_commands
from grove.tui.cli_mailbox import mailbox_app
from grove.tui.cli_node import node_app
from grove.tui.cli_notes import register as register_notes_commands
from grove.tui.cli_onboarding import (
    AgentChoice,
    render_outcomes,
    resolve_agents,
    run_onboarding,
)
from grove.tui.cli_onboarding import register as register_onboarding_commands
from grove.tui.cli_quota import register as register_quota_commands
from grove.tui.cli_service import register as register_service_commands
from grove.tui.cli_sessions import recollect_session, sessions_app
from grove.tui.cli_setup import register as register_setup_commands
from grove.tui.cli_shell import register as register_shell_commands
from grove.tui.cli_usage import usage_app
from grove.tui.cli_vacuum import register as register_vacuum_commands
from grove.tui.cli_watch import trigger_app, watch_app
from grove.tui.cli_web import register as register_web_commands
from grove.tui.cli_workspace import register as register_workspace_commands
from grove.tui.cli_workspace import warn_if_store_disowns_caller

app = typer.Typer(
    name="grove",
    help="Tend git worktrees + tmux sessions like branches in a forest.",
    no_args_is_help=False,
)

config_app = typer.Typer(
    name="config",
    help="Inspect and scaffold Grove configuration files.",
    no_args_is_help=True,
)
app.add_typer(config_app, name="config")

auth_app = typer.Typer(
    name="auth",
    help="Approve / deny pairing requests and manage active sessions.",
    no_args_is_help=True,
)
app.add_typer(auth_app, name="auth")
register_login_commands(auth_app)
app.add_typer(sessions_app, name="sessions")
app.add_typer(mailbox_app, name="mailbox")
app.add_typer(watch_app, name="watch")
app.add_typer(trigger_app, name="trigger")

# `grove recollect` — the SAME function as `grove sessions recollect`, grafted
# flat like `ls` and `version`. Not a second implementation: Typer registers the
# one callable under both names, so they cannot drift.
#
# It earns the flat name on DISCOVERABILITY, which is the whole point of the
# verb. Its caller is an agent that has just lost the earlier half of its own
# context to compaction and needs to recover what it was asked — and an agent in
# that state guesses `grove recollect`, not a subgroup it would have to enumerate
# first. The grouped name stays because it is genuinely a per-session drill-in
# alongside `list`/`show`/`dump`; the reasoning for that lives on the function.
app.command("recollect")(recollect_session)
app.add_typer(doctor_app, name="doctor")
app.add_typer(federation_app, name="federation")
app.add_typer(node_app, name="node")
app.add_typer(usage_app, name="usage")

# Flat workspace verbs (`grove create` / `grove message`) — grafted on like
# `ls`/`version` rather than nested under a `workspace` subgroup.
register_workspace_commands(app)
register_diagram_commands(app)
register_quota_commands(app)

# `grove skills install` / `grove mcp install` — onboard Claude/Codex.
register_onboarding_commands(app)


# `grove completions install` — teach the user's shell to complete `grove`.
# A sibling of the onboarding verbs rather than part of them: those install
# Grove INTO an agent tool, this one installs Grove into a shell.
register_completion_commands(app)


# `grove code` — open a containerized workspace's container in VS Code.
register_code_commands(app)


# `grove shell` — an interactive, persistent shell inside that container.
register_shell_commands(app)


# `grove vacuum` — one reaper pass by hand; exit 1 when the host has leaks.
register_vacuum_commands(app)


# `grove agent …` — several agents in one container. Its own noun
# rather than an `--agent` flag on every existing verb: a single-agent workspace
# is the overwhelming case and keeps every verb's signature untouched.
register_agent_commands(app)


# `grove control …` — trigger a session's controls (compact, model, `grove:`
# commands). Its own noun so the workspace can be an option: the common caller
# is an agent addressing its OWN session, which `GROVE_PHASE_FILE` resolves.
register_control_commands(app)
register_notes_commands(app)


# `grove web` — serve the dashboard the wheel ships, on the user's own Node.
register_web_commands(app)


# `grove service` — run the daemon and dashboard under launchd or systemd.
register_service_commands(app)


# `grove setup` — the first command after an install: agents, services, skills.
register_setup_commands(app)


# ─── default command (TUI) ──────────────────────────────────────────────────


@app.callback(invoke_without_command=True)
def main(ctx: typer.Context) -> None:
    """Default entry: launch the TUI when no subcommand is given."""
    _configure_logging()
    # A user-level CA covers the process rather than one repo: `grove config
    # show` may read a project, but a forge call from any subcommand is equally
    # entitled to the configured deployment trust.
    #
    # An unreadable config must NOT fail the command here: `version` and `debug`
    # touch no network and used to die on a file they never needed, so a broken
    # config took down the one command that tells you which Grove you are
    # running. Verbs that DO need config load it themselves and report it with
    # the context of what was asked. Falling back to the env var is the route
    # `grove.mcp` already relies on, not a silent downgrade — and a
    # `TrustStoreError` stays fatal, because that names a CA somebody configured
    # on purpose and a quiet fallback makes a broken private PKI look healthy.
    try:
        ca_path: str | None = load_config(None).tls.ca_path
    except GroveError as exc:
        logger.debug("config unreadable, falling back to {}: {}", CA_PATH_ENV, exc)
        ca_path = os.environ.get(CA_PATH_ENV)
    try:
        degraded = use_system_trust_store(ca_path)
    except TrustStoreError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    # A host whose system store itself cannot be read still gets Grove's bundled
    # public roots. A configured additional root is never allowed that fallback.
    if degraded is not None:
        logger.debug("using the bundled CA roots: {}", degraded)
    if ctx.invoked_subcommand is not None:
        return
    # Lazy import: subcommands like `version` shouldn't pay the textual import cost.
    from grove.tui.app import GroveApp  # noqa: PLC0415

    try:
        manager = build()
    except GroveError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    GroveApp(manager).run()


# ─── ls ─────────────────────────────────────────────────────────────────────


@app.command("ls")
def list_workspaces() -> None:
    """Print this repo's workspaces as JSON."""
    # A short or empty listing is the first symptom of a store the caller never
    # meant to read, and it is indistinguishable from an empty repo. See
    # `warn_if_store_disowns_caller` — stderr, so `grove ls | jq` is unaffected.
    warn_if_store_disowns_caller()
    try:
        manager = build()
    except GroveError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    states = manager.list()
    payload = [
        {
            "id": s.id,
            "title": s.title,
            "agent": s.agent_name,
            "branch": s.branch,
            "status": s.status.value,
            "worktree_path": s.worktree_path,
            "tmux_session": s.tmux_session,
            "runtime": s.runtime.value,
            "runtime_fallback_reason": s.runtime_fallback_reason,
            "runtime_default_config": s.runtime_default_config,
            "runtime_no_tmux": s.runtime_no_tmux,
        }
        for s in states
    ]
    typer.echo(json.dumps(payload, indent=2))


# ─── config subgroup ────────────────────────────────────────────────────────


@config_app.command("show")
def config_show() -> None:
    """Print the merged effective config for the current repo."""
    try:
        cfg = load_config(detect_root(Path.cwd()))
    except GroveError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(dump_config_json(cfg))


# Deliberately NO `autocompletion=`. Click's `_custom_shell_complete` REPLACES
# the parameter type's own completion rather than adding to it, so a completer
# here would trade the filesystem — the actual domain of "a repo to register" —
# for a list of repos Grove already knows, i.e. exactly the ones that are no-ops.
# A bare `Path` completes directories, which is the right answer.
_PROJECT_PATH_ARGUMENT = typer.Argument(
    None, help="Repo path (default: the current directory's repo)."
)


@config_app.command("add-project")
def config_add_project(
    path: Path | None = _PROJECT_PATH_ARGUMENT,
) -> None:
    """Register a git repo in the user config's known-projects list.

    Adds ``path`` (default: cwd) to ``GroveConfig.projects`` so it shows up in
    every cross-project surface (dashboard, project picker, ``known_roots()``)
    even with zero workspaces — without needing its own committed
    ``.grove/config.json``.
    """
    repo_root = detect_root(path or Path.cwd())
    if repo_root is None:
        typer.secho("not in a git repository", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1)

    target = paths.user_config_path()
    try:
        added = add_known_project(repo_root, target=target)
    except GroveError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    if added:
        typer.secho(f"added {repo_root} to {target}", fg=typer.colors.GREEN)
    else:
        typer.echo(f"{repo_root} is already known ({target})")


@config_app.command("init")
def config_init(
    *,
    force: bool = typer.Option(False, "--force", "-f", help="Overwrite an existing config file."),
    with_onboarding: bool = typer.Option(
        False,
        "--with-onboarding",
        help=(
            "Also install Grove's skills and register Grove as an MCP "
            "server for this project, non-interactively (see `grove skills "
            "install` / `grove mcp install` to run either on demand)."
        ),
    ),
) -> None:
    """Scaffold a project config at <repo>/.grove/config.json."""
    repo_root = detect_root(Path.cwd())
    if repo_root is None:
        typer.secho("not in a git repository", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1)

    target = paths.project_config_path(repo_root)
    if target.exists() and not force:
        typer.secho(
            f"{target} already exists; pass --force to overwrite", fg=typer.colors.YELLOW, err=True
        )
        raise typer.Exit(code=1)

    schema_target = paths.user_schema_path()
    schema_path = write_schema(schema_target)
    try:
        rel_schema = os.path.relpath(schema_path, target.parent)
    except ValueError:
        rel_schema = str(schema_path)

    stub = {
        "$schema": rel_schema,
        "worktree": {
            "root_template": "${repo}/.worktrees",
            "branch_prefix": "grove/",
        },
        "agents": [
            {"name": "claude", "command": "claude", "description": "Anthropic Claude Code"},
        ],
        "init_script": {
            "enabled": False,
        },
    }
    paths.ensure_dir(target.parent)
    target.write_text(json.dumps(stub, indent=2) + "\n", encoding="utf-8", newline="\n")
    typer.echo(f"wrote {target}")
    typer.echo(f"schema:  {schema_path}")

    if with_onboarding:
        typer.echo("\nonboarding:")
        outcomes = run_onboarding(
            actions=["skill", "mcp"],
            targets=["project"],
            agents=resolve_agents(AgentChoice.all),
            repo_root=repo_root,
        )
        render_outcomes(outcomes)


@config_app.command("schema")
def config_schema(
    *,
    stdout: bool = typer.Option(
        False,
        "--stdout",
        help="Print the JSON Schema to stdout instead of writing to disk.",
    ),
) -> None:
    """Write the JSON Schema next to the user config (for IDE autocomplete).

    Pass --stdout to print the schema instead — the docs-build pipeline pipes
    this output into a hook that renders the configuration-reference page,
    so the docs always match the live Pydantic model.
    """
    if stdout:
        typer.echo(dump_schema_json(), nl=False)
        return
    path = write_schema()
    typer.echo(f"wrote {path}")


# ─── version + debug ────────────────────────────────────────────────────────


@app.command("version")
def show_version() -> None:
    """Print the installed Grove version."""
    typer.echo(f"grove {__version__}")


@app.command("agent-hook", hidden=True)
def agent_hook() -> None:
    """Internal: Claude Code status hook.

    Reads one hook event as JSON on stdin and writes a per-session status sidecar
    the Activity Dashboard reads for push status (precise BLOCKED). Installed via
    ``claude --settings`` when ``hooks.enabled`` — not meant to be run by hand.
    """
    raise typer.Exit(run_hook_from_stdin())


@app.command("debug")
def debug() -> None:
    """Print resolved paths used by Grove, and why they resolved there.

    ``path_overrides`` names the environment variables currently redirecting the
    user config/state roots, empty when Grove is using its ordinary per-user
    locations. It exists because the paths alone cannot distinguish "this is
    where Grove lives" from "this is where something in my environment sent it"
    — and a `grove` that inherited a stray ``XDG_STATE_HOME`` reads a different
    workspace store and reports a fleet that does not exist, with every surface
    agreeing and none of them saying why.
    """
    repo_root = detect_root(Path.cwd())
    try:
        cfg = load_config(repo_root)
        config_loaded = True
    except GroveError:
        cfg = None
        config_loaded = False

    typer.echo(
        json.dumps(
            {
                "user_config_path": str(paths.user_config_path()),
                "user_state_path": str(paths.user_state_path()),
                "user_schema_path": str(paths.user_schema_path()),
                "project_config_path": (
                    str(paths.project_config_path(repo_root)) if repo_root else None
                ),
                "project_local_config_path": (
                    str(paths.project_local_config_path(repo_root)) if repo_root else None
                ),
                "repo_root": str(repo_root) if repo_root else None,
                "config_loaded": config_loaded,
                "federation": cfg.federation.status if cfg is not None else None,
                "path_overrides": paths.dir_overrides(),
            },
            indent=2,
        )
    )


# ─── auth subgroup ──────────────────────────────────────────────────────────


def _auth_store() -> object:
    """Local helper: build a SessionStore using the user's resolved auth path.

    Returns ``object`` to keep the type annotation cheap; callers know
    they're getting a ``SessionStore``. The deferred import keeps Typer's
    help generation snappy when the subcommand isn't used.
    """
    from grove.core.auth import SessionStore  # noqa: PLC0415

    return SessionStore()


@auth_app.command("pending")
def auth_pending() -> None:
    """List pending pairing requests waiting for approval."""
    store = _auth_store()
    challenges = store.list_pending_challenges()  # type: ignore[attr-defined]
    if not challenges:
        typer.echo("no pending pairings")
        return
    for c in challenges:
        typer.echo(
            f"{c.challenge_id}  code={c.code}  label={c.label!r}  "
            f"state={c.state.value}  expires_at={c.expires_at.isoformat()}"
        )


_CHALLENGE_ARGUMENT = typer.Argument(
    ...,
    help="Challenge id from `auth pending`.",
    autocompletion=Complete.pairing_challenges,
)


@auth_app.command("approve")
def auth_approve(
    challenge_id: str = _CHALLENGE_ARGUMENT,
) -> None:
    """Approve a pending pairing request. The requesting client picks up the
    token via its own polling endpoint — this command never prints a token."""
    try:
        cid = UUID(challenge_id)
    except ValueError as exc:
        typer.secho(f"invalid challenge id: {challenge_id}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    store = _auth_store()
    try:
        challenge = store.pair_approve(cid)  # type: ignore[attr-defined]
    except GroveError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"approved {challenge.challenge_id} (label={challenge.label!r})")


@auth_app.command("deny")
def auth_deny(
    challenge_id: str = _CHALLENGE_ARGUMENT,
) -> None:
    """Deny a pending pairing request."""
    try:
        cid = UUID(challenge_id)
    except ValueError as exc:
        typer.secho(f"invalid challenge id: {challenge_id}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    store = _auth_store()
    try:
        challenge = store.pair_deny(cid)  # type: ignore[attr-defined]
    except GroveError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"denied {challenge.challenge_id} (label={challenge.label!r})")


@auth_app.command("sessions")
def auth_sessions() -> None:
    """List currently-active sessions (revoked sessions hidden)."""
    store = _auth_store()
    sessions = store.list_sessions()  # type: ignore[attr-defined]
    if not sessions:
        typer.echo("no active sessions")
        return
    for s in sessions:
        who = f"  user={s.email or s.subject}" if s.subject else ""
        typer.echo(
            f"{s.session_id}  label={s.label!r}{who}  "
            f"created_at={s.created_at.isoformat()}  expires_at={s.expires_at.isoformat()}"
        )


@auth_app.command("revoke")
def auth_revoke(
    session_id: str = typer.Argument(
        ...,
        help="Session id from `auth sessions`.",
        autocompletion=Complete.auth_sessions,
    ),
) -> None:
    """Revoke an active session (kicks that device until it pairs again)."""
    try:
        sid = UUID(session_id)
    except ValueError as exc:
        typer.secho(f"invalid session id: {session_id}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    store = _auth_store()
    try:
        store.revoke(sid)  # type: ignore[attr-defined]
    except GroveError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"revoked {session_id}")


# ─── helpers ────────────────────────────────────────────────────────────────


def _configure_logging() -> None:
    """Route loguru output to stderr at WARNING by default; DEBUG if GROVE_DEBUG."""
    level = "DEBUG" if os.environ.get("GROVE_DEBUG") else "WARNING"
    logger.remove()
    logger.add(sys.stderr, level=level, colorize=True)
