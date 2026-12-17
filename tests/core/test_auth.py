"""Unit tests for ``grove.core.auth.SessionStore``.

Pin the state-machine semantics (pair_init / approve / deny / poll / consume),
the persistence shape, sliding TTLs, GC, rate limits, and tamper resistance.
Side effects (clock, RNG, file path) are injected so the tests run hermetic.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from grove.core.auth import (
    TOKEN_PREFIX,
    ChallengePurpose,
    ChallengeState,
    Session,
    SessionOrigin,
    SessionStore,
)
from grove.core.errors import (
    AuthInvalidToken,
    AuthModeConflict,
    AuthRateLimited,
    AuthStoreUnreadable,
    GroveError,
    PairingAlreadyResolved,
    PairingNotFound,
    SessionNotFound,
)


@pytest.fixture
def store_path(tmp_path: Path) -> Path:
    return tmp_path / "auth.json"


class _ManualClock:
    """Deterministic clock for the store. Tests advance it explicitly."""

    def __init__(self, *, start: datetime | None = None) -> None:
        self._now = start or datetime(2026, 5, 9, 12, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self._now

    def advance(self, delta: timedelta) -> None:
        self._now += delta


def _fresh_store(
    path: Path,
    *,
    clock: _ManualClock | None = None,
    pair_init_per_minute: int = 5,
    pair_poll_per_minute: int = 60,
    session_ttl: timedelta = timedelta(days=30),
    pairing_ttl: timedelta = timedelta(minutes=5),
) -> tuple[SessionStore, _ManualClock]:
    clk = clock or _ManualClock()
    rng = secrets.SystemRandom()
    return (
        SessionStore(
            path=path,
            session_ttl=session_ttl,
            pairing_ttl=pairing_ttl,
            pair_init_per_minute=pair_init_per_minute,
            pair_poll_per_minute=pair_poll_per_minute,
            clock=clk,
            rng=rng,
        ),
        clk,
    )


def _pair(store: SessionStore, label: str) -> Session:
    """One paired session through the real pairing flow."""
    challenge = store.pair_init(label=label)
    store.pair_approve(challenge.challenge_id)
    _, token = store.pair_poll(challenge.challenge_id)
    assert token is not None
    return store.validate(token)


# ─── pair_init ──────────────────────────────────────────────────────────────


def test_pair_init_creates_pending_challenge_with_uppercase_dashed_code(store_path: Path) -> None:
    store, _ = _fresh_store(store_path)
    challenge = store.pair_init(label="Alice's iPhone")
    assert challenge.state == ChallengeState.PENDING
    assert challenge.label == "Alice's iPhone"
    # Code is XXXX-XXXX from the safe alphabet.
    raw = challenge.code.replace("-", "")
    assert len(raw) == 8
    assert all(c in "BCDFGHJKMNPQRSTVWXYZ23456789" for c in raw)
    assert challenge.code[4] == "-"


def test_pair_init_persists_challenge_to_disk(store_path: Path) -> None:
    store, _ = _fresh_store(store_path)
    challenge = store.pair_init(label="phone")
    assert store_path.exists()
    # A fresh store loaded from the same path sees the challenge.
    other, _ = _fresh_store(store_path)
    pending = other.list_pending_challenges()
    assert [c.challenge_id for c in pending] == [challenge.challenge_id]


def test_pair_init_rejects_empty_or_too_long_label(store_path: Path) -> None:
    store, _ = _fresh_store(store_path)
    with pytest.raises(GroveError):
        store.pair_init(label="   ")
    with pytest.raises(GroveError):
        store.pair_init(label="x" * 200)


def test_pair_init_strips_label_whitespace(store_path: Path) -> None:
    store, _ = _fresh_store(store_path)
    challenge = store.pair_init(label="  laptop  ")
    assert challenge.label == "laptop"


def test_pair_init_rate_limits_per_source_address(store_path: Path) -> None:
    store, _ = _fresh_store(store_path, pair_init_per_minute=2)
    store.pair_init(label="a", requester_addr="10.0.0.1")
    store.pair_init(label="b", requester_addr="10.0.0.1")
    with pytest.raises(AuthRateLimited):
        store.pair_init(label="c", requester_addr="10.0.0.1")
    # Different source has its own bucket.
    store.pair_init(label="d", requester_addr="10.0.0.2")


def test_pair_init_local_caller_bypasses_rate_limit(store_path: Path) -> None:
    """In-process callers (CLI / tests) pass requester_addr=None — no limit."""
    store, _ = _fresh_store(store_path, pair_init_per_minute=1)
    for i in range(10):
        store.pair_init(label=f"local-{i}")  # no requester_addr


# ─── approve / deny ─────────────────────────────────────────────────────────


def test_pair_approve_transitions_pending_to_approved(store_path: Path) -> None:
    store, _ = _fresh_store(store_path)
    c = store.pair_init(label="phone")
    approved = store.pair_approve(c.challenge_id)
    assert approved.state == ChallengeState.APPROVED


def test_pair_approve_idempotent_on_already_approved(store_path: Path) -> None:
    store, _ = _fresh_store(store_path)
    c = store.pair_init(label="phone")
    store.pair_approve(c.challenge_id)
    again = store.pair_approve(c.challenge_id)
    assert again.state == ChallengeState.APPROVED


def test_pair_approve_rejects_terminal_states(store_path: Path) -> None:
    store, _ = _fresh_store(store_path)
    c = store.pair_init(label="phone")
    store.pair_deny(c.challenge_id)
    with pytest.raises(PairingAlreadyResolved):
        store.pair_approve(c.challenge_id)


def test_pair_deny_transitions_pending_to_denied(store_path: Path) -> None:
    store, _ = _fresh_store(store_path)
    c = store.pair_init(label="phone")
    denied = store.pair_deny(c.challenge_id)
    assert denied.state == ChallengeState.DENIED


def test_pair_approve_unknown_id_raises(store_path: Path) -> None:
    store, _ = _fresh_store(store_path)
    with pytest.raises(PairingNotFound):
        store.pair_approve(uuid4())


# ─── poll / consume ─────────────────────────────────────────────────────────


def test_pair_poll_pending_returns_no_token(store_path: Path) -> None:
    store, _ = _fresh_store(store_path)
    c = store.pair_init(label="phone")
    challenge, token = store.pair_poll(c.challenge_id)
    assert challenge.state == ChallengeState.PENDING
    assert token is None


def test_pair_poll_after_approve_mints_token_once(store_path: Path) -> None:
    store, _ = _fresh_store(store_path)
    c = store.pair_init(label="phone")
    store.pair_approve(c.challenge_id)
    challenge, token = store.pair_poll(c.challenge_id)
    assert challenge.state == ChallengeState.CONSUMED
    assert token is not None
    assert token.startswith(TOKEN_PREFIX)
    # Second poll returns no token — token is single-use.
    challenge2, token2 = store.pair_poll(c.challenge_id)
    assert challenge2.state == ChallengeState.CONSUMED
    assert token2 is None


def test_pair_poll_session_is_persisted_with_hash_only(store_path: Path) -> None:
    store, _ = _fresh_store(store_path)
    c = store.pair_init(label="phone")
    store.pair_approve(c.challenge_id)
    _, token = store.pair_poll(c.challenge_id)
    assert token is not None
    sessions = store.list_sessions()
    assert len(sessions) == 1
    assert sessions[0].label == "phone"
    # Persisted file contains only the hash, never the plaintext.
    raw = store_path.read_text()
    assert token not in raw
    # SHA-256 hex is 64 chars — sanity-check it's there.
    assert sessions[0].token_hash and len(sessions[0].token_hash) == 64


def test_pair_poll_denied_returns_denied_no_token(store_path: Path) -> None:
    store, _ = _fresh_store(store_path)
    c = store.pair_init(label="phone")
    store.pair_deny(c.challenge_id)
    challenge, token = store.pair_poll(c.challenge_id)
    assert challenge.state == ChallengeState.DENIED
    assert token is None


def test_pair_poll_expired_returns_expired_no_token(store_path: Path) -> None:
    store, clock = _fresh_store(store_path, pairing_ttl=timedelta(minutes=5))
    c = store.pair_init(label="phone")
    clock.advance(timedelta(minutes=10))
    challenge, token = store.pair_poll(c.challenge_id)
    assert challenge.state == ChallengeState.EXPIRED
    assert token is None


def test_pair_poll_rate_limits_per_source(store_path: Path) -> None:
    store, _ = _fresh_store(store_path, pair_poll_per_minute=2)
    c = store.pair_init(label="phone")
    store.pair_poll(c.challenge_id, requester_addr="1.1.1.1")
    store.pair_poll(c.challenge_id, requester_addr="1.1.1.1")
    with pytest.raises(AuthRateLimited):
        store.pair_poll(c.challenge_id, requester_addr="1.1.1.1")


# ─── validate / revoke ──────────────────────────────────────────────────────


def test_validate_returns_session_for_valid_token(store_path: Path) -> None:
    store, _ = _fresh_store(store_path)
    c = store.pair_init(label="phone")
    store.pair_approve(c.challenge_id)
    _, token = store.pair_poll(c.challenge_id)
    assert token is not None
    session = store.validate(token)
    assert session.label == "phone"


def test_validate_rejects_malformed_token(store_path: Path) -> None:
    store, _ = _fresh_store(store_path)
    with pytest.raises(AuthInvalidToken):
        store.validate("not-a-token")
    with pytest.raises(AuthInvalidToken):
        store.validate("")
    with pytest.raises(AuthInvalidToken):
        store.validate("grove_v0_oldformat")


def test_validate_rejects_unknown_token(store_path: Path) -> None:
    store, _ = _fresh_store(store_path)
    with pytest.raises(AuthInvalidToken):
        store.validate(f"{TOKEN_PREFIX}aaaaaaaa")


def test_validate_rejects_revoked_session(store_path: Path) -> None:
    store, _ = _fresh_store(store_path)
    c = store.pair_init(label="phone")
    store.pair_approve(c.challenge_id)
    _, token = store.pair_poll(c.challenge_id)
    assert token is not None
    sess = store.validate(token)
    store.revoke(sess.session_id)
    with pytest.raises(AuthInvalidToken):
        store.validate(token)


def test_validate_rejects_expired_session(store_path: Path) -> None:
    store, clock = _fresh_store(store_path, session_ttl=timedelta(hours=1))
    c = store.pair_init(label="phone")
    store.pair_approve(c.challenge_id)
    _, token = store.pair_poll(c.challenge_id)
    assert token is not None
    clock.advance(timedelta(hours=2))
    with pytest.raises(AuthInvalidToken):
        store.validate(token)


def test_validate_slides_session_expiry_on_each_call(store_path: Path) -> None:
    """Each ``validate()`` outside the throttle window pushes ``expires_at`` forward."""
    store, clock = _fresh_store(store_path, session_ttl=timedelta(hours=1))
    c = store.pair_init(label="phone")
    store.pair_approve(c.challenge_id)
    _, token = store.pair_poll(c.challenge_id)
    assert token is not None
    first_session = store.validate(token)
    initial_expiry = first_session.expires_at

    clock.advance(timedelta(minutes=2))  # past the 60-second write-throttle
    refreshed = store.validate(token)
    assert refreshed.expires_at > initial_expiry


def test_revoke_unknown_session_raises(store_path: Path) -> None:
    store, _ = _fresh_store(store_path)
    with pytest.raises(SessionNotFound):
        store.revoke(uuid4())


# ─── persistence + GC ───────────────────────────────────────────────────────


def test_store_persists_sessions_across_instances(store_path: Path) -> None:
    a, _ = _fresh_store(store_path)
    c = a.pair_init(label="phone")
    a.pair_approve(c.challenge_id)
    _, token = a.pair_poll(c.challenge_id)
    assert token is not None

    b, _ = _fresh_store(store_path)
    sess = b.validate(token)
    assert sess.label == "phone"


def test_gc_drops_stale_terminal_challenges(store_path: Path) -> None:
    store, clock = _fresh_store(store_path, pairing_ttl=timedelta(minutes=5))
    c = store.pair_init(label="phone")
    store.pair_deny(c.challenge_id)
    clock.advance(timedelta(minutes=15))
    # A read after the GC window cleans it up.
    assert store.list_pending_challenges() == []
    # Subsequent get_challenge raises (record purged).
    with pytest.raises(PairingNotFound):
        store.get_challenge(c.challenge_id)


def test_pending_challenge_promotes_to_expired_after_ttl(store_path: Path) -> None:
    store, clock = _fresh_store(store_path, pairing_ttl=timedelta(minutes=5))
    c = store.pair_init(label="phone")
    clock.advance(timedelta(minutes=6))
    # Pending challenge past TTL is reported as EXPIRED, not PENDING.
    fetched = store.get_challenge(c.challenge_id)
    assert fetched.state == ChallengeState.EXPIRED


def test_disk_file_does_not_contain_plaintext_token(store_path: Path) -> None:
    """The strongest tamper invariant — what's on disk is never a credential."""
    store, _ = _fresh_store(store_path)
    c = store.pair_init(label="phone")
    store.pair_approve(c.challenge_id)
    _, token = store.pair_poll(c.challenge_id)
    assert token is not None
    contents = store_path.read_text()
    assert token not in contents
    assert TOKEN_PREFIX not in contents


