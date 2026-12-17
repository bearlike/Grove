"""Authentication router + ``require_session`` dependency for the daemon.

Every existing daemon endpoint is gated through ``require_session``; the
two pairing endpoints (``POST /auth/pair`` + ``GET /auth/pair/{id}``) are the
only unauthenticated entry points and form the bootstrap path. Approval is
NOT exposed over HTTP — it lives inside the engine, surfaced by the TUI
modal and the ``grove auth approve`` CLI (in-process, no HTTP), so a remote
caller cannot self-approve.

Error envelope matches the rest of the daemon: ``{"detail": {"error":
<code>, "message": <text>}}``. Codes pinned in
``grove.core.contracts.AuthErrorEnvelope``.
"""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Final
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from starlette.status import (
    HTTP_401_UNAUTHORIZED,
    HTTP_404_NOT_FOUND,
    HTTP_409_CONFLICT,
    HTTP_429_TOO_MANY_REQUESTS,
    HTTP_503_SERVICE_UNAVAILABLE,
)

from grove.core.agents.hook import ClaudeHook
from grove.core.auth import ChallengePurpose, Session, SessionStore
from grove.core.contracts.auth import (
    CreatedTokenView,
    CreateTokenRequest,
    OidcExchangeRequest,
    PairingChallengeView,
    PairRequest,
    PairResultView,
    SessionView,
    SignInView,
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
from grove.daemon.oidc import OidcVerifier
from grove.daemon.principal import Principal

#: ASGI scope key holding the signed-in person a hub forwarded to a node.
#: Set only by ``FederationProxy._admit`` after verifying the hub signature.
FEDERATION_PERSON_SCOPE: Final = "grove.federation.person"

#: ASGI scope key marking a request that entered a node via ``FederationProxy._admit``.
FEDERATION_FROM_HUB_SCOPE: Final = "grove.federation.from_hub"


def from_hub(request: Request) -> bool:
    """Whether ``request`` entered this node through a verified hub forward.

    Args:
        request: The inbound HTTP request.

    Returns:
        ``True`` only when ``FederationProxy._admit`` set the hub-handoff scope
        key; ``False`` for direct requests.
    """
    return bool(request.scope.get(FEDERATION_FROM_HUB_SCOPE))


def _envelope(code: str, message: str) -> dict[str, str]:
    """Daemon-wide error envelope shape — kept here so the auth router and
    the main app share one helper rather than two near-duplicates. FastAPI
    wraps this under the ``detail`` key automatically."""
    return {"error": code, "message": message}


#: Auth-domain error → (status, wire code). A linear ``isinstance`` scan like
#: the engine map in ``app.py``, so the same rule applies: a subclass entry MUST
#: precede its parent. ``AuthStoreUnreadable`` is 503 and never a 4xx — a
#: server-side storage fault the caller did nothing to cause and no re-request
#: fixes; it has to be listed rather than left to fall through, because the
#: pair routes read a bare ``GroveError`` as bad caller input.
_AUTH_ERROR_HTTP: tuple[tuple[type[GroveError], int, str], ...] = (
    (AuthInvalidToken, HTTP_401_UNAUTHORIZED, "auth_invalid"),
    (AuthModeConflict, HTTP_409_CONFLICT, "auth_mode_conflict"),
    (PairingNotFound, HTTP_404_NOT_FOUND, "pair_not_found"),
    (PairingAlreadyResolved, HTTP_409_CONFLICT, "pair_already_resolved"),
    (AuthRateLimited, HTTP_429_TOO_MANY_REQUESTS, "rate_limited"),
    (SessionNotFound, HTTP_404_NOT_FOUND, "session_not_found"),
    (AuthStoreUnreadable, HTTP_503_SERVICE_UNAVAILABLE, "auth_store_unavailable"),
)


def _http_for(exc: GroveError) -> HTTPException:
    """Map auth/pair engine errors to HTTP. First match wins."""
    for cls, status, code in _AUTH_ERROR_HTTP:
        if isinstance(exc, cls):
            return HTTPException(status, _envelope(code, str(exc)))
    return HTTPException(500, _envelope("grove_error", str(exc)))


# ─── dependency ─────────────────────────────────────────────────────────────


def make_require_principal(
    *,
    auth_store: SessionStore,
    enabled: bool,
    oidc: OidcVerifier | None = None,
    people_only: bool = False,
) -> Callable[[Request], Awaitable[Principal]]:
    """Build the dependency every authenticated route takes: the caller, or a 401.

    Two bearers are accepted. An OIDC ID token from the configured issuer is
    verified against its JWKS. Anything else is a Grove session bearer from
    ``auth.json``: a person's, minted by the OIDC exchange, or the local user's,
    minted by pairing.

    The principal is also left on ``request.state.principal`` for a handler
    that needs it without taking a second dependency.

    Args:
        auth_store: Where Grove session bearers are validated.
        enabled: Whether auth is on at all; off admits every caller as local.
        oidc: The issuer's verifier, or ``None`` when no ID token is accepted.
        people_only: Refuse paired remote devices. A federation whose people
            sign in sets it, because a paired bearer names a device rather than
            a person; this host's own ``local`` processes (workers, hub
            forwarding, host CLI) remain admitted.
    """
    require_session = make_require_session(auth_store=auth_store, enabled=enabled)

    async def require_principal(request: Request) -> Principal:
        header = request.headers.get("authorization", "")
        token = header[len("Bearer ") :].strip() if header.lower().startswith("bearer ") else ""
        if oidc is not None and oidc.enabled and OidcVerifier.looks_like_jwt(token):
            try:
                principal = await asyncio.to_thread(oidc.verify, token)
            except AuthInvalidToken as exc:
                raise HTTPException(
                    HTTP_401_UNAUTHORIZED, _envelope("auth_invalid", str(exc))
                ) from exc
        else:
            principal = Principal.of_session(await require_session(request))
        if people_only and principal.kind == "paired":
            raise _http_for(AuthModeConflict("in a federation a person signs in; pairing is off"))
        # A hub vouched for this person on a verified forward, so on this node
        # the request is theirs. ``FederationProxy._admit`` is the only writer.
        person = request.scope.get(FEDERATION_PERSON_SCOPE)
        if isinstance(person, Mapping):
            principal = replace(principal, kind="human", **person)
        request.state.principal = principal
        return principal

    return require_principal


def principal_of(request: Request) -> Principal:
    """The caller ``require_principal`` admitted, or the local user when auth is off."""
    principal = getattr(request.state, "principal", None)
    return (
        principal if isinstance(principal, Principal) else Principal.of_session(_SENTINEL_SESSION)
    )


def make_require_session(
    *,
    auth_store: SessionStore,
    enabled: bool,
) -> Callable[[Request], Awaitable[Session]]:
    """Build the ``require_session`` dependency closed over a store.

    Returns a callable suitable for ``Depends(...)``. We use a factory
    rather than a module-level coroutine so each app instance can pin its
    own store + enabled flag (tests benefit; the closure stays
    deterministic).

    When ``enabled=False`` the dep short-circuits to a synthetic Session only
    without a bearer; supplied tokens remain scope-checked in test scaffolding.
    """

    async def require_session(request: Request) -> Session:
        header = request.headers.get("authorization", "")
        if not enabled and not header.lower().startswith("bearer "):
            # Test-only path — return a sentinel session so handlers that
            # access ``request.state.session`` still work. A supplied bearer
            # still takes the real scope check below, so this shortcut cannot
            # hide a scoped-token regression.
            return _SENTINEL_SESSION
        if enabled and not header.lower().startswith("bearer "):
            raise HTTPException(
                HTTP_401_UNAUTHORIZED,
                _envelope("auth_missing", "missing or malformed Authorization header"),
            )
        token = header[len("Bearer ") :].strip()
        try:
            session = auth_store.validate(token)
        except AuthInvalidToken as exc:
            raise HTTPException(
                HTTP_401_UNAUTHORIZED,
                _envelope("auth_invalid", str(exc)),
            ) from exc
        return session

    return require_session


def make_require_hook_token(*, enabled: bool) -> Callable[[Request], Awaitable[None]]:
    """Build the hook-ingest route's auth dependency.

    A same-host shared secret (:meth:`ClaudeHook.ensure_ingest_token`), never
    the `SessionStore` pairing bearer `require_session` checks — pairing needs
    a human to approve a challenge, and the native Claude Code http hook fires
    on every tracked event with nobody watching. ``enabled=False`` mirrors
    `make_require_session`'s test-only escape hatch (`cfg.auth.enabled`), so
    the same config flag gates both auth mechanisms together.
    """

    async def require_hook_token(request: Request) -> None:
        if not enabled:
            return
        header = request.headers.get("authorization", "")
        token = header[len("Bearer ") :].strip() if header.lower().startswith("bearer ") else ""
        if not token or not secrets.compare_digest(token, ClaudeHook.ensure_ingest_token()):
            raise HTTPException(
                HTTP_401_UNAUTHORIZED,
                _envelope("auth_invalid", "missing or invalid hook token"),
            )

    return require_hook_token


_SENTINEL_SESSION = Session(
    session_id=UUID("00000000-0000-0000-0000-000000000000"),
    label="<auth-disabled>",
    token_hash="",
    created_at=datetime.fromtimestamp(0, tz=UTC),
    expires_at=datetime.fromtimestamp(2**31 - 1, tz=UTC),
    last_seen_at=datetime.fromtimestamp(0, tz=UTC),
    revoked_at=None,
)


# ─── router ─────────────────────────────────────────────────────────────────


class _AuthRouter:
    """Auth route handlers bound to one ``SessionStore`` and OIDC verifier."""

    def __init__(
        self,
        *,
        auth_store: SessionStore,
        require_principal: Callable[[Request], Awaitable[Principal]],
        oidc: OidcVerifier | None,
        people_only: bool,
    ) -> None:
        self._store = auth_store
        self._require_principal = require_principal
        self._oidc = oidc
        self._people_only = people_only

    def router(self) -> APIRouter:
        """Assemble the ``/auth`` FastAPI router."""
        router = APIRouter(prefix="/auth", tags=["auth"])
        auth_dep = [Depends(self._require_principal)]
        router.add_api_route(
            "/pair", self.pair_init, methods=["POST"], response_model=PairingChallengeView
        )
        router.add_api_route(
            "/pair/{challenge_id}",
            self.pair_poll,
            methods=["GET"],
            response_model=PairResultView,
        )
        router.add_api_route(
            "/login/{challenge_id}",
            self.login_challenge,
            methods=["GET"],
            response_model=PairingChallengeView,
            dependencies=auth_dep,
        )
        router.add_api_route(
            "/login/{challenge_id}/approve",
            self.login_approve,
            methods=["POST"],
            status_code=204,
            dependencies=auth_dep,
        )
        router.add_api_route(
            "/oidc/session", self.oidc_session, methods=["POST"], response_model=SignInView
        )
        router.add_api_route(
            "/pair/{challenge_id}/deny",
            self.pair_deny,
            methods=["POST"],
            status_code=204,
            dependencies=auth_dep,
        )
        router.add_api_route(
            "/sessions",
            self.list_sessions,
            methods=["GET"],
            response_model=list[SessionView],
            dependencies=auth_dep,
        )
        router.add_api_route(
            "/sessions/me",
            self.session_me,
            methods=["GET"],
            response_model=SessionView,
            dependencies=auth_dep,
        )
        router.add_api_route(
            "/sessions/{session_id}",
            self.revoke,
            methods=["DELETE"],
            status_code=204,
            dependencies=auth_dep,
        )
        router.add_api_route(
            "/tokens",
            self.create_token,
            methods=["POST"],
            response_model=CreatedTokenView,
            dependencies=auth_dep,
        )
        router.add_api_route(
            "/pending",
            self.list_pending,
            methods=["GET"],
            response_model=list[PairingChallengeView],
            dependencies=auth_dep,
        )
        return router

    async def pair_init(self, req: PairRequest, request: Request) -> PairingChallengeView:
        """Start a device pairing or terminal sign-in challenge."""
        if req.purpose == ChallengePurpose.PAIR and self._people_only:
            raise _http_for(AuthModeConflict("in a federation a person signs in; pairing is off"))
        if req.purpose == ChallengePurpose.LOGIN and (self._oidc is None or not self._oidc.enabled):
            raise HTTPException(
                HTTP_404_NOT_FOUND, _envelope("oidc_not_configured", "no OIDC issuer is configured")
            )
        try:
            challenge = self._store.pair_init(
                label=req.label,
                purpose=req.purpose,
                requester_addr=request.client.host if request.client else None,
            )
        except (AuthRateLimited, AuthStoreUnreadable) as exc:
            # AuthStoreUnreadable MUST be caught before the bare `GroveError`
            # below, which exists only for the label rules: otherwise a corrupt
            # or unreadable `auth.json` would be reported as `invalid_label`,
            # telling a user with a perfectly good label that their input was
            # wrong — and handing an unauthenticated caller the absolute path
            # of the file while doing it.
            raise _http_for(exc) from exc
        except GroveError as exc:
            raise HTTPException(422, _envelope("invalid_label", str(exc))) from exc
        return PairingChallengeView.from_engine(challenge)

    async def pair_poll(self, challenge_id: UUID, request: Request) -> PairResultView:
        """Poll a pairing or terminal sign-in challenge; returns the bearer once on consume."""
        try:
            challenge, token = self._store.pair_poll(
                challenge_id,
                requester_addr=request.client.host if request.client else None,
            )
        except (PairingNotFound, AuthRateLimited, AuthStoreUnreadable) as exc:
            raise _http_for(exc) from exc
        if token is not None:
            session = self._store.validate(token)
            return PairResultView.consumed(challenge, token=token, session=session)
        return PairResultView.pending(challenge)

    async def login_challenge(self, challenge_id: UUID) -> PairingChallengeView:
        """Inspect a pending terminal sign-in challenge for browser confirmation.

        Never returns ``PAIR`` challenges so device-pairing codes stay host-only.
        """
        try:
            challenge = self._store.get_challenge(challenge_id)
        except PairingNotFound as exc:
            raise _http_for(exc) from exc
        if challenge.purpose != ChallengePurpose.LOGIN:
            raise _http_for(PairingNotFound(f"no login challenge with id {challenge_id}"))
        return PairingChallengeView.from_engine(challenge)

    async def login_approve(self, challenge_id: UUID, request: Request) -> None:
        """Approve a terminal sign-in challenge as the signed-in caller.

        Only a signed-in person (``caller.kind == "human"``) may approve a
        ``LOGIN`` challenge over HTTP. Device pairing approval stays host-only.
        """
        caller = principal_of(request)
        if caller.kind != "human":
            raise _http_for(
                AuthModeConflict("only a signed-in person may approve a terminal sign-in")
            )
        try:
            self._store.login_approve(
                challenge_id,
                subject=caller.subject,
                issuer=caller.issuer,
                email=caller.email,
            )
        except (PairingNotFound, PairingAlreadyResolved, AuthModeConflict) as exc:
            raise _http_for(exc) from exc

    async def oidc_session(self, req: OidcExchangeRequest) -> SignInView:
        """Trade a verified ID token for a Grove bearer that names the same person."""
        if self._oidc is None or not self._oidc.enabled:
            raise HTTPException(
                HTTP_404_NOT_FOUND, _envelope("oidc_not_configured", "no OIDC issuer is configured")
            )
        try:
            person = await asyncio.to_thread(self._oidc.verify, req.id_token)
            token = self._store.mint_human(
                req.label,
                subject=person.subject,
                issuer=person.issuer,
                email=person.email,
            )
        except (AuthInvalidToken, AuthStoreUnreadable) as exc:
            raise _http_for(exc) from exc
        session = self._store.validate(token)
        return SignInView(
            token=token,
            expires_at=session.expires_at,
            subject=person.subject,
            email=person.email or None,
        )

    async def pair_deny(self, challenge_id: UUID) -> None:
        """Deny a pending pairing or terminal sign-in challenge."""
        try:
            self._store.pair_deny(challenge_id)
        except (PairingNotFound, PairingAlreadyResolved) as exc:
            raise _http_for(exc) from exc

    async def list_sessions(self, request: Request) -> list[SessionView]:
        """List active sessions; a signed-in person sees only their own."""
        caller = principal_of(request)
        sessions = self._store.list_sessions()
        if caller.kind == "human":
            sessions = [
                s for s in sessions if s.owned_by(issuer=caller.issuer, subject=caller.subject)
            ]
        return [SessionView.from_engine(s) for s in sessions]

    async def session_me(self, request: Request) -> SessionView:
        """The caller's own session; a raw ID token caller is described from the token."""
        caller = principal_of(request)
        for session in self._store.list_sessions():
            if str(session.session_id) == caller.token_id:
                return SessionView.from_engine(session)
        return SessionView.of_principal(
            subject=caller.subject,
            token_id=caller.token_id,
            expires_at=caller.expires_at,
            email=caller.email,
        )

    async def revoke(self, session_id: UUID, request: Request) -> None:
        """Revoke an active session; a signed-in person may revoke only their own."""
        caller = principal_of(request)
        if caller.kind == "human":
            target = next(
                (s for s in self._store.list_sessions() if s.session_id == session_id), None
            )
            if target is None or not target.owned_by(issuer=caller.issuer, subject=caller.subject):
                raise _http_for(SessionNotFound(f"no session with id {session_id}"))
        try:
            self._store.revoke(session_id)
        except SessionNotFound as exc:
            raise _http_for(exc) from exc

    async def create_token(self, req: CreateTokenRequest, request: Request) -> CreatedTokenView:
        """Mint a named, fixed-expiry API token for the signed-in caller.

        Stored in the same ``SessionStore`` and validated on the same bearer
        path as every other session. Plaintext token is returned once.
        """
        caller = principal_of(request)
        if caller.kind != "human":
            raise _http_for(
                AuthModeConflict("sign in as a person before creating a personal API token")
            )
        try:
            token = self._store.mint_human(
                req.label,
                subject=caller.subject,
                issuer=caller.issuer,
                email=caller.email,
                ttl=timedelta(days=req.expires_in_days),
                sliding=False,
            )
        except AuthStoreUnreadable as exc:
            raise _http_for(exc) from exc
        except GroveError as exc:
            raise HTTPException(422, _envelope("invalid_label", str(exc))) from exc
        session = self._store.validate(token)
        return CreatedTokenView(
            session_id=session.session_id,
            label=session.label,
            token=token,
            created_at=session.created_at,
            expires_at=session.expires_at,
            subject=session.subject,
            email=session.email or None,
        )

    async def list_pending(self) -> list[PairingChallengeView]:
        """Surface in-progress device pairings to authorized clients."""
        return [PairingChallengeView.from_engine(c) for c in self._store.list_pending_challenges()]


def build_auth_router(
    *,
    auth_store: SessionStore,
    require_principal: Callable[[Request], Awaitable[Principal]],
    oidc: OidcVerifier | None = None,
    people_only: bool = False,
) -> APIRouter:
    """Auth endpoints. Pairing, its poll and the OIDC exchange are unauthenticated by design.

    Where only people sign in (``people_only``) device pairing refuses with
    ``auth_mode_conflict``: a paired bearer names a device, and every daemon
    there needs to know which person is asking.
    """
    return _AuthRouter(
        auth_store=auth_store,
        require_principal=require_principal,
        oidc=oidc,
        people_only=people_only,
    ).router()


__all__ = [
    "FEDERATION_FROM_HUB_SCOPE",
    "FEDERATION_PERSON_SCOPE",
    "Principal",
    "build_auth_router",
    "from_hub",
    "make_require_hook_token",
    "make_require_principal",
    "make_require_session",
    "principal_of",
]
