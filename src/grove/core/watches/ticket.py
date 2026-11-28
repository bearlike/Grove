"""Watch an attached issue or pull request, and describe what a person changed.

Two classes, one question each:

* :class:`TicketChange` is PURE. It compares two snapshots plus the comments
  that arrived between them, and writes the text a recipient reads. It knows
  nothing about forges, schedules or mail.
* :class:`TicketWatcher` is the I/O edge. It reads the ticket through the
  shared :class:`~grove.core.tickets.reads.TicketReads` cache (at most once a
  minute per ticket, however many workspaces hold it), lists the thread only
  when the comment count rose, and hands the scheduler the new baseline.

**Grove's own writes must never come back as a change, or the product loops.**
The sticky comment is edited every few seconds. If each edit woke the agent,
the agent would report a new phase, and the comment would be edited again. The
exclusion is built into what is compared, not bolted on as a filter afterwards:

* The snapshot holds only fields a person changes. Assignees are left out
  because Grove assigns its own account; the last-updated time is left out
  because a sticky edit can move it.
* The description is digested after
  :func:`~grove.core.issueops.footer.splice_footer` has removed Grove's badge
  region.
* A new comment counts unless it carries an issue-ops marker, which only Grove's
  own status comment and signed replies do.

**A comment is reported whoever wrote it, with its author named.** The account
the provider's token authenticates as is shared: the operator comments with it
and so does every agent running ``gh``. Dropping its comments, as this module
once did, also dropped everything the operator wrote on their own pull request
(measured on one: 55 of 103 thread entries). Grove cannot tell the two apart,
so it reports the comment, says which account wrote it, and leaves the reading
to the recipient.

A change that is only Grove's own (the count rose because Grove commented)
still moves the baseline, but silently, with an empty summary.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import ClassVar

from loguru import logger

from grove.core.contracts.tickets import TicketComment
from grove.core.contracts.watches import TicketPredicate, TicketSnapshot, WatchOutcome
from grove.core.errors import GroveError
from grove.core.issueops.footer import splice_footer
from grove.core.issueops.marker import SIGNATURE_MARKER, STICKY_MARKER
from grove.core.tickets.provider import TicketProvider, TicketState
from grove.core.tickets.reads import TicketReads
from grove.core.watches.watcher import StillWatching, Watcher

ProviderLookup = Callable[[TicketPredicate], TicketProvider | None]
"""The provider the watched workspace's repo configures, or ``None`` if it is gone.

A lookup rather than a registry, so this module never imports the engine's
orchestration, which is the same reason ``CommandWatcher`` takes one.
"""


@dataclass(frozen=True, slots=True)
class TicketChange:
    """What a person changed on one ticket between two checks. Pure; no I/O."""

    label: str
    before: TicketSnapshot
    after: TicketSnapshot
    comments: tuple[TicketComment, ...] = ()
    #: The account the provider's token belongs to, or ``None`` when it cannot say.
    own_login: str | None = None

    EXCERPT_CHARS: ClassVar[int] = 280
    """How much of one comment a message quotes; the mail points at the thread, not a copy."""

    @staticmethod
    def snapshot(state: TicketState) -> TicketSnapshot:
        """The person-authored part of one read, with Grove's badge footer removed first."""
        digest = None
        if state.body is not None:
            human = splice_footer(state.body, "")
            digest = hashlib.sha256(human.encode()).hexdigest()
        return TicketSnapshot(
            title=state.ref.title,
            status=state.ref.status,
            draft=state.ref.draft,
            body_digest=digest,
            comment_count=state.comment_count,
        )

    def lines(self) -> list[str]:
        """One sentence per change a person made, in the order a reader triages them."""
        before, after = self.before, self.after
        out: list[str] = []
        if before.status != after.status:
            out.append(
                f"State changed from {before.status or 'unknown'} to {after.status or 'unknown'}."
            )
        if before.draft != after.draft:
            out.append("Marked ready for review." if before.draft else "Converted to a draft.")
        if before.title != after.title:
            out.append(f"Title changed from {before.title!r} to {after.title!r}.")
        if before.body_digest is not None and before.body_digest != after.body_digest:
            out.append("The description was edited.")
        for comment in self.comments:
            text = " ".join(comment.body.split())
            if len(text) > self.EXCERPT_CHARS:
                text = text[: self.EXCERPT_CHARS - 1] + "…"
            out.append(f"New comment from {self._author(comment)}: {text}")
        return out

    def _author(self, comment: TicketComment) -> str:
        """Who wrote one comment, as the mail names them.

        Args:
            comment: The comment.

        Returns:
            The login, marked when it is the account Grove's own agents use,
            because that one name covers the operator and every agent.
        """
        if comment.author is None:
            return "someone"
        if comment.author == self.own_login:
            return f"{comment.author} (the account Grove's agents use)"
        return comment.author

    def summary(self) -> str:
        """The mailed text, or ``""`` when nothing a person did is in it.

        It must stand alone, because it usually lands in a fresh turn. The
        closing caveat is there because Grove cannot tell an agent's own action
        (taken with the operator's token) from the operator's.
        """
        lines = self.lines()
        if not lines:
            return ""
        return "\n".join(
            [
                f"{self.label} changed:",
                *(f"- {line}" for line in lines),
                "",
                "The account Grove's agents use is shared by the operator and every"
                " agent, so a comment from it may be the operator's, another agent's or"
                " your own. Read who it answers before acting on it.",
            ]
        )


