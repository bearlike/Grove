"""Cross-project activity aggregation — the hub both clients consume.

The ``ActivityService`` is the tool-agnostic top of the Activity Dashboard.
It enumerates every workspace across every repo (via the
``RepoRegistry``), resolves each workspace's agent session(s), parses their
activity through the agent adapters, **blends** the transcript-derived status
with Grove's existing tmux-driven workspace reconciliation into one
``AgentActivityState``, attaches cheap diff stats, and exposes:

- ``snapshot()`` — one grouped-by-project picture for a render, and
- ``subscribe()`` + ``poll_once()`` — a delta bus the daemon (SSE) and the TUI
  (in-process) drive on a tick.

One engine source, two renderers. The service produces plain dataclasses (engine
IR); the ``contracts.activity`` Views serialize them for the wire. Best-effort
throughout (the peek contract): an unreadable transcript or a dead tmux session
degrades a field, it never breaks the snapshot.
"""

from __future__ import annotations

import contextlib
import itertools
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import IntFlag, auto
from pathlib import Path
from threading import Lock, RLock
from typing import TYPE_CHECKING, Literal

from loguru import logger

from grove.core import paths as core_paths
from grove.core.agents import (
    AgentActivity,
    AgentActivityState,
    AgentQuestion,
    AgentSession,
    SessionProvenance,
    TodoList,
    get_adapter,
    tool_outcomes,
)
from grove.core.agents.base import AgentAdapter, FleetActivityAdapter
from grove.core.agents.hook import (
    DEFAULT_SIDECAR_MAX_AGE_SECONDS,
    ClaudeHook,
    HookRecord,
    SubagentHookRecord,
)
from grove.core.agents.session_registry import NativeClaudeSession, NativeSessionRegistry
from grove.core.agents.transcript_scope import config_dir_override
from grove.core.contracts.usage import DurationView, GenerationLatencyView, TokenClassesView
from grove.core.errors import GitError, GroveError, WorkspaceNotFound
from grove.core.git import GitRepo
from grove.core.launch import AgentExit
from grove.core.manager import WorkspaceEvent, WorkspaceManager
from grove.core.phase import PhaseReport
from grove.core.registry import RepoRegistry
from grove.core.spine_facts import SpineFactsCache
from grove.core.workspace import CommitSummary, Runtime, WorkspaceState, WorkspaceStatus
from grove.core.workspace_history import WorkspaceHistoryStore

if TYPE_CHECKING:
    from grove.core.agents import AgentMessage

DeltaKind = Literal["workspace_changed", "session_activity", "workspace_source_changed"]


class RefreshDomain(IntFlag):
    """The independently-readable facts a workspace activity row combines.

    A source hint names the facts it invalidates; combining hints is a union so
    a pending worktree edge can never erase an earlier transcript edge.
    """

    TRANSCRIPT = auto()
    WORKTREE = auto()
    PHASE = auto()
    RUNTIME = auto()
    FULL = TRANSCRIPT | WORKTREE | PHASE | RUNTIME


# ─── engine IR (in-process; the contracts.activity Views mirror these) ──────


@dataclass(slots=True, frozen=True)
class LiveCounters:
    """In-flight token counters for a session mid-generation.

    Distinct from ``AgentActivity.tokens_in``/``tokens_out`` (the
    transcript-derived totals, settled once a turn flushes): this is a
    *faster* tier a client renders WHILE generating, sourced from whatever
    live side-channel is active — the wire-truth proxy is the primary
    source, with partial-message deltas or OTel metrics as fallbacks. The
    whole block is ``None`` on ``SessionActivity.live`` when no such tier is
    reporting (hidden, never zeroed) — see ``ActivityService._live_counters``.
    """

    tokens_in: int
    tokens_out: int
    generating_since: datetime


@dataclass(slots=True, frozen=True)
class SessionActivity:
    """One agent session paired with its computed activity.

    ``live`` is the optional live-counters block — ``None`` until a live
    tier is wired; the wire mirror hides the whole block rather than
    showing zeros.

    ``duration`` is the SAME ``DurationView`` the session catalog and the
    project-scoped listing already publish (:func:`grove.core.session_duration.duration_of`
    over ``adapter.read_messages``) — reused rather than re-derived, so a
    workspace card and a session-browse row can never disagree about one
    session's clocks. ``None`` on a row this tick's read never priced (a
    fleet-entry ``SessionActivity``, built by ``_fleet_entries`` from a
    different projection that carries no message spine); ``ActivityService``
    fills it wherever it resolves one.

    ``tokens`` unfolds ``activity.tokens_in`` (fresh input + cache read + cache
    creation, folded together BY DESIGN — see ``ClaudeCodeAdapter.usage_tokens``)
    back into its classes, off the same message spine ``duration`` reduces:
    cache reads routinely dwarf fresh input and are billed far cheaper, so the
    fold alone cannot explain a nine-figure number, only report it. Same
    nullability rule and the same population as ``duration``.

    ``latency`` is the model's own average response wait — generation
    intervals only, never folded with tool time the way ``duration.execution_ms``
    is. Same reduction (:func:`grove.core.session_duration.generation_latency_of`),
    same message spine, same nullability rule as ``duration`` and ``tokens``.
    """

    session: AgentSession
    activity: AgentActivity
    live: LiveCounters | None = None
    duration: DurationView | None = None
    tokens: TokenClassesView | None = None
    latency: GenerationLatencyView | None = None
    #: Main-thread compactions so far, off the same spine read; ``None`` when unread.
    #: Not on the wire: the trigger watcher is its one reader.
    compactions: int | None = None
    #: The file the main thread last edited, off the same spine read; ``None`` when
    #: unread or nothing was edited. Not on the wire: the trigger watcher reads it.
    last_edit_path: str | None = None
    # The adapter's immutable answer before runtime/sidecar evidence changes its
    # displayed state. It lets a runtime-only edge reblend without a re-parse.
    polled_activity: AgentActivity | None = None


@dataclass(slots=True, frozen=True)
class TodoProgress:
    """How far through its checklist an agent is — COUNTS ONLY, never the items.

    The bounded projection of ``TodoList`` that a dashboard card renders
    as "4/10 done". The full item list stays fetch-on-demand behind
    ``GET /workspaces/{id}/todo``: this rides the ~1 Hz ``session_activity``
    delta for every workspace on the host, and the contracts boundary forbids
    embedding an unbounded payload in that stream (the same rule that keeps
    session turns off it). A checklist is legitimately long and legitimately
    verbose; four integers are neither.

    A counts-only shape is also the only one that stays honest under the cap it
    would otherwise need — a truncated list of items reads as *the* list, where
    a count of 10 with 4 done cannot be misread.
    """

    total: int
    completed: int
    in_progress: int
    pending: int

    @classmethod
    def from_todo(cls, todo: TodoList | None) -> TodoProgress | None:
        """Count ``todo``'s items by status, or ``None`` if there is no list.

        ``None`` (no todo tool called yet) is deliberately NOT an empty
        progress: "this agent keeps no checklist" and "this agent's checklist is
        empty" are different facts, and a client must be able to hide the
        indicator for the first rather than render 0/0 — the same
        absence-is-not-a-value rule ``PhaseView`` and ``LiveCounters`` follow.

        ``total`` is sent rather than left to the client to sum, for the reason
        ``PhaseView.total`` exists: two renderers deriving the same number two
        ways is two chances to disagree.
        """
        if todo is None:
            return None
        statuses = [item.status for item in todo.items]
        return cls(
            total=len(statuses),
            completed=statuses.count("completed"),
            in_progress=statuses.count("in_progress"),
            pending=statuses.count("pending"),
        )


@dataclass(slots=True, frozen=True)
class QueueDepth:
    """How much the HARNESS is holding for this workspace — a COUNT, never the
    messages.

    The ``TodoProgress`` shape for the same reason: this rides the ~1 Hz
    ``session_activity`` delta for every workspace on the host, and a queue is
    unbounded in both length and text where the full list is one fetch away
    behind ``GET /workspaces/{id}/queue``. One integer renders "2 waiting" on
    every card for a fixed cost.

    A value OBJECT rather than a bare int on the row, so the fingerprint can
    join it whole: a fingerprint that samples one field of a composite goes
    stale silently the day a second field is added, and the symptom is a UI that
    looks merely slow.
    """

    pending: int

    @classmethod
    def from_queue(cls, queued: Sequence[object]) -> QueueDepth | None:
        """The depth of ``queued``, or ``None`` when nothing is waiting.

        ``None`` deliberately collapses "this harness has no queue Grove can
        read" with "the queue is empty", because a card renders both the same
        way — no indicator. The distinction that a client DOES act on lives on
        the fetch-on-demand route, whose ``WorkspaceQueueView.supported`` tells
        "nothing waiting" from "no idea". Putting a `supported` flag on the tick
        as well would ship a fact nothing renders, ~1 Hz, per workspace.
        """
        return cls(pending=len(queued)) if queued else None


@dataclass(slots=True, frozen=True)
class FleetSummary:
    """How many sub-agents this session's Claude Code hook has pushed status
    for, and how many are still running — COUNTS ONLY, the ``TodoProgress`` /
    ``QueueDepth`` shape applied to the live sub-agent fleet.

    Sourced from :meth:`ClaudeHook.list_subagents` — the hook's per-agent
    sidecar push, not a transcript parse — so a sub-agent shows up here the
    instant its ``SubagentStart`` fires, before its own sidechain transcript
    file necessarily exists on disk. The full per-agent roster (name, current
    tool, elapsed time) stays fetch-on-demand behind
    ``GET /workspaces/{id}/fleet``: this rides the ~1 Hz ``session_activity``
    delta for every workspace on the host, and a fleet is exactly as unbounded
    as a todo list or a message queue.
    """

    active: int
    total: int

    @classmethod
    def from_records(cls, records: Sequence[SubagentHookRecord]) -> FleetSummary | None:
        """Count ``records`` by state, or ``None`` when this session has
        pushed no sub-agent status at all — the same absence-is-not-a-value
        rule :meth:`TodoProgress.from_todo` follows: "never spawned a
        sub-agent" and "every sub-agent already finished" are different facts
        a client acts on differently (hide the indicator vs. show 0 active of
        N), so only the first collapses to ``None``.

        A sub-agent counts as active whenever its pushed state is not the
        terminal WAITING (settled only by an explicit ``SubagentStop`` — see
        :class:`SubagentHookRecord`), so a quiet-but-still-running sub-agent
        stays counted rather than aging out.
        """
        if not records:
            return None
        active = sum(1 for r in records if r.state is not AgentActivityState.WAITING)
        return cls(active=active, total=len(records))


