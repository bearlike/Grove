"""#965: who is calling, from an OIDC ID token or a Grove bearer, and whose workspaces they see."""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from joserfc import jwt
from joserfc.jwk import KeySet, RSAKey

from grove.core.auth import SessionStore
from grove.core.config import GroveConfig, OidcConfig
from grove.core.contracts.mailboxes import HumanMailboxAddress
from grove.core.errors import AuthInvalidToken
from grove.core.store import JsonWorkspaceStore
from grove.daemon import build_app
from grove.daemon.oidc import OidcVerifier
from tests.conftest import FakeTmux

ISSUER = "https://id.example.com"
CLIENT = "grove-test"
KEY = RSAKey.generate_key(2048, parameters={"kid": "k1"})
_REAL_CLIENT = httpx.Client


def _issuer() -> httpx.Client:
    """An in-memory OIDC issuer: discovery plus a JWKS holding :data:`KEY`."""
    jwks = KeySet([KEY]).as_dict(private=False)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("openid-configuration"):
            return httpx.Response(200, json={"issuer": ISSUER, "jwks_uri": f"{ISSUER}/jwks"})
        return httpx.Response(200, json=jwks)

    return _REAL_CLIENT(transport=httpx.MockTransport(handler))


def _id_token(
    sub: str = "alice",
    *,
    aud: str = CLIENT,
    exp_in: int = 600,
    email: str | None = None,
    email_verified: object = None,
) -> str:
    claims: dict[str, object] = {
        "iss": ISSUER,
        "sub": sub,
        "aud": aud,
        "exp": int(time.time()) + exp_in,
    }
    if email is not None:
        claims["email"] = email
    if email_verified is not None:
        claims["email_verified"] = email_verified
    return jwt.encode({"alg": "RS256", "kid": "k1"}, claims, KEY)


def test_a_valid_id_token_names_a_human_principal() -> None:
    verifier = OidcVerifier(OidcConfig(issuer=ISSUER, client_id=CLIENT), client=_issuer())
    principal = verifier.verify(_id_token("alice"))
    assert (principal.subject, principal.issuer, principal.kind) == ("alice", ISSUER, "human")
    assert principal.mailbox == HumanMailboxAddress.of(ISSUER, "alice")


@pytest.mark.parametrize(
    "token",
    [_id_token(aud="other"), _id_token(exp_in=-60)],
    # Stable ids: the token is minted per collection, and the CI census matches
    # test ids across two collections.
    ids=["wrong-audience", "expired"],
)
def test_a_token_for_another_audience_or_already_expired_is_refused(token: str) -> None:
    verifier = OidcVerifier(OidcConfig(issuer=ISSUER, client_id=CLIENT), client=_issuer())
    with pytest.raises(AuthInvalidToken):
        verifier.verify(token)


