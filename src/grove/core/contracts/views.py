"""Pydantic mirrors of engine dataclasses — the wire shape.

These types are the daemon's response models. The engine continues to
use the underlying dataclasses (``WorkspaceState`` etc.) for in-process
state; ``Views`` exist purely so anything crossing a client/server
boundary is Pydantic-validated and JSON-Schema-documented, per the
``CLAUDE.md`` boundary rule.

Each ``View`` is field-for-field with its source dataclass, minus
internal-only fields explicitly excluded (e.g. ``init_log_path``,
``init_env``). Add ``from_*`` classmethods only — no inverse direction;
the engine never accepts a View.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from grove.core.config import BranchMode, GroveConfig, LaunchSource
from grove.core.container_runtime import ContainerRuntimeState
from grove.core.contracts.artifacts import ArtifactRef
from grove.core.contracts.diagrams import DiagramSessionView
from grove.core.contracts.mailboxes import HumanMailboxAddress
from grove.core.contracts.tickets import TicketRef
from grove.core.tmux import AttachInstruction, ContainerAttach, HostAttach
from grove.core.workspace import (
    BranchProvenance,
    CommitScope,
    CommitSummary,
    DiffUnavailable,
    InitStatus,
    Placement,
    ProvisionProgress,
    ProvisionStatus,
    Runtime,
    WorkspaceDiff,
    WorkspacePeek,
    WorkspaceState,
    WorkspaceStatus,
)

if TYPE_CHECKING:
    # Imported for annotation only. ``Project`` lives in ``grove.core.registry``,
    # which pulls in the manager and the store; a runtime import here would drag
    # both into every contracts import. ``from_project`` duck-types instead.
    from grove.core.registry import Project


class WorkspacePanelView(BaseModel):
    """One panel currently resolvable for an authenticated workspace response.

    The response carries only the browser-facing proxy URL — never the service,
    compose project, container id, or internal address it resolved through. The
    omitted configuration is an ownership-sensitive implementation detail, while
    this small view is exactly what a tab strip needs to render an iframe.
    """

    model_config = ConfigDict(frozen=True)

    name: str
    title: str
    url: str


class WorkspaceStateView(BaseModel):
    """Wire mirror of ``grove.core.workspace.WorkspaceState``."""

    model_config = ConfigDict(frozen=True)

    id: str
    title: str
    repo_root: str
    branch: str
    base_branch: str
    # The commit this workspace started from — the anchor every "since created"
    # read measures against. Null for a record created before Grove recorded it
    # (and for a repo that had no commits at all): null means *unknown*, never
    # "the workspace has done nothing", so a client renders it as absent rather
    # than as a zero baseline. Defaulted, so an older client decodes unchanged.
    base_commit: str | None = None
    worktree_path: str
    # The worktree the changes are read from when the agent moved its work out
    # of `worktree_path`; null means `worktree_path` itself. Defaulted, so an
    # older client decodes unchanged.
    work_path: str | None = None
    tmux_session: str
    agent_name: str
    status: WorkspaceStatus
    created_at: datetime
    updated_at: datetime
    paused_at: datetime | None = None
    frozen_at: datetime | None = None
    thawed_at: datetime | None = None
    # Set while a frozen remote workspace is released to a snapshot; `frozen_at`
    # stays set beside it, so a reader without this field still sees "frozen".
    hibernated_at: datetime | None = None
    # Optional on the wire, like every field added after the view shipped, so a
    # client building a view by hand need not name it; the daemon always sends it.
    created_by: str | None = None
    # The creator's mailbox, for ``grove mailbox send --to owner`` and the web
    # inbox. Derived from the creator's identity key, so it names no email.
    owner_id: str | None = None
    error_detail: str | None = None
    description: str | None = None
    init_status: InitStatus | None = None
    init_duration_ms: int | None = None
    branch_provenance: BranchProvenance = BranchProvenance.GROVE_CREATED
    placement: Placement = Placement.WORKTREE
    ticket_refs: list[TicketRef] = []
    # `default_factory`, not `= []`: an emitted `default` makes the generated
    # TypeScript field required (see contracts/CLAUDE.md).
    artifact_refs: list[ArtifactRef] = Field(default_factory=list)
    # Ids of the artifacts pinned to the top of the list, in no order of their own.
    artifact_pins: list[str] = Field(default_factory=list)
    # Runtime facts. Every one carries a default that means "an ordinary
    # host workspace", so a client built against the older schema decodes a
    # newer payload unchanged — the same defaulting discipline `placement` used.
    runtime: Runtime = Runtime.HOST
    runtime_fallback_reason: str | None = None
    remote_runtime: str | None = None
    """The ``runtimes.<name>`` block a remote workspace runs on; ``None`` for any other."""
    project_subpath: str = ""
    """Where the agent starts, relative to the worktree root; ``""`` is the root."""
    provision_status: ProvisionStatus | None = None
    provision_duration_ms: int | None = None
    # When the in-flight provision started. Every client renders "building for
    # 2m10s" from this plus its own clock rather than from a server-computed
    # elapsed, which would be stale the instant it left the daemon — the same
    # reason `created_at` crosses raw. `provision_duration_ms` is its finished
    # twin: exactly one of the two is meaningful at a time.
    provision_started_at: datetime | None = None
    container: ContainerRuntimeState | None = None
    # Whether this workspace runs Grove's packaged default container config —
    # what every surface renders the "default container" NOTICE from. Distinct
    # from `runtime_fallback_reason`, which is a degradation: a repo with no
    # devcontainer.json still got the isolation it asked for.
    runtime_default_config: bool = False
    # Derived from `container.tmux_command` (see `WorkspaceState.runtime_no_tmux`)
    # — no field of this name is ever persisted. True iff this is a container
    # workspace whose image ships no in-container tmux, so the agent runs bare
    # and dies with the client that launched it.
    runtime_no_tmux: bool = False
    # Grove owns the agent session on its native protocol (interrupt, model
    # switch and answers go to the provider's control channel, never a pane).
    # Defaults False so a pre-native client decodes an older payload unchanged.
    native: bool = False
    telemetry_session_id: str = ""
    """The id every trace this workspace produces is keyed by — the Langfuse
    SESSION that reassembles Grove's replay and the harness's own spans into
    one run (:attr:`WorkspaceState.telemetry_session_id`).

    On the wire because it is the ONE value a browser needs to build a link
    into the operator's Langfuse and cannot derive: it is the harness's own
    session id where the harness has one and the tmux session where it does
    not (codex mints nothing), and only the engine knows which. Empty string
    for a pre-field payload, never a fabricated id."""
    # The public share link's capability token, or None when the workspace is
    # private (the default). It rides THIS view — an authenticated-only shape —
    # rather than a route of its own, because the only client that needs it is
    # the one already holding the workspace it belongs to, and the surface that
    # renders the link is the Controls tab on that same payload.
    #
    # It is deliberately NOT on any public view: the unauthenticated shapes in
    # `contracts/public.py` are a hand-written allowlist and this field is not
    # in it, so a shared page can never echo its own token back nor learn
    # another's. Defaults to None so an older client decodes unchanged.
    share_token: str | None = None
    # Which transcript the share link shows, recorded when the link was issued.
    # None means the link is not pinned (it was issued before pinning existed,
    # or the workspace is private) and the public reader follows the workspace's
    # own primary session instead.
    #
    # Unlike `share_token` this is NOT a credential and carries no host detail,
    # so it also crosses to the public reader — as `session_id` plus
    # `session_pinned` on `PublicWorkspaceView`. It rides here so the sharing
    # surface can show WHAT it is publishing, not merely that it is publishing:
    # a link whose pinned session has drifted from the workspace's current one
    # is the state a user needs to see in order to decide whether to re-pin.
    share_session_id: str | None = None
    # Resolved at the daemon edge instead of from the stored state: containment
    # relies on live Docker membership, so a persisted list would turn a stopped
    # service into a stale promise. Empty means no configured panel is available.
    panels: list[WorkspacePanelView] = []
    diagram: DiagramSessionView | None = None

    @classmethod
    def from_state(cls, s: WorkspaceState) -> WorkspaceStateView:
        return cls(
            id=s.id,
            title=s.title,
            repo_root=s.repo_root,
            branch=s.branch,
            base_branch=s.base_branch,
            base_commit=s.base_commit,
            worktree_path=s.worktree_path,
            work_path=s.work_path,
            tmux_session=s.tmux_session,
            agent_name=s.agent_name,
            status=s.status,
            created_at=s.created_at,
            updated_at=s.updated_at,
            paused_at=s.paused_at,
            frozen_at=s.frozen_at,
            thawed_at=s.thawed_at,
            hibernated_at=s.hibernated_at,
            created_by=s.created_by,
            owner_id=HumanMailboxAddress.of(s.created_issuer, s.created_by).user_id,
            error_detail=s.error_detail,
            description=s.description,
            init_status=s.init_status,
            init_duration_ms=s.init_duration_ms,
            branch_provenance=s.branch_provenance,
            telemetry_session_id=s.telemetry_session_id,
            placement=s.placement,
            runtime=s.runtime,
            runtime_fallback_reason=s.runtime_fallback_reason,
            remote_runtime=s.remote.runtime if s.remote is not None else None,
            project_subpath=s.project_subpath,
            runtime_default_config=s.runtime_default_config,
            runtime_no_tmux=s.runtime_no_tmux,
            native=s.native,
            provision_status=s.provision_status,
            provision_duration_ms=s.provision_duration_ms,
            provision_started_at=s.provision_started_at,
            # Frozen model — safe to share with the record rather than copy.
            container=s.container,
            share_token=s.share_token,
            share_session_id=s.share_session_id,
            diagram=s.diagram,
            # TicketRef is frozen/immutable; the list is copied so the view can
            # never alias and mutate the engine record's refs.
            ticket_refs=list(s.ticket_refs),
            artifact_refs=list(s.artifact_refs),
            artifact_pins=list(s.artifact_pins),
        )


class CommitSummaryView(BaseModel):
    """Wire mirror of ``grove.core.workspace.CommitSummary``.

    ``scope`` describes the RANGE the list came from, not the commit, so every
    row of one response carries the same value — a bare-array response has
    nowhere else to put a property of the whole answer, and an envelope would be
    a breaking shape change for both shipped consumers. Defaults to ``None`` so
    a client that has not been taught the field decodes unchanged, and so that
    a list which asked no anchoring question makes no claim.
    """

    model_config = ConfigDict(frozen=True)

    sha: str
    subject: str
    committed_at: datetime
    scope: CommitScope | None = None

    @classmethod
    def from_summary(cls, c: CommitSummary) -> CommitSummaryView:
        return cls(sha=c.sha, subject=c.subject, committed_at=c.committed_at, scope=c.scope)


class WorkspacePeekView(BaseModel):
    """Wire mirror of ``grove.core.workspace.WorkspacePeek``."""

    model_config = ConfigDict(frozen=True)

    state: WorkspaceStateView
    base_ahead: int
    base_behind: int
    diff_added: int
    diff_removed: int
    dirty_files: int
    recent_commits: list[CommitSummaryView]
    agent_snapshot: str | None
    snapshot_taken_at: datetime | None

    @classmethod
    def from_peek(cls, p: WorkspacePeek) -> WorkspacePeekView:
        return cls(
            state=WorkspaceStateView.from_state(p.state),
            base_ahead=p.base_ahead,
            base_behind=p.base_behind,
            diff_added=p.diff_added,
            diff_removed=p.diff_removed,
            dirty_files=p.dirty_files,
            recent_commits=[CommitSummaryView.from_summary(c) for c in p.recent_commits],
            agent_snapshot=p.agent_snapshot,
            snapshot_taken_at=p.snapshot_taken_at,
        )


class WorkspacePaneView(BaseModel):
    """One-shot ANSI snapshot of a workspace's agent tmux pane.

    The focused-pane source for the dashboard's "one live focus": a client polls
    this for the single expanded card (status-gated to WORKING) rather than
    mounting N live terminals. ``ansi`` is ``tmux capture-pane -e`` output (SGR
    only — safe to render as colored text or to strip); ``None`` when the session
    isn't live or has no pane. Best-effort like peek — the route never raises.
    """

    model_config = ConfigDict(frozen=True)

    workspace_id: str
    ansi: str | None
    taken_at: datetime | None

    @classmethod
    def from_capture(
        cls, workspace_id: str, snapshot: str | None, taken_at: datetime | None
    ) -> WorkspacePaneView:
        return cls(workspace_id=workspace_id, ansi=snapshot, taken_at=taken_at)


class ProvisionProgressView(BaseModel):
    """Wire mirror of ``grove.core.workspace.ProvisionProgress``.

    The fetch-on-demand half of the provisioning axis. ``WorkspaceStateView``
    already streams *whether* a workspace is provisioning and since when; this
    answers *is it still moving*, which only the provisioner's own log can say.
    It is a separate route rather than a field on the state view because
    reading it costs a file read per workspace, and the activity poll walks
    every workspace on the host ~every 2 s.

    ``provision_log_path`` is deliberately absent: it is a host path, the
    ``init_log_path`` precedent. A client that wants the log reads ``lines``.
    """

    model_config = ConfigDict(frozen=True)

    elapsed_ms: int | None
    headline: str
    lines: list[str]

    @classmethod
    def from_progress(cls, p: ProvisionProgress) -> ProvisionProgressView:
        return cls(elapsed_ms=p.elapsed_ms, headline=p.headline, lines=list(p.lines))


class WorkspaceDiffView(BaseModel):
    """Wire mirror of ``grove.core.workspace.WorkspaceDiff`` — a RAW unified patch.

    ``patch`` crosses exactly as ``git diff`` emitted it and is deliberately
    NOT parsed into files and hunks: the clients already vendor a diff renderer
    that reads the format, so a structured schema here would be a second model
    of it maintained on both sides of the wire forever, and every fix would
    need shipping twice. Binary files therefore arrive as git's own
    ``Binary files … differ`` line rather than being filtered out.

    **``available: false`` is not "no changes".** It means git could not answer
    at all — no repo, a paused workspace whose worktree is gone — and the UI
    owes the reader helper text there where an empty patch is an empty state.
    Conflating them sends someone hunting for changes that were never there.
    """

    model_config = ConfigDict(frozen=True)

    patch: str
    files: int
    """How many files the RETURNED patch contains — not how many changed, when
    ``truncated``. The two agree whenever nothing was withheld."""

    truncated: bool
    """The cap cut the patch, always at a whole-file boundary so what arrives
    is still valid. Fetch one file at a time with ``?path=`` rather than
    expecting a bigger body."""

    available: bool = True
    reason: DiffUnavailable | None = None
    """Set if and only if ``available`` is false."""

    @classmethod
    def from_diff(cls, d: WorkspaceDiff) -> WorkspaceDiffView:
        return cls(
            patch=d.patch,
            files=d.files,
            truncated=d.truncated,
            available=d.available,
            reason=d.reason,
        )


class HostAttachView(BaseModel):
    """Wire mirror of ``grove.core.tmux.HostAttach``."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["host"] = "host"
    tmux_session: str
    inside_outer_tmux: bool
    read_only: bool = False
    """A native workspace: the pane is Grove's worker printing protocol frames,
    so the attach is a viewer (``-r``) and keystrokes never reach it. Defaults
    ``False`` so an older daemon's payload decodes as the writable attach it is."""
    tmux_socket: str = ""
    """The workspace's own tmux server (``tmux -L <socket>``); empty is the shared
    default. Defaults empty so an older daemon's payload decodes unchanged."""

    def attach_argv(self) -> list[str]:
        """The argv a FRESH pty runs to attach (the daemon's xterm.js bridge).

        Always a plain ``attach``: ``inside_outer_tmux`` describes the DAEMON
        host's own environment, which says nothing about a pty this process is
        about to fork. The variant still carries the flag because a wire client
        that hands the user a command to paste needs to warn them (MCP does).
        """
        return HostAttach(
            tmux_session=self.tmux_session,
            inside_outer_tmux=False,
            read_only=self.read_only,
            tmux_socket=self.tmux_socket,
        ).attach_argv()

    @classmethod
    def from_instruction(cls, a: HostAttach) -> HostAttachView:
        return cls(
            tmux_session=a.tmux_session,
            inside_outer_tmux=a.inside_outer_tmux,
            read_only=a.read_only,
            tmux_socket=a.tmux_socket,
        )


