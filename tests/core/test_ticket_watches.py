"""Standing ticket watches: a person's change reaches the workspace, Grove's own never does.

Every test here is written from a way the feature could fail its user: a real
change that is never reported, Grove's own sticky comment waking the agent in a
loop, a forge hammered once per workspace, or a watch that outlives its
workspace. The forge is an in-memory fake whose writes move its own next read,
because a fake that only scripts answers cannot catch a feedback loop.
"""

from __future__ import annotations

import itertools
from datetime import UTC, datetime, timedelta

from grove.core.activity import DashboardDelta
from grove.core.contracts.mailboxes import MailboxAddress
from grove.core.contracts.tickets import TicketComment, TicketRef
from grove.core.contracts.watches import (
    CiPredicate,
    CommandPredicate,
    TicketPredicate,
    TimerPredicate,
    WatchOutcome,
    WatchRegistration,
)
from grove.core.errors import TicketProviderError
from grove.core.issueops.footer import render_footer, splice_footer
from grove.core.issueops.marker import SIGNATURE_MARKER, STICKY_MARKER
from grove.core.tickets.provider import TicketState
from grove.core.tickets.reads import TicketReads
from grove.core.watches.log import WatchLog
from grove.core.watches.scheduler import WatchScheduler
from grove.core.watches.subscriptions import StandingWatches
from grove.core.watches.ticket import TicketWatcher
from grove.core.watches.watcher import TimerWatcher, Watcher, WatcherRegistry
from grove.core.workspace import WorkspaceState, WorkspaceStatus

