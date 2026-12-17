"""Wire shapes for a person's inbox: the conversations Grove keeps and how to act on them.

The mail itself is ``grove.core.contracts.mailboxes``. This module is the
reader's side: a list of conversations, one conversation's letters, and the
three things a signed-in person can do (change state, reply, start a new one).
Every route that takes or returns these reads the person from the session, so
none of them names a mailbox.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from grove.core.contracts.mailboxes import (
    InboxLabel,
    InboxPayload,
    MailboxAddress,
    MailboxFile,
    MailboxMessageId,
    WorkspaceFileId,
)
from grove.core.contracts.questions import QuestionAnswerItem

# Drafts live in the browser, so the server knows three views. ``all`` is the
# only one that includes an archived conversation.
InboxViewName = Literal["inbox", "sent", "all"]

InboxDirection = Literal["in", "out"]


class InboxMessageView(BaseModel):
    """One letter. ``in`` came from the agent and ``out`` is the person's own.

    ``answered_by`` is set on a letter with questions once a reply carrying
    answers points at it, and names that reply. ``read_at`` is ``None`` for an
    incoming letter the person has not opened.
    """

    model_config = ConfigDict(frozen=True)

    id: MailboxMessageId
    in_reply_to: MailboxMessageId | None = None
    direction: InboxDirection
    body: str
    inbox: InboxPayload | None = None
    files: list[MailboxFile] = Field(default_factory=list)
    answered_by: MailboxMessageId | None = None
    created_at: datetime
    read_at: datetime | None = None


class InboxConversationView(BaseModel):
    """One conversation, with everything a list row draws and nothing it must fetch.

    ``thread_id`` is the id of the first letter. ``unread`` counts incoming
    letters not yet opened. ``last_is_reply`` is true when the newest letter is
    the person's own and answers an earlier one. ``workspace_title`` is kept
    from the last letter so the row still reads well after a kill.
    ``file_previews`` holds up to two distinct resolved files from the thread
    (newest letters first, preserving order within each letter). ``needs_answer``
    is true when the newest letter carrying questions in the thread has not yet
    been answered.
    """

    model_config = ConfigDict(frozen=True)

    thread_id: MailboxMessageId
    workspace: MailboxAddress
    workspace_title: str
    subject: str
    labels: list[str] = Field(default_factory=list)
    pinned: bool
    archived: bool
    messages: int
    incoming: int
    unread: int
    files: int
    file_previews: list[MailboxFile] = Field(default_factory=list, max_length=2)
    # `default_factory`, not `default=False`: a JSON Schema `default` makes
    # openapi-typescript emit a required property, breaking existing fixtures.
    needs_answer: bool = Field(default_factory=lambda: False)
    last_direction: InboxDirection
    last_is_reply: bool
    preview: str
    last_at: datetime


class InboxListView(BaseModel):
    """One page of conversations, pinned first and then newest first.

    ``unread`` counts unread conversations in the Inbox view whatever the
    filter, which is the figure the rail shows. ``next_cursor`` is ``None`` on
    the last page.
    """

    model_config = ConfigDict(frozen=True)

    unread: int
    conversations: list[InboxConversationView] = Field(default_factory=list)
    next_cursor: str | None = None


class InboxThreadView(BaseModel):
    """One conversation and its letters, oldest first."""

    model_config = ConfigDict(frozen=True)

    conversation: InboxConversationView
    messages: list[InboxMessageView] = Field(default_factory=list)


class InboxUnreadView(BaseModel):
    """How many Inbox conversations hold unread mail after a change."""

    model_config = ConfigDict(frozen=True)

    unread: int


class InboxModifyRequest(BaseModel):
    """Change state on up to 100 conversations. A field left out is left alone.

    ``read=True`` marks incoming letters read, up to ``read_through`` when it is
    given so a letter that arrived after the page was drawn stays unread.
    ``read=False`` clears the newest incoming letter. ``labels`` replaces the set.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    thread_ids: list[MailboxMessageId] = Field(min_length=1, max_length=100)
    read: bool | None = None
    read_through: MailboxMessageId | None = None
    pinned: bool | None = None
    archived: bool | None = None
    labels: list[InboxLabel] | None = Field(default=None, max_length=10)

    @model_validator(mode="after")
    def _changes_something(self) -> InboxModifyRequest:
        """A request that names no change is a mistake, not a no-op."""
        if all(v is None for v in (self.read, self.pinned, self.archived, self.labels)):
            raise ValueError("set at least one of read, pinned, archived or labels")
        return self


class InboxReplyRequest(BaseModel):
    """A person's reply in a conversation: text, or answers to one letter's questions.

    ``answers`` goes with ``question_id``, the letter that asked, and holds one
    item per question in order. Text alone never answers a question. The
    recipient is the conversation's workspace and cannot be named here.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    body: str | None = Field(default=None, max_length=65_536)
    answers: list[QuestionAnswerItem] = Field(default_factory=list, max_length=5)
    question_id: MailboxMessageId | None = None
    attachments: list[WorkspaceFileId] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def _says_something(self) -> InboxReplyRequest:
        """Answers name their letter, and a reply without answers needs text."""
        if bool(self.answers) != (self.question_id is not None):
            raise ValueError("answers and question_id go together")
        if not self.answers and not (self.body or "").strip():
            raise ValueError("a reply needs text or answers")
        return self


class InboxComposeRequest(BaseModel):
    """A person's first letter to one workspace. The sender is the session's person."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    recipient: MailboxAddress
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=65_536)
    attachments: list[WorkspaceFileId] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def _non_blank(self) -> InboxComposeRequest:
        """Whitespace is not a subject or a letter."""
        if not self.subject.strip() or not self.body.strip():
            raise ValueError("subject and body must contain non-whitespace text")
        return self


__all__ = [
    "InboxComposeRequest",
    "InboxConversationView",
    "InboxDirection",
    "InboxListView",
    "InboxMessageView",
    "InboxModifyRequest",
    "InboxReplyRequest",
    "InboxThreadView",
    "InboxUnreadView",
    "InboxViewName",
]