class ContainerAttachView(BaseModel):
    """Wire mirror of ``grove.core.tmux.ContainerAttach``."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["container"] = "container"
    argv: tuple[str, ...]
    read_only: bool = False
    """The argv already attaches as a viewer; see :attr:`HostAttachView.read_only`."""

    def attach_argv(self) -> list[str]:
        """The argv a fresh pty runs — already complete; see :class:`ContainerAttach`."""
        return list(self.argv)

    @classmethod
    def from_instruction(cls, a: ContainerAttach) -> ContainerAttachView:
        return cls(argv=a.argv, read_only=a.read_only)


#: Wire-level discriminated union mirroring ``grove.core.tmux.AttachInstruction``.
#: Clients dispatch on ``kind``; both variants answer ``attach_argv()``, so a
#: client that only wants a terminal never has to branch at all.
type AttachInstructionView = Annotated[
    HostAttachView | ContainerAttachView, Field(discriminator="kind")
]

#: Decodes a wire payload into the union. A ``type`` alias has no
#: ``model_validate``, and a client still has to get from JSON to a variant.
ATTACH_INSTRUCTION_ADAPTER: TypeAdapter[AttachInstructionView] = TypeAdapter(AttachInstructionView)


def attach_instruction_view(instruction: AttachInstruction) -> AttachInstructionView:
    """The wire mirror of *instruction*.

    A module-level function rather than a ``from_instruction`` classmethod
    because the dispatch is between two closed unions: neither variant owns the
    choice, and a union alias has no class body to hang it on. The per-variant
    field mapping still lives on the variants, where it can't drift.
    """
    if isinstance(instruction, HostAttach):
        return HostAttachView.from_instruction(instruction)
    return ContainerAttachView.from_instruction(instruction)


class ProjectView(BaseModel):
    """Wire mirror of ``grove.core.registry.Project`` — one listable project.

    The answer to "which repos can I work in", which a remote client cannot
    derive on its own: the engine unions store-derived roots with the
    config-declared ``projects`` list, so a freshly added or fully drained
    repo still appears.

    ``repo_root`` is the value every repo-scoped call wants (``/agents``,
    ``/branches``, ``create``). ``cwd`` differs from it only for a nested
    project, where several projects share one repo root and differ only in
    where the agent session starts. Field names match ``ProjectGroupView``
    so the two read as the same concept on the wire.
    """

    model_config = ConfigDict(frozen=True)

    repo_root: str
    repo_name: str
    cwd: str

    @classmethod
    def from_project(cls, p: Project) -> ProjectView:
        return cls(
            repo_root=str(p.repo_root),
            # Display name only. Derived here rather than stored so it cannot
            # drift from the path, matching how ProjectGroupView names a repo.
            repo_name=p.repo_root.name,
            cwd=str(p.cwd),
        )


class AgentCwdView(BaseModel):
    """One labelled working directory a create surface may offer.

    ``path`` is repo-relative and is what a client SENDS (as
    ``CreateWorkspaceRequest.project_cwd``); ``label`` is only ever displayed.
    Keeping the label off the wire is what lets a project rename one without
    invalidating any workspace already created from it.
    """

    model_config = ConfigDict(frozen=True)

    label: str
    path: str


class RuntimeTargetView(BaseModel):
    """One place a create may run: a daemon, and the remote runtimes it configures.

    ``node`` is ``None`` for the daemon answering; on a federation hub every
    reachable node follows by name. A client sends ``node`` as
    ``CreateWorkspaceRequest.node`` and one of ``runtimes`` as its
    ``remote_runtime`` with ``runtime: "remote"``.
    """

    model_config = ConfigDict(frozen=True)

    node: str | None
    runtimes: tuple[str, ...] = ()


class LaunchProblemView(BaseModel):
    """One reason a create would be refused, named by the request field that owns it."""

    model_config = ConfigDict(frozen=True)

    field: str
    error: str
    message: str


class LaunchAdjustmentView(BaseModel):
    """One answer the engine changed so the draft can run, and why, in one sentence.

    ``value`` is the answer taken, in the request's own vocabulary (a roster
    name for ``agent_name``, a branch-plan kind for ``branch_plan``, a runtime
    for ``runtime``). A form shows ``reason`` as-is and never re-derives it.
    """

    model_config = ConfigDict(frozen=True)

    field: str
    value: str
    reason: str


class WorkspaceDefaultsView(BaseModel):
    """What an untouched create will launch, for a new-workspace form to pre-select.

    Resolved by the engine's own ``LaunchResolver`` against an empty request, so
    it is exactly what a create that omits every launch field gets. ``sources``
    says where each answer came from, keyed by ``CreateWorkspaceRequest`` field
    name: ``project`` or ``user`` for a saved default, ``config`` for another
    configured source, ``builtin`` for Grove's own starting answer.
    """

    model_config = ConfigDict(frozen=True)

    agent: str | None
    """The agent an untouched create launches; ``None`` only with no agents configured."""
    runtime: Literal["host", "container"]
    brief: bool
    model: str | None
    """The model forwarded to ``agent``; ``None`` leaves the tool's own default."""
    branch_mode: BranchMode
    """``root`` (current checkout) unless a saved default says otherwise."""
    base_ref: str | None
    skip_init: bool
    agent_cwds: tuple[AgentCwdView, ...] = ()
    """The repo's labelled agent working directories, in declaration order.

    Read-only enrichment: it comes from ``agent_cwds``, a section a project
    commits, NOT from the ``defaults`` object ``PUT /defaults`` replaces — so
    this field rides the GET and is simply absent from the write shape. That
    asymmetry is deliberate. ``defaults`` can be saved at USER scope and
    applies to every project on the machine, where a repo-relative path like
    ``webapp`` means nothing.
    """
    agent_cwd: str | None = None
    """The relative path an untouched create will actually use, or ``None`` for
    the worktree root — so a form can pre-select the right row rather than
    guessing which entry is the default."""
    targets: tuple[RuntimeTargetView, ...] = ()
    """Where a create may run: this daemon first, then each reachable node on a
    hub. Read-only enrichment like ``agent_cwds``, and never a saved default:
    ``runtime`` above stays host or container."""
    sources: dict[str, LaunchSource] = Field(default_factory=dict)
    """Where each answer above came from, by request field name
    (``agent_name``, ``runtime``, ``branch_plan``, ``model``, ``brief``,
    ``skip_init``, ``project_cwd``)."""
    problems: tuple[LaunchProblemView, ...] = ()
    """Why an untouched create would be refused, e.g. a saved branch mode that
    needs a branch name. Empty when it would pass validation."""

    @classmethod
    def from_config(cls, cfg: GroveConfig) -> WorkspaceDefaultsView:
        """Resolve create-form answers from one repo's fully merged config.

        Every resolution here is the ENGINE's own (``LaunchResolver``), never a
        second copy: this view's whole promise is that it shows what an
        untouched create will do, and it can only keep that promise by asking
        the same code the create asks. It answered `runtime` from its own copy
        of the rule once, and drifted from it the day `defaults.runtime` landed
        in the config and not in the resolver.
        """
        # Deferred: the resolver imports the request contract, which sits
        # beside this module in `contracts`.
        from grove.core.contracts.requests import CreateWorkspaceRequest  # noqa: PLC0415
        from grove.core.launch_resolution import LaunchResolver  # noqa: PLC0415

        launch = LaunchResolver.resolve(cfg, CreateWorkspaceRequest())
        plan = launch.branch_plan
        if plan is None:
            branch_mode: BranchMode = cfg.defaults.branch_mode or "root"
        else:
            branch_mode = "root" if plan.kind == "root" else "auto"
        return cls(
            agent=launch.agent.name if launch.agent is not None else None,
            runtime="container" if launch.runtime.value == "container" else "host",
            brief=launch.brief,
            model=launch.model,
            branch_mode=branch_mode,
            base_ref=cfg.defaults.base_ref,
            skip_init=launch.skip_init,
            agent_cwds=tuple(
                AgentCwdView(label=label, path=path)
                for label, path in cfg.agent_cwds.entries.items()
            ),
            agent_cwd=cfg.agent_cwds.default_path(),
            targets=(RuntimeTargetView(node=None, runtimes=cfg.resident_runtimes),),
            sources=dict(launch.sources),
            problems=tuple(
                LaunchProblemView(field=p.field, error=p.error, message=p.message)
                for p in launch.problems
            ),
        )


