"""Contacts and addressed mail, independent of how a recipient is delivered to.

Grove is a trusted single-user environment, so a contact is any live managed
agent and a message is addressed like email: ``sender`` and ``recipient``, a
``subject``, a ``body``. There is no enrollment, no per-peer credential and no
caller-supplied generation — knowing an address is enough to write to it, and
liveness is resolved at delivery rather than handed out in advance.

**``sender`` is DECLARED, never proven.** It says who the writer claims to be so
a reply has somewhere to go, and the rendered footer states it as a claim. A
reader must not treat it as authorization, and Grove never does: peer mail
arrives on the same channel a human types into, under the ``<grove-mailbox>``
fence that exists precisely to say *another agent is talking and Grove only
carried the bytes*.

**A person has a mailbox too.** ``HumanMailboxAddress`` names one, and mail with
a person at either end is the only mail Grove keeps (``grove.core.mailbox_store``).
The one exception to "declared" lives at the route, not here: a person's address
as ``sender`` is accepted only from the signed-in inbox routes, which take it
from the session.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from grove.core.contracts.questions import AgentQuestionOptionView, QuestionAnswerItem

MailboxMessageId = Annotated[str, Field(pattern=r"^mbx_[a-f0-9]{32}$")]

# Why a delivery SUBMITTED to a terminal is not a delivery READ by an agent, and
# why the vocabulary stays this small: `delivered` means Grove handed the bytes
# to the recipient's transport, `rejected` means it refused before that, and
# `unknown` means the transport neither confirmed nor refused. Nothing here
# claims a model read or acted on the text, and no stage may ever be minted to
# suggest otherwise.
MailboxStage = Literal["delivered", "rejected", "unknown"]

# Refusal reasons, one per thing a writer can actually do about it: the
# recipient is not live (respawn or resume it), the body is too large (send
# less), or the transport failed (the workspace's own error says why).
# ``invalid_reference`` covers the two things mail to or from a person may point
# at and get wrong: a parent message that is not in that conversation, and a file
# id that does not resolve in the workspace it must belong to.
MailboxReason = Literal["not_live", "too_large", "transport_failed", "invalid_reference"]

UserId = Annotated[str, Field(pattern=r"^usr_[a-f0-9]{32}$")]

# Artifact ids and upload ids share this shape and live in different stores.
# Which store an id names comes from the field that carries it, never its text.
WorkspaceFileId = Annotated[str, Field(pattern=r"^[0-9a-f]{12}$")]

InboxLabel = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9:_-]{0,31}$")]

#: The realm of this host's own user, who signs in through no identity provider.
HOST_REALM: Final = "0" * 8


class MailboxAddress(BaseModel):
    """A managed agent slot, never a PID, display name or transcript path.

    ``agent`` is the empty string for a workspace's own primary agent and names
    an additional in-container agent otherwise — the same slot vocabulary
    ``peek_pane(agent=)`` and ``send_message(agent=)`` already take.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    workspace_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    agent: str = Field(default="", max_length=64, pattern=r"^[A-Za-z0-9_-]*$")


class HumanMailboxAddress(BaseModel):
    """A person's mailbox, named by who they are to their identity provider.

    ``user_id`` is ``usr_`` then 32 hex characters in two parts. The first 8
    are the realm: a digest of the OIDC issuer, or :data:`HOST_REALM` for the
    host's own user. The last 24 are a digest of ``(issuer, subject)``, the same
    pair ``Principal.identity_key`` holds.

    That gives one id per person on every daemon that trusts the same issuer,
    keeps two issuers that reuse a ``sub`` apart, and lets a reader tell which
    identity provider an id came from without a lookup. It carries no email, so
    it survives one changing and is safe in a URL or a log line.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    user_id: UserId

    @classmethod
    def of(cls, issuer: str, subject: str) -> HumanMailboxAddress:
        """The mailbox of the person an identity provider calls ``subject``.

        Args:
            issuer: The OIDC ``iss`` that vouched for the person. Empty for the
                host's own user.
            subject: The provider's stable ``sub`` for the person, or ``local``.

        Returns:
            The address. The same pair always gives the same one.
        """
        person = hashlib.sha256(f"{issuer}\0{subject}".encode()).hexdigest()[:24]
        return cls(user_id=f"usr_{cls.realm_of(issuer)}{person}")

    @staticmethod
    def realm_of(issuer: str) -> str:
        """The 8 hex characters every person from one identity provider shares.

        Args:
            issuer: The OIDC ``iss``. Empty for the host's own user.

        Returns:
            A digest of the issuer, or :data:`HOST_REALM` when there is none.
        """
        return hashlib.sha256(issuer.encode()).hexdigest()[:8] if issuer else HOST_REALM

    @property
    def realm(self) -> str:
        """The 8 hex characters naming the identity provider. :data:`HOST_REALM` for the host."""
        return self.user_id[4:12]


#: Either end of a message: an agent slot or a person.
MailboxParty = MailboxAddress | HumanMailboxAddress


class MailboxFile(BaseModel):
    """One file or link a letter points at, as Grove resolved it when the letter was sent.

    ``source`` says which store ``id`` belongs to: an ``artifact`` of the agent's
    workspace, or an ``upload`` a person made to it. ``url`` is set only for a
    link artifact. Never a path: the reader opens the file through the
    workspace's own content route.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: WorkspaceFileId
    name: str = Field(max_length=255)
    source: Literal["artifact", "upload"]
    url: str | None = None


