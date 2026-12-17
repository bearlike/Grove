"""``grove auth login`` / ``logout`` / ``token``: browser sign-in and personal API tokens.

``grove auth login`` starts a ``login`` challenge on the daemon (reusing
``POST /auth/pair`` and ``GET /auth/pair/{id}``), prints the approval URL and
short code, and opens the browser when attached to a TTY. The person signs in
through the dashboard's existing OIDC flow and confirms the code; the CLI's
poll receives a Grove session for that person and saves it 0600 beside
``auth.json``.

``grove auth token`` mints, lists and revokes named, fixed-expiry personal API
tokens for the signed-in person, used anywhere through ``GROVE_API_TOKEN``.
"""

from __future__ import annotations

import json
import os
import sys
import time
import webbrowser
from contextlib import suppress
from typing import Annotated

import httpx
import typer

from grove.core import paths

_POLL_INTERVAL_S = 2.0
_DEFAULT_POLL_TIMEOUT_S = 300.0
_DEFAULT_DAEMON = "http://127.0.0.1:7421"

token_app = typer.Typer(
    help="Create, list and revoke your own personal API tokens (`GROVE_API_TOKEN`).",
    no_args_is_help=True,
)


def _caller_bearer() -> str:
    """Resolve the signed-in caller's bearer from ``GROVE_API_TOKEN`` or saved login."""
    env_token = os.environ.get("GROVE_API_TOKEN", "").strip()
    if env_token:
        return env_token
    login_file = paths.user_login_path()
    if login_file.is_file():
        with suppress(OSError, json.JSONDecodeError, KeyError):
            saved = str(json.loads(login_file.read_text(encoding="utf-8"))["token"]).strip()
            if saved:
                return saved
    typer.echo("not signed in - run `grove auth login` first", err=True)
    raise typer.Exit(code=2)


def _daemon_url(explicit: str) -> str:
    return (explicit.strip() or os.environ.get("GROVE_API_URL", _DEFAULT_DAEMON)).rstrip("/")


def login(
    daemon: Annotated[str, typer.Option(help="The daemon to sign in to.")] = _DEFAULT_DAEMON,
    web: Annotated[
        str,
        typer.Option(
            help="The dashboard URL to open for approval. Defaults to configured web URL."
        ),
    ] = "",
    label: Annotated[str, typer.Option(help="Names this sign-in in `grove auth sessions`.")] = (
        "cli"
    ),
) -> None:
    """Sign in through the web dashboard and save the resulting session."""
    from grove.core.config import load_config  # noqa: PLC0415

    web_base = (
        web.strip()
        or load_config(repo_root=None).notifications.deep_link_base_url.strip()
        or "http://localhost:3000"
    )
    base = _daemon_url(daemon)
    with httpx.Client(timeout=30.0) as http:
        started = http.post(f"{base}/auth/pair", json={"label": label, "purpose": "login"})
        if started.status_code == 404:
            typer.echo("OIDC sign-in is not configured on the daemon", err=True)
            raise typer.Exit(code=2)
        if started.status_code != 200:
            typer.echo(f"could not start sign-in: {started.text}", err=True)
            raise typer.Exit(code=1)
        challenge = started.json()
        challenge_id = str(challenge["challenge_id"])
        code = str(challenge["code"])
        approve_url = f"{web_base.rstrip('/')}/auth/cli?challenge={challenge_id}"
        typer.echo(f"Confirm code {code} in your browser:")
        typer.echo(approve_url)
        if sys.stdout.isatty():
            with suppress(Exception):
                webbrowser.open(approve_url)
        result = _poll(http, base, challenge_id)
    paths.write_atomic(paths.user_login_path(), json.dumps({"token": result["token"]}), mode=0o600)
    who = result.get("email") or result.get("subject") or "unknown"
    typer.echo(f"signed in as {who}")