def test_gc_drops_an_expired_session_that_was_never_revoked(store_path: Path) -> None:
    """The prune must keep exactly the sessions it is written to drop.

    ``expires_at > now or revoked_at is None`` would keep every expired session
    that nobody explicitly revoked — i.e. all of them, since expiry is how a
    session normally ends — so the file would only grow and ``validate``'s
    O(N) scan pays for it on every authenticated request.
    """
    store, clock = _fresh_store(store_path, session_ttl=timedelta(hours=1))
    for label in ("phone", "laptop"):
        _pair(store, label)
    assert len(store.list_sessions(include_revoked=True)) == 2

    clock.advance(timedelta(hours=2))
    assert store.list_sessions(include_revoked=True) == []


def test_a_revoked_session_is_pruned_after_a_day_not_after_its_ttl(store_path: Path) -> None:
    """A revoked bearer can never validate, so its TTL is not a reason to keep it.

    Measured 2026-10-15: 9,953 of 10,812 sessions in one host's file were
    revoked and unexpired, because `mint_local` retires an abandoned
    `local-mailbox` session on every send and the prune waited 30 days for
    each. It stays listable for a day, so the device view still shows a recent
    revocation, and then it goes.
    """
    store, clock = _fresh_store(store_path, session_ttl=timedelta(days=30))
    kept = _pair(store, "kept")
    revoked = _pair(store, "revoked")
    store.revoke(revoked.session_id)
    assert {s.label for s in store.list_sessions(include_revoked=True)} == {"kept", "revoked"}

    clock.advance(SessionStore.REVOKED_RETENTION + timedelta(minutes=1))
    assert [s.session_id for s in store.list_sessions(include_revoked=True)] == [kept.session_id]
    # The prune reaches disk on the next write, not only the read view.
    store.pair_init(label="any write")
    assert str(revoked.session_id) not in store_path.read_text()