@dataclass(slots=True, frozen=True)
class WorkspaceActivity:
    """A workspace's dashboard row: reconciled state + its sessions + cheap stats.

    ``pane_target`` is the tmux target a client promotes to a live pane on
    hover/focus; ``None`` when the session isn't live. ``base_ahead`` / ``diff_*``
    are the cheap ``--shortstat`` totals for the card — the full diff stays on the
    peek focus path (never load full diffs for a list).

    ``dirty_files`` counts uncommitted paths in the worktree — the live "the
    agent is editing" signal that precedes any commit.

    ``recent_commits`` is the durable "latest activity" signal: the last few
    commits on the workspace branch, newest first. The card reads
    ``recent_commits[0]`` ("what was done, and when it was committed") as its
    latest-activity line — commits are precise and timestamped, where the
    transcript-derived task text is ephemeral. ``observed_at`` is when this row
    was produced (the per-card "updated Xs ago"); the dashboard-wide refresh time
    is ``DashboardSnapshot.generated_at``.

    ``phase``, ``todo``, ``queue`` and ``fleet`` are the "how is the TASK going"
    fields, all ``None`` when there is nothing to say. They are DERIVED per tick
    from durable artifacts (a worktree file, the transcript, the harness's own
    queue, the hook's per-sub-agent sidecars) exactly like the session activity
    above — none is persisted onto ``WorkspaceState``, so nothing here can go
    stale relative to what the agent last wrote. All default so the row can
    still be constructed from the fields that predate them.

    ``branch`` is derived the same way and for the same reason, but against a
    field that ALREADY EXISTS on the state — and that is the trap it closes.
    ``WorkspaceState.branch`` is a create-time snapshot nothing refreshes, so
    every reader that treated it as current reported the branch the workspace was
    born on: an agent that branched afterwards had its stats computed elsewhere
    and its issue-ops comment naming a stale branch and tip commit on a public
    tracker. It is deliberately NOT written back — that field is the identity
    ``resume`` rebuilds the worktree from. Empty falls back to ``state.branch``,
    so a row built without it behaves exactly as before.
    """

    state: WorkspaceState
    sessions: tuple[SessionActivity, ...]
    base_ahead: int
    base_behind: int
    diff_added: int
    diff_removed: int
    dirty_files: int
    pane_target: str | None
    recent_commits: tuple[CommitSummary, ...]
    observed_at: datetime
    phase: PhaseReport | None = None
    todo: TodoProgress | None = None
    queue: QueueDepth | None = None
    fleet: FleetSummary | None = None
    branch: str = ""

    @property
    def live_branch(self) -> str:
        """The branch to RENDER and reason about: the live one, else the recorded one.

        One accessor so no consumer has to remember which of the two fields is
        current — the distinction that produced the bug in the first place.
        """
        return self.branch or self.state.branch

    @property
    def primary(self) -> AgentActivity | None:
        """The first (Grove-launched) session's activity, or ``None`` if untracked."""
        return self.sessions[0].activity if self.sessions else None

    @property
    def needs_attention(self) -> bool:
        # Sub-agent fleet entries (``AgentSession.parent_session_id`` set)
        # are itemized DETAIL, not separate top-level conversations: a worker
        # that finished normally settles to WAITING, which is exactly an
        # ATTENTION_STATE for a real human-facing session but means nothing of
        # the sort for a sub-agent — every workspace that ever ran one to
        # completion would otherwise spuriously ping "needs me". Only a
        # top-level session (grove_launched or a hand-started/discovered extra)
        # can raise this.
        return any(
            s.activity.needs_attention for s in self.sessions if s.session.parent_session_id is None
        )

    @property
    def fingerprint(self) -> tuple[object, ...]:
        """Cheap change-key for delta detection — what a poll compares tick to tick.

        ``observed_at`` is deliberately excluded: it changes every tick and would
        make every card emit a delta on every poll. The last commit sha is
        included so a fresh commit streams promptly even when it doesn't move the
        ahead/behind counts (an amend on the tip).

        ``phase``, ``todo``, ``queue`` and ``fleet`` go in WHOLE rather than
        field-by-field: each is a frozen value object that compares by value, so
        including the object cannot forget a field a later change adds — where
        the per-session tuple below must stay explicit precisely because
        ``AgentActivity`` carries fields that churn every tick. Note this makes
        ``PhaseReport.updated_at``
        part of the key on purpose: unlike ``observed_at`` it moves only when the
        agent actually rewrites the file, so a re-report of the same phase is a
        real "still here" signal worth streaming, not per-tick noise.
        """
        return (
            self.state.status,
            # The attached tickets: attaching moves nothing else on the row,
            # and it can happen in another process (`grove tickets attach`),
            # so without this member no subscriber would ever hear about it.
            tuple(ref.key for ref in self.state.ticket_refs),
            self.diff_added,
            self.diff_removed,
            self.dirty_files,
            self.base_ahead,
            self.base_behind,
            self.recent_commits[0].sha if self.recent_commits else None,
            self.phase,
            self.todo,
            self.queue,
            self.fleet,
            # Every session, not just the primary: a hand-started secondary's
            # state change must stream too, and a sessions set going empty (a
            # discovery miss) is itself a change worth emitting.
            tuple(
                (
                    s.activity.state,
                    s.activity.last_event_at,
                    s.activity.assistant_replies,
                    s.activity.tool_calls,
                    # A live question batch appearing or resolving must stream at
                    # once — it can arrive without a state change (the capturing
                    # PreToolUse is WORKING, like the tool call it gates).
                    tuple(q.id for q in s.activity.questions),
                    # Live counters: included so a client sees the token
                    # count tick up ~1Hz while generating, and sees the block
                    # disappear the moment a live tier stops reporting (e.g. the
                    # turn flushed and the transcript's own totals took over).
                    s.live.tokens_in if s.live is not None else None,
                    s.live.tokens_out if s.live is not None else None,
                    # A native step (compacting, retrying) starting or ending
                    # moves nothing else on the row: the state stays WORKING
                    # and the transcript is silent until it ends. The value is
                    # frozen, so the whole object keys.
                    s.activity.native.operation if s.activity.native is not None else None,
                    s.activity.native.compact_error if s.activity.native is not None else None,
                )
                for s in self.sessions
            ),
        )


@dataclass(slots=True, frozen=True)
class ProjectGroup:
    """One project's workspace rows, the dashboard's default grouping.

    ``repo_root`` is the git repo that anchors the worktrees; ``cwd`` is the
    project's working directory. For a top-level repo ``cwd == repo_root``; for a
    nested project ``cwd`` is a subdirectory, so several groups can share
    one ``repo_root`` and are distinguished by ``cwd``. ``repo_name`` stays the
    repo's basename; clients show ``cwd`` (or its tail) to disambiguate siblings.
    """

    repo_root: str
    repo_name: str
    cwd: str
    workspaces: tuple[WorkspaceActivity, ...]
    error: str | None = None
    """Why this project could not be read, or ``None`` when it was read fine.

    A project whose ``.grove/config.json`` will not parse is exactly the one an
    operator most needs the dashboard to name, so it is surfaced as a DEGRADED
    group rather than dropped. Silently omitting it would let the fleet look
    healthy while one repo had quietly vanished. ``workspaces`` is empty when
    set — nothing could be listed — so a client renders the reason in place of
    rows.
    """


@dataclass(slots=True, frozen=True)
class DashboardSnapshot:
    """The whole cross-project picture for one render."""

    projects: tuple[ProjectGroup, ...]
    generated_at: datetime

    def iter_workspaces(self) -> Iterator[WorkspaceActivity]:
        for group in self.projects:
            yield from group.workspaces

    @property
    def total_workspaces(self) -> int:
        return sum(len(g.workspaces) for g in self.projects)

    @property
    def needs_attention(self) -> int:
        return sum(1 for w in self.iter_workspaces() if w.needs_attention)


@dataclass(slots=True, frozen=True)
class DashboardDelta:
    """A change on the activity bus (engine event; the wire ``DashboardEvent`` mirrors it).

    ``workspace_changed`` is a lifecycle wake-up (create/kill/pause/…) — payload is
    ``None`` and the client re-fetches, mirroring ``WorkspaceEvent``'s pull model.
    ``session_activity`` carries the freshly recomputed ``WorkspaceActivity`` so a
    client can patch a single card without a full re-fetch.
    """

    kind: DeltaKind
    seq: int
    workspace_id: str
    repo_root: str | None = None
    workspace: WorkspaceActivity | None = None
    detail: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True, frozen=True)
class _SpineFacts:
    """Everything ONE pass over a session's message spine yields.

    A value object rather than three return values, for the reason
    ``QueueDepth``'s docstring gives about the fingerprint: a composite that
    travels whole cannot forget a member the day a fourth reduction is added.

    It exists because three of them arrived one at a time, each written as its
    own method with its own memo — and each re-called ``adapter.read_messages``.
    That call is memoized to a ``stat`` on an unchanged transcript, so it is
    cheap, but it is not free: measured on the largest real transcript on this
    host (9,568 messages, 33 MB) a warm ``read_messages`` costs **3.5 ms**
    against ``parse_activity``'s 3.4 ms, so the tick was paying ~10.5 ms per
    session where 3.5 ms would do — three times the yardstick this file's own
    guidance names ("measure it against ``parse_activity`` rather than against
    zero"). Two of the three calls were pure duplication.

    One read, three reductions, one memo.
    """

    duration: DurationView
    tokens: TokenClassesView
    latency: GenerationLatencyView
    compactions: int
    last_edit_path: str | None


