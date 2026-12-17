"""The in-process workspace verbs — lifecycle + read/inspect.

The lifecycle verbs (``create`` / ``message`` / ``pause`` / ``resume`` /
``respawn`` / ``kill`` / ``attach``) mirror the daemon's ``POST
/workspaces`` family over the SAME engine path the TUI uses — a direct
``WorkspaceManager``, never an HTTP round-trip. A verb that NAMES a
workspace resolves it host-wide and binds the Manager to the repo the
record names, so it works from any directory (including outside a git
repo entirely); only ``create`` and the cwd-inference branch of
``resolve_or_infer_workspace`` ask where the caller is standing.
``grove create`` closes a real gap: without it, creation
is reachable only through the daemon API + MCP, so a human or an agent at
a shell could not spin up a workspace.

The read verb (``show``) is the CLI analogue of the TUI peek rail: a
read-only, single-workspace, multi-perspective inspector (git + agent +
transcript + todo + live pane) completing CLI↔TUI↔MCP read parity. It
composes the engine's existing best-effort read seams and never touches
lifecycle.

The ``phase`` verb reports/reads the task-phase axis (``grove.core.phase``):
an agent-reported "how far through its task am I" claim, orthogonal to the
tmux/session status ``show`` already renders. It lives here rather than in
its own module — it is one more flat, thin-shell workspace verb, the same
shape as every other command in this file, and a dedicated ``cli_phase.py``
would only split one Typer command away from its siblings for no reader
benefit (YAGNI).

Every command is registered flat on the top-level app (``grove create``,
not ``grove workspace create``) by :func:`register` in ``cli.py``,
matching the historical flatness of ``grove ls`` / ``grove version``.

A workspace on a federation node is in no store on this host. A verb that
names one falls through to :class:`~grove.tui.cli_hub.NodeWorkspaces`, the
engine's verbs sent to this hub's daemon, which forwards each to the owner. A
verb that hands over a terminal or reads the owner's processes cannot be
forwarded, and it refuses by naming the node.

The real logic here is two small atomic classes: :class:`BranchFlags`
maps the mutually-exclusive branch flags to the wire :class:`BranchPlan`
discriminated union; :class:`WorkspaceInspection` composes the read seams
into the single inspector ``show`` prints. Both are kept off the Typer
command bodies so they can be unit-tested without ``CliRunner``.

The ``tickets`` subgroup (attach / list / detach / handover / owned /
handback) is the one exception to
the flat-verb convention above: three related verbs sharing one noun and
one ``--workspace`` option earn a small ``typer.Typer`` the same way
``grove sessions`` and ``grove config`` already do, rather than crowding
three more top-level names into the flat namespace — and ``attach`` is
unavailable as a bare top-level verb regardless, since `attach_workspace`
already owns it (tmux attach). Resolution (URL / ``#42`` / ``owner/repo#42``
→ provider + id + kind) is entirely engine-side (``WorkspaceManager.
attach_link`` / ``ticket_providers.resolve_link``) — these commands are a
thin shell, same as every other verb in this file.

``handover`` / ``owned`` / ``handback`` are the human-driven face of the
assignee work queue, and they run the SAME ``PickupEngine`` path the daemon's
background poll runs — deliberately, because a command that handed a ticket over
by a different route would claim the durable marker differently or render a
different prompt, and the divergence would only ever surface in production.
``handover`` is also the answer for "assign it to me NOW": the poll reconciles
assignments on its own cadence, this does it on the spot.

The ``fleet`` verb is a scriptable, JSON-only read of every
workspace this HOST knows about — lifecycle status, blended agent activity,
task phase, and ticket refs in one payload, so a shell orchestrator does not
have to loop ``grove show`` once per workspace to assemble what the daemon
already computes per tick. It is a new noun, not a flag on ``ls``, because it
is a genuinely different cost class: ``ls`` is a whole-file store read plus
tmux reconciliation, ``fleet`` additionally parses every workspace's
transcript and runs git ahead/behind/diff — folding that behind a flag would
put two cost profiles under one verb name, which a hypothetical
``ls --activity`` would do. It reuses
:meth:`grove.core.activity.ActivityService.snapshot` — the exact composition
the TUI dashboard, the daemon's ``GET /activity``, and the MCP
``grove_get_fleet_status`` tool already share — and serializes it through the
same :class:`~grove.core.contracts.activity.DashboardSnapshotView`, so all
four surfaces describe a fleet identically; nothing here re-derives the
blend. Host-wide (like ``grove sessions list --host``), not repo-scoped like
``ls``/``show``/``phase``: a fleet supervisor watches every project on the
host, and the MCP/daemon counterpart it must match is host-wide too.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import humanize
import typer
from loguru import logger

from grove.core import (
    ActivityService,
    AutoBranch,
    BranchPlan,
    CreateWorkspaceRequest,
    ExistingLocalBranch,
    GroveError,
    NewNamedBranch,
    RepoRegistry,
    RootBranch,
    SessionExplorer,
    SessionListing,
    TrackRemoteBranch,
    WorkspaceManager,
    WorkspacePeek,
    WorkspaceState,
    build,
    load_config,
    paths,
)
from grove.core.agents import SessionTurn, TodoList
from grove.core.contracts.activity import DashboardSnapshotView, SessionActivityView
from grove.core.contracts.artifacts import ArtifactRef
from grove.core.contracts.phase import PhaseView, TicketPhaseView
from grove.core.contracts.sessions import SessionTurnView, TodoListView
from grove.core.contracts.tickets import TicketRef
from grove.core.contracts.views import (
    WorkspaceDefaultsView,
    WorkspacePeekView,
    WorkspaceStateView,
)
from grove.core.errors import WorkspaceNotFound
from grove.core.issueops import HandoverKey, PickupEngine
from grove.core.phase import (
    PHASE_ORDER,
    PhaseFile,
    PhaseReport,
    TicketClaim,
    normalize_phase,
)
from grove.core.store import JsonWorkspaceStore
from grove.core.tmux import AttachInstruction
from grove.core.workspace import WorkspaceTitle
from grove.tui.cli_complete import Complete
from grove.tui.cli_hub import NodeWorkspaces, Workspace

type _Phase = PhaseReport | PhaseView
"""A workspace's phase claim: this host's report, or a node's wire view."""

type _Claim = TicketClaim | TicketPhaseView
"""One ticket's phase claim, from either side."""


@dataclass(frozen=True, slots=True)
class BranchFlags:
    """The five mutually-exclusive branch-source flags + the shared ``--base``.

    One atomic value object owning the policy "which flag becomes which
    :class:`BranchPlan` variant, and which combinations are illegal". Keeping
    it off the Typer command body lets the mapping be exercised directly in a
    unit test (no ``CliRunner``), and keeps the command a thin shell.

    Mutual exclusion: at most one of ``worktree`` / ``branch`` / ``checkout`` /
    ``track`` / ``root`` may be set. With none set (and no ``base``) the request
    omits its plan and the engine resolves it, the current checkout by default.
    ``base`` is a modifier that only makes sense for the two variants that
    create a *new* branch off a ref (Auto, NewNamed); it is rejected against
    ``--checkout``/``--track``/``--root`` rather than silently ignored, so a
    wrong invocation fails loudly instead of doing the wrong thing quietly.
    """

    branch: str | None = None
    checkout: str | None = None
    track: str | None = None
    root: bool = False
    base: str | None = None
    worktree: bool = False

    def to_plan(self) -> BranchPlan:
        """Resolve the flags to a single :class:`BranchPlan`, or raise.

        Raises :class:`GroveError` (the CLI's clean-error currency) on any
        illegal combination so the command surfaces it the same way it
        surfaces an engine error — one message, non-zero exit.
        """
        chosen = [
            name
            for name, on in (
                ("--worktree", self.worktree),
                ("--branch", self.branch is not None),
                ("--checkout", self.checkout is not None),
                ("--track", self.track is not None),
                ("--root", self.root),
            )
            if on
        ]
        if len(chosen) > 1:
            joined = ", ".join(chosen)
            raise GroveError(f"branch flags are mutually exclusive; got {joined}")

        base_incompatible = self.checkout is not None or self.track is not None or self.root
        if base_incompatible and self.base is not None:
            # --base only modifies a freshly-created branch (Auto / NewNamed).
            target = "--checkout" if self.checkout else "--track" if self.track else "--root"
            raise GroveError(f"--base has no effect with {target}; drop one of them")

        if self.root:
            return RootBranch()
        if self.checkout is not None:
            return ExistingLocalBranch(name=self.checkout)
        if self.track is not None:
            return TrackRemoteBranch(remote_ref=self.track)
        if self.branch is not None:
            return NewNamedBranch(name=self.branch, base_ref=self.base or "HEAD")
        # --worktree, or a bare --base: slug the title off the base.
        return AutoBranch(base_ref=self.base or "HEAD")

    @property
    def any_set(self) -> bool:
        """Whether the user picked a branch source at all.

        The discriminator for "send a plan or let the engine resolve one": an
        explicit flag always wins, and ``base`` counts, because a base only
        means anything for a freshly created branch.
        """
        return (
            self.worktree
            or self.base is not None
            or self.branch is not None
            or self.checkout is not None
            or self.track is not None
            or self.root
        )


@dataclass(frozen=True, slots=True)
class QuickCreate:
    """What ``grove create`` decides itself before the engine resolves the rest.

    Every launch field a flag leaves unset is omitted from the request, and the
    engine's ``LaunchResolver`` answers it (saved project default, then user
    default, then built-in) exactly as it does for every other client. This
    class owns only the one thing that resolution does not: the generated
    title.

    Kept off the Typer command body for the same reason as
    :class:`BranchFlags`: the policy is unit-testable without ``CliRunner``.
    """

    defaults: WorkspaceDefaultsView

    def title(self, explicit: str | None) -> str:
        """A human's title, or the engine's generated ``wk-`` name standing in for one.

        Neither a title nor a prompt belongs before the workspace exists — a
        person names a task once they have started it. The generated name is
        the one rule every client shares (:class:`WorkspaceTitle`), and the
        agent is asked to replace it once it knows the task.
        """
        return explicit if explicit is not None else WorkspaceTitle.generate()