def test_a_damaged_auth_file_is_a_typed_storage_fault_carrying_no_path(
    store_path: Path,
) -> None:
    """A storage fault must not be reported as the CALLER's label being invalid.

    ``pair_init``'s bare-``GroveError`` arm is the label rules only; a storage
    fault needs its own type or the two are indistinguishable at the route. The
    path stays out of the message because the endpoint that surfaces it
    (``POST /auth/pair``) is unauthenticated by design — it goes to the log.
    """
    store, _ = _fresh_store(store_path)
    store.pair_init(label="phone")
    store_path.write_text('{"version": 1, "challenges": [', encoding="utf-8")

    with pytest.raises(AuthStoreUnreadable) as caught:
        store.list_sessions()
    assert str(store_path) not in str(caught.value)
    # Still a GroveError, so nothing that catches the base type stops working.
    assert isinstance(caught.value, GroveError)


def test_auth_file_is_written_0600_with_no_readable_window(store_path: Path) -> None:
    """The explicit mode IS the protection — the config dir is 0755."""
    store, _ = _fresh_store(store_path)
    store.pair_init(label="phone")
    assert stat.S_IMODE(store_path.stat().st_mode) == 0o600
    # No stage file survives, and none was ever visible at the final path. The
    # `.lock` sidecar is the cross-process write lock, deliberately left behind.
    assert {p.name for p in store_path.parent.iterdir()} == {
        store_path.name,
        store_path.name + ".lock",
    }


