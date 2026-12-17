"""``grove auth`` Typer subcommand surface.

Every CLI command talks to the engine in-process via ``SessionStore`` —
no HTTP. These tests exercise the full surface (pending / approve /
deny / sessions / revoke), pin the no-pending-pairings empty state, and
explicitly verify that ``approve`` does NOT print the token (the token
flows out only through the daemon's poll endpoint, never via stdout).
"""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from typer.testing import CliRunner

from grove.core import paths
from grove.core.auth import SessionStore
from grove.tui.cli import app


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


@pytest.fixture
def store(tmp_state_dir: Path) -> SessionStore:
    del tmp_state_dir  # path redirection ran above
    return SessionStore()


def test_pending_no_challenges_says_so(runner: CliRunner, store: SessionStore) -> None:
    del store
    result = runner.invoke(app, ["auth", "pending"])
    assert result.exit_code == 0
    assert "no pending pairings" in result.output


def test_pending_lists_challenges(runner: CliRunner, store: SessionStore) -> None:
    challenge = store.pair_init(label="phone")
    result = runner.invoke(app, ["auth", "pending"])
    assert result.exit_code == 0
    assert str(challenge.challenge_id) in result.output
    assert challenge.code in result.output
    assert "phone" in result.output


def test_approve_flips_state_without_printing_token(runner: CliRunner, store: SessionStore) -> None:
    challenge = store.pair_init(label="phone")
    result = runner.invoke(app, ["auth", "approve", str(challenge.challenge_id)])
    assert result.exit_code == 0
    assert "approved" in result.output
    # Token must NEVER appear in CLI output — the requesting client picks
    # it up via the daemon poll, not via the approver's terminal.
    assert "grove_v1_" not in result.output
    # And the engine state reflects the approval.
    fresh = SessionStore()
    pending = fresh.list_pending_challenges()
    assert any(
        p.challenge_id == challenge.challenge_id and p.state.value == "approved" for p in pending
    )


def test_deny_flips_state(runner: CliRunner, store: SessionStore) -> None:
    challenge = store.pair_init(label="phone")
    result = runner.invoke(app, ["auth", "deny", str(challenge.challenge_id)])
    assert result.exit_code == 0
    assert "denied" in result.output


def test_approve_unknown_id_returns_nonzero(runner: CliRunner, store: SessionStore) -> None:
    del store
    result = runner.invoke(app, ["auth", "approve", "00000000-0000-0000-0000-000000000000"])
    assert result.exit_code == 1


def test_approve_with_invalid_uuid_returns_nonzero(runner: CliRunner) -> None:
    result = runner.invoke(app, ["auth", "approve", "not-a-uuid"])
    assert result.exit_code == 1


def test_sessions_empty_says_so(runner: CliRunner, store: SessionStore) -> None:
    del store
    result = runner.invoke(app, ["auth", "sessions"])
    assert result.exit_code == 0
    assert "no active sessions" in result.output


def test_sessions_lists_paired_devices(runner: CliRunner, store: SessionStore) -> None:
    challenge = store.pair_init(label="phone")
    store.pair_approve(challenge.challenge_id)
    _, token = store.pair_poll(challenge.challenge_id)
    assert token is not None
    result = runner.invoke(app, ["auth", "sessions"])
    assert result.exit_code == 0
    assert "phone" in result.output


def test_sessions_shows_verified_email_instead_of_numeric_sub(
    runner: CliRunner, store: SessionStore
) -> None:
    store.mint_human(
        "browser (oidc)",
        subject="108291048291048291048",
        issuer="https://id.example.com",
        email="alice@example.com",
    )
    result = runner.invoke(app, ["auth", "sessions"])
    assert result.exit_code == 0
    assert "alice@example.com" in result.output
    assert "108291048291048291048" not in result.output


def test_revoke_drops_a_session(runner: CliRunner, store: SessionStore) -> None:
    challenge = store.pair_init(label="phone")
    store.pair_approve(challenge.challenge_id)
    _, token = store.pair_poll(challenge.challenge_id)
    assert token is not None
    sessions = store.list_sessions()
    assert len(sessions) == 1
    sid: UUID = sessions[0].session_id
    result = runner.invoke(app, ["auth", "revoke", str(sid)])
    assert result.exit_code == 0
    assert SessionStore().list_sessions() == []