# Same prompt/role glyphs the TUI transcript surfaces use (cli_sessions mirrors
# them); deliberate, not mistyped ASCII. The prompt chevron is the zsh glyph too.
_PROMPT_GLYPH = "❯"  # noqa: RUF001
_TEXT_CAP = 200  # one transcript line per row; the CLI is a glance, not a reader
_PANE_TAIL_LINES = 12  # last ~screenful of the agent's terminal
_ANSI_SGR = re.compile(r"\x1b\[[0-9;]*m")
# Terminal-safe checklist glyphs — same vocabulary as the TUI's own
# CHECKBOX_MARK/ANSWERED_MARK (grove.tui._turns), redrawn locally rather than
# imported: that module builds Rich `Text` for a Textual widget, this one
# writes plain strings via `typer.echo`, so the two renderers share a
# convention, not code.
_TODO_GLYPH: dict[str, str] = {"pending": "☐", "in_progress": "▸", "completed": "✓"}

_RUNTIME_OPTION = typer.Option(
    None,
    "--runtime",
    help="Where to run the agent: host, container, or the name of a configured "
    "remote runtime (a runtimes.<name> block, e.g. --runtime sandbox). Omit to "
    "use the configured default. Create-time only, never editable.",
    autocompletion=Complete.runtimes,
)

# Three-valued like `--runtime`, and a module-level singleton for the same B008
# reason: `bool | None` is not one of the primitive types ruff exempts inline.
_BRIEF_OPTION = typer.Option(
    None,
    "--brief/--no-brief",
    help="Hand the agent Grove's first-turn brief pointing it at the "
    "working-in-grove skill. Omit to use the configured default "
    "(brief.enabled). Create-time only; the choice is persisted.",
)

_NATIVE_OPTION = typer.Option(
    None,
    "--native/--terminal",
    help="Run the agent as a Grove-owned native session (headless; interrupt, "
    "model switch and answers go to its own protocol) or in its interactive "
    "terminal. Omit to use the roster entry's own default. Claude Code and "
    "Codex only; the choice is persisted.",
)

# Same B008 exemption gap as `_RUNTIME_OPTION` above: `TaskPhase | None` is a
# Literal union, not one of the primitive types ruff exempts inline.
_PHASE_ARGUMENT = typer.Argument(
    None,
    help="Phase to set. Omit — with or without a ref — to print the "
    "current phase instead of setting one.",
)


def _truncate(text: str, cap: int = _TEXT_CAP) -> str:
    """One-line, whitespace-collapsed clip — the cli_sessions pattern, kept local
    so ``show`` doesn't import a private from a sibling module."""
    text = " ".join(text.split())
    return text if len(text) <= cap else text[: cap - 1].rstrip() + "…"


def _ago(when: datetime | None) -> str:
    if when is None:
        return "-"
    return humanize.naturaldelta(datetime.now(UTC) - when) + " ago"


def _hyperlink(text: str, url: str | None) -> str:
    """``text`` as an OSC 8 terminal hyperlink to ``url``, or unchanged.

    The escape wraps the label and carries the URL out-of-band, so a ticket id
    becomes clickable at **zero rendered width** — which is what makes showing
    the link affordable on a line that already crops. A terminal without OSC 8
    support ignores the sequence and prints the label alone.

    Gated on ``isatty`` for the same reason the colour is: a redirected stdout
    is being read by a program, and an escape sequence in that stream is
    corruption rather than presentation. That gate is also what keeps this out
    of ``--json``, where a link would be part of the value.
    """
    if not url or not sys.stdout.isatty():
        return text
    return f"\033]8;;{url}\033\\{text}\033]8;;\033\\"


def _emit_runtime_marks(state: Workspace) -> None:
    """The runtime marks, different tones, shared by create + show.

    Fallback (arm 4 — runtime unavailable) is a persistent WARNING naming the
    reason + the `grove respawn` remedy; it never clears itself. Default
    container (arm 3 — no project `.devcontainer/`) is a quiet NOTICE, not a
    degradation — it names `grove init devcontainer` as the graduation path.
    Mutually exclusive by construction: a fallback workspace runs on HOST, so
    it can never also carry the default-container notice.

    No in-container tmux is a THIRD, independent mark: a container that
    came up fine but shipped no tmux binary and has no Grove-bundled fallback
    for its architecture. Independent of the other two — it can coexist with
    the default-container notice (both are container-mode facts) but never
    with the fallback warning (fallback means the workspace runs on HOST, so
    `container` is None). Also a persistent WARNING, for the same reason as
    the fallback mark: the agent dies with the terminal that launched it and
    does not survive detach, which is exactly the kind of degradation a user
    must see before they walk away, not discover after.

    The compose mark is INDEPENDENT of both and is why `is_compose` exists:
    mode is tracked separately from ownership on the record, so a stack and a
    single container render distinctly wherever a user can look, rather than
    identically. The two tones carry the consequence rather than the fact: an owned
    stack tears down whole, an unverifiable one leaves its siblings running, and
    that is the difference a user needs *before* they run `kill`, not after.
    """
    if state.runtime_fallback_reason:
        typer.secho(
            f"  ⚠ runtime fallback: {state.runtime_fallback_reason} — "
            "fix the runtime, then `grove respawn` to promote (branch + worktree preserved)",
            fg=typer.colors.YELLOW,
        )
    elif state.runtime_default_config:
        typer.echo(
            "  ⓘ default container: no project .devcontainer/ — "
            "`grove init devcontainer` to graduate to a committed config"
        )
    if state.runtime_no_tmux:
        typer.secho(
            "  ⚠ no in-container tmux: the agent dies with your terminal and "
            "does not survive detach — install tmux in the image, or Grove has "
            "no bundle for this architecture",
            fg=typer.colors.YELLOW,
        )
    _emit_compose_mark(state)


def _emit_compose_mark(state: Workspace) -> None:
    """Name the compose stack this workspace runs in, and what `kill` will reach."""
    container = state.container
    if container is None or not container.is_compose:
        return
    project = container.compose_project
    if container.compose_owned:
        typer.echo(
            f"  ⓘ compose stack {project} — `kill` tears down the whole stack; "
            "its declared volumes are kept"
        )
        return
    typer.secho(
        f"  ⚠ compose stack {project} unverified — `kill` reaches this container only; "
        "sibling services, the network and any stack volumes are left on the host",
        fg=typer.colors.YELLOW,
    )


@dataclass(frozen=True, slots=True)
class _ResolvedRefs:
    """Enriched ticket refs plus the reason any of them stayed bare.

    Two fields rather than one list because a bare ref is ambiguous on its own:
    "this ticket has no title" and "the tracker could not be reached" render
    identically, and a reader acts on them very differently. ``failure`` is the
    first error's text, shown once beneath the list — the same "cannot tell must
    not be spelled as an answer" rule the engine applies to container liveness.
    """

    refs: tuple[TicketRef, ...]
    failure: str | None = None


def _resolve_refs(
    manager: WorkspaceManager | NodeWorkspaces, refs: Sequence[TicketRef]
) -> _ResolvedRefs:
    """Fetch each stored ref's live title/status. Best-effort, one GET per ref.

    A ref is persisted BARE (provider + id + kind) on purpose — display fields
    are an on-demand fetch rather than stale persisted state — so a title only
    exists if something asks the tracker for it. That ask is network I/O, and
    the tickets layer confines a provider's I/O face to an EDGE: a command body
    qualifies, a lifecycle path never does, which is why this is a module
    function here rather than a manager method.

    Every failure degrades to the bare ref rather than raising — an unreachable
    tracker, a missing credential, a deleted ticket and a provider that is not
    configured all still render an id and a working link — but the reason is
    CARRIED OUT rather than swallowed. A pull request goes to the pulls
    namespace because the issues endpoint calls a merged PR "closed".

    One-shot by design: a CLI process lives for seconds, so there is no memo
    here. A ticking surface must not reuse this as-is.
    """
    if isinstance(manager, NodeWorkspaces):
        # The node's tracker credentials are its own, so its refs stay bare here.
        return _ResolvedRefs(tuple(refs))
    resolved: list[TicketRef] = []
    failure: str | None = None
    for ref in refs:
        try:
            provider = manager.ticket_providers.get(ref.provider)
            resolved.append(
                provider.get_pull_request(ref.id)
                if ref.kind == "pull_request"
                else provider.get_ticket(ref.id)
            )
        except Exception as exc:  # enrichment never fails a read command
            logger.debug("ticket enrichment failed for {}: {}", ref.key, exc)
            failure = failure or str(exc)
            resolved.append(ref)
    return _ResolvedRefs(tuple(resolved), failure)