# ─── mint_local ─────────────────────────────────────────────────────────────


def test_mint_local_does_not_accumulate_abandoned_sessions(store_path: Path) -> None:
    """One label, many short-lived runs: the incident was 274 `local-watch` devices.

    Each run mints and exits without revoking. After the idle window every
    earlier run's session is abandoned, so only the newest may stay live.
    """
    store, clock = _fresh_store(store_path)
    for _ in range(20):
        store.mint_local("local-watch")
        clock.advance(SessionStore.LOCAL_IDLE_REVOKE_AFTER + timedelta(seconds=1))
    token = store.mint_local("local-watch")

    live = [s for s in store.list_sessions() if s.label == "local-watch"]
    assert len(live) == 1
    assert store.validate(token).session_id == live[0].session_id


def test_mint_local_keeps_a_concurrent_client_with_the_same_label(store_path: Path) -> None:
    """Two MCP servers share a label; the second mint must not revoke the first."""
    store, clock = _fresh_store(store_path)
    first = store.mint_local("local-mcp")
    clock.advance(timedelta(minutes=1))
    store.validate(first)  # the first client is still making requests
    store.mint_local("local-mcp")

    assert store.validate(first).label == "local-mcp"
    assert len([s for s in store.list_sessions() if s.label == "local-mcp"]) == 2