def test_cli_login_opens_dashboard_challenge_and_saves_session(
    runner: CliRunner, tmp_state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del tmp_state_dir
    polls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal polls
        if request.method == "POST" and request.url.path == "/auth/pair":
            payload = json.loads(request.content)
            assert payload == {"label": "laptop-cli", "purpose": "login"}
            return httpx.Response(
                200,
                json={
                    "challenge_id": "11111111-1111-1111-1111-111111111111",
                    "label": "laptop-cli",
                    "code": "ABCD-EFGH",
                    "created_at": "2026-12-07T00:00:00Z",
                    "expires_at": "2026-12-07T00:05:00Z",
                    "state": "pending",
                    "purpose": "login",
                },
            )
        if request.method == "GET" and request.url.path.startswith("/auth/pair/"):
            polls += 1
            if polls == 1:
                return httpx.Response(
                    200,
                    json={
                        "challenge_id": "11111111-1111-1111-1111-111111111111",
                        "state": "pending",
                        "token": None,
                        "expires_at": None,
                    },
                )
            return httpx.Response(
                200,
                json={
                    "challenge_id": "11111111-1111-1111-1111-111111111111",
                    "state": "consumed",
                    "token": "grove_v1_test_cli_bearer",
                    "expires_at": "2027-01-06T00:00:00Z",
                    "subject": "sub-123",
                    "email": "alice@example.com",
                },
            )
        return httpx.Response(404)

    real_client = httpx.Client
    monkeypatch.setattr(
        "grove.tui.cli_login.httpx.Client",
        lambda **kw: real_client(transport=httpx.MockTransport(handler)),
    )
    monkeypatch.setattr("grove.tui.cli_login.time.sleep", lambda _s: None)

    result = runner.invoke(
        app,
        [
            "auth",
            "login",
            "--daemon",
            "http://127.0.0.1:7421",
            "--web",
            "https://grove.example.com",
            "--label",
            "laptop-cli",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "ABCD-EFGH" in result.output
    assert (
        "https://grove.example.com/auth/cli?challenge=11111111-1111-1111-1111-111111111111"
        in result.output
    )
    assert "signed in as alice@example.com" in result.output
    saved = json.loads(paths.user_login_path().read_text())
    assert saved == {"token": "grove_v1_test_cli_bearer"}


def test_cli_token_create_list_and_revoke(
    runner: CliRunner, tmp_state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del tmp_state_dir
    paths.write_atomic(
        paths.user_login_path(), json.dumps({"token": "grove_v1_saved_human"}), mode=0o600
    )
    seen: list[tuple[str, str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, request.headers.get("authorization")))
        if request.method == "POST" and request.url.path == "/auth/tokens":
            body = json.loads(request.content)
            assert body == {"label": "ci-runner", "expires_in_days": 14}
            return httpx.Response(
                200,
                json={
                    "session_id": "22222222-2222-2222-2222-222222222222",
                    "label": "ci-runner",
                    "token": "grove_v1_minted_api_token",
                    "created_at": "2026-12-07T00:00:00Z",
                    "expires_at": "2026-12-21T00:00:00Z",
                    "subject": "sub-123",
                    "email": "alice@example.com",
                },
            )
        if request.method == "GET" and request.url.path == "/auth/sessions":
            return httpx.Response(
                200,
                json=[
                    {
                        "session_id": "22222222-2222-2222-2222-222222222222",
                        "label": "ci-runner",
                        "created_at": "2026-12-07T00:00:00Z",
                        "expires_at": "2026-12-21T00:00:00Z",
                        "last_seen_at": "2026-12-07T00:00:00Z",
                        "revoked": False,
                        "subject": "sub-123",
                        "email": "alice@example.com",
                        "sliding": False,
                    }
                ],
            )
        if request.method == "DELETE" and request.url.path.startswith("/auth/sessions/"):
            return httpx.Response(204)
        return httpx.Response(404)

    real_client = httpx.Client
    monkeypatch.setattr(
        "grove.tui.cli_login.httpx.Client",
        lambda **kw: real_client(transport=httpx.MockTransport(handler)),
    )

    created = runner.invoke(app, ["auth", "token", "create", "ci-runner", "--expires-days", "14"])
    assert created.exit_code == 0, created.output
    assert "grove_v1_minted_api_token" in created.output

    listed = runner.invoke(app, ["auth", "token", "list"])
    assert listed.exit_code == 0, listed.output
    assert "ci-runner" in listed.output
    assert "kind=token" in listed.output

    revoked = runner.invoke(
        app, ["auth", "token", "revoke", "22222222-2222-2222-2222-222222222222"]
    )
    assert revoked.exit_code == 0, revoked.output
    assert all(auth_hdr == "Bearer grove_v1_saved_human" for _, _, auth_hdr in seen)