@dataclass(frozen=True, slots=True)
class WorkspaceInspection:
    """One workspace's read-only multi-perspective snapshot for `grove show`.

    Composes the engine's existing read seams (the manager's WorkspacePeek =
    git + agent pane, the SessionExplorer's transcript tail) into the single
    inspector the CLI prints — the shell analogue of the TUI peek rail. Pure
    composition: no engine logic, no lifecycle side effects.
    """

    peek: WorkspacePeek | WorkspacePeekView
    primary: SessionListing | SessionActivityView | None
    turns: tuple[SessionTurn, ...] | tuple[SessionTurnView, ...]
    todo: TodoList | TodoListView | None = None
    tickets: _ResolvedRefs = _ResolvedRefs(())
    """The attached issues/PRs with their display fields resolved, so the
    inspector can name a ticket rather than only number it. Defaulted empty for
    the same reason ``todo`` and ``phase`` are: the value still constructs from
    the fields that predate it."""

    phase: _Phase | None = None
    """The task axis. Defaulted like ``todo`` so the value still constructs from
    the fields that predate it, and rendered as its own section because `show`
    is the CLI's whole-workspace inspector: it already prints the lifecycle
    status and the agent's live state, and leaving out the third axis meant the
    one status a caller SETS was the one status `show` would not report back."""

    @classmethod
    def gather(
        cls,
        manager: WorkspaceManager,
        explorer: SessionExplorer,
        workspace_id: str,
        *,
        last_turns: int = 10,
    ) -> WorkspaceInspection:
        """Compose a peek (git + pane) with the workspace's newest session, its
        recent turns, its current todo/checklist, and its reported task
        phase. Every read is best-effort by contract — ``peek`` never raises,
        and the session tail, todo, and phase all degrade to empty/None rather
        than break the inspector (transcripts can be absent, mid-write, or
        remote-only; a sessionless workspace has nothing for ``latest_todo`` to
        resolve; a workspace whose agent never reported has no phase file)."""
        peek = manager.peek(workspace_id)
        primary: SessionListing | None = None
        turns: tuple[SessionTurn, ...] = ()
        try:
            listings = explorer.for_workspace(workspace_id)
            if listings:
                # The listing scan is metadata-only, and this inspector prints the
                # agent's parsed state — so the ONE row it shows opts into the
                # full read by identity, rather than the scan parsing every
                # neighbour transcript to answer for one.
                primary = explorer.enriched(listings[0])  # newest-first
                turns = explorer.turns_for(primary, last=last_turns)
        except GroveError:
            # A discovery miss is "no agent session", not a command failure —
            # the inspector still prints identity + git.
            primary = None
            turns = ()
        try:
            todo = manager.latest_todo(workspace_id)
        except GroveError:
            # AgentSessionNotFound (no recorded agent session) — same "read
            # degrades, command doesn't fail" contract as the turns read above.
            todo = None
        try:
            phase = manager.phase(workspace_id)
        except GroveError:
            # `phase_for` is already best-effort about an absent/corrupt file
            # (that's a `None`, the common answer); this catches only the store
            # lookup around it, so the inspector degrades like every section.
            phase = None
        return cls(
            peek=peek,
            primary=primary,
            turns=turns,
            tickets=_resolve_refs(manager, peek.state.ticket_refs),
            todo=todo,
            phase=phase,
        )

    @classmethod
    def from_node(
        cls, node: NodeWorkspaces, workspace_id: str, *, last_turns: int = 10
    ) -> WorkspaceInspection:
        """The same inspection, read from the node that runs the workspace.

        Args:
            node: The verbs bound to the owning node.
            workspace_id: The workspace to inspect.
            last_turns: How many transcript turns to keep from the tail.

        Returns:
            The inspection, with wire views where ``gather`` holds engine values.

        Raises:
            GroveError: The node did not answer the first read. The session
                tail and the todo list degrade to empty, as they do in ``gather``.
        """
        peek = node.peek(workspace_id)
        primary: SessionActivityView | None = None
        turns: tuple[SessionTurnView, ...] = ()
        todo: TodoListView | None = None
        try:
            primary, turns = node.session_tail(workspace_id, last=last_turns)
            todo = node.latest_todo(workspace_id)
        except GroveError as exc:
            logger.debug("node session reads degraded for {}: {}", workspace_id, exc)
        return cls(
            peek=peek,
            primary=primary,
            turns=turns,
            tickets=_ResolvedRefs(tuple(peek.state.ticket_refs)),
            todo=todo,
            phase=node.phase(workspace_id),
        )

    def emit(self) -> None:
        """Print the inspection in sections, each a small method over this
        value's own state. Empty sections degrade to a short note rather than a
        blank — the reader always learns *why* a perspective is missing."""
        self._emit_identity()
        self._emit_tickets()
        self._emit_git()
        self._emit_agent()
        self._emit_todo()
        self._emit_transcript()
        self._emit_pane()

    def _emit_identity(self) -> None:
        state = self.peek.state
        typer.secho(f"{state.id}  {state.title}", fg=typer.colors.GREEN, bold=True)
        # Description sits directly under the title because the two are one
        # fact — what this workspace IS — and it is the pair `grove edit`
        # writes. Absent renders as nothing at all rather than a "(none)" note:
        # unlike the sections below, a missing description is not a perspective
        # that failed to resolve, it is a field nobody filled in.
        if state.description:
            typer.echo(f"  {_truncate(state.description, cap=200)}")
        typer.echo(f"  branch:    {state.branch}  (base {state.base_branch})")
        typer.echo(f"  agent:     {state.agent_name}")
        typer.echo(f"  status:    {state.status.value}")
        # The task axis sits with the lifecycle status rather than in a section
        # of its own: both are one-line facts ABOUT the workspace, where the
        # `agent`/`todo` sections below are what the agent is doing inside it.
        typer.echo(f"  phase:     {_phase_summary(self.phase)}")
        typer.echo(f"  placement: {state.placement.value}")
        typer.echo(f"  worktree:  {state.worktree_path}")
        typer.echo(f"  runtime:   {state.runtime.value}")
        _emit_runtime_marks(state)

    def _emit_tickets(self) -> None:
        """The attached issues/PRs, each with the phase claimed ABOUT IT.

        The join is a pure ``dict`` lookup on ``TicketRef.key`` against the
        phase report this inspection already gathered — the same key the store
        deduplicates on and the same one the webapp joins by — so the whole
        per-ticket axis costs no extra read. A ref with no claim renders
        without a phase segment: absence of a report is not step zero.
        """
        if not self.tickets.refs:
            return
        typer.secho("\ntickets", fg=typer.colors.CYAN, bold=True)
        claims = {c.ticket: c for c in self.phase.tickets} if self.phase else {}
        _emit_ticket_refs(self.tickets, claims)

    def _emit_git(self) -> None:
        p = self.peek
        typer.secho("\ngit", fg=typer.colors.CYAN, bold=True)
        typer.echo(f"  ahead {p.base_ahead} · behind {p.base_behind}")
        typer.echo(f"  diff +{p.diff_added} -{p.diff_removed} · dirty {p.dirty_files}")
        if p.recent_commits:
            typer.echo("  recent commits:")
            for commit in p.recent_commits:
                subject = _truncate(commit.subject)
                typer.echo(f"    {commit.sha}  {subject}  ({_ago(commit.committed_at)})")
        else:
            typer.echo("  (no commits yet)")

    def _emit_agent(self) -> None:
        typer.secho("\nagent", fg=typer.colors.CYAN, bold=True)
        if self.primary is None:
            typer.echo("  (no agent session)")
            return
        # A local listing carries its parsed state one level down; a node's row is flat.
        a = (
            self.primary.summary.activity
            if isinstance(self.primary, SessionListing)
            else self.primary.activity
        )
        if a is None:
            # Enrichment is best-effort (a vanished or unreadable transcript), so
            # the section says so rather than printing fabricated zeros.
            typer.echo("  (agent state not readable)")
            return
        typer.echo(
            f"  {a.state.value}"
            + (f" · {a.model}" if a.model else "")
            + f" · {a.human_turns} turns · {a.assistant_replies} replies"
            f" · {a.tool_calls} tools · tokens {a.tokens_in}↓ {a.tokens_out}↑"
        )
        # The live ongoing-action line: the reserved interpreter slot wins,
        # else the raw current-task; absent is the default (skip cleanly).
        live = a.interpreted_status or a.current_task
        if live:
            typer.echo(f"  {_truncate(live)}")

    def _emit_todo(self) -> None:
        typer.secho("\ntodo", fg=typer.colors.CYAN, bold=True)
        if self.todo is None or not self.todo.items:
            typer.echo("  (no todo list)")
            return
        done = sum(1 for item in self.todo.items if item.status == "completed")
        typer.echo(f"  {done}/{len(self.todo.items)} done")
        for item in self.todo.items:
            glyph = _TODO_GLYPH[item.status]
            in_progress = item.status == "in_progress"
            label = item.active_form if in_progress and item.active_form else item.content
            typer.echo(f"  {glyph} {_truncate(label)}")

    def _emit_transcript(self) -> None:
        typer.secho("\ntranscript", fg=typer.colors.CYAN, bold=True)
        if not self.turns:
            typer.echo("  (no transcript)")
            return
        for turn in self.turns:
            prompt = _truncate(turn.user_text) if turn.user_text else "(continuation)"
            typer.echo(f"  {_PROMPT_GLYPH} {prompt}")
            for entry in turn.entries:
                glyph = "⚒" if entry.role == "tool" else "⏺"
                typer.echo(f"    {glyph} {_truncate(entry.text)}")

    def _emit_pane(self) -> None:
        typer.secho("\nlive pane", fg=typer.colors.CYAN, bold=True)
        snapshot = self.peek.agent_snapshot
        if not snapshot:
            typer.echo("  (no live pane)")
            return
        typer.echo(f"  captured {_ago(self.peek.snapshot_taken_at)}")
        lines = _ANSI_SGR.sub("", snapshot).splitlines()
        for line in lines[-_PANE_TAIL_LINES:]:
            typer.echo(f"  │ {line}")


@contextmanager
def clean_exit() -> Iterator[None]:
    """Funnel any ``GroveError`` to a one-line red message + exit 1.

    The CLI's uniform error currency, wrapped around every verb body so each
    command reads as pure intent (build → resolve → run → report) with no
    repeated try/except. Engine errors — outside a repo, unknown agent, branch
    conflict, not-running, no pane — all surface identically.
    """
    try:
        yield
    except GroveError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc


def host_registry() -> RepoRegistry:
    """A host-wide :class:`RepoRegistry` — every repo this machine knows.

    ``load_config(repo_root=None)`` (user + built-in layers, no single project's
    overlay) plus the shared global store, with ``config_loader`` wired so each
    repo's Manager still resolves its OWN cascade on first access — that is what
    keeps a project-scoped agent or init script working for a workspace reached
    from outside its repo.

    The third call site of this two-line recipe (``_activity_service`` here,
    ``cli_sessions._catalog``), which is where it stops being a coincidence and
    starts being a definition, so both now read it from here.
    """
    return RepoRegistry(
        cfg=load_config(repo_root=None),
        store=JsonWorkspaceStore(),
        config_loader=load_config,
    )


def resolve_workspace(ref: str) -> tuple[WorkspaceManager, WorkspaceState]:
    """The workspace ``ref`` names, wherever on this host it lives, and a
    Manager bound to its repo.

    **Deliberately not scoped to the cwd's repo.** A workspace id is
    host-unique and the record itself names the repo, so requiring the caller
    to also be standing inside that repo was a precondition the operation never
    had — and it made ``grove attach <id>`` fail outside any git repo at all,
    which is exactly when a person reaches for it. Every id-addressed verb goes
    through here and inherits that.

    Resolution and its errors live on ``RepoRegistry.resolve_workspace``; this
    is the CLI's adapter onto it.

    For the verbs that only work where the workspace runs: handing over a
    terminal, entering its container, reading its processes. Every other verb
    resolves through :func:`reach_workspace`.

    Raises:
        GroveError: Nothing matches, several match, or the workspace runs on a
            federation node, in which case the message names the node.
    """
    try:
        return host_registry().resolve_workspace(ref)
    except WorkspaceNotFound:
        # Raises the same miss again off a hub, or when no node lists the ref.
        node, state = NodeWorkspaces.find(ref)
    raise GroveError(
        f"workspace {state.id} ({state.title}) runs on node {node.node}; "
        "run this command on that machine"
    )