def test_mint_local_leaves_other_labels_alone(store_path: Path) -> None:
    store, clock = _fresh_store(store_path)
    phone = store.mint_local("phone")
    clock.advance(SessionStore.LOCAL_IDLE_REVOKE_AFTER + timedelta(seconds=1))
    store.mint_local("local-watch")

    assert store.validate(phone).label == "phone"


def test_mint_local_is_not_rate_limited(store_path: Path) -> None:
    """A burst of local CLI calls must not hit the remote-pairing limiter."""
    store, _ = _fresh_store(store_path, pair_init_per_minute=1)
    tokens = {store.mint_local("local-watch") for _ in range(10)}
    assert len(tokens) == 10


# ─── the records format ─────────────────────────────────────────────────────


def _v1_auth_file(path: Path, clock: _ManualClock, *, live: int, revoked: int) -> list[str]:
    """A version-1 single-document auth file. Returns the ids of the sessions to keep."""
    now = clock()
    keep: list[str] = []
    sessions = []
    for n in range(live + revoked):
        session_id = str(uuid4())
        is_revoked = n >= live
        sessions.append(
            {
                "session_id": session_id,
                "label": f"device-{n}",
                "token_hash": f"{n:064x}",
                "created_at": (now - timedelta(days=2)).isoformat(),
                "expires_at": (now + timedelta(days=20)).isoformat(),
                "last_seen_at": (now - timedelta(days=2)).isoformat(),
                "revoked_at": (now - timedelta(days=2)).isoformat() if is_revoked else None,
            }
        )
        if not is_revoked:
            keep.append(session_id)
    path.write_text(
        json.dumps({"version": 1, "challenges": [], "sessions": sessions}, indent=2),
        encoding="utf-8",
    )
    return keep