def _poll(
    http: httpx.Client,
    daemon_base: str,
    challenge_id: str,
    *,
    interval: float = _POLL_INTERVAL_S,
    timeout: float = _DEFAULT_POLL_TIMEOUT_S,
) -> dict[str, object]:
    """Poll ``GET /auth/pair/{id}`` until the browser approves, denies, or expires it.

    Args:
        http: Open HTTP client targeting the daemon.
        daemon_base: Daemon URL without a trailing slash.
        challenge_id: Challenge UUID returned by ``POST /auth/pair``.
        interval: Seconds between polls.
        timeout: Maximum seconds to wait before exiting with an error.

    Returns:
        The consumed ``PairResultView`` JSON payload carrying ``token``.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(interval)
        answer = http.get(f"{daemon_base}/auth/pair/{challenge_id}")
        if answer.status_code != 200:
            typer.echo(f"sign-in check failed: {answer.text}", err=True)
            raise typer.Exit(code=1)
        body: dict[str, object] = answer.json()
        state = body.get("state")
        if state == "consumed" and body.get("token"):
            return body
        if state in {"denied", "expired"}:
            typer.echo(f"sign-in {state}", err=True)
            raise typer.Exit(code=1)
    typer.echo("sign-in timed out before the code was approved", err=True)
    raise typer.Exit(code=1)


def logout() -> None:
    """Forget the saved sign-in; local clients go back to this host's own user."""
    paths.user_login_path().unlink(missing_ok=True)
    typer.echo("signed out")


@token_app.command("create")
def token_create(
    name: Annotated[str, typer.Argument(help="Human-readable name for this API token.")],
    expires_days: Annotated[
        int,
        typer.Option("--expires-days", min=1, max=365, help="Fixed lifetime in days (1-365)."),
    ] = 30,
    daemon: Annotated[str, typer.Option(help="The daemon to mint the token on.")] = "",
) -> None:
    """Mint a named, expiring API token for your signed-in account (shown once)."""
    bearer = _caller_bearer()
    base = _daemon_url(daemon)
    with httpx.Client(timeout=30.0) as http:
        resp = http.post(
            f"{base}/auth/tokens",
            headers={"authorization": f"Bearer {bearer}"},
            json={"label": name, "expires_in_days": expires_days},
        )
    if resp.status_code != 200:
        typer.echo(f"could not create API token: {resp.text}", err=True)
        raise typer.Exit(code=1)
    body = resp.json()
    typer.echo(body["token"])
    typer.secho(
        f"id={body['session_id']}  label={body['label']!r}  "
        f"expires_at={body['expires_at']} (shown once; use as GROVE_API_TOKEN)",
        err=True,
    )


@token_app.command("list")
def token_list(
    daemon: Annotated[str, typer.Option(help="The daemon to query.")] = "",
) -> None:
    """List your active sessions and API tokens."""
    bearer = _caller_bearer()
    base = _daemon_url(daemon)
    with httpx.Client(timeout=30.0) as http:
        resp = http.get(
            f"{base}/auth/sessions",
            headers={"authorization": f"Bearer {bearer}"},
        )
    if resp.status_code != 200:
        typer.echo(f"could not list tokens: {resp.text}", err=True)
        raise typer.Exit(code=1)
    rows = resp.json()
    if not rows:
        typer.echo("no active sessions or tokens")
        return
    for row in rows:
        kind = "token" if row.get("sliding") is False else "session"
        typer.echo(
            f"{row['session_id']}  kind={kind}  label={row['label']!r}  "
            f"expires_at={row['expires_at']}"
        )


@token_app.command("revoke")
def token_revoke(
    session_id: Annotated[str, typer.Argument(help="Session or token id from `auth token list`.")],
    daemon: Annotated[str, typer.Option(help="The daemon to revoke on.")] = "",
) -> None:
    """Revoke one of your own sessions or API tokens."""
    bearer = _caller_bearer()
    base = _daemon_url(daemon)
    with httpx.Client(timeout=30.0) as http:
        resp = http.delete(
            f"{base}/auth/sessions/{session_id}",
            headers={"authorization": f"Bearer {bearer}"},
        )
    if resp.status_code != 204:
        typer.echo(f"could not revoke token: {resp.text}", err=True)
        raise typer.Exit(code=1)
    typer.echo(f"revoked {session_id}")


def register(auth_app: typer.Typer) -> None:
    """Graft ``login``, ``logout`` and ``token`` onto ``grove auth``."""
    auth_app.command("login")(login)
    auth_app.command("logout")(logout)
    auth_app.add_typer(token_app, name="token")


__all__ = ["register"]