def reach_workspace(
    ref: str | None,
) -> tuple[WorkspaceManager | NodeWorkspaces, Workspace]:
    """The workspace ``ref`` names, on this host or on one of its hub's nodes.

    Args:
        ref: An id or id prefix, or ``None`` for the caller's own workspace
            (:func:`resolve_or_infer_workspace`), which is always on this host.

    Returns:
        The verbs to run and the workspace they act on. A node's workspace
        comes with :class:`NodeWorkspaces` and its wire view. This host wins
        when both hold a match, and a node is asked only after a miss here.

    Raises:
        GroveError: Nothing matches on this host or any reachable node, or the
            ref is ambiguous on the side that matched.
    """
    if ref is None:
        return resolve_or_infer_workspace(None)
    try:
        return host_registry().resolve_workspace(ref)
    except WorkspaceNotFound:
        return NodeWorkspaces.find(ref)


def workspace_view(state: Workspace) -> WorkspaceStateView:
    """``state`` as the wire view ``--json`` prints, whichever side it came from."""
    return state if isinstance(state, WorkspaceStateView) else WorkspaceStateView.from_state(state)


def pinned_session(state: Workspace, asked: str) -> str:
    """The session a pin landed on.

    Args:
        state: The workspace after the pin.
        asked: The session reference as the caller typed it.

    Returns:
        The full session id on this host. A node's view carries no session id,
        so its answer is ``asked``.
    """
    return asked if isinstance(state, WorkspaceStateView) else str(state.agent_session_id)


def own_workspace_ref() -> str | None:
    """This caller's OWN workspace id, from the phase file Grove named for it.

    ``GROVE_PHASE_FILE`` is published into every Grove-launched agent's
    environment and its basename encodes the workspace id (and agent slot), so
    an agent asking about "my workspace" has an unambiguous answer that no
    directory can supply. Returns ``None`` outside such a session — a human at a
    shell, which is exactly when cwd inference is the right question.

    **A directory does not identify an agent, and this is the same fact
    `core/phase.py` is built on, reaching the CLI.** Several ROOT workspaces
    share one repo root and several agents share one container worktree, so
    inference from the cwd answers *which workspace is here*, never *which
    workspace is asking* — and when the two differ the command acts on a
    stranger. The env var is what the agent is already told to trust, so
    preferring it makes the CLI and the file agree by construction.

    Deliberately NOT validated against the store here: this returns a REF, and
    the caller resolves it through the ordinary path so a stale or unreachable
    id produces the same honest error any bad ref does.
    """
    named = os.environ.get(PhaseFile.PATH_ENV)
    return PhaseFile.workspace_id_in(named) if named else None


def warn_if_store_disowns_caller() -> str | None:
    """Say so when the resolved store does not contain the caller's OWN workspace.

    Returns the warning text (also written to stderr), or ``None`` when there is
    nothing to say. Never raises and never changes what any command does — this
    is a diagnosis printed beside a result, not a refusal.

    **The check is cheap and specific because it compares two facts Grove
    already has**: ``GROVE_PHASE_FILE`` names the workspace this session IS, and
    the store says which workspaces exist. A session whose own id is missing
    from its own store is almost certainly reading somebody else's store —
    there is no ordinary way to be launched by a Grove that then cannot find
    you. Measured 2026-09-17: a `grove` that inherited a leaked
    ``XDG_STATE_HOME`` listed one workspace where the repo had three, reported
    three fictional ones host-wide, and answered ``no workspace matches`` for
    the caller's own id — every surface self-consistent, none of them saying
    why, and the obvious reading ("my workspace was never registered") wrong.

    It names the environment override when there is one, because that is the
    remedy; without one the mismatch is still worth reporting (a hand-edited or
    half-restored state file reaches the same place) and the honest answer is
    the mismatch alone. Gated on the variable being set, so a human at a shell —
    who has no own workspace to disown — pays nothing.
    """
    own = own_workspace_ref()
    if own is None:
        return None
    try:
        known = {state.id for state in JsonWorkspaceStore().load_all()}
    except Exception as exc:  # a diagnosis must never break the command it rides
        logger.debug("own-workspace cross-check skipped: {}", exc)
        return None
    if own in known:
        return None
    overrides = paths.dir_overrides()
    detail = (
        " — set by " + ", ".join(f"{k}={v}" for k, v in sorted(overrides.items()))
        if overrides
        else ""
    )
    message = (
        f"warning: this session's own workspace ({own[:12]}) is absent from the "
        f"workspace store at {paths.user_state_path()}{detail}; Grove is probably "
        "reading a different store than the one that launched it (`grove debug`)"
    )
    typer.secho(message, fg=typer.colors.YELLOW, err=True)
    return message


def resolve_or_infer_workspace(
    ref: str | None, *, manager: WorkspaceManager | None = None
) -> tuple[WorkspaceManager, WorkspaceState]:
    """The workspace named by ``ref`` (host-wide id-prefix), or — when ref is
    omitted — this session's OWN workspace, else the one containing the cwd.

    The precedence is explicit ref > ``GROVE_PHASE_FILE`` > cwd, and the middle
    term is the one that makes this safe for an agent. See
    :func:`own_workspace_ref`: a shared worktree can only say which workspace is
    *here*, so for a Grove-launched session the env var is both more specific
    and the answer it is already told to trust. A human at a shell has no such
    variable and falls through to inference exactly as before.

    Only the inference branch needs a repo, because only it asks a question
    about where the caller is standing; ``manager`` is the already-bound
    Manager to infer within, built from the cwd when not supplied.

    **Ambiguity is refused out loud, never resolved silently.** Ties at the
    same depth are collected, not broken by picking whichever ``manager.list()``
    happens to yield first — equal depth is not an edge case, it is exactly ROOT
    placement, where every root workspace on a repo shares the repo root as its
    worktree. Every cwd-inferring verb shares this: ``grove show``, ``grove
    phase``, ``grove tickets``. Picking one of several and reporting nothing is
    the worst available answer for all three, since the caller acts on a
    workspace it did not name; naming the candidates costs one line and leaves
    the user a ref to paste.
    """
    if ref is not None:
        return resolve_workspace(ref)
    own = own_workspace_ref()
    if own is not None:
        # Host-wide, like any other id: the session's own workspace may well be
        # a ROOT workspace of a repo the caller is not standing in.
        try:
            return resolve_workspace(own)
        except GroveError:
            # "Grove launched me and cannot find me" is the wrong-store
            # signature, and the bare ref error names only the id. Diagnose,
            # then re-raise: refusing is right — falling back to the cwd here
            # is precisely how a claim lands on a stranger's workspace.
            warn_if_store_disowns_caller()
            raise
    manager = manager if manager is not None else build()
    cwd = Path.cwd().resolve()
    # Compare RESOLVED Path objects, never raw strings (git emits '/', str(Path)
    # emits '\\' on Windows — the per-repo cross-platform rule). A ROOT workspace's
    # worktree IS the repo root, so the longest/most-specific ancestor wins when a
    # worktree nests under the root — and ties are collected, never broken.
    best: list[WorkspaceState] = []
    best_depth = -1
    for state in manager.list():
        root = Path(state.worktree_path).resolve()
        if cwd == root or root in cwd.parents:
            depth = len(root.parts)
            if depth > best_depth:
                best, best_depth = [state], depth
            elif depth == best_depth:
                best.append(state)
    if not best:
        raise GroveError("run inside a workspace worktree, or pass an id (see `grove ls`)")
    if len(best) > 1:
        rows = ", ".join(f"{s.id} ({s.title})" for s in best[:8])
        raise GroveError(
            f"{len(best)} workspaces share this directory — name one explicitly: {rows}"
        )
    return manager, best[0]