def test_upgrading_keeps_every_paired_device_and_backs_the_old_file_up(store_path: Path) -> None:
    """A migration that loses a session signs that device out with no warning.

    The original file is kept as `.v1.bak` before anything is rewritten,
    because this runs once per host and is the one step a later version
    cannot repair.
    """
    clock = _ManualClock()
    keep = _v1_auth_file(store_path, clock, live=5, revoked=0)
    original = store_path.read_bytes()
    store, _ = _fresh_store(store_path, clock=clock)

    assert sorted(str(s.session_id) for s in store.list_sessions()) == sorted(keep)
    assert store_path.read_text().startswith('{"format":"grove-records","store":"auth"')
    assert (store_path.parent / "auth.json.v1.bak").read_bytes() == original
    assert stat.S_IMODE((store_path.parent / "auth.json.v1.bak").stat().st_mode) == 0o600


def test_upgrading_drops_long_revoked_sessions_on_the_first_write(store_path: Path) -> None:
    clock = _ManualClock()
    keep = _v1_auth_file(store_path, clock, live=3, revoked=40)
    store, _ = _fresh_store(store_path, clock=clock)
    store.pair_init(label="any write")
    on_disk = store_path.read_text()
    assert sum(1 for line in on_disk.splitlines() if '"kind":"session"' in line) == len(keep)


def test_a_bit_flip_in_one_session_signs_out_only_that_device(store_path: Path) -> None:
    """The whole file used to be one parse, so one byte signed out every device."""
    store, _ = _fresh_store(store_path)
    for label in ("phone", "laptop", "tablet"):
        _pair(store, label)
    lines = store_path.read_bytes().split(b"\n")
    victim = next(
        i for i, line in enumerate(lines) if b'"kind":"session"' in line and b"laptop" in line
    )
    lines[victim] = lines[victim].replace(b'"label":"laptop"', b'"label":"laptoq"')
    store_path.write_bytes(b"\n".join(lines))

    fresh, _ = _fresh_store(store_path)
    assert {s.label for s in fresh.list_sessions()} == {"phone", "tablet"}


def test_validating_an_unchanged_file_never_re_reads_it(store_path: Path) -> None:
    """`validate` runs on every authenticated request; it was a 4.3 MB parse each time."""
    store, _ = _fresh_store(store_path)
    for label in ("phone", "laptop"):
        _pair(store, label)
    challenge = store.pair_init(label="watch")
    store.pair_approve(challenge.challenge_id)
    _, token = store.pair_poll(challenge.challenge_id)
    assert token is not None
    store.validate(token)
    decoded = store._file.decodes
    for _ in range(100):
        store.validate(token)
    assert store._file.decodes == decoded


def test_session_origin_distinguishes_local_paired_and_human_across_reload(
    store_path: Path,
) -> None:
    store, clock = _fresh_store(store_path)
    local_tok = store.mint_local("native-worker-1234")
    paired_session = _pair(store, "laptop")
    human_tok = store.mint_human("browser", subject="sub-123", issuer="https://id.example.com")

    reloaded, _ = _fresh_store(store_path, clock=clock)
    assert reloaded.validate(local_tok).origin == SessionOrigin.LOCAL
    assert reloaded.validate(human_tok).origin == SessionOrigin.HUMAN
    by_id = {s.session_id: s for s in reloaded.list_sessions()}
    assert by_id[paired_session.session_id].origin == SessionOrigin.PAIRED