class ActivityService:
    """Aggregates workspaces, sessions, and activity across every repo.

    Holds no workspace state of its own — it reads through the ``RepoRegistry``
    and the agent adapters on demand. The only state it keeps is the subscriber
    list, the per-workspace change fingerprints (for ``poll_once`` delta
    detection), a monotonic ``seq``, and a small ``GitRepo`` cache.

    The timer lives at the edge: the daemon and the TUI own the tick and call
    ``poll_once()``; the service keeps time-of-day out of its core, exactly like
    the manager keeps side effects at the boundary.
    """

    # The projection has one worker: a remote command that exceeds this budget
    # must degrade one row rather than turn the worker's 120-second git bound
    # into fleet-wide latency.
    PROJECTION_WORKER_TIMEOUT_SECONDS = 5.0

    def __init__(
        self,
        *,
        registry: RepoRegistry,
        history: WorkspaceHistoryStore | None = None,
    ) -> None:
        self._registry = registry
        # The durable record of what each workspace CLAIMED. Injected for tests;
        # built lazily otherwise, so constructing a service touches no file.
        self._history = history
        self._history_resolved = history is not None
        self._subs: list[Callable[[DashboardDelta], None]] = []
        # Repos whose manager bus we've already bridged, so re-scanning for new
        # repos never double-subscribes.
        self._bridged: set[Path] = set()
        self._bridge_unsubs: list[Callable[[], None]] = []
        # itertools.count is atomic under the GIL, so the daemon can stamp event
        # ids from a worker thread (poll_once in an executor) and the loop thread
        # (SSE snapshot frames) without a lock or a torn counter.
        self._seq = itertools.count(1)
        self._last_fingerprint: dict[str, tuple[object, ...]] = {}
        # Last definitive (state, settled_at) per session id — the hysteresis
        # memory that keeps a transient read failure (mid-write JSONL tail,
        # remote /events timeout) from flashing a live session back to
        # STARTING/UNKNOWN. Unbounded like the registry: loopback-only, small N,
        # tiny entries.
        self._settled: dict[str, tuple[AgentActivityState, datetime]] = {}
        self._git_cache: dict[Path, GitRepo] = {}
        # ONE per-session memo for every reduction over the message spine,
        # keyed by message COUNT rather than a stat signature (see
        # ``_session_spine_facts``) — unbounded like ``_settled`` above and for
        # the same reason: loopback-only, small N, tiny entries. It was three
        # parallel dicts fed by three separate reads until the cost was
        # measured; ``_SpineFacts`` carries that measurement.
        self._spine_cache: dict[
            str,
            tuple[
                tuple[object, ...],
                tuple[object, ...] | None,
                SpineFactsCache,
                _SpineFacts | None,
            ],
        ] = {}
        self._spine_lock = Lock()
        self._projection_lock = RLock()
        self._bootstrap_lock = Lock()
        self._projection: DashboardSnapshot | None = None
        self._projection_seq = 0
        self._rows: dict[str, WorkspaceActivity] = {}
        self._session_workspaces: dict[str, set[str]] = {}
        self._registry_unsub = registry.subscribe_managers(self._bridge_manager)

    def _bridge_manager(self, root: Path, manager: WorkspaceManager) -> None:
        if root not in self._bridged:
            self._bridge_unsubs.append(manager.subscribe(self._bridge_callback(str(root))))
            self._bridged.add(root)

    # ─── snapshot ──────────────────────────────────────────────────────────

    def snapshot(self) -> DashboardSnapshot:
        """Read the maintained projection, bootstrapping it if nobody has yet.

        ORDINARILY THIS IS A PURE READ: the runtime owner bootstraps at startup
        and every later change arrives as an event, so the projection is already
        there and this takes the lock and returns. The fallback exists because
        the alternative for an unbootstrapped projection is answering with an
        EMPTY FLEET — indistinguishable on the wire from a host that genuinely
        has no workspaces, which is the one answer a maintained projection must
        never invent.

        Building it here rather than blocking startup is what keeps daemon
        readiness independent of fleet size: `/healthz` reads no projection, and
        a caller that does read one is the caller that should wait for it.
        `bootstrap` is idempotent under its own lock, so concurrent first
        readers do one scan between them, not one each.
        """
        with self._projection_lock:
            if self._projection is not None:
                return self._projection
        self.bootstrap()
        with self._projection_lock:
            if self._projection is None:
                return DashboardSnapshot(projects=(), generated_at=_utcnow())
            return self._projection

    def snapshot_with_cursor(self) -> tuple[DashboardSnapshot, int]:
        """Capture state and its applied watermark under the same publication lock.

        THE BOOTSTRAP HAPPENS BEFORE THE LOCK, NEVER INSIDE IT. `snapshot` may
        now build the projection on demand, and building it takes
        `_bootstrap_lock` and then `_projection_lock` (through
        `apply_reconcile`). Calling it while already holding `_projection_lock`
        inverted that order, and two threads — one bootstrapping, one reading a
        cursor — deadlocked the whole daemon: every request including `/healthz`
        hung, because the loop thread was among them.

        Bootstrapping first costs nothing in the steady state (the projection
        exists, so it is one uncontended lock round-trip) and the pair stays
        atomic, because the snapshot and the sequence are still read together
        under one acquisition below.
        """
        self.bootstrap()
        with self._projection_lock:
            if self._projection is None:
                return DashboardSnapshot(projects=(), generated_at=_utcnow()), self._projection_seq
            return self._projection, self._projection_seq

    def bootstrap(self) -> DashboardSnapshot:
        """Build initial state once before accepting source events or readers."""
        with self._bootstrap_lock:
            if self._projection is not None:
                return self.snapshot()
            return self.reconcile()

    def prepare_reconcile(self) -> DashboardSnapshot:
        """Read the authoritative fleet snapshot without mutating the projection."""
        return self._collect_snapshot()

    def reconcile(self) -> DashboardSnapshot:
        """Synchronously recover the projection for non-runtime callers."""
        snapshot = self.prepare_reconcile()
        self.apply_reconcile(snapshot, emit=False)
        return snapshot

    def apply_reconcile(  # noqa: PLR0912
        self, snapshot: DashboardSnapshot, *, emit: bool
    ) -> None:
        """Publish a prepared snapshot and report every row changed by recovery.

        Collection runs off-loop. This owner-side half keeps persistence and event
        publication fenced to a live runtime generation, and makes a lost source
        edge visible to already-connected SSE clients rather than only to a
        later full snapshot reader.
        """
        deltas: list[DashboardDelta] = []
        current = {row.state.id: row for group in snapshot.projects for row in group.workspaces}
        with self._projection_lock:
            previous = self._rows
            for row in current.values():
                self._persist_transition(row)
            self._rows = current
            self._projection = snapshot
            self._session_workspaces.clear()
            for row in current.values():
                self._index_sessions(row)
            current_sessions = set(self._session_workspaces)
            for row in previous.values():
                for session_id in self._row_session_ids(row):
                    if session_id not in current_sessions:
                        self._settled.pop(session_id, None)
                        self._spine_cache.pop(session_id, None)
            removed = set(previous) - set(current)
            for workspace_id in removed:
                self._last_fingerprint.pop(workspace_id, None)
            if emit:
                for workspace_id, previous_row in previous.items():
                    if workspace_id not in current:
                        deltas.append(
                            DashboardDelta(
                                kind="workspace_changed",
                                seq=self.next_seq(),
                                workspace_id=workspace_id,
                                repo_root=previous_row.state.repo_root,
                                detail={"event": "killed"},
                            )
                        )
                for workspace_id, current_row in current.items():
                    old = previous.get(workspace_id)
                    if old is None or old.fingerprint != current_row.fingerprint:
                        deltas.append(
                            DashboardDelta(
                                kind="session_activity",
                                seq=self.next_seq(),
                                workspace_id=workspace_id,
                                repo_root=current_row.state.repo_root,
                                workspace=current_row,
                            )
                        )
            if deltas:
                self._projection_seq = deltas[-1].seq
            elif self._projection_seq == 0:
                self._projection_seq = self.next_seq()
        for delta in deltas:
            self._emit(delta)

    def workspace_keys_for_session(self, session_id: str) -> tuple[tuple[str, str], ...]:
        with self._projection_lock:
            return tuple(
                (self._rows[key].state.repo_root, key)
                for key in self._session_workspaces.get(session_id, ())
            )

    def _index_sessions(self, row: WorkspaceActivity) -> None:
        if row.state.agent_session_id:
            self._session_workspaces.setdefault(row.state.agent_session_id, set()).add(row.state.id)
        for session in row.sessions:
            self._session_workspaces.setdefault(session.session.session_id, set()).add(row.state.id)

    def workspace_row(self, repo_root: str, workspace_id: str) -> WorkspaceActivity | None:
        """One workspace's activity row, without ever scanning the fleet.

        The per-request seam behind ``GET /workspaces/{id}/activity``. It exists
        because a page about ONE workspace was reading its session id off
        ``snapshot()``, and ``snapshot`` BOOTSTRAPS when no projection exists
        yet — so the first reader after a daemon start paid for every workspace
        on the host before the page could paint. Measured on the reference host:
        a 40.6 s bootstrap, 22.4 s of it spent on two OFFLINE workspaces whose
        transcripts that page never renders.

        Two paths, and which one runs is the whole design:

        - **The projection already holds this row** — the ordinary case, because
          the ~1 Hz poll maintains it. Then this is a dict lookup under the
          existing lock and costs nothing (measured: the maintained fleet read
          answers in ~2 ms for exactly this reason). The row is the same object
          the stream publishes, so a page cannot disagree with its own stream.
        - **It does not** (no projection yet, or a workspace created since the
          last tick). Then exactly ONE workspace is computed. This is the path
          that used to be a fleet bootstrap, and the whole point is that a page
          about one workspace now waits for one workspace.

        Deliberately neither bootstraps nor publishes: a request must not build
        the shared projection (that is the poll's job, and the cost this exists
        to avoid) and must not advance a sequence the stream's consumers order
        on. ``None`` for an unknown workspace, so the route owns the 404.
        """
        with self._projection_lock:
            maintained = self._rows.get(workspace_id)
        if maintained is not None:
            return maintained
        mgr = self._registry.get(Path(repo_root))
        try:
            state = mgr.reconciled(workspace_id)
        except WorkspaceNotFound:
            return None
        return self._workspace_activity(mgr, state)

    def prepare_workspace_refresh(
        self,
        repo_root: str,
        workspace_id: str,
        *,
        domains: RefreshDomain = RefreshDomain.FULL,
    ) -> WorkspaceActivity | None:
        """Read only invalidated parts of one maintained workspace row.

        ``reconciled`` rather than ``get`` keeps the displayed status on every
        path. Unknown/lifecycle recovery keeps the default full refresh; an
        edge-specific caller reuses all retained immutable facts it did not
        invalidate.
        """
        mgr = self._registry.get(Path(repo_root))
        try:
            state = mgr.reconciled(workspace_id)
        except WorkspaceNotFound:
            return None
        with self._projection_lock:
            previous = self._rows.get(workspace_id)
        # `reconciled` legitimately moves the computed status (ACTIVE/IDLE/…)
        # every tick; comparing the WHOLE state would demote every runtime edge
        # to a full refresh and erase the saving the domain exists for. Compare
        # the PERSISTED identity only — everything `_reconcile_status` computes
        # is exactly what a partial refresh is trusted to recompute itself.
        if (
            previous is None
            or previous.state.updated_at != state.updated_at
            or previous.state.id != state.id
            or domains == RefreshDomain.FULL
        ):
            return self._workspace_activity(mgr, state)
        return self._refresh_row(mgr, state, previous, domains)

    def _refresh_row(
        self,
        mgr: WorkspaceManager,
        state: WorkspaceState,
        previous: WorkspaceActivity,
        domains: RefreshDomain,
    ) -> WorkspaceActivity:
        """Replace only the row facts the invalidation domain names."""
        row = replace(previous, state=state, observed_at=_utcnow())
        if domains & RefreshDomain.TRANSCRIPT:
            sessions = tuple(self.sessions_for(mgr, state))
            row = replace(
                row,
                sessions=sessions,
                todo=self._todo_progress(mgr, state, sessions),
                queue=self._queue_depth(mgr, state, sessions),
                fleet=self._fleet_summary(mgr, state),
            )
        # A worker that cannot answer keeps the retained facts `row` already carries.
        readable = not self._worker_unreadable(state)
        if readable and domains & RefreshDomain.WORKTREE:
            row = self._replace_worktree_facts(row, state)
        if readable and domains & RefreshDomain.PHASE:
            try:
                phase = (
                    self._phase(mgr, state, strict=True)
                    if state.runtime is Runtime.REMOTE
                    else self._phase(mgr, state)
                )
            except GroveError as exc:
                if state.runtime is not Runtime.REMOTE:
                    raise
                logger.debug("activity remote phase({}) failed: {}", state.id, exc)
            else:
                row = replace(row, phase=phase)
        if domains & RefreshDomain.RUNTIME:
            row = replace(row, sessions=self._reblend_sessions(mgr, state, row.sessions))
        return row

    def _reblend_sessions(
        self,
        mgr: WorkspaceManager,
        state: WorkspaceState,
        sessions: tuple[SessionActivity, ...],
    ) -> tuple[SessionActivity, ...]:
        """Reapply every non-transcript status source, over the RETAINED transcript.

        Mirrors ``_session_activity``'s post-parse pipeline exactly — native
        corroboration, the hook-sidecar override, the recorded-exit override,
        hysteresis — so a runtime-only edge (tmux active/idle, container
        liveness, a recorded agent exit) can never silently drop a BLOCKED or
        ERROR verdict the transcript domain already established by reblending
        through a simplified copy of the policy. Reading the sidecar and the
        exit recorder is a single small-file stat each, not a transcript
        parse or a git call — the cost this domain exists to avoid.
        """
        now = _utcnow()
        agent_exit = mgr.agent_exit(state)
        rebuilt: list[SessionActivity] = []
        for session in sessions:
            transcript = session.polled_activity or session.activity
            kind = session.session.adapter_kind
            adapter = get_adapter(kind)
            sidecar = self._remote_push(
                state,
                (
                    ClaudeHook.read(
                        session.session.session_id, sidecar_dir=core_paths.agent_sidecar_dir()
                    )
                    if kind == "claude_code"
                    else None
                ),
            )
            if state.runtime is Runtime.REMOTE:
                transcript = self._remote_clock(state, transcript, sidecar)
            native = (
                NativeSessionRegistry.for_session(session.session.session_id)
                if kind == "claude_code"
                else None
            )
            has_transcript = (
                session.session.transcript_path is not None
                or transcript.state is not AgentActivityState.UNKNOWN
            )
            pane_not_authoritative = adapter.remote or not mgr.provides_pane
            blended = self._blend(
                state.status,
                transcript,
                has_transcript=has_transcript,
                provenance=session.session.provenance,
                remote=pane_not_authoritative,
                now=now,
            )
            if native is not None:
                blended = self._with_native_status(blended, native)
            if sidecar is not None and sidecar.supersedes_poll(
                now=now, transcript_at=transcript.last_event_at
            ):
                blended = sidecar.state
            blended = self._with_native_step(blended, sidecar)
            if agent_exit is not None and agent_exit.failed:
                blended = AgentActivityState.ERROR
            blended = self._settle(session.session.session_id, blended, now)
            rebuilt.append(
                replace(
                    session,
                    activity=replace(
                        session.activity,
                        state=blended,
                        last_event_at=transcript.last_event_at,
                        current_task=(
                            agent_exit.reason
                            if agent_exit is not None and agent_exit.failed
                            else session.activity.current_task
                        ),
                    ),
                )
            )
        return tuple(rebuilt)

    def apply_workspace_refresh(
        self, repo_root: str, workspace_id: str, row: WorkspaceActivity | None
    ) -> None:
        """Publish the owner-approved result of one prepared workspace read."""
        if row is None:
            self.remove_workspace(repo_root, workspace_id)
            return
        self._persist_transition(row)
        with self._projection_lock:
            previous = self._rows.get(workspace_id)
            self._remove_session_index(workspace_id, evict=False)
            self._rows[workspace_id] = row
            self._index_sessions(row)
            self._replace_projection_row(repo_root, workspace_id, row)
            if previous is not None and previous.fingerprint == row.fingerprint:
                return
            self._projection_seq = self.next_seq()
            delta = DashboardDelta(
                kind="session_activity",
                seq=self._projection_seq,
                workspace_id=workspace_id,
                repo_root=repo_root,
                workspace=row,
            )
        self._emit(delta)

    def source_changed(self, repo_root: str, workspace_id: str) -> None:
        """Invalidate content queries even when activity counters stayed equal."""
        self._emit(
            DashboardDelta(
                kind="workspace_source_changed",
                seq=self.next_seq(),
                workspace_id=workspace_id,
                repo_root=repo_root,
            )
        )

    def refresh_workspace(self, repo_root: str, workspace_id: str) -> None:
        """Synchronously refresh one key for non-runtime callers."""
        self.apply_workspace_refresh(
            repo_root, workspace_id, self.prepare_workspace_refresh(repo_root, workspace_id)
        )

    def _persist_transition(self, row: WorkspaceActivity) -> None:
        previous = self._rows.get(row.state.id)
        if previous is None or (
            previous.phase != row.phase or previous.state.ticket_refs != row.state.ticket_refs
        ):
            self._record_history(row.state, row.phase)

    def remove_workspace(self, repo_root: str, workspace_id: str) -> None:
        with self._projection_lock:
            self._remove_session_index(workspace_id)
            previous = self._rows.pop(workspace_id, None)
            self._last_fingerprint.pop(workspace_id, None)
            self._replace_projection_row(repo_root, workspace_id, None)
            if previous is None:
                return
            self._projection_seq = self.next_seq()
            delta = DashboardDelta(
                kind="workspace_changed",
                seq=self._projection_seq,
                workspace_id=workspace_id,
                repo_root=repo_root,
                detail={"event": "killed"},
            )
        self._emit(delta)

    @staticmethod
    def _row_session_ids(row: WorkspaceActivity) -> set[str]:
        sessions = {session.session.session_id for session in row.sessions}
        if row.state.agent_session_id:
            sessions.add(row.state.agent_session_id)
        return sessions

    def _remove_session_index(self, workspace_id: str, *, evict: bool = True) -> None:
        previous = self._rows.get(workspace_id)
        if previous is None:
            return
        sessions = self._row_session_ids(previous)
        for session_id in sessions:
            ids = self._session_workspaces.get(session_id)
            if ids is None:
                continue
            ids.discard(workspace_id)
            if not ids:
                del self._session_workspaces[session_id]
                if evict:
                    self._settled.pop(session_id, None)
                    self._spine_cache.pop(session_id, None)

    def _replace_projection_row(
        self, repo_root: str, workspace_id: str, row: WorkspaceActivity | None
    ) -> None:
        groups = list(self._projection.projects) if self._projection is not None else []
        target = str(Path(repo_root) / row.state.project_subpath) if row is not None else None
        found = False
        for index, group in enumerate(groups):
            rows = tuple(item for item in group.workspaces if item.state.id != workspace_id)
            if row is not None and group.cwd == target:
                rows = (*rows, row)
                found = True
            groups[index] = replace(group, workspaces=rows)
        if row is not None and not found:
            groups.append(
                ProjectGroup(
                    repo_root=repo_root,
                    repo_name=Path(repo_root).name,
                    cwd=target or repo_root,
                    workspaces=(row,),
                )
            )
        self._projection = DashboardSnapshot(
            projects=tuple(sorted(groups, key=lambda group: group.cwd)), generated_at=_utcnow()
        )

    def _collect_snapshot(self) -> DashboardSnapshot:
        """One grouped-by-project picture across every known repo.

        Reuses ``RepoRegistry.known_roots()`` + per-manager ``list()`` (which
        already reconciles workspace status), then layers agent activity on top.
        Bounded subprocess work per running workspace — the same discipline the
        peek rail already follows.
        """
        self._ensure_bridged()
        # One group per known *project*. Several nested projects can share
        # one repo root — and thus one Manager — so workspaces are listed once per
        # repo and split into groups by their persisted ``project_subpath``. A
        # workspace whose subpath matches no declared project still gets its own
        # implied group (no row is ever dropped); every declared project appears
        # even when empty, carried per-project regardless of whether it has
        # workspaces.
        seeded: dict[Path, dict[str, Path]] = {}  # repo_root → {subpath: project_cwd}
        for project in self._registry.known_projects():
            root = project.repo_root.resolve()
            sub = self._subpath(root, project.cwd)
            seeded.setdefault(root, {})[sub] = project.cwd
        groups: list[ProjectGroup] = []
        for root, declared in seeded.items():
            try:
                mgr = self._registry.get(root)
            except Exception as exc:  # best-effort: never break the snapshot
                # The same isolation the per-workspace git reads below already
                # have. This one gates the whole ITERATION rather than one row,
                # so without it a stray comma in one repo's config blanks the
                # dashboard for every repo, plus every open SSE stream.
                logger.warning("activity: project {} unreadable: {}", root, exc)
                groups.extend(self._degraded_groups(root, declared, exc))
                continue
            cwds = dict(declared)  # subpath → project cwd (seeds empty groups)
            rows_by_sub: dict[str, list[WorkspaceActivity]] = {sub: [] for sub in cwds}
            for state in mgr.list():
                sub = state.project_subpath
                cwds.setdefault(sub, root / sub if sub else root)
                rows_by_sub.setdefault(sub, []).append(self._workspace_activity(mgr, state))
            for sub, cwd in cwds.items():
                groups.append(
                    ProjectGroup(
                        repo_root=str(root),
                        repo_name=root.name,
                        cwd=str(cwd),
                        workspaces=tuple(rows_by_sub.get(sub, [])),
                    )
                )
        groups.sort(key=lambda g: g.cwd)
        return DashboardSnapshot(projects=tuple(groups), generated_at=_utcnow())

    def regroup_projects(self) -> tuple[DashboardSnapshot, int]:
        """Re-fit the held projection to the registry's CURRENT project list.

        A project added to or removed from config changes the groups and no
        row, so this reads no workspace, transcript or git — unlike
        `reconcile`, which re-reads the whole fleet (measured 57 s on a busy
        host) to answer the same question. Rows stay in the group they already
        sit in; a group no row holds and no project declares is dropped.
        Returns the new snapshot with its cursor, for a caller to push.
        """
        projects = self._registry.known_projects()
        self.bootstrap()
        with self._projection_lock:
            held = {g.cwd: g for g in self._projection.projects} if self._projection else {}
            groups = {
                str(p.cwd): held.get(str(p.cwd))
                or ProjectGroup(
                    repo_root=str(p.repo_root),
                    repo_name=p.repo_root.name,
                    cwd=str(p.cwd),
                    workspaces=(),
                )
                for p in projects
            }
            for cwd, group in held.items():
                if group.workspaces:
                    groups.setdefault(cwd, group)
            self._projection = DashboardSnapshot(
                projects=tuple(sorted(groups.values(), key=lambda g: g.cwd)),
                generated_at=_utcnow(),
            )
            self._projection_seq = self.next_seq()
            return self._projection, self._projection_seq

    @staticmethod
    def _subpath(repo_root: Path, cwd: Path) -> str:
        """POSIX subpath of ``cwd`` under ``repo_root`` ("" when they're equal).

        Mirrors ``WorkspaceManager._project_subpath`` so a declared project's cwd
        keys the same group its workspaces (whose ``project_subpath`` the manager
        derived the same way) land in."""
        try:
            rel = cwd.resolve().relative_to(repo_root)
        except ValueError:
            return ""
        posix = rel.as_posix()
        return "" if posix == "." else posix

    # ─── delta bus ─────────────────────────────────────────────────────────

    def subscribe(self, callback: Callable[[DashboardDelta], None]) -> Callable[[], None]:
        """Register a delta callback. Returns an unsubscribe handle (idempotent)."""
        self._subs.append(callback)

        def _unsub() -> None:
            with contextlib.suppress(ValueError):
                self._subs.remove(callback)

        return _unsub

    @staticmethod
    def _degraded_groups(
        root: Path, declared: dict[str, Path], exc: Exception
    ) -> list[ProjectGroup]:
        """One rowless group per declared project of a repo that could not be read.

        Per DECLARED project rather than one per repo, so a repo hosting several
        nested projects degrades the same shape it renders when healthy —
        a client's grouping does not change under failure, only its contents.
        """
        reason = f"{type(exc).__name__}: {exc}"
        return [
            ProjectGroup(
                repo_root=str(root),
                repo_name=root.name,
                cwd=str(cwd),
                workspaces=(),
                error=reason,
            )
            for cwd in declared.values()
        ]

    def poll_once(self) -> None:
        """Compatibility entry for explicit reconciliation, not recurring discovery.

        Delegates to ``apply_reconcile(emit=True)`` rather than diffing itself.
        The earlier shape snapshotted ``_rows``, called ``reconcile()`` — which
        REPLACES ``_rows`` on its way through ``apply_reconcile`` — and then
        compared against a baseline that had already been overwritten, so it
        emitted nothing and every notification trigger driven by an explicit
        poll went silent. ``apply_reconcile`` already owns the diff, the
        removal deltas and the cursor, so the second copy could only ever be
        the wrong one.
        """
        self.apply_reconcile(self.prepare_reconcile(), emit=True)

    def close(self) -> None:
        """Tear down all manager-bus bridges and subscribers (daemon shutdown)."""
        for unsub in self._bridge_unsubs:
            with contextlib.suppress(Exception):
                unsub()
        self._registry_unsub()
        self._bridge_unsubs.clear()
        self._bridged.clear()
        self._subs.clear()
        with self._projection_lock:
            self._rows.clear()
            self._session_workspaces.clear()
            self._projection = None
            self._settled.clear()
            self._spine_cache.clear()
            self._git_cache.clear()

    # ─── per-workspace computation ─────────────────────────────────────────

    def _workspace_activity(
        self, mgr: WorkspaceManager, state: WorkspaceState
    ) -> WorkspaceActivity:
        sessions = tuple(self.sessions_for(mgr, state))
        if self._worker_unreadable(state):
            with self._projection_lock:
                previous = self._rows.get(state.id)
            facts = self._carried_facts(state, previous)
            phase = previous.phase if previous is not None else None
        else:
            try:
                facts = self._worktree_facts(state)
                phase = (
                    self._phase(mgr, state, strict=True)
                    if state.runtime is Runtime.REMOTE
                    else self._phase(mgr, state)
                )
            except (GitError, GroveError) as exc:
                # A remote worker that missed the projection deadline is no more
                # readable than a frozen one. Keep its last facts rather than
                # letting one row's timeout delay every other row's refresh.
                if state.runtime is not Runtime.REMOTE:
                    raise
                logger.debug("activity remote worktree({}) failed: {}", state.id, exc)
                with self._projection_lock:
                    previous = self._rows.get(state.id)
                facts = self._carried_facts(state, previous)
                phase = previous.phase if previous is not None else None
        ahead, behind, added, removed, dirty, pane_target, commits, branch = facts
        return WorkspaceActivity(
            state=state,
            sessions=sessions,
            base_ahead=ahead,
            base_behind=behind,
            diff_added=added,
            diff_removed=removed,
            dirty_files=dirty,
            pane_target=pane_target,
            recent_commits=commits,
            observed_at=_utcnow(),
            phase=phase,
            todo=self._todo_progress(mgr, state, sessions),
            queue=self._queue_depth(mgr, state, sessions),
            fleet=self._fleet_summary(mgr, state),
            branch=branch,
        )

    def _replace_worktree_facts(
        self, row: WorkspaceActivity, state: WorkspaceState
    ) -> WorkspaceActivity:
        """Replace every git-derived member while leaving transcript facts intact."""
        try:
            facts = self._worktree_facts(state)
            ahead, behind, added, removed, dirty, pane_target, commits, branch = facts
        except GitError as exc:
            if state.runtime is not Runtime.REMOTE:
                raise
            logger.debug("activity remote worktree({}) failed: {}", state.id, exc)
            return row
        return replace(
            row,
            base_ahead=ahead,
            base_behind=behind,
            diff_added=added,
            diff_removed=removed,
            dirty_files=dirty,
            pane_target=pane_target,
            recent_commits=commits,
            branch=branch,
        )

    @staticmethod
    def _worker_unreadable(state: WorkspaceState) -> bool:
        """Whether a remote workspace's worker cannot answer a read right now.

        A frozen or hibernated workload is paused or gone, and an OFFLINE one
        has no worker on the channel (``RemoteRuntime.liveness``). Each read
        through it would wait out ``GitRepo.TIMEOUT_SECONDS``, and a full
        refresh makes about six of them on the projection's ONE thread, so a
        single frozen remote stalled every row on the host for 11 m 39 s
        (#1070). Frozen is Grove's own stamp, so it holds whether or not the
        platform's pause took.

        Returns:
            ``True`` for a REMOTE workspace that is frozen, hibernated or
            OFFLINE; ``False`` for every other workspace.
        """
        return state.runtime is Runtime.REMOTE and (
            state.frozen_at is not None
            or state.hibernated_at is not None
            or state.status is WorkspaceStatus.OFFLINE
        )

    @staticmethod
    def _carried_facts(
        state: WorkspaceState, previous: WorkspaceActivity | None
    ) -> tuple[int, int, int, int, int, str | None, tuple[CommitSummary, ...], str]:
        """The git and pane facts of the last row, for a worker that cannot be read.

        Args:
            state: The workspace being refreshed.
            previous: Its maintained row, or ``None`` when it has none yet.

        Returns:
            The previous row's facts, or zeros and the recorded branch when there
            is no previous row: the same answer a failed read already degrades to.
        """
        if previous is None:
            return 0, 0, 0, 0, 0, None, (), state.branch
        return (
            previous.base_ahead,
            previous.base_behind,
            previous.diff_added,
            previous.diff_removed,
            previous.dirty_files,
            previous.pane_target,
            previous.recent_commits,
            previous.branch,
        )

    def _worktree_facts(
        self, state: WorkspaceState
    ) -> tuple[int, int, int, int, int, str | None, tuple[CommitSummary, ...], str]:
        """The git and pane facts an actual worktree edge invalidates."""
        remote = state.runtime is Runtime.REMOTE
        git = self._git_of(state)
        # Only a remote row hands its bounded reader over: a local row's live
        # branch is its WORKTREE's HEAD, and `git` here answers for the repo root.
        branch = self._live_branch(state, git=git if remote else None, strict=remote)
        try:
            ahead, behind = git.ahead_behind(branch, state.base_branch)
        except Exception as exc:
            if remote:
                raise
            logger.debug("activity ahead_behind({}) failed: {}", state.id, exc)
            ahead = behind = 0
        try:
            added, removed = git.diff_stats(branch, state.diff_base)
        except Exception as exc:
            if remote:
                raise
            logger.debug("activity diff_stats({}) failed: {}", state.id, exc)
            added = removed = 0
        try:
            dirty = git.dirty_file_count(state.changes_root)
        except Exception as exc:
            if remote:
                raise
            logger.debug("activity dirty_file_count({}) failed: {}", state.id, exc)
            dirty = 0
        try:
            pane_target = self._registry.get(Path(state.repo_root)).pane_target_for(state)
        except Exception as exc:
            logger.debug("activity pane_target({}) failed: {}", state.id, exc)
            pane_target = None
        try:
            commits = git.recent_commits(branch, limit=3)
        except Exception as exc:
            if remote:
                raise
            logger.debug("activity recent_commits({}) failed: {}", state.id, exc)
            commits = ()
        return ahead, behind, added, removed, dirty, pane_target, commits, branch

    @classmethod
    def _phase(
        cls, mgr: WorkspaceManager, state: WorkspaceState, *, strict: bool = False
    ) -> PhaseReport | None:
        try:
            return mgr.phase_for(
                state,
                timeout=cls.PROJECTION_WORKER_TIMEOUT_SECONDS
                if state.runtime is Runtime.REMOTE
                else None,
                strict=strict,
            )
        except Exception as exc:
            if strict:
                raise
            logger.debug("activity phase({}) failed: {}", state.id, exc)
            return None

    @staticmethod
    def _todo_progress(
        mgr: WorkspaceManager, state: WorkspaceState, sessions: Sequence[SessionActivity]
    ) -> TodoProgress | None:
        try:
            return TodoProgress.from_todo(
                mgr.latest_todo_for(
                    state, session_id=sessions[0].session.session_id if sessions else None
                )
            )
        except Exception as exc:
            logger.debug("activity latest_todo({}) failed: {}", state.id, exc)
            return None

    @staticmethod
    def _queue_depth(
        mgr: WorkspaceManager, state: WorkspaceState, sessions: Sequence[SessionActivity]
    ) -> QueueDepth | None:
        try:
            return QueueDepth.from_queue(
                mgr.pending_queue_for(
                    state, session_id=sessions[0].session.session_id if sessions else None
                )
            )
        except Exception as exc:
            logger.debug("activity pending_queue({}) failed: {}", state.id, exc)
            return None

    @staticmethod
    def _fleet_summary(mgr: WorkspaceManager, state: WorkspaceState) -> FleetSummary | None:
        try:
            return (
                FleetSummary.from_records(
                    ClaudeHook.list_subagents(
                        state.agent_session_id, sidecar_dir=core_paths.agent_sidecar_dir()
                    )
                )
                if state.agent_session_id and mgr.effective_kind(state) == "claude_code"
                else None
            )
        except Exception as exc:
            logger.debug("activity fleet({}) failed: {}", state.id, exc)
            return None

    def sessions_for(self, mgr: WorkspaceManager, state: WorkspaceState) -> list[SessionActivity]:
        """The workspace's agent session(s) with blended activity.

        Public seam with two consumers — the daemon's poll (via
        ``_workspace_activity``) and the TUI list screen's slow tick — so the
        blend + hook-sidecar policy stays in this single site.

        Discovery is a read-only fs glob over ``state.transcript_scan_cwds`` —
        ``agent_cwd`` (``worktree/subpath``, where the agent runs) unioned with
        the worktree root (a session hand-started at the repo root of a nested
        project records *its* cwd), led by the transcript context's own
        recorded cwd when the workspace has one. It **always runs**,
        adapter-gated only (generic/shell discover nothing):
        ``cfg.hooks.enabled`` gates the sidecar push, never read-only
        discovery.

        Every adapter read below is wrapped in ``mgr.transcript_scope(state)`` —
        an agent launched under a pinned ``CLAUDE_CONFIG_DIR``/``CODEX_HOME``
        wrote its transcript where this process's ambient env does not point,
        and an unscoped read finds nothing and pins the card at STARTING. That
        is the manager's shared seam, not a local copy: this file once kept its
        own two-line version, which is exactly how the same invariant came to be
        forgotten at four other read sites.

        Two paths, by whether Grove minted a deterministic id at create:

        - **Minted id present** (the happy path): that ``grove_launched``
          session is the primary; only the discovered sessions this workspace
          *adopts* ride along as ``fs_discovered`` extras. Candidates are
          pre-filtered on CHEAP head metadata (birth) + the sidecar BEFORE any
          full parse (#F5), so per-tick cost is O(new sessions), not O(history) —
          a historical transcript predating the workspace is excluded from the
          card entirely (the "adopt only what's ours; the rest is noise"
          precedent). Exception: a minted id that is a *dead pointer* yields the
          primary slot to the newest adopted session; the minted entry rides
          behind and reclaims primary the moment it materializes.
        - **No minted id** — a workspace whose agent wasn't ``kind="claude_code"``
          at create, one created before minting existed, or a purely hand-started
          run. With no minted session there is no reference pane, so adoption is
          birth-only (#F1); adopt the single most-recent session that passes.
          Nothing adopted (every candidate predates this workspace, e.g. a reused
          ROOT cwd) → honestly sessionless.

        Adoption weighs transcript birth AND a hook sidecar proving the session
        was live in this workspace's own PANE after creation
        (`ClaudeHook.adopts`) — the sidecar arm lets a session *resumed* inside
        the pane (born before the workspace) be adopted, and the pane check keeps
        a shared cwd (ROOT placement) from adopting another live workspace's
        session (#F1).
        """
        kind = mgr.effective_kind(state)
        adapter = get_adapter(kind)
        now = _utcnow()
        # The single cwd a one-shot read keys off: the transcript context's
        # recorded cwd when the workspace has one, else `agent_cwd` — which is
        # exactly what `transcript_scan_cwds` puts first, by documented order.
        minted_cwd = state.transcript_scan_cwds[0]
        # Read ONCE per workspace per tick, not once per session: the agent
        # command is the workspace's, so its exit is a workspace-level fact
        # that every session in this pane inherits. `None` — the overwhelmingly
        # common case — means the command has not exited.
        #
        # Asked of the MANAGER rather than the file: where the fact lives is a
        # property of the runtime, and only the manager knows which one this
        # workspace has. A host agent's exit is in the recorder's
        # file (one failed stat); a containerized agent under an in-container
        # tmux IS the pane's process, so tmux holds its exit status and the file
        # would never have been written.
        agent_exit = mgr.agent_exit(state)

        if state.agent_session_id:
            # Read the minted sidecar ONCE (#F9): it drives the minted blend,
            # the dead-pointer test, AND is the reference pane every candidate's
            # adoption is verified against (#F1).
            minted_sidecar = ClaudeHook.read(
                state.agent_session_id, sidecar_dir=core_paths.agent_sidecar_dir()
            )
            reference_pane = minted_sidecar.tmux_pane if minted_sidecar is not None else None
            minted = self._session_activity(
                mgr,
                state,
                kind,
                state.agent_session_id,
                "grove_launched",
                now,
                sidecar=minted_sidecar,
                cwd=minted_cwd,
                agent_exit=agent_exit,
            )
            minted_fleet = self._fleet_entries(mgr, kind, state, state.agent_session_id, minted_cwd)
            # Only the adopted concurrent sessions ride along; the cheap pre-filter
            # already dropped history, so a full parse is paid per NEW session, not
            # per historical transcript in the cwd (#F5).
            extras: list[SessionActivity] = []
            extras_fleet: list[SessionActivity] = []
            for sid, cwd, sidecar in self._adopted_candidates(
                mgr,
                adapter,
                state,
                reference_pane=reference_pane,
                exclude_id=state.agent_session_id,
            ):
                extras.append(
                    self._session_activity(
                        mgr,
                        state,
                        kind,
                        sid,
                        "fs_discovered",
                        now,
                        sidecar=sidecar,
                        cwd=cwd,
                        agent_exit=agent_exit,
                    )
                )
                extras_fleet.extend(self._fleet_entries(mgr, kind, state, sid, cwd))
            if self._minted_unmaterialized(adapter, minted, minted_sidecar, now) and extras:
                # The minted --session-id is a dead pointer (rotated by `/clear`,
                # hand-restarted, or ended). Extras are already adoption-filtered
                # and newest-first, so the head is the live session to promote;
                # the minted entry rides behind and reclaims primary the moment
                # it materializes.
                return [*extras, *extras_fleet, minted, *minted_fleet]
            return [minted, *minted_fleet, *extras, *extras_fleet]

        # No minted id: recover the *live* session by discovery — birth-only, as
        # there is no minted session to source a reference pane from (#F1). The
        # pre-filter walks scan_cwds newest-first and returns adopted candidates
        # only, so we full-parse just the most-recent one (the rest is noise).
        for sid, cwd, sidecar in self._adopted_candidates(
            mgr, adapter, state, reference_pane=None, exclude_id=None
        ):
            primary = self._session_activity(
                mgr,
                state,
                kind,
                sid,
                "fs_discovered",
                now,
                sidecar=sidecar,
                cwd=cwd,
                agent_exit=agent_exit,
            )
            return [primary, *self._fleet_entries(mgr, kind, state, sid, cwd)]
        return []

    def _fleet_entries(
        self,
        mgr: WorkspaceManager,
        kind: str,
        state: WorkspaceState,
        session_id: str,
        cwd: Path,
    ) -> list[SessionActivity]:
        """Itemized in-session sub-agent fleet members for one session —
        additional ``WorkspaceActivityView.sessions`` rows alongside the
        primary/adopted-extra entries, each an ordinary ``SessionActivity`` (its
        ``AgentSession.parent_session_id`` points back at ``session_id``) so no
        new wire shape is needed. The existing ``active_subagents`` COUNT is
        untouched — it stays derived inside ``parse_activity`` — this only adds
        the itemized detail alongside it.

        Answered by any adapter that records a structural child relation
        (``FleetActivityAdapter``: Claude Code's sidechain threads, OpenCode's
        child sessions); every other kind is a cheap no-op. This runs on the
        activity poll, so an adapter lists only children that are still live.
        A CLI ``--bg`` background run is a separate top-level session, not a
        sub-agent thread, so it is out of scope here.
        """
        adapter = get_adapter(kind)
        if not isinstance(adapter, FleetActivityAdapter):
            return []
        with mgr.transcript_scope(state):
            return [
                SessionActivity(session=session, activity=fleet_activity)
                for session, fleet_activity in adapter.fleet_activity(cwd, session_id)
            ]

    def _adopted_candidates(
        self,
        mgr: WorkspaceManager,
        adapter: AgentAdapter,
        state: WorkspaceState,
        *,
        reference_pane: str | None,
        exclude_id: str | None,
    ) -> list[tuple[str, Path, HookRecord | None]]:
        """Discovered sessions this workspace adopts — cheaply pre-filtered (#F5).

        Unions ``discover_births`` across ``state.transcript_scan_cwds`` (#F7;
        the context's recorded cwd rides at the head of that union), sorts the
        result newest-first by mtime, then applies the adoption gate on
        the CHEAP head metadata (birth) plus the sidecar — reading each
        candidate's sidecar exactly once (#F9) — BEFORE the caller pays any full
        transcript parse. Returns ``(session_id, cwd, sidecar)`` for the passers,
        newest-first: the cwd the session was discovered under (so its parse and
        pane check key on the right directory across a nested project's union)
        and the already-read sidecar (so the caller reuses it for the blend). A
        candidate that predates the workspace and left no pane-live sidecar is
        dropped here and never full-parsed.

        Only the discovery union is env-scoped: the sidecar reads and the
        adoption gate below are env-independent, so the process-global config-dir
        override is held across the globs alone and released before them.
        """
        merged: list[tuple[str, datetime | None, float, Path]] = []
        with mgr.transcript_scope(state):
            for cwd in state.transcript_scan_cwds:
                for sid, born_at, mtime in adapter.discover_births(cwd, exclude_id=exclude_id):
                    merged.append((sid, born_at, mtime, cwd))
        merged.sort(key=lambda t: -t[2])  # newest-first by mtime across the union
        out: list[tuple[str, Path, HookRecord | None]] = []
        seen: set[str] = set()
        for sid, born_at, _mtime, cwd in merged:
            if sid in seen:
                continue
            seen.add(sid)
            sidecar = ClaudeHook.read(sid, sidecar_dir=core_paths.agent_sidecar_dir())
            if ClaudeHook.adopts(
                state, born_at, candidate=sidecar, reference_pane=reference_pane, cwd=cwd
            ):
                out.append((sid, cwd, sidecar))
        return out

    def _minted_unmaterialized(
        self,
        adapter: AgentAdapter,
        minted: SessionActivity,
        sidecar: HookRecord | None,
        now: datetime,
    ) -> bool:
        """Whether the minted ``--session-id`` is a dead pointer eligible for recovery.

        The minted id carries no live work in three shapes: an in-process
        rotation (`/clear` mints a fresh id in the same claude), a hand-restart,
        or the session ending outright. A materialized session — one with a
        transcript on disk — is NEVER a dead pointer (#F6): a just-remapped or
        resumed session whose last hook event is ``SessionEnd`` has a transcript
        and must stay primary, showing its honest idle/done state, rather than
        being demoted against the trusted manual pin. So both detectors require
        no transcript:

        - **No transcript, blend STARTING/UNKNOWN** — nothing was written under
          this id and no sidecar settled it, so it's honestly empty.
        - **No transcript, latest sidecar event ``SessionEnd``** — the session is
          over even though ``SessionEnd`` settles the blend to IDLE (not
          STARTING/UNKNOWN); without this the dead pointer reads as a live-but-quiet
          session and recovery never runs. Gated on the sidecar still superseding
          the poll, so a transcript that somehow outran the ``SessionEnd`` keeps
          the id materialized.

        The threaded ``sidecar`` is the minted session's, read once by the caller
        (#F9). Remote adapters never recover this way (no local session to rotate).
        """
        if adapter.remote or minted.session.transcript_path is not None:
            return False
        if (
            sidecar is not None
            and sidecar.event == "SessionEnd"
            and sidecar.supersedes_poll(now=now, transcript_at=minted.activity.last_event_at)
        ):
            return True
        return minted.activity.state in (
            AgentActivityState.STARTING,
            AgentActivityState.UNKNOWN,
        )

    def _session_activity(
        self,
        mgr: WorkspaceManager,
        state: WorkspaceState,
        kind: str,
        session_id: str,
        provenance: SessionProvenance,
        now: datetime,
        *,
        sidecar: HookRecord | None,
        cwd: Path,
        agent_exit: AgentExit | None = None,
    ) -> SessionActivity:
        adapter = get_adapter(kind)
        sidecar = self._remote_push(state, sidecar)
        # ``cwd`` is the directory this session was discovered under — agent_cwd
        # for the minted session, the discovered cwd for an extra (which may be
        # the worktree root for a nested project's root-recorded session, #F7).
        # Both filesystem adapters exact-string-match it, so keying locate/parse
        # off the wrong directory would miss the transcript.
        #
        # The ``sidecar`` is pre-read once per session per tick (#F9) and reused
        # for both the push-status override and the pending-question surface.
        # locate stays alongside the (cwd, session_id)-keyed parse: the paths
        # feed the displayed transcript_path and the STARTING detection below.
        #
        # Both reads resolve the adapter's config dir from THIS process's env, so
        # a workspace whose agent was launched under a pinned one is read inside
        # its scope — held around this pair only, never the blend below.
        with mgr.transcript_scope(state):
            paths = adapter.locate_transcripts(cwd, session_id)
            transcript = adapter.parse_activity(cwd, session_id)
            spine = self._session_spine_facts(adapter, cwd, session_id)
            native = (
                NativeSessionRegistry.for_session(session_id) if kind == "claude_code" else None
            )
        if state.runtime is Runtime.REMOTE:
            transcript = self._remote_clock(state, transcript, sidecar)
        # Remote adapters surface state with no local file, so "materialized"
        # can't mean "a file exists" — UNKNOWN-and-fileless is the only true
        # STARTING window.
        has_transcript = bool(paths) or transcript.state is not AgentActivityState.UNKNOWN
        # A headless workspace has no tmux pane, exactly like a remote
        # adapter: the local pane says nothing about the agent's work, so the
        # transcript/adapter is the sole live-state authority. Fold it into the
        # blend's `remote` (pane-not-authoritative) arm — but ONLY the blend;
        # `_minted_unmaterialized` still uses `adapter.remote` directly, since a
        # headless claude_code transcript can still rotate (`/clear`) and recover.
        pane_not_authoritative = adapter.remote or not mgr.provides_pane
        blended = self._blend(
            state.status,
            transcript,
            has_transcript=has_transcript,
            provenance=provenance,
            remote=pane_not_authoritative,
            now=now,
        )
        # Claude Code's pid-keyed registry reports the live interactive pane's
        # native busy/idle status.  It corroborates the tmux dimension only: an
        # absent/stale record leaves today's transcript+tmux blend untouched, and
        # it has no BLOCKED state, so the hook sidecar must still outrank it.
        if native is not None:
            blended = self._with_native_status(blended, native)
        # Push-status override: a sidecar from the managed hook is the
        # authoritative signal — it sees BLOCKED (permission prompt) and the clean
        # waiting/done split that polling can't. It outranks the poll until the
        # transcript outruns it (the record's own staleness call); absent or
        # superseded → polled blend stands.
        if sidecar is not None and sidecar.supersedes_poll(
            now=now, transcript_at=transcript.last_event_at
        ):
            blended = sidecar.state
        blended = self._with_native_step(blended, sidecar)
        # A recorded non-zero exit outranks everything above. It is the
        # one signal that is a FACT rather than an inference: the agent command
        # ran and returned, so no transcript tail, pane heartbeat or sidecar
        # push can still be describing a live agent. It sits after the sidecar
        # override deliberately — an agent that pushed SessionStart and then
        # died would otherwise read as working forever off that stale push.
        #
        # Placed BEFORE `_settle` so a dead agent settles like any other
        # definitive state. Nothing here can flap: `agent_exit` is None until
        # the command actually exits, so a slow-starting agent takes this branch
        # never, not merely rarely.
        if agent_exit is not None and agent_exit.failed:
            blended = AgentActivityState.ERROR
            transcript = replace(transcript, current_task=agent_exit.reason)
        blended = self._settle(session_id, blended, now)
        # Live questions: the same sidecar may carry a batch captured at
        # ask-time (before the transcript flushes them). Surfaced independently of
        # the state override above and cross-checked against the transcript so a
        # resolved batch never lingers on the stream.
        questions = self._pending_questions(mgr, kind, state, cwd, session_id, sidecar, transcript)
        # The window has two sources, one per provider, and the sidecar wins
        # where it speaks: Codex's parser reads it off the rollout, Claude's
        # transcript never carries it and only the statusLine arm of the hook
        # sidecar does. A sidecar with none leaves the parser's answer alone.
        # Its unavailable reason is a separate fact: legacy native workers wrote
        # cumulative usage, so the window is suppressed and a respawn is needed.
        if sidecar is not None:
            context = sidecar.context if sidecar.context is not None else transcript.context
            transcript = replace(
                transcript,
                context=context,
                context_unavailable_reason=(
                    sidecar.context_unavailable_reason if context is None else None
                ),
            )
        # Stream facts exist only for a native session and only on its sidecar;
        # a terminal session's transcript never carries them, so `None` stands.
        if sidecar is not None and sidecar.native is not None:
            transcript = replace(transcript, native=sidecar.native)
        live = self._live_counters(state=blended, transcript=transcript)
        session = AgentSession(
            session_id=session_id,
            transcript_path=paths[0] if paths else None,
            adapter_kind=kind,
            provenance=provenance,
            tmux_window=mgr.config.tmux.agent_window_name,
        )
        return SessionActivity(
            session=session,
            activity=replace(transcript, state=blended, questions=questions),
            live=live,
            duration=spine.duration if spine else None,
            tokens=spine.tokens if spine else None,
            latency=spine.latency if spine else None,
            compactions=spine.compactions if spine else None,
            last_edit_path=spine.last_edit_path if spine else None,
            polled_activity=transcript,
        )

    def _session_spine_facts(
        self, adapter: AgentAdapter, cwd: Path, session_id: str
    ) -> _SpineFacts | None:
        """The session's clocks, token classes and model wait — ONE read, ONE memo.

        Every member is a pure reduction over ``adapter.read_messages``, which
        is itself memoized to a ``stat`` on an unchanged transcript (the same
        incremental cache ``parse_activity`` uses). The READ is therefore cheap
        but not free — 3.5 ms warm on this host's largest transcript — which is
        why it happens once here rather than once per reduction; see
        ``_SpineFacts`` for the measurement that forced the collapse.

        Retained immutable message identities prove which prefix is unchanged.
        Only an appended suffix is reduced; replacement or reordering rebuilds
        exactly. A count alone is not a version: split-block continuations can
        change tokens and tool calls without adding a message.

        Caller holds ``mgr.transcript_scope(state)`` already; this makes no
        further env assumption. Best-effort: an adapter that cannot answer (a
        vanished file, a remote timeout) degrades to ``None`` for the whole
        triple — never a fabricated zero, a folded total or a 0 ms average.
        """
        identity = (
            type(adapter),
            str(cwd),
            config_dir_override("CLAUDE_CONFIG_DIR"),
            config_dir_override("CODEX_HOME"),
            config_dir_override("XDG_DATA_HOME"),
        )
        sig_fn = getattr(adapter, "session_signature", None)
        sig = sig_fn(session_id) if callable(sig_fn) else None
        if sig is not None:
            with self._spine_lock:
                cached = self._spine_cache.get(session_id)
                if cached is not None and cached[0] == identity and cached[1] == sig:
                    return cached[3]
        try:
            messages = adapter.read_messages(cwd, session_id)
        except Exception as exc:  # best-effort: never break the snapshot
            logger.debug("activity spine read_messages({}) failed: {}", session_id, exc)
            return None
        with self._spine_lock:
            cached = self._spine_cache.get(session_id)
            reducer, previous = (
                (cached[2], cached[3])
                if cached is not None and cached[0] == identity
                else (SpineFactsCache(), None)
            )
            current = reducer.facts(messages)
            if previous is not None and previous.duration is current.duration:
                if sig is not None:
                    self._spine_cache[session_id] = (identity, sig, reducer, previous)
                return previous
            facts = _SpineFacts(
                duration=current.duration,
                tokens=current.token_classes,
                latency=current.generation_latency,
                compactions=current.compactions,
                last_edit_path=current.last_edit_path,
            )
            self._spine_cache[session_id] = (identity, sig, reducer, facts)
            return facts

    @staticmethod
    def _live_counters(
        *, state: AgentActivityState, transcript: AgentActivity
    ) -> LiveCounters | None:
        """The in-flight token block for a session mid-generation.

        No fast side-channel is wired yet — the wire-truth proxy is the
        primary source, with partial-message deltas or OTel metrics as
        fallbacks — so this degrades to ``None`` (hidden, never zeroed) until
        one lands. This call site is where it plugs in: called once per
        session per poll tick, i.e. throttled to the existing ~1-2s
        ``poll_once`` cadence — no separate timer, no new SSE frame type, it
        rides the same ``session_activity`` delta the fingerprint above already
        emits.

        The reconciliation rule for whoever wires a real source: only report
        while ``state is WORKING`` (mid-generation); the instant a turn flushes
        the transcript's own ``tokens_in``/``tokens_out`` become authoritative
        again, so the live block must stop appearing rather than being reset —
        a client that keeps seeing it after settling would show a stale count
        fighting the cumulative total instead of yielding to it.
        """
        del state, transcript  # reserved for the live wire-truth proxy
        return None

    def _pending_questions(
        self,
        mgr: WorkspaceManager,
        kind: str,
        state: WorkspaceState,
        worktree: Path,
        session_id: str,
        sidecar: HookRecord | None,
        transcript: AgentActivity,
    ) -> tuple[AgentQuestion, ...]:
        """The batch the agent is asking right now, or ``()``.

        Normalizes the sidecar's captured payload through the shared
        ``from_tool_call`` seam (no question shape re-derived), then confirms it's
        still pending. One ``AskUserQuestion`` call carries up to four questions
        answered atomically, so the whole group is returned (ordered as asked) or
        none of it. The cross-check is cheap by construction: Claude Code flushes
        nothing while a question is on screen, so while the transcript's last event
        predates the ask the batch is definitely still pending and no re-parse is
        needed. Only once the transcript advances past ``asked_at`` do we read the
        turns to see whether the resolving ``tool_result`` (an answer OR an
        Esc-cancel ``is_error``) has landed for this ``tool_use_id`` (the batch
        shares one, resolving together).

        Takes ``kind`` + ``state`` rather than a resolved adapter because the
        cross-check is itself an env-dependent transcript read: unscoped, a
        pinned workspace could never see the resolving result and an
        already-answered batch would linger on the stream forever.

        With no sidecar capture the PARSER's own answer stands. That is not a
        fallback but the other half of the seam: a provider with no hook
        mechanism (codex) has to read its pending questions out of the
        transcript, and a provider whose transcript stays silent while a question
        is on screen (claude_code) has to read them from the hook. The claude
        parser leaves ``questions`` empty, so this is byte-identical to returning
        ``()`` there.
        """
        if sidecar is None or sidecar.question is None:
            return transcript.questions
        pending = sidecar.question
        questions = AgentQuestion.from_tool_call(
            pending.tool_name, pending.tool_input, pending.tool_use_id
        )
        if not questions:
            return ()
        advanced = (
            transcript.last_event_at is not None and transcript.last_event_at > pending.asked_at
        )
        if not advanced:
            return questions
        with mgr.transcript_scope(state):
            resolved = self._question_resolved(
                get_adapter(kind), worktree, session_id, pending.tool_use_id
            )
        return () if resolved else questions

    @staticmethod
    def _question_resolved(
        adapter: AgentAdapter, worktree: Path, session_id: str, tool_use_id: str
    ) -> bool:
        """Whether the transcript already resolved or moved past ``tool_use_id``.

        Native providers can flush the question before its answer; unrelated
        subagent activity must not turn question presence into resolution.
        Empty and cancelled results still resolve the call, as does a later
        main-thread user or assistant message (e.g. a resumed session that
        branched past an abandoned ask and will never write its tool_result).
        A failed read cannot confirm resolution, so the capture remains pending.
        """
        try:
            messages = adapter.read_messages(worktree, session_id)
        except Exception as exc:  # best-effort: never break the snapshot
            logger.debug(
                "activity question-resolution read_messages({}) failed: {}", session_id, exc
            )
            return False
        if tool_use_id in tool_outcomes(messages):
            return True
        seen_ask = False
        for message in messages:
            if message.is_sidechain:
                continue
            if seen_ask and message.role in ("user", "assistant"):
                return True
            if message.role == "assistant" and any(
                block.type == "tool_use" and block.tool_use_id == tool_use_id
                for block in message.content
            ):
                seen_ask = True
        return False

    def _history_store(self) -> WorkspaceHistoryStore:
        """The durable claim record, built on first use."""
        if not self._history_resolved:
            self._history = WorkspaceHistoryStore()
            self._history_resolved = True
        assert self._history is not None
        return self._history

    def _record_history(self, state: WorkspaceState, phase: PhaseReport | None) -> None:
        """Persist this tick's phase claim and attached tickets, best-effort.

        Swallows everything: this rides the ~1 Hz snapshot for every workspace
        on the host, so a failure here must cost one history row rather than a
        dashboard — the same contract `peek` has. The store logs its own write
        failures, so this only catches what construction itself can raise.
        """
        try:
            store = self._history_store()
            store.record_progress(state.id, phase)
            store.record_tickets(state.id, state.ticket_refs)
        except Exception as exc:
            logger.debug("activity history({}) failed: {}", state.id, exc)

    @staticmethod
    def _blend(
        ws_status: WorkspaceStatus,
        transcript: AgentActivity,
        *,
        has_transcript: bool,
        provenance: SessionProvenance,
        remote: bool,
        now: datetime,
    ) -> AgentActivityState:
        """The single status-blend policy site (mirrors ``_reconcile_status``).

        Combines the transcript-derived state with Grove's already-reconciled
        workspace status (which encodes the tmux activity dimension: ACTIVE = a
        pane emitted output within the threshold, IDLE = quiet). Because the
        manager already computed that, the blend needs no extra tmux call.

        Truth table:
          - no transcript materialized (no file AND nothing parseable — remote
            adapters have no file but still surface state) → STARTING for a
            grove_launched session (created lazily on its first turn), else
            UNKNOWN (an fs_discovered file that vanished/raced between
            discover and read).
          - transcript UNKNOWN/ERROR/WAITING/BLOCKED → returned as-is (definitive
            signals; an ended turn stays WAITING, a needs-input prompt stays
            BLOCKED, regardless of tmux noise).
          - transcript WORKING (tool_use / mid-stream tail):
              · pane not authoritative (remote adapter, headless or native
                workspace) AND the transcript carries no clock → WORKING: the
                backend's status is all there is, and the local pane runs a
                bare shell (gating on it read every busy remote agent as IDLE).
              · workspace ACTIVE (tmux fresh) → WORKING.
              · transcript fresh (``last_event_at`` within the sidecar window) →
                WORKING. The adapter's own abstraction outranks the tmux
                heuristic: a thinking/long-tool agent emits no pane output, and
                demoting on the quiet pane alone was the flaky WORKING→IDLE
                flapping. Tmux becomes the tiebreak only once the transcript
                itself has gone stale.
              · otherwise (both signals stale, or session not live) → IDLE — a
                tool_use tail with nothing advancing is alive-but-stalled (or a
                killed agent whose transcript froze mid-tool); precise BLOCKED
                needs a hook. This arm applies to a paneless session too: its
                clock is the mirrored transcript or the worker's push
                (``_remote_clock``), and a native session whose fleet spawn
                never closed (``_SubagentFleet``) read WORKING for days
                because the paneless arm used to skip this check entirely
                (measured 2026-10-29).
        """
        # No transcript materialized: only a Grove-launched session is legitimately
        # mid-STARTING (nothing written yet on its first turn). An fs_discovered
        # session whose file we confirmed in discover() but can't read now is a
        # vanished/raced transcript → UNKNOWN, never a false "starting".
        if not has_transcript:
            return (
                AgentActivityState.STARTING
                if provenance == "grove_launched"
                else AgentActivityState.UNKNOWN
            )
        t = transcript.state
        if t in (
            AgentActivityState.UNKNOWN,
            AgentActivityState.ERROR,
            AgentActivityState.WAITING,
            AgentActivityState.BLOCKED,
        ):
            return t
        if remote and transcript.last_event_at is None:
            return t
        if ws_status == WorkspaceStatus.ACTIVE and not remote:
            return AgentActivityState.WORKING
        if (
            transcript.last_event_at is not None
            and (now - transcript.last_event_at).total_seconds() <= DEFAULT_SIDECAR_MAX_AGE_SECONDS
        ):
            return AgentActivityState.WORKING
        return AgentActivityState.IDLE

    @staticmethod
    def _remote_push(state: WorkspaceState, sidecar: HookRecord | None) -> HookRecord | None:
        """The pushed state a session's blend may use, given where its workspace runs.

        A remote session's only agent axis is what its worker pushed (#1030),
        and a worker that can no longer be reached pushes nothing more: its
        last ``Stop`` would otherwise read WAITING forever, with a clock the
        idle watcher would act on against a workload nobody can reach.
        ``RemoteRuntime.liveness`` already reads such a workspace OFFLINE, so
        that answer outranks the stale push here.
        """
        if state.runtime is Runtime.REMOTE and state.status is WorkspaceStatus.OFFLINE:
            return None
        return sidecar

    @staticmethod
    def _remote_clock(
        state: WorkspaceState, transcript: AgentActivity, sidecar: HookRecord | None
    ) -> AgentActivity:
        """A remote session's event time: the newer of its transcript and its push.

        The worker mirrors its transcript to this host (``transcript_mirror``),
        so the parse carries a clock once the first chunk has landed; before
        that, or for a worker that declares no mirror, the parse has none. The
        sidecar's ``ts`` is the daemon's receipt of the newest edge the worker
        reported, accurate to the network, and it lands before the bytes that
        describe it, so the later of the two is the honest answer.

        A workspace read OFFLINE has NO clock, whatever either source says: the
        idle rule gates on this field alone, and a clock for a workload nobody
        can reach would freeze it against a worker that cannot answer the
        freeze (the ``_remote_push`` rule, which withholds the push for the
        same reason, applied to the mirrored copy too).
        """
        if state.status is WorkspaceStatus.OFFLINE:
            return replace(transcript, last_event_at=None)
        pushed = sidecar.ts if sidecar is not None else None
        parsed = transcript.last_event_at
        if pushed is None or (parsed is not None and parsed > pushed):
            return replace(transcript, last_event_at=parsed)
        return replace(transcript, last_event_at=pushed)

    @staticmethod
    def _with_native_step(
        blended: AgentActivityState, sidecar: HookRecord | None
    ) -> AgentActivityState:
        """A native step the owner reports (compacting, retrying) means the agent is busy.

        `/compact` on an idle session leaves the transcript tail at its last
        reply, so only the owner's step says a turn is running. It lifts
        WAITING/IDLE only; BLOCKED and ERROR still outrank it.
        """
        native = sidecar.native if sidecar is not None else None
        if (
            native is not None
            and native.operation is not None
            and blended
            in (
                AgentActivityState.WAITING,
                AgentActivityState.IDLE,
            )
        ):
            return AgentActivityState.WORKING
        return blended

    @staticmethod
    def _with_native_status(
        blended: AgentActivityState, native: NativeClaudeSession
    ) -> AgentActivityState:
        """Apply native busy/idle evidence without reclassifying a transcript.

        Native status answers the dimension the workspace status estimates.  It
        cannot make an unmaterialized or terminal/error transcript live, and it
        deliberately has no say over ``BLOCKED``; that state remains exclusive to
        the hook sidecar, which is applied after this corroboration.
        """
        if blended not in (AgentActivityState.WORKING, AgentActivityState.IDLE):
            return blended
        return AgentActivityState.WORKING if native.status == "busy" else AgentActivityState.IDLE

    def _settle(
        self, session_id: str, fresh: AgentActivityState, now: datetime
    ) -> AgentActivityState:
        """Hysteresis: a degraded read never erases a definitive state.

        A live session's read can transiently collapse to STARTING/UNKNOWN — a
        JSONL tail caught mid-write, a remote ``/events`` timeout, a transcript
        glob racing a file rotation — and the memoryless blend would flash the
        card back to "starting" each time. Keep the last definitive state for
        the degraded tick; the next clean read takes over. A session that never
        materialized keeps its honest STARTING/UNKNOWN.

        A settled WORKING expires on the sidecar's window (the same dead-agent
        guard, same reason): with hooks on, ``SessionStart`` settles WORKING
        before any transcript exists, so a workspace whose agent dies at boot —
        or is simply never prompted — would otherwise read WORKING forever once
        the degraded fallthrough starts answering from this cache. Settled
        WAITING/BLOCKED/ERROR/IDLE stay age-less: nothing happened since, so
        they are still true.
        """
        degraded = fresh in (AgentActivityState.STARTING, AgentActivityState.UNKNOWN)
        cached = self._settled.get(session_id)
        if degraded and cached is not None:
            state, settled_at = cached
            expired = (
                state is AgentActivityState.WORKING
                and (now - settled_at).total_seconds() > DEFAULT_SIDECAR_MAX_AGE_SECONDS
            )
            if state is not AgentActivityState.STARTING and not expired:
                return state
        self._settled[session_id] = (fresh, now)
        return fresh

    # ─── manager-bus bridge ────────────────────────────────────────────────

    def _ensure_bridged(self) -> None:
        """Subscribe to every known repo's manager bus exactly once.

        Lifecycle events (create/kill/pause/resume/respawn/update) become
        ``workspace_changed`` deltas so structural changes stream promptly without
        waiting for the next poll. Re-scanning picks up repos created after the
        service started.
        """
        for root in self._registry.known_roots():
            key = root.resolve()
            if key in self._bridged:
                continue
            try:
                mgr = self._registry.get(key)
            except Exception as exc:  # best-effort: never break the caller
                # Deliberately NOT added to `_bridged`: an unreadable repo is
                # retried on the next call, so fixing the config recovers the
                # stream without restarting the daemon. This runs FIRST in both
                # `snapshot` and `poll_once`, so an unguarded raise here takes
                # down the whole dashboard — the guards further in are never
                # even reached.
                logger.warning("activity: project {} not bridged: {}", key, exc)
                continue
            self._bridge_manager(key, mgr)

    def _bridge_callback(self, repo_root: str) -> Callable[[WorkspaceEvent], None]:
        def _on_event(event: WorkspaceEvent) -> None:
            self._emit(
                DashboardDelta(
                    kind="workspace_changed",
                    seq=self.next_seq(),
                    workspace_id=event.workspace_id,
                    repo_root=repo_root,
                    detail={"event": event.kind, **event.detail},
                )
            )

        return _on_event

    # ─── internal ──────────────────────────────────────────────────────────

    def _live_branch(
        self, state: WorkspaceState, *, git: GitRepo | None = None, strict: bool = False
    ) -> str:
        """The branch the workspace is on NOW, falling back to the recorded one.

        ``WorkspaceState.branch`` is a CREATE-TIME snapshot that nothing
        refreshes, and it is read as though it were current by four git reads
        here plus the issue-ops comment — so an agent that branched after create
        had its ahead/behind, diff stats and "latest activity" commits all
        computed against a branch it had left, and the sticky comment named that
        branch and its tip commit on a public tracker. ROOT placement makes it
        the normal case rather than the exception: Grove creates no branch there,
        records whatever HEAD pointed at, and the agent is routinely told to
        branch off it.

        **Derived per tick, never written back.** That field is IDENTITY, not
        display: ``resume`` passes it to ``worktree_add(existing_branch=…)``, so
        persisting the live value would fix a rendered string and break the verb
        that recreates the worktree.

        Read from ``worktree_path``, not ``repo_root`` — a linked worktree has
        its own HEAD, and the repo root answers for the main checkout, which is
        wrong for every worktree-placed workspace. Detached HEAD answers ``None``
        and keeps the recorded name, which is the honest fallback: a detached
        worktree has no branch to report.
        """
        try:
            live = (
                git
                if git is not None
                else (
                    self._git_of(state)
                    if state.runtime is Runtime.REMOTE
                    else self._git_for(state.changes_root)
                )
            ).current_branch()
        except Exception as exc:  # best-effort, exactly like the reads around it
            if strict:
                raise
            logger.debug("activity current_branch({}) failed: {}", state.id, exc)
            return state.branch
        return live or state.branch

    def _git_of(self, state: WorkspaceState) -> GitRepo:
        """This workspace's git reads: the cached local repo, or its remote worker's."""
        if state.runtime is Runtime.REMOTE:
            return self._registry.get(Path(state.repo_root)).git_for(
                state, runner_timeout=self.PROJECTION_WORKER_TIMEOUT_SECONDS
            )
        return self._git_for(Path(state.repo_root))

    def _git_for(self, repo_root: Path) -> GitRepo:
        key = repo_root.resolve()
        git = self._git_cache.get(key)
        if git is None:
            git = GitRepo(key)
            self._git_cache[key] = git
        return git

    def _emit(self, delta: DashboardDelta) -> None:
        for callback in list(self._subs):
            try:
                callback(delta)
            except Exception as exc:  # subscriber bugs must not break the service
                logger.warning("dashboard subscriber raised on {} delta: {}", delta.kind, exc)

    def next_seq(self) -> int:
        """Next monotonic event id. Public so the daemon's SSE layer stamps its
        snapshot/heartbeat frames from the *same* sequence as the deltas, keeping
        Last-Event-ID replay coherent across both."""
        return next(self._seq)