def create_workspace(
    title: str | None = typer.Argument(
        None,
        help="Human label for the workspace; its slug seeds the worktree path "
        "and tmux session name. Omit it and Grove mints a short id like wk-8f3a2c. "
        "Example: grove create 'fix login bug' --agent claude",
    ),
    *,
    agent: str | None = typer.Option(
        None,
        "--agent",
        "-a",
        help="Agent to launch (must match a name in your config's agents list, "
        "e.g. claude). Defaults to your saved answer; see `grove config show`.",
        autocompletion=Complete.agents,
    ),
    model: str | None = typer.Option(
        None,
        "--model",
        "-m",
        help="Model id for the agent tool (e.g. claude: fable/opus/sonnet/haiku · codex: "
        "gpt-5.5). Any id accepted; omit for the tool's default.",
        autocompletion=Complete.models,
    ),
    effort: str | None = typer.Option(
        None,
        "--effort",
        help="Reasoning effort for the agent tool (claude: low…max · codex: minimal…xhigh). "
        "Must be a level the agent lists; omit for the tool's default.",
    ),
    branch: str | None = typer.Option(
        None,
        "--branch",
        "-b",
        help="Create a NEW branch with this exact name off --base "
        "(e.g. --branch feature/login). Mutually exclusive with "
        "--checkout/--track/--root.",
    ),
    checkout: str | None = typer.Option(
        None,
        "--checkout",
        "-c",
        help="Check out an EXISTING local branch into the worktree "
        "(e.g. --checkout my-wip). Kept on kill (it's your branch).",
        autocompletion=Complete.local_branches,
    ),
    track: str | None = typer.Option(
        None,
        "--track",
        "-t",
        help="Track a remote branch by creating a fresh local tracking branch "
        "(e.g. --track origin/feature/login).",
        autocompletion=Complete.remote_branches,
    ),
    worktree: bool = typer.Option(
        False,
        "--worktree",
        "-w",
        help="Work in an isolated worktree on a fresh branch named from the title, "
        "off --base. Without a branch flag the workspace uses your saved branch mode, "
        "else the current checkout.",
    ),
    root: bool = typer.Option(
        False,
        "--root",
        help="Run in the repo root on the current branch — no worktree, "
        "no new branch. The in-place escape hatch.",
    ),
    base: str | None = typer.Option(
        None,
        "--base",
        help="Git ref to base a NEW branch on (default HEAD). Only valid with "
        "the default Auto branch or --branch (e.g. --base origin/main).",
        autocompletion=Complete.refs,
    ),
    description: str | None = typer.Option(
        None, "--description", "-d", help="Optional free-form note attached to the workspace."
    ),
    no_init: bool = typer.Option(
        False, "--no-init", help="Skip the init script for this create only."
    ),
    runtime: str | None = _RUNTIME_OPTION,
    node: str | None = typer.Option(
        None,
        "--node",
        help="On a federation hub, the connected node to create on, by name. "
        "Omit to let the hub pick a node that fits.",
    ),
    brief: bool | None = _BRIEF_OPTION,
    native: bool | None = _NATIVE_OPTION,
    prompt: str | None = typer.Option(
        None,
        "--prompt",
        "-p",
        help="The agent's first task, delivered race-free as the session boots "
        "so the workspace starts working immediately instead of idling. "
        'Example: grove create "fix login" -a claude -p "make the failing test pass".',
    ),
    resume_session: str | None = typer.Option(
        None,
        "--resume-session",
        help="Continue an EXISTING agent session in the new workspace instead of "
        "starting fresh (claude --resume / codex resume <id>). Pass a session id "
        "or a unique id prefix (see `grove sessions list`). Only claude/codex agents.",
        autocompletion=Complete.sessions,
    ),
    cwd: str | None = typer.Option(
        None,
        "--cwd",
        help="Start the agent in this subdirectory instead of the worktree root, "
        "given RELATIVE TO THE REPO ROOT (e.g. --cwd webapp). The worktree, the "
        "branch and the init script still anchor at the root — only the agent "
        "session moves, which is what makes two subdirectories of one repo "
        "distinct projects. An absolute path is taken as-is. Omit it to use the "
        "repo's configured default (`agent_cwds.default`), or the worktree root "
        "where none is declared; `grove config show` lists the declared set.",
        autocompletion=Complete.cwds,
    ),
    attach: bool | None = typer.Option(
        None,
        "--attach/--no-attach",
        help="Hand your terminal to the new workspace's agent once it is up. "
        "Unset, this happens whenever the output is a terminal — a script whose "
        "output is piped keeps its process. Pass either form to decide "
        "explicitly.",
    ),
) -> None:
    """Create a workspace and launch its agent (in-process, like the TUI).

    With no arguments at all this resolves your saved defaults (a project's
    beat your own), mints a short id for the title, creates the workspace and
    drops you into it. An explicit flag beats any saved default. With nothing
    saved, the agent runs on the host in the current checkout, with no new
    branch or worktree. Pick exactly one branch flag to choose otherwise:

    \b
      grove create                            # saved defaults, created, attached
      grove create --agent codex              # same, agent overridden
      grove create --cwd webapp               # agent starts in ./webapp
      grove create "fix login" --worktree     # isolated worktree, fresh branch
      grove create "fix login" --agent claude
      grove create "fix login" --agent claude --branch fix/login --base origin/main
      grove create "review pr" --agent claude --checkout existing-wip
      grove create "track ci"  --agent claude --track origin/feature/ci
      grove create "in place"  --agent claude --root

    Prints the new workspace id, branch, and worktree path on success;
    surfaces an engine error (unknown agent, branch conflict) with a clean
    message and a non-zero exit.
    """
    instruction = None
    with clean_exit():
        manager = build()
        quick = QuickCreate(defaults=WorkspaceDefaultsView.from_config(manager.config))
        flags = BranchFlags(
            branch=branch,
            checkout=checkout,
            track=track,
            root=root,
            base=base,
            worktree=worktree,
        )
        explicit: dict[str, object] = {}
        if flags.any_set:
            explicit["branch_plan"] = flags.to_plan()
        if no_init:
            explicit["skip_init"] = True
        if prompt is not None:
            explicit["initial_prompt"] = prompt
        request = CreateWorkspaceRequest(
            agent_name=agent,
            title=quick.title(title),
            description=description,
            # Every launch field left UNSET when the user named none: the
            # engine resolves an omitted one (agent and branch plan included)
            # from the saved `defaults`. Passing a resolved answer back would
            # pin today's config onto the workspace forever.
            **explicit,
            resume_session_id=resume_session,
            model=model,
            effort=effort,
            **CreateWorkspaceRequest.runtime_fields(runtime),
            node=node,
            brief=brief,
            native=native,
            project_cwd=Path(cwd) if cwd is not None else None,
        )
        if NodeWorkspaces.places(node):
            # Only the hub daemon places a create; the engine here ignores `node`.
            view = NodeWorkspaces.create(
                request.model_copy(update={"repo_root": manager.repo_root})
            )
            try:
                # A hub with no node yet keeps the create, and it is then local.
                state = manager.get(view.id)
            except WorkspaceNotFound:
                where = f"on node {node}" if node is not None else "where the hub placed it"
                typer.secho(f"created {view.id} {where}", fg=typer.colors.GREEN)
                typer.echo(f"  title:    {view.title}")
                typer.echo(f"  agent:    {view.agent_name}")
                typer.echo(f"  branch:   {view.branch}")
                typer.echo(f"  worktree: {view.worktree_path}")
                typer.echo(f"  runtime:  {view.runtime.value}")
                if attach or (attach is None and sys.stdout.isatty()):
                    typer.secho(
                        "not attached: a placed workspace's terminal is on its node",
                        fg=typer.colors.YELLOW,
                        err=True,
                    )
                return
        else:
            state = manager.create(request)
        typer.secho(f"created {state.id}", fg=typer.colors.GREEN)
        typer.echo(f"  title:    {state.title}")
        typer.echo(f"  agent:    {state.agent_name}")
        typer.echo(f"  branch:   {state.branch}")
        typer.echo(f"  worktree: {state.worktree_path}")
        if state.project_subpath:
            typer.echo(f"  cwd:      {state.agent_cwd}")
        typer.echo(f"  session:  {state.tmux_session}")
        typer.echo(f"  runtime:  {state.runtime.value}")
        _emit_runtime_marks(state)
        # Handing the terminal over means REPLACING this process, so an unset
        # flag must not do it to a caller that cannot possibly want it: a piped
        # or redirected `grove create` is a script by definition, and `--attach`
        # is there for the one that redirects and still wants the handoff.
        if attach or (attach is None and sys.stdout.isatty()):
            # The id is already in hand, so this needs no second workspace
            # lookup — unlike `grove attach`, which has to resolve a prefix.
            instruction = manager.attach(state.id)
    if instruction is not None:
        # Outside clean_exit for the same reason `grove attach` is: exec
        # replaces this process, so it never returns and raises no GroveError.
        _exec_attach(instruction)


def _exec_attach(instruction: AttachInstruction) -> None:
    """Replace this process with the way in, saying first when it is a viewer.

    A native workspace's pane is Grove's worker printing protocol frames, and
    the attach is read-only so a stray Ctrl-C cannot kill the session's owner.
    Inside an outer tmux the way in is `switch-client` (or, for a workspace on
    its own tmux server, a new outer window running the attach), and
    `switch-client -r` TOGGLES the client's flag rather than setting it, so
    that arm stays writable — and the notice is the one place a person is told
    to keep their hands off the pane.
    The binary is resolved off PATH by design (tmux is Grove's one hard runtime
    dep; a missing one surfaces as the OS's exec error).
    """
    if instruction.read_only:
        typer.secho(
            "native session: attaching read-only to the protocol event log; "
            "steer with `grove message` / the dashboard, detach with Ctrl-b d",
            fg=typer.colors.YELLOW,
            err=True,
        )
    argv = instruction.terminal_argv()
    os.execvp(argv[0], argv)


def message_workspace(
    workspace: str = typer.Argument(
        ...,
        help="Workspace id or unique id prefix (see `grove ls`). "
        "Example: grove message a1b2 'run the tests'",
        autocompletion=Complete.workspaces,
    ),
    text: str = typer.Argument(..., help="The follow-up text to type into the agent and submit."),
) -> None:
    """Send a follow-up message to a running workspace's agent (steer it).

    Mirrors the TUI's steer modal and the daemon's
    ``POST /workspaces/{id}/message``: resolves the id prefix, then injects
    ``text`` into the agent pane (or re-engages a remote-backed session).
    Surfaces a clean error if the workspace isn't running or no pane resolves.

    \b
      grove message a1b2 "now add a test for the empty case"
    """
    with clean_exit():
        manager, state = reach_workspace(workspace)
        manager.send_message(state.id, text)
        typer.secho(f"sent to {state.id} ({state.title})", fg=typer.colors.GREEN)


# ─── lifecycle verbs (parity with the TUI keys + the MCP tools) ───────────────
# Each is a thin shell over one WorkspaceManager method: resolve an id-prefix,
# run the op, report. The engine owns every rule (a non-running pause, a root
# pause, a missing worktree) and raises the typed error clean_exit renders.

# One Argument object shared by every lifecycle verb, so the completer is
# attached in exactly one place and a new verb inherits it for free.
_WORKSPACE_ARG = typer.Argument(
    ...,
    help="Workspace id or unique id prefix (see `grove ls`).",
    autocompletion=Complete.workspaces,
)


def pause_workspace(
    workspace: str = _WORKSPACE_ARG,
    *,
    force: bool = typer.Option(
        False, "--force", "-f", help="Pause even with uncommitted changes in the worktree."
    ),
) -> None:
    """Pause a workspace: remove its worktree, keep the branch (resume rebuilds it).

    Refuses a dirty worktree unless ``--force`` — Grove never discards your
    uncommitted work silently.

    \b
      grove pause a1b2
    """
    with clean_exit():
        manager, state = reach_workspace(workspace)
        manager.pause(state.id, force=force)
        typer.secho(f"paused {state.id} ({state.title})", fg=typer.colors.GREEN)


def resume_workspace(workspace: str = _WORKSPACE_ARG) -> None:
    """Resume a paused workspace: recreate its worktree from the branch + relaunch.

    \b
      grove resume a1b2
    """
    with clean_exit():
        manager, state = reach_workspace(workspace)
        manager.resume(state.id)
        typer.secho(f"resumed {state.id} ({state.title})", fg=typer.colors.GREEN)