class TicketWatcher(Watcher[TicketPredicate]):
    """Report each change a person makes to an attached ticket. Never settles on its own."""

    kind = "ticket"

    def __init__(self, providers: ProviderLookup, reads: TicketReads) -> None:
        self._providers = providers
        self._reads = reads

    def observe(self, predicate: TicketPredicate, now: datetime) -> StillWatching | None:  # noqa: ARG002
        """``None`` for "nothing moved" or "could not tell"; otherwise carry on from a new baseline.

        The first check has no baseline yet and records one silently, so the
        state the ticket was in when it was attached is never reported as news.
        """
        provider = self._providers(predicate)
        if provider is None:
            return None
        try:
            state = self._reads.state(provider, predicate.ticket_id, predicate.ticket_kind)
            after = TicketChange.snapshot(state)
            before = predicate.baseline
            if before == after:
                return None
            comments = (
                () if before is None else self._new_comments(provider, predicate, before, after)
            )
            own = None if before is None else self._own_login(provider)
        except GroveError as exc:
            logger.debug(
                "ticket watch could not read {}#{}: {}",
                predicate.provider,
                predicate.ticket_id,
                exc,
            )
            return None
        carry_on = predicate.model_copy(update={"baseline": after})
        if before is None:
            return StillWatching(carry_on)
        noun = "Pull request" if predicate.ticket_kind == "pull_request" else "Issue"
        summary = TicketChange(
            label=f"{noun} #{predicate.ticket_id}",
            before=before,
            after=after,
            comments=comments,
            own_login=own,
        ).summary()
        outcome = WatchOutcome(ok=True, summary=summary, url=state.ref.url) if summary else None
        return StillWatching(carry_on, outcome)

    def _new_comments(
        self,
        provider: TicketProvider,
        predicate: TicketPredicate,
        before: TicketSnapshot,
        after: TicketSnapshot,
    ) -> tuple[TicketComment, ...]:
        """The newest thread entries Grove did not write, listed only when the count rose.

        A review that landed is followed by its inline comments. The thread
        entry for one says only that a review was submitted, and what the
        reviewer wrote on each line is the part a recipient acts on.

        Args:
            provider: The ticket's tracker.
            predicate: Names the ticket and whether it is a pull request.
            before: The snapshot the watch held.
            after: The snapshot just read.

        Returns:
            Comments and reviews oldest first, each review's inline comments
            after it. Empty when the count did not rise or cannot be compared.
        """
        if before.comment_count is None or after.comment_count is None:
            return ()
        added = after.comment_count - before.comment_count
        if added <= 0:
            return ()
        comments = provider.list_comments(predicate.ticket_id)
        reviews = (
            provider.list_reviews(predicate.ticket_id)
            if predicate.ticket_kind == "pull_request"
            else []
        )
        undated = datetime.min.replace(tzinfo=UTC)
        # Everything ``comment_count`` counts, oldest first.
        thread = sorted([*comments, *reviews], key=lambda entry: entry.created_at or undated)
        newest = [entry for entry in thread[-added:] if not self._is_groves(entry)]
        landed = {id(review) for review in reviews}
        if not any(id(entry) in landed for entry in newest):
            return tuple(newest)
        # One extra read, and only on a check where a review actually arrived.
        inline = provider.list_review_comments(predicate.ticket_id)
        out: list[TicketComment] = []
        for entry in newest:
            out.append(entry)
            if id(entry) in landed:
                out.extend(inline.get(entry.id, ()))
        return tuple(out)

    @staticmethod
    def _is_groves(comment: TicketComment) -> bool:
        """Whether Grove wrote this itself: its status comment or one of its signed replies."""
        return SIGNATURE_MARKER in comment.body or STICKY_MARKER in comment.body

    @staticmethod
    def _own_login(provider: TicketProvider) -> str | None:
        """The bot account, or ``None`` when the tracker cannot say (the markers still apply)."""
        try:
            return provider.viewer_login()
        except GroveError:
            return None


__all__ = ["ProviderLookup", "TicketChange", "TicketWatcher"]