@pytest.fixture
def app_parts(
    tmp_state_dir: Path,
    tmp_path: Path,
    tmp_repo: Path,
    fake_tmux: FakeTmux,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[TestClient, SessionStore, JsonWorkspaceStore]:
    del fake_tmux, tmp_state_dir
    monkeypatch.setattr("grove.daemon.oidc.httpx.Client", lambda **_kw: _issuer())
    cfg = GroveConfig.model_validate(
        {
            "auth": {"oidc": {"issuer": ISSUER, "client_id": CLIENT}},
            "reaper": {"enabled": False},
            "container": {"enabled": False},
        }
    )
    store = JsonWorkspaceStore(path=tmp_path / "state.json")
    auth = SessionStore(path=tmp_path / "auth.json")
    return TestClient(build_app(cfg=cfg, store=store, auth_store=auth)), auth, store


def test_sign_in_mints_a_bearer_whose_creates_and_listing_are_the_persons(
    app_parts: tuple[TestClient, SessionStore, JsonWorkspaceStore], tmp_repo: Path
) -> None:
    client, auth, store = app_parts
    signed = client.post("/auth/oidc/session", json={"id_token": _id_token("alice")})
    assert signed.status_code == 200, signed.text
    alice = {"authorization": f"Bearer {signed.json()['token']}"}
    assert client.get("/auth/sessions/me", headers=alice).json()["subject"] == "alice"

    created = client.post(
        "/workspaces",
        headers=alice,
        json={"agent_name": "claude", "title": "mine", "repo_root": str(tmp_repo)},
    )
    assert created.status_code == 200, created.text
    assert created.json()["created_by"] == "alice"
    assert created.json()["owner_id"] == HumanMailboxAddress.of(ISSUER, "alice").user_id
    # Somebody else's workspace, and a legacy record that decodes as the local user.
    other = store.get(created.json()["id"])
    store.save(replace(other, id="b" * 32, tmux_session="other", created_by="bob"))

    mine = client.get("/workspaces", headers=alice).json()
    everyone = client.get("/workspaces", params={"creator": "all"}, headers=alice).json()
    assert [w["created_by"] for w in mine] == ["alice"]
    assert sorted(w["created_by"] for w in everyone) == ["alice", "bob"]
    # A paired local user sees only the local user's work by default.
    local = {"authorization": f"Bearer {auth.mint_local('local-test')}"}
    assert client.get("/workspaces", headers=local).json() == []


def _federated_client(tmp_path: Path, sessions: SessionStore, **extra: object) -> TestClient:
    """A hub daemon over ``sessions``; ``extra`` adds config sections beside the federation."""
    cfg = GroveConfig.model_validate(
        {
            "federation": {"enabled": True, "node": {"role": "hub"}},
            "reaper": {"enabled": False},
            **extra,
        }
    )
    return TestClient(
        build_app(cfg=cfg, store=JsonWorkspaceStore(path=tmp_path / "s.json"), auth_store=sessions)
    )


def test_a_federation_whose_people_sign_in_refuses_paired_devices_but_admits_host_and_people(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("grove.daemon.oidc.httpx.Client", lambda **_kw: _issuer())
    auth = SessionStore(path=tmp_path / "auth.json")
    # Mint a paired device BEFORE federation+OIDC starts, as if paired earlier.
    challenge = auth.pair_init(label="old-laptop")
    auth.pair_approve(challenge.challenge_id)
    _, paired_token = auth.pair_poll(challenge.challenge_id)
    assert paired_token is not None

    client = _federated_client(
        tmp_path, auth, auth={"oidc": {"issuer": ISSUER, "client_id": CLIENT}}
    )
    # New device pairing is refused with 409 auth_mode_conflict.
    pair_attempt = client.post("/auth/pair", json={"label": "laptop"})
    assert pair_attempt.status_code == 409
    assert pair_attempt.json()["detail"]["error"] == "auth_mode_conflict"

    # An existing paired device bearer is refused with 409 auth_mode_conflict.
    paired_resp = client.get("/workspaces", headers={"authorization": f"Bearer {paired_token}"})
    assert paired_resp.status_code == 409
    assert paired_resp.json()["detail"]["error"] == "auth_mode_conflict"

    # Host-local bearers keep working: workers, federation forwarding, and `grove node token`.
    worker = {"authorization": f"Bearer {auth.mint_local('native-worker-12345678')}"}
    forward = {"authorization": f"Bearer {auth.mint_local('federation-forward')}"}
    host_cli = {"authorization": f"Bearer {auth.mint_local('local-node')}"}
    assert client.get("/workspaces", headers=worker).status_code == 200
    assert client.get("/workspaces", headers=forward).status_code == 200
    assert client.post("/nodes/token", headers=host_cli).status_code == 200

    # A signed-in person's bearer succeeds.
    signed = client.post("/auth/oidc/session", json={"id_token": _id_token("alice")})
    assert signed.status_code == 200, signed.text
    alice = {"authorization": f"Bearer {signed.json()['token']}"}
    assert client.get("/workspaces", headers=alice).status_code == 200


def test_a_federation_with_no_issuer_is_one_persons_machines(tmp_path: Path) -> None:
    # Refusing the local user here left a daemon nobody could reach: with no
    # issuer every bearer is local, so `grove node token` itself was refused.
    auth = SessionStore(path=tmp_path / "auth.json")
    client = _federated_client(tmp_path, auth)
    assert client.post("/auth/pair", json={"label": "laptop"}).status_code == 200
    local = {"authorization": f"Bearer {auth.mint_local('local-test')}"}
    assert client.get("/workspaces", headers=local).status_code == 200
    assert client.post("/nodes/token", headers=local).status_code == 200


def test_oidc_allowlist_admits_matching_domain_or_email_and_refuses_others() -> None:
    verifier = OidcVerifier(
        OidcConfig(
            issuer=ISSUER,
            client_id=CLIENT,
            allowed_domains=["Example.COM"],
            allowed_emails=["Contractor@Partner.Example"],
        ),
        client=_issuer(),
    )
    # Matching domain (case-insensitive) with verified email succeeds.
    assert (
        verifier.verify(_id_token("u1", email="Alice@example.com", email_verified=True)).subject
        == "u1"
    )
    # Matching exact email outside allowed_domains succeeds.
    assert (
        verifier.verify(
            _id_token("u2", email="contractor@partner.example", email_verified=True)
        ).subject
        == "u2"
    )
    # Unlisted email is refused.
    with pytest.raises(AuthInvalidToken, match="allowlist"):
        verifier.verify(_id_token("u3", email="stranger@other.example", email_verified=True))
    # Missing email is refused.
    with pytest.raises(AuthInvalidToken, match="email"):
        verifier.verify(_id_token("u4"))
    # Unverified email (False, missing, or truthy non-bool string) is refused.
    for verified in (False, None, "true", 1):
        with pytest.raises(AuthInvalidToken, match="verified"):
            verifier.verify(_id_token("u5", email="alice@example.com", email_verified=verified))


def test_oidc_allowlist_refuses_unlisted_user_at_session_exchange(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("grove.daemon.oidc.httpx.Client", lambda **_kw: _issuer())
    auth = SessionStore(path=tmp_path / "auth.json")
    client = _federated_client(
        tmp_path,
        auth,
        auth={
            "oidc": {
                "issuer": ISSUER,
                "client_id": CLIENT,
                "allowed_domains": ["example.com"],
            }
        },
    )
    refused = client.post(
        "/auth/oidc/session",
        json={"id_token": _id_token("u1", email="outsider@other.example", email_verified=True)},
    )
    assert refused.status_code == 401
    admitted = client.post(
        "/auth/oidc/session",
        json={"id_token": _id_token("u2", email="alice@example.com", email_verified=True)},
    )
    assert admitted.status_code == 200


def test_sign_in_stores_verified_email_for_display_while_keying_on_issuer_and_sub(
    app_parts: tuple[TestClient, SessionStore, JsonWorkspaceStore], tmp_repo: Path
) -> None:
    client, _auth, _store = app_parts
    sub = "108291048291048291048"
    signed = client.post(
        "/auth/oidc/session",
        json={
            "id_token": _id_token(sub, email="Alice@Example.COM", email_verified=True),
            "label": "browser",
        },
    )
    assert signed.status_code == 200, signed.text
    body = signed.json()
    assert body["subject"] == sub
    assert body["email"] == "alice@example.com"

    headers = {"authorization": f"Bearer {body['token']}"}
    me = client.get("/auth/sessions/me", headers=headers).json()
    assert me["subject"] == sub
    assert me["email"] == "alice@example.com"

    # Unverified email is not stored as the person's display email.
    unverified = client.post(
        "/auth/oidc/session",
        json={
            "id_token": _id_token("99999", email="spoof@example.com", email_verified=False),
            "label": "browser",
        },
    )
    assert unverified.status_code == 200
    assert unverified.json()["email"] is None

    # Identity key stays sub, so creating a workspace records sub, not email.
    created = client.post(
        "/workspaces",
        headers=headers,
        json={"agent_name": "claude", "title": "email-display", "repo_root": str(tmp_repo)},
    )
    assert created.status_code == 200, created.text
    assert created.json()["created_by"] == sub


def test_browser_approved_terminal_login_works_under_federated_oidc_while_pairing_stays_host_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("grove.daemon.oidc.httpx.Client", lambda **_kw: _issuer())
    auth = SessionStore(path=tmp_path / "auth.json")
    client = _federated_client(
        tmp_path, auth, auth={"oidc": {"issuer": ISSUER, "client_id": CLIENT}}
    )
    # 1. CLI starts a login challenge (allowed even when people_only refuses device pairing).
    started = client.post("/auth/pair", json={"label": "cli-laptop", "purpose": "login"})
    assert started.status_code == 200, started.text
    challenge_id = started.json()["challenge_id"]
    assert started.json()["purpose"] == "login"

    # 2. Unauthenticated or non-human callers cannot approve a terminal sign-in.
    assert client.post(f"/auth/login/{challenge_id}/approve").status_code == 401
    host_headers = {"authorization": f"Bearer {auth.mint_local('local-cli')}"}
    local_approve = client.post(f"/auth/login/{challenge_id}/approve", headers=host_headers)
    assert local_approve.status_code == 409
    assert local_approve.json()["detail"]["error"] == "auth_mode_conflict"

    # 3. Signed-in person inspects and approves their own terminal sign-in.
    signed = client.post(
        "/auth/oidc/session",
        json={"id_token": _id_token("sub-alice", email="alice@example.com", email_verified=True)},
    )
    alice_headers = {"authorization": f"Bearer {signed.json()['token']}"}
    fetched = client.get(f"/auth/login/{challenge_id}", headers=alice_headers)
    assert fetched.status_code == 200
    assert fetched.json()["code"] == started.json()["code"]

    # Device pairing challenges cannot be read or approved through the login routes.
    pair_ch = auth.pair_init(label="rogue-device")
    assert (
        client.get(f"/auth/login/{pair_ch.challenge_id}", headers=alice_headers).status_code == 404
    )
    bad_approve = client.post(f"/auth/login/{pair_ch.challenge_id}/approve", headers=alice_headers)
    assert bad_approve.status_code == 409
    assert bad_approve.json()["detail"]["error"] == "auth_mode_conflict"

    # 4. Approving the login challenge lets the CLI's poll consume a human session once.
    assert (
        client.post(f"/auth/login/{challenge_id}/approve", headers=alice_headers).status_code == 204
    )
    polled = client.get(f"/auth/pair/{challenge_id}")
    assert polled.status_code == 200
    body = polled.json()
    assert body["state"] == "consumed"
    assert body["subject"] == "sub-alice"
    assert body["email"] == "alice@example.com"
    cli_headers = {"authorization": f"Bearer {body['token']}"}
    me = client.get("/auth/sessions/me", headers=cli_headers).json()
    assert (me["subject"], me["email"]) == ("sub-alice", "alice@example.com")
    # Single-use: second poll returns no token.
    assert client.get(f"/auth/pair/{challenge_id}").json()["token"] is None


def test_login_challenge_is_refused_when_oidc_is_not_configured(tmp_path: Path) -> None:
    auth = SessionStore(path=tmp_path / "auth.json")
    client = _federated_client(tmp_path, auth)
    resp = client.post("/auth/pair", json={"label": "cli", "purpose": "login"})
    assert resp.status_code == 404
    assert resp.json()["detail"]["error"] == "oidc_not_configured"


def test_personal_api_tokens_and_per_person_session_scoping(
    app_parts: tuple[TestClient, SessionStore, JsonWorkspaceStore], tmp_repo: Path
) -> None:
    client, auth, _store = app_parts
    # Sign in Alice and Bob, plus a host-local session.
    alice_signin = client.post(
        "/auth/oidc/session",
        json={
            "id_token": _id_token("sub-alice", email="alice@example.com", email_verified=True),
            "label": "alice-browser",
        },
    )
    bob_signin = client.post(
        "/auth/oidc/session",
        json={
            "id_token": _id_token("sub-bob", email="bob@example.com", email_verified=True),
            "label": "bob-browser",
        },
    )
    alice_h = {"authorization": f"Bearer {alice_signin.json()['token']}"}
    bob_h = {"authorization": f"Bearer {bob_signin.json()['token']}"}
    local_token = auth.mint_local("host-cli")
    local_h = {"authorization": f"Bearer {local_token}"}
    local_session_id = str(auth.validate(local_token).session_id)

    # Non-human local caller cannot mint a personal API token.
    local_mint = client.post(
        "/auth/tokens", headers=local_h, json={"label": "nope", "expires_in_days": 7}
    )
    assert local_mint.status_code == 409
    assert local_mint.json()["detail"]["error"] == "auth_mode_conflict"

    # Alice mints a named, expiring API token for herself.
    created = client.post(
        "/auth/tokens", headers=alice_h, json={"label": "ci-runner", "expires_in_days": 14}
    )
    assert created.status_code == 200, created.text
    tok_body = created.json()
    assert tok_body["label"] == "ci-runner"
    assert tok_body["subject"] == "sub-alice"
    assert tok_body["email"] == "alice@example.com"
    api_h = {"authorization": f"Bearer {tok_body['token']}"}

    # The API token validates on the same bearer path and attributes workspaces to Alice.
    me = client.get("/auth/sessions/me", headers=api_h).json()
    assert me["label"] == "ci-runner"
    assert me["sliding"] is False
    assert me["email"] == "alice@example.com"
    ws = client.post(
        "/workspaces",
        headers=api_h,
        json={"agent_name": "claude", "title": "from-token", "repo_root": str(tmp_repo)},
    )
    assert ws.status_code == 200, ws.text
    assert ws.json()["created_by"] == "sub-alice"

    # Per-person scoping: Alice sees only Alice's sessions; host sees all.
    alice_sessions = client.get("/auth/sessions", headers=alice_h).json()
    assert {s["label"] for s in alice_sessions} == {"alice-browser", "ci-runner"}
    bob_sessions = client.get("/auth/sessions", headers=bob_h).json()
    assert {s["label"] for s in bob_sessions} == {"bob-browser"}
    host_sessions = client.get("/auth/sessions", headers=local_h).json()
    assert {"alice-browser", "ci-runner", "bob-browser", "host-cli"}.issubset(
        {s["label"] for s in host_sessions}
    )

    # Alice cannot revoke Bob's session or a host-local session (404, both stay live).
    bob_id = bob_sessions[0]["session_id"]
    assert client.delete(f"/auth/sessions/{bob_id}", headers=alice_h).status_code == 404
    assert client.delete(f"/auth/sessions/{local_session_id}", headers=alice_h).status_code == 404
    assert client.get("/auth/sessions/me", headers=bob_h).status_code == 200
    assert client.get("/auth/sessions/me", headers=local_h).status_code == 200

    # Alice revokes her own API token; it immediately stops working.
    assert (
        client.delete(f"/auth/sessions/{tok_body['session_id']}", headers=alice_h).status_code
        == 204
    )
    assert client.get("/auth/sessions/me", headers=api_h).status_code == 401