def respawn_workspace(workspace: str = _WORKSPACE_ARG) -> None:
    """Respawn a workspace whose tmux session vanished (worktree intact).

    Recreates the session + layout; the branch and worktree are untouched.
    Use this — not ``resume`` — when the agent's terminal died but the files
    are still on disk.

    \b
      grove respawn a1b2
    """
    with clean_exit():
        manager, state = reach_workspace(workspace)
        manager.respawn(state.id)
        typer.secho(f"respawned {state.id} ({state.title})", fg=typer.colors.GREEN)


def fork_workspace(
    workspace: str = _WORKSPACE_ARG,
    *,
    agent: str | None = typer.Option(
        None,
        "--agent",
        help="Run the fork on this agent instead of the source's own. An agent "
        "of another kind moves the conversation to that tool.",
    ),
) -> None:
    """Fork a workspace's conversation into a new workspace.

    The new workspace gets its own worktree on a branch cut from the source's
    branch, and its agent starts from a copy of the source conversation. The
    source keeps running. Claude Code, Codex and native OpenCode agents fork
    onto themselves. ``--agent`` moves a conversation into an OpenCode agent
    from any agent whose transcript Grove reads.

    \b
      grove fork a1b2
      grove fork a1b2 --agent opencode
    """
    with clean_exit():
        manager, state = reach_workspace(workspace)
        fork = manager.fork(state.id, agent_name=agent)
        typer.secho(f"forked {state.id} into {fork.id} ({fork.title})", fg=typer.colors.GREEN)
        typer.echo(f"  branch:   {fork.branch}")
        typer.echo(f"  worktree: {fork.worktree_path}")