class InboxQuestion(BaseModel):
    """One question an agent puts to a person in a letter.

    The three kinds are the subset of ``AgentQuestionKind`` a letter can carry.
    A yes or no question is a ``single_select`` with two options.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    kind: Literal["single_select", "multi_select", "free_text"]
    prompt: str = Field(min_length=1, max_length=1000)
    header: str | None = Field(default=None, max_length=40)
    options: list[AgentQuestionOptionView] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def _options_fit_kind(self) -> InboxQuestion:
        """A choice needs at least two options, and free text takes none."""
        if self.kind == "free_text":
            if self.options:
                raise ValueError("a free_text question takes no options")
        elif len(self.options) < 2:
            raise ValueError(f"a {self.kind} question needs at least two options")
        return self


class InboxPayload(BaseModel):
    """What a letter carries beyond its text, when a person is at one end.

    ``artifacts`` is for an agent's letter and names artifacts registered on the
    sending workspace. ``attachments`` is for a person's letter and names uploads
    made to the receiving workspace. A letter carries one list or neither.
    ``answers`` holds one item per question of the letter it replies to, in order.
    ``labels`` count on the first letter of a conversation only.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = 1
    questions: list[InboxQuestion] = Field(default_factory=list, max_length=5)
    answers: list[QuestionAnswerItem] = Field(default_factory=list, max_length=5)
    artifacts: list[WorkspaceFileId] = Field(default_factory=list, max_length=10)
    attachments: list[WorkspaceFileId] = Field(default_factory=list, max_length=10)
    labels: list[InboxLabel] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def _coherent(self) -> InboxPayload:
        """One file list at most, and no id named twice."""
        if self.artifacts and self.attachments:
            raise ValueError("a letter carries artifacts or attachments, never both")
        for name in ("artifacts", "attachments", "labels"):
            values = getattr(self, name)
            if len(set(values)) != len(values):
                raise ValueError(f"{name} must not repeat a value")
        ids = [question.id for question in self.questions]
        if len(set(ids)) != len(ids):
            raise ValueError("question ids must be unique within a letter")
        return self

    @property
    def files(self) -> list[str]:
        """The ids of the one file list this letter carries. Empty when it carries none."""
        return self.artifacts or self.attachments


class MailboxContact(BaseModel):
    """One addressable agent or person, as the directory sees it right now.

    ``live`` is the whole admission rule: a contact that is not live cannot be
    delivered to, and every other field is description. It is resolved per
    listing rather than stored, so a paused workspace stops being writable the
    moment it pauses without anything having to invalidate a registration.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    address: MailboxParty
    display_name: str
    provider: str
    # ``human`` is a person: always live, because their mail is kept for them.
    runtime: Literal["host", "container", "remote", "human"]
    live: bool


class MailboxDirectory(BaseModel):
    """Every contact this host can currently deliver to."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    protocol_version: Literal[2] = 2
    body_limit_bytes: int = Field(gt=0)
    contacts: list[MailboxContact] = Field(default_factory=list)


class MailboxSendRequest(BaseModel):
    """One addressed message. The writer names both ends.

    ``in_reply_to`` correlates a reply for a reader; it never routes one, so a
    conversation survives a receipt expiring or the daemon restarting. That is
    the whole reason replying is an ordinary send with the addresses swapped
    rather than a second verb over a server-held receipt.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    sender: MailboxParty
    recipient: MailboxParty
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=1_048_576)
    in_reply_to: MailboxMessageId | None = None
    inbox: InboxPayload | None = None

    @field_validator("subject", "body")
    @classmethod
    def non_blank(cls, value: str) -> str:
        """Whitespace-only text is an empty message wearing a costume."""
        if not value.strip():
            raise ValueError("must contain non-whitespace text")
        return value

    @model_validator(mode="after")
    def _one_agent_end(self) -> MailboxSendRequest:
        """Mail always has an agent at one end, and only a person's mail carries ``inbox``."""
        people = isinstance(self.sender, HumanMailboxAddress) + isinstance(
            self.recipient, HumanMailboxAddress
        )
        if people == 2:
            raise ValueError("mail between two people is not carried")
        if self.inbox is not None and people == 0:
            raise ValueError("inbox is for mail to or from a person")
        return self

    @property
    def person(self) -> HumanMailboxAddress | None:
        """The person at one end of this message. ``None`` for mail between two agents."""
        for end in (self.sender, self.recipient):
            if isinstance(end, HumanMailboxAddress):
                return end
        return None

    @property
    def workspace(self) -> MailboxAddress:
        """The agent end of this message; the recipient when both ends are agents."""
        if isinstance(self.recipient, MailboxAddress):
            return self.recipient
        assert isinstance(self.sender, MailboxAddress)
        return self.sender


class MailboxReceipt(BaseModel):
    """What Grove observed about ONE submission, and nothing more.

    A ``delivered`` receipt means the recipient's transport accepted the bytes.
    It is not evidence that a model read them, agreed with them, or acted.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    message_id: MailboxMessageId | None = None
    sender: MailboxParty | None = None
    recipient: MailboxParty | None = None
    stage: MailboxStage
    reason: MailboxReason | None = None
    detail: str | None = None
    created_at: datetime
    # The files a delivered letter carried, as resolved at delivery. Empty for
    # mail without files and for every receipt that is not ``delivered``.
    files: list[MailboxFile] = Field(default_factory=list)
