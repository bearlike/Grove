"""Declarative Inbox conversations for the screenshot demo world.

Kept free of filesystem and SQLite side effects like every sibling in
``fixture/``: ``demo.json`` declares the threads, letters, questions and
artifact payloads, and ``planter/fleet.py`` materializes them through
``WorkspaceManager.attach_artifact`` and ``MailboxStore``.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from grove.core.contracts.mailboxes import InboxLabel, InboxQuestion

_FROZEN = ConfigDict(extra="forbid", frozen=True)


class DemoInboxFile(BaseModel):
    """One workspace artifact attached to an incoming agent letter."""

    model_config = _FROZEN

    name: str = Field(min_length=1)
    title: str | None = None
    content: str | None = None
    chart: bool = False

    @model_validator(mode="after")
    def _has_source(self) -> DemoInboxFile:
        if self.chart == (self.content is not None):
            raise ValueError("set exactly one of content or chart=True")
        return self


class DemoInboxLetter(BaseModel):
    """One letter in a demo Inbox conversation, ordered oldest first."""

    model_config = _FROZEN

    direction: Literal["in", "out"]
    body: str = Field(min_length=1)
    minutes_ago: int = Field(ge=1)
    read: bool = True
    questions: tuple[InboxQuestion, ...] = ()
    files: tuple[DemoInboxFile, ...] = ()

    @model_validator(mode="after")
    def _outgoing_stays_plain(self) -> DemoInboxLetter:
        if self.direction == "out" and (not self.read or self.questions or self.files):
            raise ValueError("outgoing demo letters are read and carry neither questions nor agent artifacts")
        return self


class DemoInboxThread(BaseModel):
    """One conversation between the local demo user and a live demo workspace."""

    model_config = _FROZEN

    workspace: str = Field(min_length=1)
    subject: str = Field(min_length=1, max_length=200)
    labels: tuple[InboxLabel, ...] = ()
    pinned: bool = False
    messages: tuple[DemoInboxLetter, ...] = Field(min_length=1)