def kill_workspace(
    workspace: str = _WORKSPACE_ARG,
    *,
    delete_branch: bool | None = typer.Option(
        None,
        "--delete-branch/--keep-branch",
        help="Delete the local branch too (default: resolve from provenance — "
        "Grove-created branches are deleted, branches you attached are kept). "
        "A remote branch is never touched.",
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip the confirmation prompt."),
) -> None:
    """Kill a workspace: end the tmux session and remove the worktree (destructive).

    The branch is deleted only when it was Grove-created (override with
    ``--delete-branch`` / ``--keep-branch``); a remote branch is never touched.

    \b
      grove kill a1b2
      grove kill a1b2 --keep-branch -y
    """
    with clean_exit():
        manager, state = reach_workspace(workspace)
        if not yes and not typer.confirm(f"kill {state.id} ({state.title})?"):
            raise typer.Abort()
        manager.kill(state.id, delete_branch=delete_branch)
        typer.secho(f"killed {state.id} ({state.title})", fg=typer.colors.GREEN)


def attach_workspace(workspace: str = _WORKSPACE_ARG) -> None:
    """Attach your terminal to a workspace's agent session (hands off to it).

    Resolves the id-prefix, then *replaces* this process with the way in the
    engine named: ``tmux attach`` / ``tmux switch-client`` for a host workspace,
    or ``devcontainer exec … tmux`` straight into the container's own tmux for a
    containerized one. The engine refuses a workspace with no live session —
    surfaced as a clean error. Detach with the usual tmux key (Ctrl-b d).
    A native workspace attaches read-only: the pane is the session's protocol
    event log, and steering goes through ``grove message`` and the dashboards.

    \b
      grove attach a1b2
    """
    with clean_exit():
        manager, state = resolve_workspace(workspace)
        instruction = manager.attach(state.id)
    # Outside clean_exit: exec replaces this process, so it never returns and
    # raises no GroveError.
    _exec_attach(instruction)


# ─── read verb (parity with the TUI peek rail + the MCP read tools) ───────────


def show_workspace(
    workspace: str | None = typer.Argument(
        None,
        help="Workspace id / unique prefix; omit to infer from the current directory.",
        autocompletion=Complete.workspaces,
    ),
    *,
    last: int = typer.Option(10, "--last", "-l", help="Recent transcript turns to show."),
    as_json: bool = typer.Option(
        False, "--json", help="Emit the workspace record as JSON instead of the human view."
    ),
) -> None:
    """Inspect a single workspace (read-only): identity, tickets, git, agent, transcript, pane.

    The CLI analogue of the TUI peek rail — composes the engine's best-effort
    read seams into one multi-perspective view. With no argument it infers the
    workspace from the cwd (run it from inside a worktree); otherwise it resolves
    an id-prefix like ``grove message`` / ``grove pause``. Never mutates.

    ``--json`` emits ``WorkspaceStateView`` — the same shape ``GET
    /workspaces/{id}`` returns, so a script parsing it already knows the schema.
    It is the record only: the git/agent/transcript perspectives are a rendering
    of several best-effort reads, and freezing them into a second wire shape
    here is how two serialisations of one workspace start to drift. Note it
    carries ``share_token`` — this is local authenticated state, not something
    to paste into a ticket.

    \b
      grove show            # infer from the current worktree
      grove show a1b2 -l 20
      grove show --json | jq .description
    """
    with clean_exit():
        manager, state = reach_workspace(workspace)
        if as_json:
            typer.echo(workspace_view(state).model_dump_json(indent=2))
            return
        if isinstance(manager, NodeWorkspaces):
            WorkspaceInspection.from_node(manager, state.id, last_turns=last).emit()
            return
        explorer = SessionExplorer.from_cwd(Path.cwd())
        WorkspaceInspection.gather(manager, explorer, state.id, last_turns=last).emit()


def edit_workspace(
    workspace: str | None = typer.Argument(
        None,
        help="Workspace id / unique prefix; omit to infer from the current directory.",
        autocompletion=Complete.workspaces,
    ),
    *,
    title: str | None = typer.Option(None, "--title", "-t", help="New title (1..120 chars)."),
    description: str | None = typer.Option(
        None, "--description", "-d", help="New description; pass an empty string to clear it."
    ),
    worktree: str | None = typer.Option(
        None,
        "--worktree",
        "-w",
        help="The worktree the changes now live in (any path inside it, e.g. `.`); "
        "pass an empty string to clear the correction.",
    ),
    base: str | None = typer.Option(
        None, "--base", "-b", help="The ref the changes are compared against, e.g. origin/main."
    ),
    session: str | None = typer.Option(
        None, "--session", "-s", help="Agent session id (unique prefix) to pin as primary."
    ),
    as_json: bool = typer.Option(
        False, "--json", help="Emit the updated workspace record as JSON."
    ),
) -> None:
    """Edit what Grove records about a workspace. Every correction lives here.

    Grove records where a workspace was started. An agent started at the repo
    root often runs ``git worktree add`` and carries on there, and from then on
    the changes, branch and commits Grove shows describe a checkout nobody is
    working in. ``--worktree`` points those reads at the right one (the branch
    follows its HEAD), ``--base`` re-anchors what the changes are compared
    against, and ``--session`` pins the primary agent session.

    \b
      grove edit --worktree .                   # my changes are in this worktree now
      grove edit --base origin/main             # compare against main
      grove edit --worktree ""                  # back to where I was started

    Renaming is the other half — metadata only.

    The write half of ``grove show``, over the same ``WorkspaceManager.update``
    seam the TUI's edit modal and ``PATCH /workspaces/{id}`` use, so all three
    normalise identically. Nothing about the workspace MOVES: the worktree path,
    the tmux session and the branch are derived from the title once at create
    and are never re-derived, because renaming them would break every attached
    client.

    This exists because a workspace could name itself and not rename itself. The
    quick-create path deliberately titles a workspace with a generated short id
    on the promise that it stays renameable, and until now the only ways to keep
    that promise were the TUI or a bearer token.

    Omitting every flag is a refusal rather than a silent no-op: an update that
    changes nothing still looks like it worked.

    \b
      grove edit --title "quota gateway"        # infer from the current worktree
      grove edit a1b2 -d "spike, do not merge"
      grove edit --description ""               # clear it
    """
    with clean_exit():
        named = {
            "title": title,
            "description": description,
            "worktree": worktree,
            "base": base,
            "session": session,
        }
        if all(value is None for value in named.values()):
            raise GroveError(
                "nothing to change: pass --title, --description, --worktree, --base or --session"
            )
        manager, state = reach_workspace(workspace)
        # Forward only what was named. `update` separates "leave alone" from
        # "clear" with its own sentinel, and an empty --description is a real
        # instruction (clear it) rather than an omission, so the two must not be
        # collapsed here. `Any` mirrors the daemon's PATCH handler for the same
        # reason it does: a `**kwargs` splat cannot be typed more narrowly than
        # the widest parameter it may reach, and the `is not None` guards are
        # the narrowing — only named fields ever get there.
        fields: dict[str, Any] = {name: value for name, value in named.items() if value is not None}
        updated = manager.update(state.id, **fields)
        if as_json:
            typer.echo(workspace_view(updated).model_dump_json(indent=2))
            return
        typer.secho(f"{updated.id}  {updated.title}", fg=typer.colors.GREEN, bold=True)
        if updated.description:
            typer.echo(f"  {_truncate(updated.description, cap=200)}")
        if updated.work_path:
            typer.echo(f"  changes read from {updated.work_path}")
        if base is not None:
            typer.echo(f"  compared against {updated.base_branch}")
        if session is not None:
            typer.echo(f"  session {pinned_session(updated, session)}")


# ─── phase verb (the task-phase axis, grove.core.phase) ───────────────────────


def _phase_summary(report: _Phase | _Claim | None) -> str:
    """One phase claim as a single line — the shared formatting for the
    workspace's own claim AND every per-ticket claim underneath it, so
    `grove phase`, `grove show`'s identity block, and the per-ticket
    breakdown never hand-roll three copies of the same string.

    ``None`` renders as an explicit "(none reported)" rather than an empty
    string: an agent that has said nothing is a distinct, common answer from
    "reported scope", and a blank would read as the latter (``PhaseFile.read``
    makes the same distinction on the engine side). ``blocked`` is a flag
    beside the phase, not a replacement — appended as a trailing note so the
    reader still sees *where it stopped* alongside *that it stopped*, mirroring
    the TUI convention (blocked is never the whole story on its own)."""
    if report is None:
        return "(none reported)"
    summary = f"{report.phase}  ({report.index + 1}/{len(PHASE_ORDER)})"
    if report.blocked:
        summary += "  (blocked)"
    return summary


def _emit_phase(state: Workspace, report: _Phase | None) -> None:
    """Print one workspace's phase claim — the `grove show` header idiom
    (bold id + title) applied to this single-purpose command, then indented
    facts. ``report is None`` is a real, common answer (nothing reported yet),
    never an error — rendered as an honest short note, same convention as
    every degraded section in :class:`WorkspaceInspection`.

    After the workspace's own claim, list every attached ticket's own claim
    (``report.tickets``) — a workspace can report progress against several
    tickets independently, and each line reuses :func:`_phase_summary` rather
    than a second hand-rolled format. An empty ``tickets`` tuple (no per-ticket
    claims, or no report at all) prints nothing extra."""
    typer.secho(f"{state.id}  {state.title}", fg=typer.colors.GREEN, bold=True)
    typer.echo(f"  phase: {_phase_summary(report)}")
    if report is None:
        return
    if report.note:
        typer.echo(f"  note:  {report.note}")
    typer.echo(f"  age:   {_ago(report.updated_at)}")
    for claim in report.tickets:
        typer.echo(f"  ticket {claim.ticket}: {_phase_summary(claim)}")
        if claim.note:
            typer.echo(f"    note:  {claim.note}")


def phase_workspace(
    ref: str | None = typer.Argument(
        None,
        help="Workspace id/prefix. With no second argument this token may "
        "instead BE the phase itself, inferring the workspace from the cwd "
        "— the common shape for an agent reporting its own progress. Omit "
        "both arguments (or pass the literal `show`) to just print the "
        "current phase.",
        autocompletion=Complete.workspaces_or_phases,
    ),
    phase: str | None = _PHASE_ARGUMENT,
    *,
    note: str | None = typer.Option(
        None, "--note", help="One-line note attached to the phase (<=200 chars)."
    ),
    ticket: str | None = typer.Option(
        None,
        "--ticket",
        help='Scope this claim to one attached ticket (its "provider:id" key) '
        "rather than the workspace as a whole — for a workspace working "
        "several attached tickets at once.",
        autocompletion=Complete.tickets,
    ),
    blocked: bool = typer.Option(
        False,
        "--blocked",
        help="Flag the phase as blocked: stuck ON this step, not just at it — "
        "a flag beside the phase, never a replacement for it.",
    ),
) -> None:
    """Report or read a workspace's task-phase: how far through its task the
    agent says it is (scope/plan/build/verify/deliver/handoff)
    — orthogonal to the tmux/session status `grove show` reports.

    The common caller is an agent sitting inside its own worktree, so a bare
    phase word is enough — the workspace is inferred from the cwd:

    \b
      grove phase plan                        # cwd-inferred, no note
      grove phase build --note "wiring the CLI verb"
      grove phase a1b2 verify                   # explicit workspace ref
      grove phase verify --ticket gitea:42      # scoped to one attached ticket
      grove phase build --blocked           # stuck on this step
      grove phase                                  # show the cwd-inferred phase
      grove phase a1b2                              # show a1b2's phase
      grove phase show                              # same as bare `grove phase`
    """
    with clean_exit():
        target_phase = phase
        target_ref = ref
        # Single-token form: `grove phase <phase>` — Click hands a lone
        # positional to the FIRST argument (`ref`), so a real phase word
        # landing there means "set, cwd-inferred", not "show workspace <word>".
        if target_phase is None and ref is not None and ref != "show":
            normalized_ref = normalize_phase(ref)
            if normalized_ref in PHASE_ORDER:
                target_phase = normalized_ref
                target_ref = None
        elif target_ref == "show":
            target_ref = None

        if target_phase is not None:
            normalized_phase = normalize_phase(target_phase)
            if normalized_phase not in PHASE_ORDER:
                raise GroveError(f"unknown task phase: {target_phase}")
            manager, state = reach_workspace(target_ref)
            written = manager.set_phase(
                state.id,
                normalized_phase,
                note,
                blocked=blocked,
                ticket=ticket,
            )
            _emit_phase(state, written)
            return

        if note is not None:
            raise GroveError(
                "--note only applies when setting a phase, e.g. `grove phase plan --note ...`"
            )
        if ticket is not None:
            raise GroveError(
                "--ticket only applies when setting a phase, "
                "e.g. `grove phase plan --ticket gitea:42`"
            )
        if blocked:
            raise GroveError(
                "--blocked only applies when setting a phase, e.g. `grove phase plan --blocked`"
            )
        manager, state = reach_workspace(target_ref)
        current = manager.phase(state.id)
        _emit_phase(state, current)


# ─── fleet verb (host-wide scriptable read, grove.core.activity) ──────────────


def _activity_service() -> ActivityService:
    """Host-wide :class:`ActivityService`, independent of the current cwd's project."""
    return ActivityService(registry=host_registry())


def fleet_status() -> None:
    """Print every workspace this host knows about as JSON: lifecycle status,
    blended agent activity, task phase, and ticket refs — one read.

    Host-wide, like ``grove sessions list --host`` — not scoped to the current
    repo like ``grove ls``/``show``/``phase``, because the read it closes a gap
    on (``grove_get_fleet_status`` over MCP, ``GET /activity`` on the daemon) is
    host-wide too, and a shell orchestrator watching several projects wants one
    call, not one per repo. The exact wire shape ``DashboardSnapshotView``
    carries — a script parsing this output already knows the schema if it has
    ever read the daemon's activity feed or the MCP tool's response.

    \b
      grove fleet
      grove fleet | jq '.projects[].workspaces[] | select(.needs_attention)'
    """
    # Before the read, not after: a fleet of strangers is most misleading at the
    # moment it is printed, and this is the surface where a wrong store is least
    # visible — every row is internally consistent and simply belongs to
    # somebody else.
    warn_if_store_disowns_caller()
    with clean_exit():
        service = _activity_service()
        try:
            service.bootstrap()
            snapshot = service.snapshot()
        finally:
            service.close()
    view = DashboardSnapshotView.from_snapshot(snapshot)
    try:
        view = NodeWorkspaces.joined(view)
    except GroveError as exc:
        # This host's own fleet is still a true answer, so it prints and says what is missing.
        typer.secho(f"warning: node workspaces are missing: {exc}", fg="yellow", err=True)
    typer.echo(view.model_dump_json(indent=2))


# ─── tickets subgroup (attach / list / detach an issue or PR) ─────────────────

_TICKET_REF_ARGUMENT = typer.Argument(
    ...,
    help="Issue/PR URL, '#42', '42', or 'owner/repo#42'. No need to name the "
    "tracker (Gitea/GitHub/Linear) — inferred from the reference and the "
    "repo's enabled providers. Ambiguous across two enabled trackers? "
    "Qualify with a full URL or 'owner/repo#id'.",
    # No completer, deliberately: attach/handover/handback take a ref from the
    # TRACKER, whose domain is every issue on a remote forge — a network round
    # trip per TAB. Detach is the one verb whose domain is already local, so it
    # gets its own argument below rather than constraining this shared one.
)

_TICKET_DETACH_ARGUMENT = typer.Argument(
    ...,
    help="Issue/PR reference to detach — the same shapes `grove tickets attach` "
    "accepts (URL / '#42' / 'owner/repo#42'), so the ref you attached with "
    "also detaches it.",
    autocompletion=Complete.tickets,
)

# `-w` not `-r`/positional: a second positional would be ambiguous with `ref`
# (Typer/click has no way to tell "one token = workspace" from "one token =
# ref" when both are optional positionals — see `phase_workspace`'s manual
# disambiguation for why that trick doesn't generalize to a REQUIRED ref).
_TICKET_WORKSPACE_OPTION = typer.Option(
    None,
    "--workspace",
    "-w",
    help="Workspace id or unique id prefix. Omit to infer from the current "
    "worktree — the common shape for an agent acting on its own workspace.",
    autocompletion=Complete.workspaces,
)

tickets_app = typer.Typer(
    name="tickets",
    help="Attach, list, and detach issue/PR links on a workspace.",
    no_args_is_help=True,
)


def _ticket_line(ref: TicketRef, claim: _Claim | None = None) -> str:
    """One attached ticket as a terminal line — the SINGLE composer, so
    ``grove tickets attach/list/detach`` and ``grove show`` cannot disagree
    about what a ticket looks like.

    The id is the link target rather than the title, because the id is the
    stable handle a person quotes and the title is the thing they read; making
    the whole line clickable would leave nothing safe to select. The URL itself
    is never printed — it was the width problem that got the link dropped from
    these surfaces in the first place, and OSC 8 costs no columns.

    Each optional segment is omitted entirely when absent rather than rendered
    as a placeholder: an unresolved title, an unreported phase and a
    non-ambiguous ref are all ordinary, and a line of "(none)" notes would bury
    the ones that carry information.
    """
    kind = "PR" if ref.kind == "pull_request" else "issue"
    line = f"  {_hyperlink(f'{ref.provider}#{ref.id}', ref.url)}  ({kind})"
    if ref.title:
        line += f"  {_truncate(ref.title, cap=72)}"
    if ref.status:
        line += f"  [{ref.status}]"
    if claim is not None:
        line += f"  · {claim.phase}"
        if claim.blocked:
            line += " (blocked)"
    if ref.ambiguous:
        line += "  ⚠ ambiguous"
    return line


def _emit_ticket_refs(resolved: _ResolvedRefs, claims: Mapping[str, _Claim] | None = None) -> None:
    if not resolved.refs:
        typer.echo("  (no tickets attached)")
        return
    by_key = claims or {}
    for ref in resolved.refs:
        typer.echo(_ticket_line(ref, by_key.get(ref.key)))
    # Say WHY a title is missing. Without this line an unreachable tracker is
    # indistinguishable from a set of untitled tickets, and the reader spends
    # the difference debugging the wrong thing.
    if resolved.failure:
        typer.secho(f"  (titles unresolved: {_truncate(resolved.failure)})", fg=typer.colors.YELLOW)


def tickets_attach(
    ref: str = _TICKET_REF_ARGUMENT,
    *,
    workspace: str | None = _TICKET_WORKSPACE_OPTION,
) -> None:
    """Attach an issue or pull request to a workspace — the one-call verb for
    an agent that just opened a PR and wants to link it to the workspace that
    made it. Provider and issue-vs-PR are both INFERRED from ``ref``; you never
    need to know or guess which tracker the repo uses. Idempotent — attaching
    the same ticket again, or re-attaching to correct a wrong kind, is a no-op
    / in-place fix, never a duplicate. While the workspace runs, its agent is
    mailed whenever a person changes the ticket.

    \b
      grove tickets attach https://github.com/acme/api/pull/42
      grove tickets attach '#42'                    # cwd-inferred workspace
      grove tickets attach 42 --workspace a1b2
      grove tickets attach acme/api#42               # qualify when ambiguous
    """
    with clean_exit():
        manager, state = reach_workspace(workspace)
        updated = manager.attach_link(state.id, ref)
        typer.secho(f"attached to {state.id} ({state.title})", fg=typer.colors.GREEN)
        _emit_ticket_refs(_resolve_refs(manager, updated.ticket_refs))


def tickets_list(
    *,
    workspace: str | None = _TICKET_WORKSPACE_OPTION,
) -> None:
    """List the issues/PRs attached to a workspace.

    \b
      grove tickets list                # cwd-inferred workspace
      grove tickets list --workspace a1b2
    """
    with clean_exit():
        manager, state = reach_workspace(workspace)
        typer.secho(f"{state.id}  {state.title}", fg=typer.colors.GREEN, bold=True)
        # The phase read is what turns a list of refs into a progress report,
        # and it is one file read the listing can afford. Best-effort by the
        # same contract every other read here follows: a workspace whose agent
        # never reported still lists its tickets.
        try:
            report = manager.phase(state.id)
        except GroveError:
            report = None
        claims = {c.ticket: c for c in report.tickets} if report else {}
        _emit_ticket_refs(_resolve_refs(manager, state.ticket_refs), claims)


def tickets_detach(
    ref: str = _TICKET_DETACH_ARGUMENT,
    *,
    workspace: str | None = _TICKET_WORKSPACE_OPTION,
) -> None:
    """Detach an issue or pull request from a workspace. Accepts the same
    reference shapes as ``grove tickets attach`` (URL / '#42' / 'owner/repo#42')
    — resolved the same way, so the ref you attached with also detaches it.
    Idempotent — detaching a ticket that was never attached is a no-op.

    \b
      grove tickets detach https://github.com/acme/api/pull/42
      grove tickets detach 42 --workspace a1b2
    """
    with clean_exit():
        manager, state = reach_workspace(workspace)
        updated: Workspace
        if isinstance(manager, NodeWorkspaces):
            # The node's own trackers resolve the reference, so it is echoed as typed.
            updated, label = manager.detach_link(state.id, ref), ref
        else:
            selector = manager.ticket_providers.resolve_link(ref)
            updated = manager.detach_ticket(state.id, selector.provider, selector.id)
            label = f"{selector.provider}#{selector.id}"
        typer.secho(f"detached {label} from {state.id}", fg=typer.colors.GREEN)
        _emit_ticket_refs(_resolve_refs(manager, updated.ticket_refs))


artifacts_app = typer.Typer(
    name="artifacts",
    help="Attach, list, and detach files and links a workspace hands back.",
    no_args_is_help=True,
)


def _emit_artifact_refs(refs: Sequence[ArtifactRef]) -> None:
    """Every attached artifact as one terminal line: id, kind, title, target."""
    if not refs:
        typer.echo("  (no artifacts attached)")
        return
    for ref in refs:
        name = ref.title or Path(ref.target).name or ref.target
        link = ref.target if ref.kind == "link" else Path(ref.target).as_uri()
        typer.echo(f"  {ref.id}  ({ref.kind})  {_hyperlink(_truncate(name, cap=60), link)}")


def artifacts_attach(
    target: str = typer.Argument(..., help="An http(s) URL, or a path to an existing file."),
    *,
    title: str | None = typer.Option(
        None, "--title", "-t", help="Label shown in place of the name."
    ),
    workspace: str | None = _TICKET_WORKSPACE_OPTION,
) -> None:
    """Attach a file or a link to a workspace so it can be opened from the
    dashboard: a plan, a report, a ``.drawio`` diagram, an external document.
    Grove stores the pointer only, so the dashboard always shows the file as it
    is now. A file must sit under the workspace checkout, the project root or
    an allowed host directory (``/tmp`` unless ``artifacts.roots`` says more).
    Idempotent: the same target again is a no-op, a new title renames it.

    \b
      grove artifacts attach docs/plan.md --title "Plan"
      grove artifacts attach /tmp/report.html
      grove artifacts attach https://example.com/design-doc
    """
    with clean_exit():
        manager, state = reach_workspace(workspace)
        # A path is relative to where the CALLER stands, which the engine
        # cannot see: it would resolve against the workspace checkout instead.
        # A node's file is named by its path on the node, so that one passes as typed.
        if "://" not in target and not isinstance(manager, NodeWorkspaces):
            target = str(Path(target).expanduser().absolute())
        updated = manager.attach_artifact(state.id, target, title)
        typer.secho(f"attached to {state.id} ({state.title})", fg=typer.colors.GREEN)
        _emit_artifact_refs(updated.artifact_refs)


def artifacts_list(*, workspace: str | None = _TICKET_WORKSPACE_OPTION) -> None:
    """List the artifacts attached to a workspace."""
    with clean_exit():
        _manager, state = reach_workspace(workspace)
        typer.secho(f"{state.id}  {state.title}", fg=typer.colors.GREEN, bold=True)
        _emit_artifact_refs(state.artifact_refs)


def artifacts_detach(
    ref: str = typer.Argument(
        ..., help="The artifact id, or the URL or path it was attached with."
    ),
    *,
    workspace: str | None = _TICKET_WORKSPACE_OPTION,
) -> None:
    """Detach an artifact from a workspace. Idempotent.

    \b
      grove artifacts detach docs/plan.md
      grove artifacts detach 3f9a1c0b7d2e
    """
    with clean_exit():
        manager, state = reach_workspace(workspace)
        # Same caller-relative rule as attach. An id or a URL is not a path on
        # disk, so only a ref that names an existing file is absolutized.
        local = not isinstance(manager, NodeWorkspaces)
        if local and "://" not in ref and Path(ref).expanduser().exists():
            ref = str(Path(ref).expanduser().absolute())
        updated = manager.detach_artifact(state.id, ref)
        typer.secho(f"detached from {state.id}", fg=typer.colors.GREEN)
        _emit_artifact_refs(updated.artifact_refs)


artifacts_app.command("attach")(artifacts_attach)
artifacts_app.command("list")(artifacts_list)
artifacts_app.command("detach")(artifacts_detach)


def _handover_key(manager: WorkspaceManager, ref: str) -> HandoverKey:
    """Resolve human-typed text to the durable key both this CLI and the poll use."""
    selector = manager.ticket_providers.resolve_link(ref)
    return PickupEngine.key_for(manager, selector.provider, selector.id)


def tickets_handover(
    ref: str = _TICKET_REF_ARGUMENT,
) -> None:
    """Hand an issue to the fleet: assign Grove's account and start a workspace on it.

    The explicit form of what assigning the bot on the tracker does implicitly.
    Records the same durable handover marker the poll uses, so the poll will not
    start a second workspace for this ticket afterwards.

    \b
      grove tickets handover 42
      grove tickets handover https://github.com/acme/api/issues/42
    """
    with clean_exit():
        manager = build()
        key = _handover_key(manager, ref)
        state = PickupEngine().hand_over(manager, key=key, source="command", now=datetime.now(UTC))
        typer.secho(f"handed {key.wire} to {state.id} ({state.title})", fg=typer.colors.GREEN)


def tickets_owned() -> None:
    """List every ticket Grove has been handed, and whether work is still live.

    Host-wide, not repo-scoped: the handover log is one file for the machine,
    and "what is my fleet holding" is a question asked from anywhere.

    \b
      grove tickets owned
    """
    with clean_exit():
        live = {s.id for s in JsonWorkspaceStore().load_all()}
        rows = PickupEngine().owned()
        if not rows:
            typer.echo("  (Grove has not been handed any tickets)")
            return
        for key, workspace_id, claimed_at in rows:
            if workspace_id is None:
                where = "no workspace started"
            elif workspace_id in live:
                where = f"workspace {workspace_id}"
            else:
                where = f"workspace {workspace_id} (gone)"
            typer.echo(f"  {key.wire}  {where}  since {claimed_at:%Y-%m-%d %H:%M}")


def tickets_handback(
    ref: str = _TICKET_REF_ARGUMENT,
) -> None:
    """Give a ticket back: unassign Grove's account, leaving any workspace alone.

    The handover marker is kept deliberately, so the poll does not immediately
    take the ticket back. Stopping the work is ``grove kill``'s job — a hand-back
    that killed a running agent would destroy uncommitted work to change a field
    on a tracker.

    \b
      grove tickets handback 42
    """
    with clean_exit():
        manager = build()
        key = _handover_key(manager, ref)
        PickupEngine().hand_back(manager, key=key, now=datetime.now(UTC))
        typer.secho(f"handed {key.wire} back", fg=typer.colors.GREEN)


tickets_app.command("attach")(tickets_attach)
tickets_app.command("list")(tickets_list)
tickets_app.command("detach")(tickets_detach)
tickets_app.command("handover")(tickets_handover)
tickets_app.command("owned")(tickets_owned)
tickets_app.command("handback")(tickets_handback)


def register(app: typer.Typer) -> None:
    """Graft the flat workspace verbs onto the top-level app.

    Flat (not a ``workspace`` subgroup) to match ``grove ls`` / ``grove
    version``; called once from ``cli.py`` alongside the ``add_typer`` mounts.
    The set mirrors the TUI keybindings and the MCP tool surface so a human at
    a shell, an agent over MCP, and the TUI all drive the same lifecycle.
    ``tickets`` is the one grafted subgroup (see the module docstring for why).
    """
    app.command("create")(create_workspace)
    app.command("message")(message_workspace)
    app.command("pause")(pause_workspace)
    app.command("resume")(resume_workspace)
    app.command("respawn")(respawn_workspace)
    app.command("fork")(fork_workspace)
    app.command("kill")(kill_workspace)
    app.command("attach")(attach_workspace)
    app.command("show")(show_workspace)
    app.command("edit")(edit_workspace)
    app.command("phase")(phase_workspace)
    app.command("fleet")(fleet_status)
    app.add_typer(tickets_app, name="tickets")
    app.add_typer(artifacts_app, name="artifacts")


__all__ = [
    "BranchFlags",
    "WorkspaceInspection",
    "own_workspace_ref",
    "register",
    "resolve_or_infer_workspace",
    "resolve_workspace",
]