def _utcnow() -> datetime:
    return datetime.now(tz=UTC)


def _token_classes_of(messages: Sequence[AgentMessage]) -> TokenClassesView:
    """Sum each token class across a message spine, kept APART — never folded
    into one number the way ``AgentActivity.tokens_in`` deliberately is (see
    ``ClaudeCodeAdapter.usage_tokens``'s docstring).

    A near-identical reduction already runs in
    ``usage.projector._session_row`` for the historical audit; this is kept as
    its own small copy rather than imported; that projector runs on refresh,
    gated by ``usage.enabled`` and pruned by retention, while this fires on
    the ~1 Hz poll for every live session on the host regardless of whether
    the audit is even enabled — a live card must not depend on a subsystem a
    user may have turned off. It also skips that projector's Codex
    provider-total override on purpose: this reduction sums each message's
    own faithful ``TokenUsage`` (Codex stamps its per-request
    ``last_token_usage`` onto the message that earned it, consumed once), so
    no per-provider branch is needed for a live class breakdown the way the
    audit's `provider_total` column needs one.

    A class is ``None`` only when EVERY message was silent on it — never a
    fabricated zero for a class some messages reported and others did not.
    """
    usages = [m.usage for m in messages if m.usage is not None]
    return TokenClassesView(
        fresh_input=_sum_present(u.input for u in usages),
        cache_read=_sum_present(u.cache_read for u in usages),
        cache_creation=_sum_present(u.cache_creation for u in usages),
        reasoning=_sum_present(u.reasoning for u in usages),
        output=_sum_present(u.output for u in usages),
    )


def _sum_present(values: Iterable[int | None]) -> int | None:
    present = [v for v in values if v is not None]
    return sum(present) if present else None