WS = "c" * 32
BOT = "grove-bot"
T0 = datetime(2026, 9, 23, 12, 0, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now


class Forge:
    """One ticket with real state: every write changes what the next read returns."""

    name = "gitea"
    context = "acme/widgets"

    def __init__(self) -> None:
        self.title = "Fix the parser"
        self.status = "open"
        self.body = "Parser drops the last token."
        self.comments: list[TicketComment] = []
        self.reviews: list[TicketComment] = []
        self.inline: dict[str, list[TicketComment]] = {}
        self.inline_reads = 0
        self.reads = 0
        self._ids = itertools.count(1)

    # the read the watcher and the publisher share; like GitHub, a PR counts its reviews
    def read_state(self, ticket_id: str, kind: str) -> TicketState:
        self.reads += 1
        ref = TicketRef(provider="gitea", id=ticket_id, title=self.title, status=self.status)
        reviews = len(self.reviews) if kind == "pull_request" else 0
        return TicketState(ref=ref, body=self.body, comment_count=len(self.comments) + reviews)

    def list_comments(self, ticket_id: str) -> list[TicketComment]:
        return list(self.comments)

    def list_reviews(self, ticket_id: str) -> list[TicketComment]:
        return list(self.reviews)

    def list_review_comments(self, ticket_id: str) -> dict[str, list[TicketComment]]:
        self.inline_reads += 1
        return dict(self.inline)

    def viewer_login(self) -> str:
        return BOT

    # writes, by a person or by Grove
    def comment(self, body: str, author: str) -> None:
        self.comments.append(TicketComment(id=str(next(self._ids)), body=body, author=author))

    def grove_sticky_flush(self) -> None:
        """What the status publisher does to a thread: its marked comment, edited again."""
        body = f"status {next(self._ids)}\n{STICKY_MARKER}\n{SIGNATURE_MARKER}"
        sticky = [c for c in self.comments if STICKY_MARKER in c.body]
        if sticky:
            index = self.comments.index(sticky[0])
            self.comments[index] = TicketComment(id=sticky[0].id, body=body, author=BOT)
        else:
            self.comments.append(TicketComment(id=str(next(self._ids)), body=body, author=BOT))

    def grove_footer_write(self) -> None:
        self.body = splice_footer(
            self.body, render_footer(workspace_url="https://grove.example/w/1")
        )


class NeverSettles(Watcher[CiPredicate]):
    """Stands in for the daemon's CI watcher, so every kind can be registered."""

    kind = "ci"

    def observe(self, predicate, now):
        return None


class CommandNeverSettles(Watcher[CommandPredicate]):
    kind = "command"

    def observe(self, predicate, now):
        return None


class Courier:
    def __init__(self) -> None:
        self.sent: list[WatchOutcome] = []

    def __call__(self, watch, outcome):
        self.sent.append(outcome)
        return "delivered", None


def _rig(tmp_path, forge: Forge | None = None):
    forge = forge or Forge()
    clock = Clock()
    courier = Courier()
    reads = TicketReads(clock=clock)
    scheduler = WatchScheduler(
        log=WatchLog(tmp_path / "watches.json"),
        # Every kind the daemon serves, because registration now refuses a kind
        # with no watcher and the reconciliation tests register all four.
        watchers=WatcherRegistry(
            [
                TicketWatcher(lambda _p: forge, reads),
                NeverSettles(),
                CommandNeverSettles(),
                TimerWatcher(),
            ]
        ),
        deliver=courier,
        clock=clock,
    )
    scheduler.prime()
    return forge, clock, courier, scheduler


def _watch(scheduler: WatchScheduler, ticket_id: str = "42") -> str:
    return scheduler.register(
        WatchRegistration(
            recipient=MailboxAddress(workspace_id=WS),
            predicate=TicketPredicate(workspace_id=WS, provider="gitea", ticket_id=ticket_id),
        )
    ).id


async def _step(clock: Clock, scheduler: WatchScheduler) -> None:
    """One minute passes and everything due is checked."""
    clock.now += timedelta(minutes=1)
    await scheduler.tick()


async def test_the_state_at_attach_is_recorded_silently_then_changes_are_mailed(tmp_path):
    forge, clock, courier, scheduler = _rig(tmp_path)
    _watch(scheduler)
    await scheduler.tick()
    assert courier.sent == []  # attaching is not news

    forge.status = "closed"
    forge.title = "Fix the tokenizer"
    forge.comment("Reproduced on main, see logs.", author="alice")
    await _step(clock, scheduler)

    [mail] = courier.sent
    assert "State changed from open to closed." in mail.summary
    assert "Title changed from 'Fix the parser' to 'Fix the tokenizer'." in mail.summary
    assert "New comment from alice: Reproduced on main, see logs." in mail.summary


async def test_a_standing_watch_keeps_going_after_it_reports(tmp_path):
    forge, clock, courier, scheduler = _rig(tmp_path)
    watch_id = _watch(scheduler)
    await scheduler.tick()
    forge.status = "closed"
    await _step(clock, scheduler)
    forge.status = "open"
    await _step(clock, scheduler)

    assert [m.summary.splitlines()[1] for m in courier.sent] == [
        "- State changed from open to closed.",
        "- State changed from closed to open.",
    ]
    row = scheduler.list().watches[0]
    assert (row.id, row.state, row.expires_at) == (watch_id, "pending", None)


async def test_groves_own_writes_never_wake_the_workspace(tmp_path):
    """The recursion guard: sticky edits, footer writes and signed replies are silent."""
    forge, clock, courier, scheduler = _rig(tmp_path)
    _watch(scheduler)
    await scheduler.tick()

    for _ in range(3):
        forge.grove_sticky_flush()
        forge.grove_footer_write()
        forge.comment(f"Opened a pull request for this.\n{SIGNATURE_MARKER}", author=BOT)
        await _step(clock, scheduler)

    assert courier.sent == []


async def test_a_comment_from_the_shared_account_is_reported_with_its_author(tmp_path):
    """The operator and every agent write through one account, so its comments are news too.

    Measured on a real pull request: 55 of 103 thread entries came from that
    account, and with them dropped the operator's own review never reached the agent.
    """
    forge, clock, courier, scheduler = _rig(tmp_path)
    _watch(scheduler)
    await scheduler.tick()
    forge.comment("Please split this into two commits.", author=BOT)
    forge.comment("Agreed.", author="alice")
    await _step(clock, scheduler)

    [mail] = courier.sent
    assert mail.summary.splitlines()[1:3] == [
        f"- New comment from {BOT} (the account Grove's agents use): "
        "Please split this into two commits.",
        "- New comment from alice: Agreed.",
    ]
    assert "may be the operator's, another agent's or your own" in mail.summary


async def test_a_human_comment_is_reported_even_beside_groves_own(tmp_path):
    forge, clock, courier, scheduler = _rig(tmp_path)
    _watch(scheduler)
    await scheduler.tick()
    forge.grove_sticky_flush()
    forge.comment("Please also cover the empty input.", author="bob")
    await _step(clock, scheduler)

    [mail] = courier.sent
    assert "New comment from bob" in mail.summary
    assert STICKY_MARKER not in mail.summary


async def test_a_review_on_a_pull_request_is_reported_in_order_with_comments(tmp_path):
    """AI reviewers post reviews, not conversation comments; both must wake the workspace."""
    forge, clock, courier, scheduler = _rig(tmp_path)
    scheduler.register(
        WatchRegistration(
            recipient=MailboxAddress(workspace_id=WS),
            predicate=TicketPredicate(
                workspace_id=WS, provider="gitea", ticket_id="42", ticket_kind="pull_request"
            ),
        )
    )
    await scheduler.tick()
    forge.reviews.append(
        TicketComment(id="r1", body="Found 2 bugs.", author="cursor[bot]", created_at=T0)
    )
    forge.comments.append(
        TicketComment(
            id="c1", body="Summary posted.", author="devin-ai[bot]", created_at=T0 + timedelta(1)
        )
    )
    await _step(clock, scheduler)

    [mail] = courier.sent
    assert mail.summary.splitlines()[1:3] == [
        "- New comment from cursor[bot]: Found 2 bugs.",
        "- New comment from devin-ai[bot]: Summary posted.",
    ]


async def test_a_review_is_followed_by_what_was_written_on_each_line(tmp_path):
    """A review's own entry is often empty; the reviewer's words sit on the diff."""
    forge, clock, courier, scheduler = _rig(tmp_path)
    scheduler.register(
        WatchRegistration(
            recipient=MailboxAddress(workspace_id=WS),
            predicate=TicketPredicate(
                workspace_id=WS, provider="gitea", ticket_id="42", ticket_kind="pull_request"
            ),
        )
    )
    await scheduler.tick()
    forge.comment("Looks close.", author="alice")
    await _step(clock, scheduler)
    # No review landed, so the inline listing is never read.
    assert forge.inline_reads == 0

    forge.reviews.append(
        TicketComment(
            id="r7",
            body="Submitted a review (commented); see its inline comments.",
            author="bob",
            created_at=T0 + timedelta(2),
        )
    )
    forge.inline = {
        "r7": [TicketComment(id="i1", body="`src/parser.py:12` Off by one here.", author="bob")],
        "r1": [TicketComment(id="i0", body="`old.py:3` An earlier review.", author="carol")],
    }
    await _step(clock, scheduler)

    assert forge.inline_reads == 1
    assert courier.sent[-1].summary.splitlines()[1:3] == [
        "- New comment from bob: Submitted a review (commented); see its inline comments.",
        "- New comment from bob: `src/parser.py:12` Off by one here.",
    ]


async def test_a_ticket_is_read_at_most_once_a_minute_however_many_watch_it(tmp_path):
    forge, clock, _courier, scheduler = _rig(tmp_path)
    for workspace in ("a" * 32, "b" * 32, "d" * 32):
        scheduler.register(
            WatchRegistration(
                recipient=MailboxAddress(workspace_id=workspace),
                predicate=TicketPredicate(workspace_id=workspace, provider="gitea", ticket_id="42"),
            )
        )
    await scheduler.tick()
    assert forge.reads == 1
    await _step(clock, scheduler)
    assert forge.reads == 2


async def test_an_unreachable_forge_is_never_reported_as_a_change(tmp_path):
    forge, clock, courier, scheduler = _rig(tmp_path)
    _watch(scheduler)
    await scheduler.tick()

    def unreachable(ticket_id, kind):
        raise TicketProviderError("503")

    forge.read_state = unreachable  # type: ignore[method-assign]
    await _step(clock, scheduler)
    assert courier.sent == []
    assert scheduler.list().watches[0].state == "pending"


def _registration(predicate) -> WatchRegistration:
    return WatchRegistration(
        recipient=MailboxAddress(workspace_id=WS),
        predicate=predicate,
        every=timedelta(minutes=1),
    )


def _all_kinds(scheduler: WatchScheduler, clock: Clock) -> list[str]:
    return [
        scheduler.register(
            _registration(
                CiPredicate(
                    provider="github",
                    owner="acme",
                    repo="widgets",
                    head_sha="a" * 40,
                )
            )
        ).id,
        scheduler.register(_registration(CommandPredicate(argv=["true"], workspace_id=WS))).id,
        scheduler.register(_registration(TimerPredicate(at=clock.now + timedelta(hours=1)))).id,
        scheduler.register(
            _registration(TicketPredicate(workspace_id=WS, provider="gitea", ticket_id="42"))
        ).id,
    ]


def _states(scheduler: WatchScheduler, watch_ids: list[str]) -> list[str]:
    rows = {row.id: row for row in scheduler.list().watches}
    return [rows[watch_id].state for watch_id in watch_ids]


def _state(status: WorkspaceStatus, refs: list[TicketRef]) -> WorkspaceState:
    return WorkspaceState(
        id=WS,
        title="t",
        repo_root="/repo",
        worktree_path="/repo/.worktrees/t",
        branch="b",
        base_branch="main",
        tmux_session="grove-t",
        agent_name="claude",
        status=status,
        created_at=T0,
        updated_at=T0,
        ticket_refs=refs,
    )


def test_subscriptions_follow_the_record_attach_detach_pause(tmp_path):
    _forge, _clock, _courier, scheduler = _rig(tmp_path)
    record: dict[str, WorkspaceState | None] = {}
    subs = StandingWatches(scheduler=scheduler, workspaces=lambda _id: record.get("ws"))

    def pending() -> set[str]:
        return {
            row.predicate.ticket_id
            for row in scheduler.list(workspace_id=WS).watches
            if row.state == "pending" and isinstance(row.predicate, TicketPredicate)
        }

    issue, pr = (
        TicketRef(provider="gitea", id="42"),
        TicketRef(provider="gitea", id="43", kind="pull_request"),
    )
    record["ws"] = _state(WorkspaceStatus.RUNNING, [issue, pr])
    subs.reconcile(WS)
    subs.reconcile(WS)  # idempotent: no second row per ticket
    assert pending() == {"42", "43"}
    assert len(scheduler.list(workspace_id=WS).watches) == 2

    record["ws"] = _state(WorkspaceStatus.RUNNING, [pr])
    subs.reconcile(WS)
    assert pending() == {"43"}

    record["ws"] = _state(WorkspaceStatus.PAUSED, [pr])
    subs.reconcile(WS)
    assert pending() == set()

    record["ws"] = None  # killed
    subs.reconcile_all([])
    assert pending() == set()


def test_a_paused_workspace_keeps_the_agents_own_waits_and_drops_standing_watches(tmp_path):
    """#976: a pause must not silently drop a timer the agent halted on."""
    _forge, clock, _courier, scheduler = _rig(tmp_path)
    record: dict[str, WorkspaceState | None] = {WS: _state(WorkspaceStatus.PAUSED, [])}
    subscriptions = StandingWatches(scheduler=scheduler, workspaces=record.get)
    watch_ids = _all_kinds(scheduler, clock)

    subscriptions.observe(
        DashboardDelta(
            kind="workspace_changed",
            seq=1,
            workspace_id=WS,
            detail={"event": "paused"},
        )
    )

    assert _states(scheduler, watch_ids) == ["pending", "pending", "pending", "cancelled"]


def test_a_killed_workspace_cancels_every_pending_recipient_owned_watch(tmp_path):
    """A kill delta has no row, so reconciliation must read the now-missing record."""
    _forge, clock, _courier, scheduler = _rig(tmp_path)
    subscriptions = StandingWatches(scheduler=scheduler, workspaces=lambda _id: None)
    watch_ids = _all_kinds(scheduler, clock)

    subscriptions.observe(
        DashboardDelta(
            kind="workspace_changed",
            seq=1,
            workspace_id=WS,
            detail={"event": "killed"},
        )
    )

    assert _states(scheduler, watch_ids) == ["cancelled"] * 4


def test_startup_cancels_all_kinds_for_a_missing_workspace(tmp_path):
    """A deleted record while the daemon was down cannot leave any callback pending."""
    _forge, clock, _courier, scheduler = _rig(tmp_path)
    subscriptions = StandingWatches(scheduler=scheduler, workspaces=lambda _id: None)
    watch_ids = _all_kinds(scheduler, clock)

    subscriptions.reconcile_all([])

    assert _states(scheduler, watch_ids) == ["cancelled"] * 4


def test_a_wait_registered_before_a_pause_is_still_pending_after_resume(tmp_path):
    """Pause then resume: the agent's timer, ci and command waits survive both edges."""
    _forge, clock, _courier, scheduler = _rig(tmp_path)
    record: dict[str, WorkspaceState | None] = {WS: _state(WorkspaceStatus.PAUSED, [])}
    subscriptions = StandingWatches(scheduler=scheduler, workspaces=record.get)
    watch_ids = _all_kinds(scheduler, clock)

    subscriptions.reconcile(WS)
    record[WS] = _state(WorkspaceStatus.RUNNING, [])
    subscriptions.reconcile(WS)

    assert _states(scheduler, watch_ids) == ["pending", "pending", "pending", "cancelled"]


def test_detaching_a_ticket_leaves_other_running_workspace_watches_pending(tmp_path):
    """Ticket attachment controls only the standing ticket subscription, never a wait."""
    _forge, clock, _courier, scheduler = _rig(tmp_path)
    record: dict[str, WorkspaceState | None] = {
        WS: _state(WorkspaceStatus.RUNNING, [TicketRef(provider="gitea", id="42")])
    }
    subscriptions = StandingWatches(scheduler=scheduler, workspaces=record.get)
    watch_ids = _all_kinds(scheduler, clock)

    subscriptions.reconcile(WS)
    record[WS] = _state(WorkspaceStatus.RUNNING, [])
    subscriptions.reconcile(WS)

    assert _states(scheduler, watch_ids) == ["pending", "pending", "pending", "cancelled"]


async def test_the_markers_alone_silence_groves_comment_when_the_login_is_unknown(tmp_path):
    """A tracker that cannot say who its token is still must not echo the sticky comment."""

    class Anonymous(Forge):
        def viewer_login(self) -> str:
            raise TicketProviderError("no /user endpoint")

    forge, clock, courier, scheduler = _rig(tmp_path, Anonymous())
    _watch(scheduler)
    await scheduler.tick()
    forge.grove_sticky_flush()
    await _step(clock, scheduler)
    assert courier.sent == []


def test_an_unreadable_log_at_startup_costs_the_orphan_sweep_never_the_daemon(tmp_path):
    """The 2026-10-15 crash loop ran through THIS call: the lifespan's reconcile_all.

    A log another Grove version wrote is refused rather than read as empty, which
    is right, and that refusal used to raise straight out of the daemon's startup
    from the final orphan sweep. The sweep is cleanup; it must log and let the
    daemon start, and the next start retries it.
    """
    _forge, _clock, _courier, scheduler = _rig(tmp_path)
    log_path = tmp_path / "watches.json"
    log_path.write_text('{"format":"grove-records","store":"watches","version":99}\n')
    scheduler._log._file.invalidate()

    StandingWatches(scheduler=scheduler, workspaces=lambda _id: None).reconcile_all([])