class WorkspaceDefaultsSaveView(BaseModel):
    """Where a complete workspace-defaults replacement landed.

    ``shadowed`` names submitted fields whose user-layer defaults still outrank
    a project-targeted write.
    """

    model_config = ConfigDict(frozen=True)

    path: str
    shadowed: tuple[str, ...]


class HealthView(BaseModel):
    """Public liveness probe — unauthenticated, no host identity.

    Returned by ``GET /healthz``. Two fields only:

    - ``status``: literal ``"ok"`` while the process answers requests.
      Reserved as a literal so future degraded states (e.g. ``"draining"``)
      can be added without breaking the discriminator on clients.
    - ``version``: ``grove.__version__``. Public-safe — already advertised
      in ``/openapi.json``'s ``info.version``.

    Deliberately omits hostname, username, started_at, uptime — those
    identify *who* runs the daemon and live behind auth in
    :class:`WhoamiView`.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["ok"] = "ok"
    version: str


class WhoamiView(BaseModel):
    """Authenticated daemon identity + uptime.

    Returned by ``GET /whoami``. Distinct from
    ``GET /auth/sessions/me`` (which describes the *calling session*) —
    this one answers "who is the daemon, on what host, since when."

    All fields are populated server-side from stdlib (``socket``,
    ``getpass``, ``platform``) and the lifespan-captured ``started_at``;
    the view itself is pure data with no engine coupling.

    ``latest_version`` / ``update_available`` carry the daemon-side release-skew
    check: the latest GitHub release tag (bare, e.g. ``0.2.0``) and whether
    it exceeds the installed ``version``. ``latest_version`` is ``None`` and
    ``update_available`` ``False`` until a successful check (offline / first
    call / error). Exposing it here lets the webapp render a "newer release"
    footer hint WITHOUT polling GitHub from the browser — one daemon-side check,
    cached for hours (see :mod:`grove.core.release`).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: str
    started_at: datetime
    uptime_seconds: int
    host: str
    user: str
    platform: str
    python_version: str
    latest_version: str | None = None
    update_available: bool = False
    # `default_factory`, not `default=False`: a `default` key makes the generated
    # TypeScript property REQUIRED, which breaks every client fixture literal.
    restart_required: bool = Field(default_factory=lambda: False)
    """The package's code on disk is newer than the code this daemon imported.

    Set after a pull into an editable install, or a reinstall, when nobody has
    restarted the daemon. The daemon then runs the code it booted with while
    every fresh CLI call runs the new code, and the two can disagree without
    either raising. Detected by source mtime (:class:`grove.core.loaded_source.LoadedSource`).
    ``False`` also covers "could not tell", because only a positive answer
    should prompt someone to restart."""
    langfuse_host: str | None = None
    """The configured Langfuse UI host (e.g. ``https://cloud.langfuse.com``),
    present only when ``telemetry.enabled`` AND the whole host/public/secret
    trio resolves — the identical test ``grove doctor`` and the launch
    boundary both use (:meth:`TelemetryConfig.derive_env` +
    :meth:`TelemetryConfig.unresolved`), so a browser button built from this
    field can never point at a host with no matching credentials. ``None``
    covers "telemetry off" and "credentials incomplete" alike; a client has no
    use for distinguishing them, since both mean render no button."""
    langfuse_project_id: str | None = None
    """The project the configured Langfuse credentials belong to, resolved from
    Langfuse's own API (a key pair names exactly one project and the config
    never does).

    Present only alongside ``langfuse_host``, because a deep link needs both:
    `{host}/project/{id}/sessions/{session}`. ``None`` when telemetry is off,
    the credentials are partial, or Langfuse could not be reached — all of
    which mean the same thing to a client, which is to link no further than
    the host it already has."""
    positive_feedback_reasons: list[str] = Field(default_factory=list)
    """The reasons a thumbs-UP may name (``telemetry.positive_feedback_reasons``).
    Empty under the same gate as ``feedback_reasons``."""
    feedback_reasons: list[str] = Field(default_factory=list)
    """The reasons a thumbs-down may name (``telemetry.feedback_reasons``), and
    the gate on rating at all: empty whenever ``langfuse_host`` is ``None``,
    because a rating with nowhere to land is a button that lies. The daemon
    refuses any reason not listed here, so the rubric in Langfuse stays the
    one the config names."""
    speech: bool = Field(default_factory=lambda: False)
    """A speech provider key is configured, so ``/speech/*`` can answer. Clients
    show the dictation microphone and the read-aloud speaker only when true."""
    federation: str = Field(default_factory=lambda: "disabled")
    """This daemon's federation state: ``disabled``, ``disabled (<reason>)`` when
    an enabled block failed validation and was switched off, or the role it runs
    as (``hub`` / ``node``)."""


__all__ = [
    "ATTACH_INSTRUCTION_ADAPTER",
    "AttachInstructionView",
    "CommitSummaryView",
    "ContainerAttachView",
    "HealthView",
    "HostAttachView",
    "LaunchProblemView",
    "ProjectView",
    "ProvisionProgressView",
    "WhoamiView",
    "WorkspaceDefaultsSaveView",
    "WorkspaceDefaultsView",
    "WorkspacePaneView",
    "WorkspacePeekView",
    "WorkspaceStateView",
    "attach_instruction_view",
]
