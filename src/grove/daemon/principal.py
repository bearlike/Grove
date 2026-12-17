"""Who is calling the daemon: one value every authenticated route can read."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from grove.core.auth import LOCAL_SUBJECT, Session, SessionOrigin
from grove.core.contracts.mailboxes import HumanMailboxAddress

#: What kind of caller a principal is: a person signed in through OIDC, this
#: host's own process (same-UID mint), or a remote device approved via pairing.
PrincipalKind = Literal["human", "local", "paired"]

_ORIGIN_KIND: dict[SessionOrigin, PrincipalKind] = {
    SessionOrigin.HUMAN: "human",
    SessionOrigin.LOCAL: "local",
    SessionOrigin.PAIRED: "paired",
}


@dataclass(frozen=True, slots=True)
class Principal:
    """Who is calling, as one value every route can read off ``request.state``.

    Grove has no roles: every signed-in person sees every session, and the
    dashboard narrows to "mine" with ``subject``. ``token_id`` names the bearer
    or ID token so a log line can be tied to one sign-in without the token.
    """

    subject: str
    issuer: str
    kind: PrincipalKind
    token_id: str
    expires_at: datetime
    email: str = ""

    @property
    def display(self) -> str:
        """Human-readable label for this caller: verified email when known, else subject."""
        return self.email or self.subject

    @property
    def identity_key(self) -> tuple[str, str]:
        """Stable per-person key ``(issuer, subject)``; survives email changes."""
        return (self.issuer, self.subject)

    @property
    def mailbox(self) -> HumanMailboxAddress:
        """This caller's personal mailbox address, derived from issuer and subject."""
        return HumanMailboxAddress.of(self.issuer, self.subject)

    @classmethod
    def of_session(cls, session: Session) -> Principal:
        """The principal a Grove session bearer stands for.

        Args:
            session: The validated session record from ``SessionStore``.

        Returns:
            A :class:`Principal` whose ``kind`` comes from ``session.origin``
            rather than inferring from an empty subject.
        """
        return cls(
            subject=session.subject or LOCAL_SUBJECT,
            issuer=session.issuer,
            kind=_ORIGIN_KIND[session.origin],
            token_id=str(session.session_id),
            expires_at=session.expires_at,
            email=session.email,
        )


__all__ = ["Principal", "PrincipalKind"]