def test_legacy_sessions_without_origin_decode_as_local_or_human(store_path: Path) -> None:
    """Pre-origin sessions: empty subject decodes as LOCAL (host's own) so workers survive."""
    clock = _ManualClock()
    now = clock()
    worker_tok = f"{TOKEN_PREFIX}workerlegacytoken"
    human_tok = f"{TOKEN_PREFIX}humanlegacytoken"
    v1_path = store_path.parent / "legacy_auth.json"
    v1_path.write_text(
        json.dumps(
            {
                "version": 1,
                "challenges": [],
                "sessions": [
                    {
                        "session_id": str(uuid4()),
                        "label": "worker",
                        "token_hash": hashlib.sha256(worker_tok.encode()).hexdigest(),
                        "created_at": now.isoformat(),
                        "expires_at": (now + timedelta(days=20)).isoformat(),
                        "last_seen_at": now.isoformat(),
                        "revoked_at": None,
                    },
                    {
                        "session_id": str(uuid4()),
                        "label": "browser",
                        "token_hash": hashlib.sha256(human_tok.encode()).hexdigest(),
                        "created_at": now.isoformat(),
                        "expires_at": (now + timedelta(days=20)).isoformat(),
                        "last_seen_at": now.isoformat(),
                        "revoked_at": None,
                        "subject": "alice",
                        "issuer": "https://id.example.com",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    migrated, _ = _fresh_store(v1_path, clock=clock)
    assert migrated.validate(worker_tok).origin == SessionOrigin.LOCAL
    assert migrated.validate(human_tok).origin == SessionOrigin.HUMAN


def test_login_challenge_mints_human_session_and_stays_separate_from_device_pairing(
    store_path: Path,
) -> None:
    store, _ = _fresh_store(store_path)
    login_ch = store.pair_init(label="cli", purpose=ChallengePurpose.LOGIN)
    pair_ch = store.pair_init(label="phone", purpose=ChallengePurpose.PAIR)

    # Host pairing list hides terminal login challenges.
    assert [c.challenge_id for c in store.list_pending_challenges()] == [pair_ch.challenge_id]
    # Host pair_approve refuses terminal login challenges; login_approve refuses pair challenges.
    with pytest.raises(AuthModeConflict):
        store.pair_approve(login_ch.challenge_id)
    with pytest.raises(AuthModeConflict):
        store.login_approve(pair_ch.challenge_id, subject="sub-1", issuer="https://id.example.com")

    approved = store.login_approve(
        login_ch.challenge_id,
        subject="sub-1",
        issuer="https://id.example.com",
        email="alice@example.com",
    )
    assert approved.state == ChallengeState.APPROVED
    consumed, token = store.pair_poll(login_ch.challenge_id)
    assert consumed.state == ChallengeState.CONSUMED
    assert token is not None
    session = store.validate(token)
    assert session.origin == SessionOrigin.HUMAN
    assert (session.subject, session.issuer, session.email) == (
        "sub-1",
        "https://id.example.com",
        "alice@example.com",
    )


def test_fixed_expiry_human_api_token_does_not_slide_on_use(store_path: Path) -> None:
    store, clock = _fresh_store(store_path)
    token = store.mint_human(
        "ci-token",
        subject="sub-1",
        issuer="https://id.example.com",
        email="alice@example.com",
        ttl=timedelta(days=7),
        sliding=False,
    )
    initial = store.validate(token)
    assert initial.sliding is False
    original_expiry = initial.expires_at

    # Using the token past the last_seen throttle updates last_seen_at without sliding expires_at.
    clock.advance(timedelta(days=3))
    used = store.validate(token)
    assert used.last_seen_at == clock()
    assert used.expires_at == original_expiry

    # Persists across reload and expires strictly at the original deadline.
    reloaded, _ = _fresh_store(store_path, clock=clock)
    assert reloaded.validate(token).sliding is False
    clock.advance(timedelta(days=4, seconds=1))
    with pytest.raises(AuthInvalidToken):
        reloaded.validate(token)
