"""WorkspaceManager — the only orchestrating class in grove.core.

A manager is bound to a single repo_root + GroveConfig. It composes the
side-effecting modules (git, tmux, store) into the lifecycle operations:
create, pause, resume, kill, attach, list. Subscribers (the TUI) are
notified via plain callbacks; no event bus, no asyncio queue.

Side effects are concentrated in `git.py` and `tmux.py`; this module
sequences them and persists state. Errors are caught at orchestration
boundaries, recorded onto the state record, emitted as `error` events,
then re-raised as GroveError so callers can render a toast.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import json
import os
import re
import secrets
import shlex
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from dataclasses import replace as _dc_replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from loguru import logger

from grove.core import channel, native, paths, permission, tmux
from grove.core.agents import (
    PLAN_APPROVAL_FIRST_ROW,
    AgentAdapter,
    AgentQuestion,
    AnswerSelection,
    FinalResult,
    QueuedMessage,
    SessionControl,
    SessionControls,
    TodoList,
    all_adapters,
    get_adapter,
    resolve_models,
)
from grove.core.agents.base import SeedableAdapter, TitledAdapter
from grove.core.agents.hook import DEFAULT_DAEMON_LOOPBACK_URL, ClaudeHook, PendingQuestion
from grove.core.agents.model import SessionSeed, label_queue
from grove.core.agents.registry import CONTEXT_VARIANT_SUFFIX
from grove.core.agents.transcript_scope import config_dir_scope
from grove.core.artifacts import ArtifactContent, ArtifactFiles
from grove.core.attachments import Attachment, AttachmentStore
from grove.core.auth import LOCAL_SUBJECT
from grove.core.config import (
    MACRO_PREFIX,
    AgentKind,
    AgentSpec,
    GroveConfig,
    TriggerRule,
    load_config,
)
from grove.core.container_agent import ContainerAgent, ContainerAgentEntry
from grove.core.container_decor import DecorPayload, DecorPlan
from grove.core.container_policy import AgentSharePlan
from grove.core.container_tmux import ContainerPaneLiveness, ContainerTmux, PaneReading
from grove.core.contracts.artifacts import ArtifactRef, ArtifactView
from grove.core.contracts.attachments import AttachmentView
from grove.core.contracts.branch_info import BranchInfo
from grove.core.contracts.branch_plan import AutoBranch, BranchMode, ResolvedBranch
from grove.core.contracts.diagrams import (
    DiagramDocumentView,
    DiagramOpenRequest,
    DiagramPreviewUploadRequest,
    DiagramPreviewView,
    DiagramSessionView,
    DiagramStopRequest,
    DiagramUpdateRequest,
)
from grove.core.contracts.questions import QuestionAnswerRequest
from grove.core.contracts.requests import CreateWorkspaceRequest
from grove.core.contracts.tickets import TicketRef, TicketSelector
from grove.core.devcontainer import DevcontainerCli
from grove.core.diagrams import DiagramFiles, DiagramPreview, DiagramPreviewFiles
from grove.core.env_source import EnvSource
from grove.core.errors import (
    AgentSessionNotFound,
    ArtifactUnavailable,
    AttachmentMissing,
    BranchAlreadyCheckedOut,
    BranchConflict,
    BranchNotFound,
    CapabilityUnavailable,
    ConfigError,
    ContainerError,
    DiagramConflict,
    DiagramUnavailable,
    EffortNotSupported,
    EnvSourceError,
    GitError,
    GroveError,
    InvalidLaunch,
    MacroNotFound,
    MewboError,
    PaneNotFound,
    QuestionAnswerInvalid,
    QuestionNotPending,
    ResumeNotSupported,
    SessionSeedError,
    SteeringUnsupported,
    TicketNotAttached,
    WorkspaceNotFound,
    WorkspaceStateError,
)
from grove.core.git import GitRepo
from grove.core.instructions import GroveInstruction
from grove.core.launch import (
    AgentExit,
    DevcontainerLaunchBackend,
    LaunchBackend,
    LaunchSpec,
    TmuxLaunchBackend,
)
from grove.core.launch_resolution import (
    LaunchAdjustment,
    LaunchProblem,
    LaunchResolution,
    LaunchResolver,
)
from grove.core.lifecycle_stages import Stages
from grove.core.mewbo import MewboClient
from grove.core.native_owners import WorktreeRead
from grove.core.otel_resource import compose_resource_attributes
from grove.core.phase import PhaseFile, PhaseReport, TaskPhase
from grove.core.preflight import HostPreflight
from grove.core.process import reap_cwd_holders
from grove.core.runtime import ContainerProvisioner, RuntimeDecision, RuntimeResolver
from grove.core.runtimes import PUSH_TOKEN_ENV, RuntimeState, WorkspaceSpec
from grove.core.store import JsonWorkspaceStore
from grove.core.tickets import TicketProviderRegistry
from grove.core.tmux import AttachInstruction
from grove.core.workspace import (
    LIVE_STATUSES,
    CommitSummary,
    InitStatus,
    Placement,
    ProvisionProgress,
    ProvisionStatus,
    Runtime,
    ShareToken,
    TranscriptContext,
    WorkspaceDiff,
    WorkspaceIdentity,
    WorkspacePeek,
    WorkspaceState,
    WorkspaceStatus,
    ensure_can_attach,
    ensure_can_kill,
    ensure_can_pause,
    ensure_can_respawn,
    ensure_can_resume,
    ensure_can_steer,
    ensure_can_update,
)
from grove.core.workspace_runtime import (
    ContainerLivenessReader,
    WorkspaceRuntime,
    WorkspaceRuntimes,
)

if TYPE_CHECKING:
    # Local-imported at call time (sessions.py imports manager.py — a module-level
    # import here would cycle); typed under TYPE_CHECKING for annotations only.
    from grove.core.sessions import SessionExplorer, SessionListing

# Module-scope alias so method return annotations don't resolve `list` to the
# `WorkspaceManager.list` method (the class-scope shadowing mypy trap — see also
# `primary_transcript`'s tuple return).
_Argv = list[str]

EventKindStr = Literal[
    "created",
    "paused",
    "resumed",
    "respawned",
    "killed",
    "updated",
    "message_sent",
    "question_answered",
    "attachment_added",
    "control_invoked",
    "error",
    "offline_detected",
    "orphaned_detected",
    # A provision has STARTED. The only event kind announcing the beginning of
    # something rather than its outcome, because it is the only step long
    # enough that its beginning is news: `created`/`resumed`/`respawned` all
    # arrive minutes later, on the far side of it.
    "provisioning",
    # Idle suspension (#970): the runtime's processes were suspended in place
    # after the cooldown, and resumed by the next message or by hand.
    "frozen",
    "thawed",
    # Hibernation (#1042): a frozen remote workload was released to a stored
    # snapshot; the next message wakes it and emits `thawed`.
    "hibernated",
]

# Agent kinds steered over their own API rather than tmux injection. The
# membership check in send_message/interrupt routes these to _steer_remote —
# the single remote dispatch point. frozenset[str] rather than AgentKind:
# the persisted agent_kind being matched is read back from JSON as plain str.
_REMOTE_STEERED_KINDS: frozenset[str] = frozenset({"mewbo"})

# Agent kinds whose tools expose an in-session SLASH-CONTROL surface — a
# ``/name`` command/skill invocation delivered through the ordinary steer path.
# The local CLI adapters (claude_code, codex, opencode); a remote (mewbo)
# session or a bare shell has none, so the trigger verbs raise
# `CapabilityUnavailable` for those. frozenset[str] (not AgentKind) — matched
# against the effective kind read back as plain str.
_CONTROL_KINDS: frozenset[str] = frozenset({"claude_code", "codex", "opencode"})
# Kinds whose native owner reports when one slash command has finished, which
# is what lets a Grove command run its steps in order. Codex's app server has
# no named-command verb to wait on, so its owner refuses a step.
_MACRO_KINDS: frozenset[str] = frozenset({"claude_code", "opencode"})
# Kinds whose TERMINAL takes the interactive ``/model <id>`` switch typed into
# the pane. OpenCode's does not: measured 2.4.3, the TUI sends that line to the
# model as a prompt, so a typed switch would cost a turn and change nothing. Its
# native session switches over the owner's control channel like the others.
_TERMINAL_MODEL_SWITCH_KINDS: frozenset[str] = frozenset({"claude_code", "codex"})

# Agent kinds that can resume an EXISTING session by explicit id at launch:
# a filesystem CLI adapter that carries a resume handle (`claude --resume <id>`,
# `codex resume <id>`). DERIVED from the adapter layer's own `resumable` flag
# rather than hand-listed, so a future resumable adapter is picked up
# automatically instead of being silently missed. A remote (mewbo) session and a
# generic shell have no launch resume handle, so create() rejects
# `resume_session_id` for anything outside this set before any side effect.
# frozenset[str] (not AgentKind) — matched against `agent.kind`.
_RESUMABLE_KINDS: frozenset[str] = frozenset(a.kind for a in all_adapters() if a.resumable)
# Kinds whose tool launches under an id Grove minted. Their owned (native)
# launch carries that id too, which is what lets a respawn continue the session.
_CLIENT_MINTED_KINDS: frozenset[str] = frozenset(
    a.kind for a in all_adapters() if a.mint_session_id() is not None
)


# Byte ceiling on one working-tree patch. Generous rather than tuned: the
# failure it prevents is a multi-MB body reaching a browser, and the escape
# hatch for a genuinely large tree is the per-file form, not a bigger number.
WORKING_DIFF_MAX_BYTES = 1_000_000

# Git writes exactly one of these per file, at the start of a line. Used ONLY to
# find a safe cut point and to count what was returned — never to parse a patch
# into a model, which is the renderer's job.
_FILE_PATCH_HEADER = re.compile(r"(?m)^diff --git ")


def _split_file_patches(patch: str) -> list[str]:
    """Split a multi-file unified diff into one string per file, order preserved.

    **Contiguous slices, so `"".join(...)` reproduces the input byte for byte** —
    that is what makes a truncated patch a pure PREFIX of git's own output
    rather than a rewrite of it. A `split()` on the header would drop the
    newline that separates two files and silently corrupt every multi-file
    patch, which is the whole reason this indexes instead.

    Anything before the first header rides with the first chunk rather than
    being dropped; git emits nothing there today, and dropping bytes is exactly
    the failure this shape exists to make impossible.
    """
    starts = [m.start() for m in _FILE_PATCH_HEADER.finditer(patch)]
    if not starts:
        return [patch] if patch else []
    bounds = starts if starts[0] == 0 else [0, *starts]
    return [patch[a:b] for a, b in zip(bounds, [*bounds[1:], len(patch)], strict=True)]


class _Unset:
    """Sentinel marker for "argument not specified" on update().

    A class (not a singleton-instance constant) so the type checker can
    distinguish "left alone" from "set to None / set to empty string" in
    the public ``update`` signature: ``title: str | _Unset = _UNSET``.
    None means "set to None" for description; the sentinel means "don't
    touch this field at all".
    """


_UNSET: _Unset = _Unset()


@dataclass(frozen=True, slots=True)
class WorkspaceEvent:
    """Lifecycle notification for clients. Pull-based render still preferred —
    treat events as wake-ups, then re-call `list()` for state."""

    kind: EventKindStr
    workspace_id: str
    detail: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class _InitRun:
    """One init-script invocation, with BOTH failure shapes normalized to `rc`.

    `tmux.run_init_script` fails two ways: the script runs and exits non-zero,
    or the call *raises* — before the subprocess ever starts (mutually exclusive
    `inline`+`path`, a missing script file) or on timeout. create() branched on
    those separately and only the exit-code arm consulted
    `init_script.fail_fast`, so a raise was unconditionally fatal: a user who
    had explicitly set `fail_fast: false` still lost every workspace (worktree,
    branch, and record) to a config typo. Translating the raise into a non-zero
    `rc` here is what lets `_init_abort_detail` be the ONE place that decides
    whether an init failure is fatal.

    The default (`rc=0`) is the "never ran" case — an init the caller gated off,
    which `_init_outcome` reports as SKIPPED.
    """

    rc: int = 0
    summary: str = ""

    @classmethod
    def from_exit_code(cls, rc: int) -> _InitRun:
        return cls(rc=rc, summary=f"init script exited {rc}")

    @classmethod
    def from_exception(cls, exc: Exception, log_path: Path | None) -> _InitRun:
        """Translate a raise into a failed run, recording the cause in the init log.

        A raise happens *before* `run_init_script` writes its log, so without
        this the one artifact that explains the failure never exists and
        `_log_failure_detail` has nothing to tail — the peek rail showed a
        rolled-back workspace with no trail at all. Written in the same section
        shape `run_init_script` uses, with the cause in the stderr section (the
        tail everyone reads). Best-effort: an unwritable log must not mask the
        failure it describes.

        `rc` is a synthetic 1 — the script never ran, so there is no real exit
        status; the honest cause is `summary`, which every caller carries into
        its message.
        """
        summary = f"init script raised: {exc}"
        if log_path is not None:
            try:
                paths.ensure_dir(log_path.parent)
                log_path.write_text(
                    f"--- stdout ---\n--- stderr ---\n{summary}\n", encoding="utf-8"
                )
            except OSError as write_exc:
                logger.warning("could not write init log to {}: {}", log_path, write_exc)
        return cls(rc=1, summary=summary)


@dataclass(slots=True)
class _ReviveBreaker:
    """Stop retrying an auto-revive that keeps failing for the same workspace.

    ``_revive_for_steer`` is best-effort by design: a failed respawn logs and
    leaves the steer's own refusal to be raised, which is the better error. The
    gap is that nothing REMEMBERS the failure, so every subsequent message pays
    a full respawn — `devcontainer up` included — to fail the same way. Measured
    on this host: six respawns in seven seconds against a wedged tmux server,
    each one a fleet-wide scan's worth of work for a workspace that could not
    come back until a human intervened.

    Deliberately not a general retry policy. It trips after a small number of
    consecutive failures and reopens on a cooldown, so a workspace whose cause
    was transient recovers on its own and one whose cause is not stops costing
    a respawn per keystroke. A SUCCESS clears the count, because the thing being
    counted is consecutive futility rather than lifetime failures.
    """

    #: Low, because each failure is expensive and the second one rarely
    #: succeeds where the first did not.
    max_failures: int = 3
    #: Long enough that a wedged runtime is not retried per message, short
    #: enough that a human fixing the cause is not left waiting.
    cooldown_seconds: float = 60.0
    #: Injected so a test can advance time without sleeping and without
    #: monkeypatching the stdlib clock out from under everything else.
    clock: Callable[[], float] = time.monotonic
    _failures: dict[str, int] = field(default_factory=dict)
    _opened_at: dict[str, float] = field(default_factory=dict)

    def allows(self, workspace_id: str) -> bool:
        """Whether an auto-revive may run for this workspace right now."""
        opened = self._opened_at.get(workspace_id)
        if opened is None:
            return True
        if self.clock() - opened < self.cooldown_seconds:
            return False
        # Cooldown elapsed: let exactly one attempt through to re-test.
        self._opened_at.pop(workspace_id, None)
        self._failures[workspace_id] = self.max_failures - 1
        return True

    def record_failure(self, workspace_id: str) -> None:
        count = self._failures.get(workspace_id, 0) + 1
        self._failures[workspace_id] = count
        if count >= self.max_failures:
            self._opened_at[workspace_id] = self.clock()
            logger.warning(
                "auto-respawn for {} failed {} times; pausing retries for {:.0f}s",
                workspace_id,
                count,
                self.cooldown_seconds,
            )

    def record_success(self, workspace_id: str) -> None:
        self._failures.pop(workspace_id, None)
        self._opened_at.pop(workspace_id, None)


class WorkspaceManager:
    """Orchestrates workspace lifecycle for one repo + one merged config."""

    def __init__(
        self,
        *,
        repo_root: Path,
        cfg: GroveConfig,
        store: JsonWorkspaceStore,
        mewbo_client: MewboClient | None = None,
        native_steer: native.NativeSteerClient | None = None,
        launch_backend: LaunchBackend | None = None,
        ticket_registry: TicketProviderRegistry | None = None,
        devcontainer_cli: DevcontainerCli | None = None,
        preflight: HostPreflight | None = None,
        config_loader: Callable[[Path], GroveConfig] | None = None,
    ) -> None:
        self._repo_root = repo_root
        self._cfg = cfg
        # How this repo's cascade is re-read for `launch_config`; `None` (an
        # in-memory config, every test) means the saved defaults never move.
        self._config_loader = config_loader
        self._store = store
        # Auto-revive is best-effort, so a failure is silent and the NEXT
        # message tries again — which turns one unrevivable workspace into a
        # respawn per steer forever. Measured: six full respawns in seven
        # seconds against a tmux server that could not answer any of them.
        self._revive_breaker = _ReviveBreaker()
        # Injected for tests (DI at the I/O boundary); production passes None
        # and the first mewbo launch builds one from cfg.mewbo.
        self._mewbo_client = mewbo_client
        # The paneless-steering delivery seam: a workspace with no tmux
        # pane routes send/answer/interrupt here instead of into a pane. Injected
        # for tests like `mewbo_client`; production builds the channel-backed
        # default lazily on first native steer.
        self._native_steer_client = native_steer
        # The swappable "start the assembled command in the workspace" seam.
        # Default is tmux; a container/headless runtime injects its own
        # backend without touching the AgentSpec/adapter/decoration composition.
        self._launch_backend = launch_backend or TmuxLaunchBackend()
        # The two container I/O boundaries, injected together for tests (a fake
        # CLI + a scripted host preflight is all a container test ever needs)
        # and built lazily in production so a host-only install never pays for
        # them. The container LAUNCH backend is NOT injectable alongside them:
        # which backend a workspace gets is decided by `state.runtime`, not by
        # construction — see `_backend_for`.
        self._devcontainer_cli = devcontainer_cli
        self._preflight = preflight
        self._runtime_resolver: RuntimeResolver | None = None
        self._container_provisioner: ContainerProvisioner | None = None
        self._container_backend: LaunchBackend | None = None
        # Post-launch runtime answers (liveness, teardown, attach). The daemon
        # owns maintained runtime sources; a standalone manager keeps the
        # one-shot container read until that owner binds its cache.
        self._runtimes = WorkspaceRuntimes(
            cfg,
            cli=self._devcontainer,
            # Only the daemon's in-process client can reach a remote worker.
            remote_runner=getattr(native_steer, "run_in_worktree", None),
            remote_reachable=getattr(native_steer, "owner_connected", None),
            remote_tailer=getattr(native_steer, "transcript_tail", None),
        )
        self._runtime_host_tmux_liveness: Callable[[str], bool | None] | None = None
        self._runtime_host_tmux_activity: Callable[[str], datetime | None] | None = None
        # The agent-pane half of container liveness: "is the agent
        # alive inside the container", memoized on its own longer window
        # because it costs four times an inspect. Built lazily, so a host-only
        # install never constructs one.
        self._pane_liveness: ContainerPaneLiveness | None = None
        # Lazily built from cfg.tickets on first access; injectable for tests so
        # an httpx.MockTransport / fake env reaches every provider.
        self._ticket_registry = ticket_registry
        self._git = GitRepo(repo_root)
        self._diagram_files = DiagramFiles()
        self._diagram_preview_files = DiagramPreviewFiles()
        self._subs: list[Callable[[WorkspaceEvent], None]] = []
        # Last reconciled status per workspace ID — drift events fire only
        # when the status actually changes, so a subscriber that refreshes
        # via list() can't trigger recursive offline_detected / orphaned_detected.
        self._last_reconciled_status: dict[str, WorkspaceStatus] = {}

    # ─── identity / accessors ──────────────────────────────────────────────

    def bind_runtime_liveness(
        self,
        *,
        container: ContainerLivenessReader,
        host_tmux: Callable[[str], bool | None],
        host_tmux_activity: Callable[[str], datetime | None],
    ) -> None:
        """Use daemon-maintained runtime facts instead of render-path probes.

        The source owner supplies an explicit initial witness before binding; a
        ``None`` result remains an unreadable boundary, never an absence claim.
        Standalone managers deliberately retain the existing direct probes.
        """
        self._runtimes.container.bind_liveness(container)
        self._runtime_host_tmux_liveness = host_tmux
        self._runtime_host_tmux_activity = host_tmux_activity

    @property
    def repo_root(self) -> Path:
        return self._repo_root

    @property
    def config(self) -> GroveConfig:
        return self._cfg

    def launch_config(self) -> GroveConfig:
        """The config every launch surface resolves against: this one, with saved defaults fresh.

        The manager's config is fixed at construction because the runtimes, the
        ticket registry and the provisioner are built from it. The ``defaults``
        section is different: ``PUT /defaults`` writes it while the daemon runs,
        and the defaults view, the launch preview and ``create`` must all see
        that write at once or they disagree about what an untouched create
        does. So only that section (and which layer saved each field) is re-read.
        The roster and runtimes stay the cached ones, so a saved default naming
        an agent added after this manager was built resolves as unknown in every
        reader alike, rather than resolving in a view and failing at launch.

        Blocking (one cascade read, ~3 ms measured): callers on an event loop
        run it in a thread.
        """
        if self._config_loader is None:
            return self._cfg
        fresh = self._config_loader(self._repo_root)
        cfg = self._cfg.model_copy(update={"defaults": fresh.defaults})
        cfg._default_sources = fresh._default_sources
        cfg._profile_sources = fresh._profile_sources
        cfg._default_layers = fresh._default_layers
        cfg._profile_layers = fresh._profile_layers
        cfg._model_agent = fresh._model_agent
        cfg.validate_launch_defaults()
        return cfg

    @property
    def store(self) -> JsonWorkspaceStore:
        return self._store

    @property
    def provides_pane(self) -> bool:
        """Whether the launch backend hosts a tmux pane (False = headless).

        The one seam every tmux-only path consults: reconciliation skips the
        has-session/pane-activity derivation when False, the activity blend
        treats the workspace like a remote adapter (pane not authoritative), and
        pane-bound steering/snapshot raise ``CapabilityUnavailable``.
        """
        return self._launch_backend.provides_pane

    @property
    def ticket_providers(self) -> TicketProviderRegistry:
        """The repo's enabled ticket providers, built once from ``cfg.tickets``.

        The single surface both the engine (pure branch parse/format, used by
        ``create``/``attach_ticket``) and the daemon's ``/tickets`` routes
        (network list/get) share — no client re-implements parsing or linking.

        Caching it for this manager's whole life — which in a daemon is the whole
        process — is safe only because no provider captures a credential: each
        resolves its ``token_env`` per request through the registry's live env
        mapping, so a token that appears later (an init script's dotenv, a rotated
        secret) is picked up without rebuilding anything. ``repo_root`` goes with
        it so a repo-relative ``tickets.env_file`` resolves against the repo whose
        cascade produced this config.
        """
        if self._ticket_registry is None:
            self._ticket_registry = TicketProviderRegistry(
                self._cfg.tickets, repo_root=self._repo_root
            )
        return self._ticket_registry

    def subscribe(self, callback: Callable[[WorkspaceEvent], None]) -> Callable[[], None]:
        """Register a sync callback. Returns an unsubscribe handle."""
        self._subs.append(callback)

        def _unsub() -> None:
            with contextlib.suppress(ValueError):
                self._subs.remove(callback)

        return _unsub

    # ─── lifecycle ─────────────────────────────────────────────────────────

    @staticmethod
    def _promote_default_model(model: str | None, agent: AgentSpec) -> str | None:
        """Prefer an offered long-context twin for an untouched saved model.

        The catalog is a presentation-only fold, while a saved default is an
        engine decision. Reconcile their old plain value only when the resolved
        catalog proves the marked twin is available; explicit request values
        skip this helper and remain provider-boundary passthrough.
        """
        if model is None or model.endswith(CONTEXT_VARIANT_SUFFIX):
            return model
        catalog = resolve_models(kind=agent.kind, command=agent.command, configured=agent.models)
        marked = model + CONTEXT_VARIANT_SUFFIX
        return marked if marked in catalog else model

    def list(self) -> list[WorkspaceState]:
        """Workspaces in this repo, with each persisted intent promoted to its
        currently-displayed status (ACTIVE / IDLE / OFFLINE / ORPHANED).

        Reconciliation calls live tmux + filesystem helpers per running
        workspace — bounded subprocess work, the same shape we already do for
        `has_session`. See `_reconcile_status` for the policy.
        """
        records = self._store.for_repo(self._repo_root)
        reconciled: list[WorkspaceState] = []
        for state in records:
            promoted = self._reconcile_status(state)
            reconciled.append(promoted)
            self._maybe_emit_status_drift(state, promoted)
        reconciled.sort(key=_list_sort_key)
        return reconciled

    def get(self, workspace_id: str) -> WorkspaceState:
        return self._store.get(workspace_id)

    def reconciled(self, workspace_id: str) -> WorkspaceState:
        """One workspace with its persisted intent promoted, exactly as ``list`` does.

        The single-workspace counterpart to ``list``, and it exists because a
        per-workspace read is now the ORDINARY path rather than a special case:
        an event-driven projection refreshes one row at a time, where the old
        poll rebuilt the fleet through ``list`` and got reconciliation for free.
        Reading ``get`` there published the RAW persisted status — so a
        container mid-build showed RUNNING instead of PROVISIONING, and every
        other computed status (ORPHANED, OFFLINE) was equally unreachable for
        any workspace the projection had already seen.

        Status is the first element of ``WorkspaceActivity.fingerprint``, which
        is what made this invisible: the row still changed, still emitted, and
        still looked alive — it was simply answering with a different question's
        answer. ``_maybe_emit_status_drift`` fires here too, so a drift observed
        through one row is reported exactly as one observed through the fleet.
        """
        persisted = self._store.get(workspace_id)
        promoted = self._reconcile_status(persisted)
        self._maybe_emit_status_drift(persisted, promoted)
        return promoted

    # ─── diagram collaboration ──────────────────────────────────────────────

    def open_diagram(self, workspace_id: str, request: DiagramOpenRequest) -> DiagramDocumentView:
        """Begin one revisioned collaboration over an existing worktree diagram.

        The descriptor is persisted only after the file has been safely opened.
        Reopening the active path is idempotent; opening another path is refused
        rather than silently abandoning a browser that can still autosave.
        """
        with self._diagram_operation_lock(workspace_id):
            state = self._store.get(workspace_id)
            with self._diagram_files.locked(Path(state.worktree_path), request.path) as target:
                existing = self._store.get(workspace_id).diagram
                if (
                    existing is not None
                    and existing.mode == "active"
                    and existing.path != request.path
                ):
                    raise DiagramConflict("active collaboration owns another path; stop it first")
                contents = self._diagram_files.contents(target)
                if (
                    existing is not None
                    and existing.mode == "active"
                    and existing.path == request.path
                ):
                    descriptor = existing
                else:
                    descriptor = DiagramSessionView(
                        path=request.path, session_id=self._mint_diagram_session_id(), mode="active"
                    )
                    self._store.update_diagram_descriptor(
                        workspace_id, expected=existing, replacement=descriptor
                    )
                    self._emit("updated", workspace_id, {"diagram_changed": "true"})
                return DiagramDocumentView(
                    diagram=descriptor, revision=contents.revision, xml=contents.xml
                )

    @staticmethod
    def _mint_diagram_session_id() -> str:
        """Mint one opaque 32-hex collaboration generation at the manager boundary."""
        return secrets.token_hex(16)

    @contextlib.contextmanager
    def _diagram_operation_lock(self, workspace_id: str) -> Iterator[None]:
        """Serialize all descriptor mutations for one workspace before file locks."""
        lock_root = paths.ensure_dir(paths.user_state_path().parent / "diagram-operations")
        with paths.exclusive_lock(lock_root / workspace_id):
            yield

    def read_diagram(self, workspace_id: str) -> DiagramDocumentView:
        """Return the current persisted document, never a browser-side draft."""
        with self._diagram_operation_lock(workspace_id):
            state = self._store.get(workspace_id)
            if state.diagram is None:
                raise DiagramUnavailable("workspace has no diagram descriptor")
            with self._diagram_files.locked(
                Path(state.worktree_path), state.diagram.path
            ) as target:
                descriptor = self._store.get(workspace_id).diagram
                if descriptor is None or descriptor.path != state.diagram.path:
                    raise DiagramConflict("diagram descriptor changed while reading; retry")
                contents = self._diagram_files.contents(target)
                return DiagramDocumentView(
                    diagram=descriptor, revision=contents.revision, xml=contents.xml
                )

    def update_diagram(
        self, workspace_id: str, request: DiagramUpdateRequest
    ) -> DiagramDocumentView:
        """Replace the active document only when its generation and bytes match."""
        with self._diagram_operation_lock(workspace_id):
            state = self._store.get(workspace_id)
            if state.diagram is None:
                raise DiagramUnavailable("workspace has no diagram descriptor")
            with self._diagram_files.locked(
                Path(state.worktree_path), state.diagram.path
            ) as target:
                descriptor = self._store.get(workspace_id).diagram
                if descriptor is None or descriptor.path != state.diagram.path:
                    raise DiagramConflict("diagram descriptor changed while updating; retry")
                if descriptor.session_id != request.session_id:
                    raise DiagramConflict(
                        "diagram session is stale; reopen or read the current document"
                    )
                if descriptor.mode != "active":
                    raise DiagramConflict(
                        "diagram collaboration is read-only; reopen before updating"
                    )
                contents = self._diagram_files.replace(
                    target, expected_revision=request.expected_revision, xml=request.xml
                )
                return DiagramDocumentView(
                    diagram=descriptor, revision=contents.revision, xml=contents.xml
                )

    def stop_diagram(self, workspace_id: str, request: DiagramStopRequest) -> DiagramDocumentView:
        """Fence an active collaboration and retain the document as read-only."""
        with self._diagram_operation_lock(workspace_id):
            state = self._store.get(workspace_id)
            if state.diagram is None:
                raise DiagramUnavailable("workspace has no diagram descriptor")
            with self._diagram_files.locked(
                Path(state.worktree_path), state.diagram.path
            ) as target:
                descriptor = self._store.get(workspace_id).diagram
                if descriptor is None or descriptor.path != state.diagram.path:
                    raise DiagramConflict("diagram descriptor changed while stopping; retry")
                if descriptor.session_id != request.session_id:
                    raise DiagramConflict(
                        "diagram session is stale; cannot stop a reopened collaboration"
                    )
                contents = self._diagram_files.contents(target)
                if contents.revision != request.expected_revision:
                    raise DiagramConflict(
                        "diagram revision is stale; read the current document before stopping"
                    )
                if descriptor.mode == "active":
                    descriptor = descriptor.model_copy(update={"mode": "read_only"})
                    self._store.update_diagram_descriptor(
                        workspace_id,
                        expected=state.diagram,
                        replacement=descriptor,
                    )
                    self._emit("updated", workspace_id, {"diagram_changed": "true"})
                return DiagramDocumentView(
                    diagram=descriptor, revision=contents.revision, xml=contents.xml
                )

    def save_diagram_preview(
        self, workspace_id: str, request: DiagramPreviewUploadRequest
    ) -> DiagramPreviewView:
        """Save a browser-rendered first-page PNG only for the current document.

        The attachment is intentionally stored only after the active descriptor
        and raw diagram bytes both match the browser's echoed session/revision.
        The operation lock makes that pair, attachment publication, and a
        concurrent stop/reopen one serialized transaction.
        """
        with self._diagram_operation_lock(workspace_id):
            state = self._store.get(workspace_id)
            descriptor = state.diagram
            if descriptor is None:
                raise DiagramUnavailable("open the Diagram tab, wait for a render, then retry")
            if descriptor.session_id != request.session_id:
                raise DiagramConflict(
                    "diagram preview session is stale; wait for the current render"
                )
            with self._diagram_files.locked(Path(state.worktree_path), descriptor.path) as target:
                current = self._store.get(workspace_id).diagram
                if current != descriptor:
                    raise DiagramConflict("diagram descriptor changed while saving preview; retry")
                contents = self._diagram_files.contents(target)
                if contents.revision != request.expected_revision:
                    raise DiagramConflict(
                        "diagram preview revision is stale; wait for the current render"
                    )
                try:
                    png = base64.b64decode(request.content_base64, validate=True)
                except binascii.Error as exc:
                    raise WorkspaceStateError("diagram preview must be base64 PNG data") from exc
                self._diagram_preview_files.validate_png(png)
                self._diagram_preview_files.ensure_root(state.worktree_path)
                self._git.ensure_excluded(*AttachmentStore.EXCLUDES)
                try:
                    attachment = AttachmentStore.store(
                        state.worktree_path, "diagram-preview.png", png
                    )
                except ValueError as exc:
                    raise GroveError(str(exc)) from exc
                except OSError as exc:
                    raise GroveError(f"could not store diagram preview: {exc}") from exc
                preview = self._diagram_preview_files.publish(
                    state.worktree_path,
                    workspace_id,
                    session_id=descriptor.session_id,
                    revision=contents.revision,
                    attachment=attachment,
                )
                self._emit(
                    "attachment_added", state.id, {"name": attachment.name, "bytes": str(len(png))}
                )
                return self._diagram_preview_view(state, preview, png)

    def read_diagram_preview(self, workspace_id: str) -> DiagramPreviewView:
        """Return the current revision's browser-rendered first-page PNG only."""
        with self._diagram_operation_lock(workspace_id):
            state = self._store.get(workspace_id)
            descriptor = state.diagram
            if descriptor is None:
                raise DiagramUnavailable("open the Diagram tab, wait for a render, then retry")
            with self._diagram_files.locked(Path(state.worktree_path), descriptor.path) as target:
                current = self._store.get(workspace_id).diagram
                if current != descriptor:
                    raise DiagramConflict("diagram descriptor changed while reading preview; retry")
                contents = self._diagram_files.contents(target)
                preview = self._diagram_preview_files.read(state.worktree_path, workspace_id)
                if (
                    preview.session_id != descriptor.session_id
                    or preview.revision != contents.revision
                ):
                    raise DiagramUnavailable(
                        "diagram preview is pending for the current revision; "
                        "open the Diagram tab, wait, then retry"
                    )
                png = self._diagram_preview_files.read_png(preview)
                return self._diagram_preview_view(state, preview, png)

    def _diagram_preview_view(
        self, state: WorkspaceState, preview: DiagramPreview, png: bytes
    ) -> DiagramPreviewView:
        """Adapt a safely resolved private preview into the fetch-on-demand wire view."""
        return DiagramPreviewView(
            session_id=preview.session_id,
            revision=preview.revision,
            attachment=AttachmentView(
                id=preview.attachment.id,
                name=preview.attachment.name,
                path=self._attachment_path(state, preview.attachment),
            ),
            content_base64=base64.b64encode(png).decode("ascii"),
        )

    def _apply_ticket_branch(
        self, resolved: ResolvedBranch, request: CreateWorkspaceRequest
    ) -> ResolvedBranch:
        """Rewrite an auto branch to carry the ticket's canonical key, if asked.

        When the caller names a ticket AND lets Grove generate the branch
        (``AutoBranch``), the name becomes ``{branch_prefix}{key}-{slug}`` so the
        tracker links PRs/commits. The provider must be enabled — raises
        ``TicketProviderNotConfigured`` here, before any side effect. A
        user-named / checkout / root plan is returned untouched; the ticket is
        still associated later via the branch re-parse.
        """
        if request.ticket is None or not isinstance(request.branch_plan, AutoBranch):
            return resolved
        stem = self.ticket_providers.format_branch_name(request.ticket, request.title)
        return _dc_replace(resolved, name=f"{self._cfg.worktree.branch_prefix}{stem}")

    def _project_subpath(self, project_cwd: Path | None) -> str:
        """Resolve a requested agent cwd to a POSIX subpath under the repo root.

        ``None`` → ``""`` (agent starts at the worktree root, the historical
        shape). Otherwise the path must be the repo root or a descendant of it;
        anything else is an ``InvalidLaunch`` on ``project_cwd``, raised before any side effect.
        Both sides are ``resolve()``d (the registry keys ``repo_root`` that way),
        so a symlinked ``project_cwd`` still maps correctly.

        **A RELATIVE path anchors on the repo root, never the process cwd.**
        Resolving it against the caller's own directory gives the same request
        different meanings in every client — the daemon serves repos it does not
        stand in, so `"webapp"` there would resolve under the systemd unit's
        working directory and fail containment for reasons no user could see.
        The repo root is the one anchor every caller already agrees on, and it
        is what someone naming a subdirectory of a project means.

        **An omitted cwd resolves the repo's own configured default
        (``agent_cwds.default``) HERE, in the engine, and not in any client.**
        A default applied client-side is one every other client silently
        discards (``defaults.branch_mode`` was, until ``LaunchResolver``).
        Resolving it at this one seam means the CLI, the TUI, the daemon, MCP
        and issue-ops all inherit it. A repo that declares no default still gets ``""`` — the
        historical worktree root — so nothing changes for anyone who has not
        opted in.
        """
        if project_cwd is None:
            configured = self._cfg.agent_cwds.default_path()
            if configured is None:
                return ""
            project_cwd = Path(configured)
        given = project_cwd.expanduser()
        resolved = (given if given.is_absolute() else self._repo_root / given).resolve()
        try:
            rel = resolved.relative_to(self._repo_root)
        except ValueError:
            raise InvalidLaunch(
                f"project cwd {resolved} is not within repo root {self._repo_root}",
                field="project_cwd",
                error="project_cwd_outside_repo",
            ) from None
        posix = rel.as_posix()
        return "" if posix == "." else posix

    def _run_init_script(
        self,
        *,
        state: WorkspaceState,
        worktree: Path,
        log_path: Path | None,
    ) -> _InitRun:
        """Run the configured init script; an init failure never raises from here.

        The one seam create/resume/respawn share, so the fail_fast policy has a
        single input shape: a raise is translated into a failed `_InitRun`
        (see `_InitRun.from_exception`) instead of propagating, leaving
        `_init_abort_detail` as the only site that decides whether the failure
        is fatal. Each caller still owns its own cleanup.

        Takes the whole `state` rather than an `extra_env` the caller composes.
        It was a shared seam that shared everything except the one thing
        it needed to: `create` passed the four `GROVE_*` variables inline and the
        other two verbs passed nothing, so a script reading `$GROVE_BRANCH`
        worked on create and silently saw an empty string on every
        `run_on_resume` resume. Deriving them here from
        `WorkspaceState.init_env` makes forgetting structurally impossible
        rather than a thing three call sites have to remember.
        """
        try:
            rc = tmux.run_init_script(
                self._cfg.init_script,
                worktree=worktree,
                repo_root=self._repo_root,
                extra_env=state.init_env,
                log_path=log_path,
            )
        except Exception as exc:
            logger.warning("init script raised: {}", exc)
            return _InitRun.from_exception(exc, log_path)
        return _InitRun.from_exit_code(rc)

    def _init_enabled(self, state: WorkspaceState, *, skip: bool = False) -> bool:
        """Does the init script run for THIS workspace — the gate all three verbs share.

        The fourth member of the init trio (`_run_init_script` / `_init_outcome`
        / `_init_abort_detail`): create/resume/respawn ask this instead of
        re-spelling the condition, so `enabled`, the per-create `skip_init`
        override, and the `applies_to` runtime scope can't drift between them.

        Reads the PERSISTED runtime, never the requested one: a workspace that
        asked for a container and fell back to the host IS a host workspace — it
        is running on the host, so a host-scoped script applies to it and a
        container-scoped one does not. False here means `InitStatus.SKIPPED`,
        the same outcome `enabled: false` has always produced.
        """
        cfg = self._cfg.init_script
        if state.runtime is Runtime.REMOTE:
            # The agent's worktree is the workload's own clone; a script run on
            # this host's copy would prepare a tree nobody works in.
            return False
        is_container = state.runtime is Runtime.CONTAINER
        return cfg.enabled and not skip and cfg.applies(is_container=is_container)

    def _init_abort_detail(self, init: _InitRun, *, log_path: Path, rollback: str) -> str | None:
        """THE fail_fast decision: the message to abort with, or None to continue.

        Both failure shapes reach here as `rc != 0` (see `_InitRun`), so
        `fail_fast: false` means "keep this workspace" for a raise exactly as it
        does for a non-zero exit — the asymmetry between them is what destroyed
        workspaces whose owner had explicitly opted out of that. Never a second
        copy of this branch at a call site; `rollback` only names what the caller
        is about to undo, and the caller owns that cleanup.

        Routed through `_log_failure_detail` like every other fail_fast init
        raise, so the abort message carries the kept log's path + tail.
        """
        if init.rc == 0:
            return None
        if not self._cfg.init_script.fail_fast:
            logger.warning("{} but fail_fast=False; continuing", init.summary)
            return None
        return _log_failure_detail(f"{init.summary}; fail_fast=True so {rollback}", log_path)

    # ─── runtime selection + container provisioning ─────────────────────────

    def _resolver(self) -> RuntimeResolver:
        """The host-vs-container decision tree, built once per manager."""
        if self._runtime_resolver is None:
            self._runtime_resolver = RuntimeResolver(
                self._cfg, cli=self._devcontainer_cli, preflight=self._preflight
            )
        return self._runtime_resolver

    def _provisioner(self) -> ContainerProvisioner:
        if self._container_provisioner is None:
            self._container_provisioner = ContainerProvisioner(
                self._cfg, repo_root=self._repo_root, cli=self._devcontainer_cli
            )
        return self._container_provisioner

    def _backend_for(self, state: WorkspaceState) -> LaunchBackend:
        """The launch backend this workspace's PERSISTED runtime selects.

        Selection reads ``state.runtime`` — never config — so ``cfg.container.enabled``
        cannot silently launch an existing workspace on the wrong backend: flipping
        the cascade default can't move an existing workspace, and an injected
        ``launch_backend`` still owns the host arm (headless is one of its
        implementations of the same seam).
        """
        if state.runtime is not Runtime.CONTAINER:
            return self._launch_backend
        if self._container_backend is None:
            self._container_backend = DevcontainerLaunchBackend(cli=self._devcontainer_cli)
        return self._container_backend

    def _provision_container(
        self, state: WorkspaceState, decision: RuntimeDecision, *, phase: str
    ) -> WorkspaceState:
        """Bring the workspace's container up; raise on failure (D5 arms 5/6).

        FATAL by contract, never a downgrade to host: an environment that exists
        but is broken must not silently launch the agent on the machine the
        workspace was created to be isolated from. The container the CLI managed
        to create is deliberately LEFT RUNNING for diagnosis — destroying it would
        remove the evidence at exactly the moment it is needed — and the raised
        message carries the provision log's path and tail — the log was written
        as the provision ran, so it exists even for a timeout. Callers own their
        own rollback around this.

        **The ONE site that decides fatality, across two failure shapes.** A
        provision fails either by raising (nothing came up, or the failure left
        no container to name) or by returning an identity whose ``provisioned``
        is False (``up`` failed but left a container running). Both end here, in
        one refusal — a policy wired to only one of the two shapes would silently
        not apply to the other.

        The returned shape is the one worth recording, so it is PERSISTED before
        the raise. Without that, a failed re-provision left the record still
        claiming the previous, successful container — so reconciliation read
        RUNNING and ``attach``/``steer`` were allowed into a container whose
        lifecycle hooks had just failed, the same condition as *no egress
        firewall*. Persisted, the workspace reconciles to OFFLINE (via
        ``ContainerState.UNPROVISIONED``), which refuses both verbs and offers
        ``respawn`` — the remedy that re-provisions. On ``create`` the save is
        undone by the caller's rollback, correctly: that record is going away
        entirely, and the raised message already names the container.
        """
        log_path = paths.provision_log_path(state.id)
        started = _utcnow()
        # Announce the provision BEFORE running it. The record has been visible
        # on every surface since the first line of `create`, and without this
        # the whole multi-minute build is indistinguishable from a dead
        # workspace — the record says RUNNING, the container does not exist yet,
        # and reconciliation reads OFFLINE. The log path is published here for
        # the same reason it is published at all: it is written line-by-line AS
        # the provision runs, so it is only useful to a waiting user WHILE the
        # provision is still going. Persisted rather than held in memory because
        # the reader is another request on another thread.
        in_flight = {
            "provision_status": ProvisionStatus.PROVISIONING,
            "provision_started_at": started.isoformat(),
            "provision_log_path": str(log_path),
            "provision_duration_ms": None,
        }
        state = _replace(state, **in_flight)
        self._record_provision_started(state, in_flight)
        self._emit("provisioning", state.id, {"phase": phase, "log_path": str(log_path)})
        self._ensure_control_files()
        # Held for the whole provision so a start-up pass in another process can
        # tell this build from one a SIGKILL interrupted (`paths.lock_is_held`).
        with paths.exclusive_lock(log_path):
            try:
                container = self._provisioner().provision(
                    workspace_id=state.id,
                    worktree=Path(state.worktree_path),
                    decision=decision,
                    log_path=log_path,
                    kind=self.effective_kind(state),
                    # The repo's own remotes are an egress destination the allowlist
                    # cannot derive from config: an agent must be able to fetch and
                    # push its own repository, and a self-hosted forge is nobody's
                    # to hard-code. Read from the REPO root, not the worktree — a
                    # freshly-added worktree shares the repo's remotes either way,
                    # and the root is readable even before the worktree exists.
                    remote_urls=self._git.remote_urls(),
                    base=state.container,
                    # Resolved here rather than inside the provisioner so the one
                    # site that can fail loudly for a missing file or a failing
                    # command is the same transaction that rolls the workspace back.
                    container_env=self._container_env(state),
                    mailbox_socket=(
                        Path(os.environ["GROVE_MAILBOX_SOCKET"])
                        if state.native and os.environ.get("GROVE_MAILBOX_SOCKET")
                        else None
                    ),
                )
            except ContainerError as exc:
                self._record_provision_failure(state, exc, started=started, log_path=log_path)
                container_id = getattr(exc, "container_id", None)
                docker_bin = self._cfg.container.docker_bin
                kept = (
                    f" container {container_id} was KEPT for diagnosis;"
                    f" remove it with `{docker_bin} rm -f {container_id}` when done"
                    if container_id
                    else ""
                )
                self._emit(
                    "error",
                    state.id,
                    {
                        "phase": phase,
                        "error": str(exc),
                        "container_id": container_id or "",
                        "log_path": str(log_path),
                    },
                )
                raise GroveError(
                    _log_failure_detail(f"container provisioning failed: {exc};{kept}", log_path)
                ) from exc
        return _replace(
            state,
            container=container,
            **_provision_outcome(True, started, log_path),
        )

    def _record_provision_started(self, state: WorkspaceState, fields: dict[str, Any]) -> None:
        """Publish the in-flight provision onto the STORED record.

        Grafted onto the record as persisted rather than saving *state*, for
        the reason ``_record_provision_failure`` documents: ``respawn`` and
        ``resume`` arrive holding a RECONCILED status (OFFLINE / PAUSED) that
        the store refuses by design, so writing the in-hand state here would
        fail every re-provision. Only `create` holds a raw persisted intent.

        Best-effort: this write exists so a waiting user can see that something
        is happening, and losing it must never cost them the provision itself.
        """
        try:
            self._store.save(_replace(self._store.get(state.id), **fields))
        except (WorkspaceNotFound, GroveError, OSError) as exc:
            logger.warning("could not record provision start for {}: {}", state.id, exc)

    def _record_provision_failure(
        self,
        state: WorkspaceState,
        exc: ContainerError,
        *,
        started: datetime,
        log_path: Path,
    ) -> None:
        """Persist the unprovisioned identity a failed provision left behind.

        The write that makes ``ContainerState.UNPROVISIONED`` reachable, and the
        reason it matters is a safety hole rather than tidiness: without it a
        failed RE-provision left the record still naming the previous,
        successful container, so the workspace reconciled to ACTIVE and
        ``attach``/``steer`` were allowed into a container whose lifecycle hooks
        had just failed — the same condition as *no egress firewall*.
        Recorded, it reconciles to OFFLINE, which refuses both verbs and points
        at ``respawn``, the verb that re-provisions.

        A failure with no identity to record (:class:`ProvisionFailed` is the
        only shape that carries one) leaves the record alone: overwriting a
        working container with nothing would lose the handle a teardown needs.

        Never saves *state* itself: a re-provision arrives holding a RECONCILED
        status (``respawn`` gets OFFLINE) and the store refuses a computed
        status by design, so the runtime fields are grafted onto the record as
        persisted — the same shape ``respawn`` uses to carry its own across. On
        ``create`` the caller's rollback then drops the whole record, correctly:
        it is going away, and the raised message already names the container.

        Best-effort throughout: losing this write must never mask the failure
        about to be raised.
        """
        container = getattr(exc, "container", None)
        if container is None:
            return
        try:
            stored = self._store.get(state.id)
        except WorkspaceNotFound:  # pragma: no cover - create saves before provisioning
            return
        self._store.save(
            _replace(
                stored,
                container=container,
                **_provision_outcome(container.provisioned, started, log_path),
            )
        )

    def _share_plan(self, state: WorkspaceState, agent: AgentSpec) -> AgentSharePlan | None:
        """The agent-config share for a CONTAINER workspace; ``None`` on the host.

        Gated on the persisted runtime rather than on ``container.enabled``, for
        the same reason backend selection is: config says what the NEXT workspace
        gets, `state.runtime` says what THIS one is.

        The launch spec carries the whole plan, not just its ``env``, because the
        backend answers ``transcript_context`` off the same mount table —
        two derivations of one fact is exactly how the env could come to point
        somewhere the mount does not. The plan's own ``env_unset`` is deliberately
        NOT applied at launch: it exists for a host pane that would inherit the
        daemon's environment, and this env crosses into a fresh container
        via ``--remote-env``, where nothing is inherited to clear.
        """
        if state.runtime is not Runtime.CONTAINER:
            return None
        return self._provisioner().share_plan(state.id, kind=agent.kind)

    def _container_env(self, state: WorkspaceState) -> EnvSource:
        """The ``container.env_file`` / ``env_command`` variables for a container.

        Gated on the PERSISTED runtime for the same reason ``_share_plan`` and
        backend selection are: config says what the next workspace gets,
        ``state.runtime`` says what this one is. A host workspace's agent already
        inherits the user's shell, so injecting there would be solving a problem
        it does not have.

        Unlike ``_share_plan`` this is RESOLVED, not derived — an ``env_command``
        runs a host process — and it is deliberately asked TWICE per workspace
        start: once to provision (the values reach the project's lifecycle hooks
        via ``--secrets-file``) and once to launch (they reach the agent via the
        launch env). The alternative was threading the resolved mapping through
        ``_provision_container``, ``_launch`` and ``_launch_spec`` for all three
        verbs to carry a value only the container arm ever reads. So the
        documented contract is that the command must be idempotent and cheap.

        Caching it on the manager would remove the second run and is the wrong
        trade: a daemon's ``WorkspaceManager`` is cached per repo for the
        process's lifetime, so the cache would hold resolved secrets in memory
        for days and serve a stale value long after the store rotated it. The
        whole point of ``env_command`` is that the values are not kept anywhere.

        The resolver raises its own ``EnvSourceError`` (it serves several config
        sections now, ``tickets`` among them), re-raised here as the
        ``ContainerError`` the create/resume/respawn fork already rolls back on —
        one narrowing at the consumer's own boundary, rather than a shared seam
        pretending every failure is a container failure.
        """
        if state.runtime is not Runtime.CONTAINER:
            return EnvSource({})
        try:
            return EnvSource.resolve(self._cfg.container, repo_root=self._repo_root)
        except EnvSourceError as exc:
            raise ContainerError(str(exc)) from exc

    def _is_promotable(self, state: WorkspaceState) -> bool:
        """Whether respawning ``state`` right now would actually promote it.

        The side-effecting half of :func:`ensure_can_respawn`'s ``promotable``:
        a workspace that fell back AND whose runtime has since become available.
        Both halves are required. A fallback reason alone is not enough — with
        containers on by default, every workspace on a machine without a
        container runtime carries one, so accepting the reason by itself would
        let respawn tear down a live session to "promote" it into a runtime
        that is still absent. Bounded (the resolver's probes are the same ones
        `grove doctor` runs) and best-effort: if the probe itself fails, the
        answer is simply "no", and the ordinary OFFLINE gate applies.
        """
        if not state.runtime_fallback_reason:
            return False
        try:
            # A fallback record wanted a container by definition, so promotion
            # re-asks for one as an INHERITED choice: unavailable degrades, never raises.
            decision = self._resolver().resolve(
                requested=Runtime.CONTAINER, repo_root=self._repo_root, explicit=False
            )
            return decision.is_container
        except GroveError:
            return False

    def _ensure_runtime(self, state: WorkspaceState, *, promote: bool) -> WorkspaceState:
        """Make ``state``'s persisted runtime ready to launch into.

        **Never re-resolves host-vs-container from config.** ``resume``/
        ``respawn`` read the persisted ``runtime``, because re-resolving would
        mean flipping ``container.enabled`` silently moved every paused
        workspace into a container on its next resume — a change of isolation
        the user never asked for on work already in flight.

        The single exception is the promotion ``respawn`` exists to offer
        (``promote=True``): a workspace carrying a ``runtime_fallback_reason``
        wanted a container and got the host only because the runtime was
        unavailable, so re-evaluating the tree is exactly what "fix docker, then
        respawn" means. A workspace that explicitly chose ``--runtime host``
        carries no reason and is therefore never auto-upgraded — that was a
        decision, not a defeat.
        """
        if promote and state.runtime_fallback_reason:
            decision = self._resolver().resolve(
                requested=Runtime.CONTAINER, repo_root=self._repo_root, explicit=False
            )
            if not decision.is_container:
                # Still unavailable: refresh the reason (it may have changed
                # from "CLI missing" to "engine down") and stay on the host.
                logger.info(
                    "respawn kept workspace {} on the host: {}",
                    state.id,
                    decision.fallback_reason,
                )
                return _replace(
                    state,
                    runtime_fallback_reason=decision.fallback_reason
                    or state.runtime_fallback_reason,
                )
            promoted = self._provision_container(
                _replace(
                    state,
                    runtime=Runtime.CONTAINER,
                    # A promotion is this workspace's first container, so which
                    # config it was built from is decided HERE, not at its
                    # original host create.
                    runtime_default_config=decision.config_path is not None,
                ),
                decision,
                phase="respawn.provision",
            )
            logger.info("workspace {} promoted host → container on respawn", state.id)
            return _replace(promoted, runtime_fallback_reason=None)
        if state.runtime is not Runtime.CONTAINER:
            return state
        # An existing container workspace: `up` again (it is idempotent and
        # re-attaches by id-label) so a relaunch after a reboot, a pause, or a
        # vanished session has something to exec into.
        return self._provision_container(
            state, self._resolver().container_decision(self._repo_root), phase="provision"
        )

    def container_unavailable_reason(self) -> str | None:
        """Why a container create would not run here right now, or ``None``; probes live.

        The same container-scoped preflight ``create`` decides with, exposed so
        a caller that previews many drafts can take one reading and reuse it.
        Blocking (several subprocesses).
        """
        return self._resolver().unavailable_reason()

    def host_refusal(self) -> str | None:
        """Why this project's committed config forbids a host create, or ``None``; probes live."""
        return self._resolver().host_refusal(self._repo_root)

    def host_unavailable_reason(self) -> str | None:
        """Why a host launch could not run here right now, or ``None``; probes git and tmux."""
        preflight = self._preflight or HostPreflight(self._cfg)
        return HostPreflight.first_failure(preflight.host_launch_checks(), "host")

    @staticmethod
    def _with_runtime_profile(
        launch: LaunchResolution,
        cfg: GroveConfig,
        request: CreateWorkspaceRequest,
        runtime: Runtime,
        remote_runtime: str | None = None,
    ) -> LaunchResolution:
        """Replace an inherited profile after runtime admission changes its row."""
        profile = LaunchResolver.profile_for(cfg, request, runtime, remote_runtime)
        sources = {**launch.sources, "agent_name": profile.source}
        model = launch.model
        if request.model is None:
            model = cfg.default_model_for(profile.agent.name) if profile.agent is not None else None
            sources["model"] = cfg.default_source("model") if model is not None else "builtin"
        adjustments = tuple(item for item in launch.adjustments if item.field != "agent_name")
        if profile.adjustment is not None:
            adjustments = (*adjustments, profile.adjustment)
        return _dc_replace(
            launch,
            agent=profile.agent,
            model=model,
            sources=sources,
            adjustments=adjustments,
        )

    @staticmethod
    def _remote_candidate(cfg: GroveConfig, request: CreateWorkspaceRequest) -> str | None:
        """The named block inferred by a profile row, else an unambiguous resident block."""
        # A requested block passes through as named, even an unknown one: the
        # admission refuses it, where substituting the only configured block
        # would launch somewhere the caller never chose.
        if request.remote_runtime is not None:
            return request.remote_runtime
        reverse = LaunchResolver.profile_runtime_row(cfg, request)
        if reverse is not None and reverse[1] is not None:
            return reverse[1]
        resident = cfg.resident_runtimes
        return resident[0] if len(resident) == 1 else None

    @staticmethod
    def _with_runtime_adjustment(
        launch: LaunchResolution, fallback_reason: str | None
    ) -> LaunchResolution:
        """Add the visible host-fallback answer when runtime admission changed it."""
        if fallback_reason is None:
            return launch
        return _dc_replace(
            launch,
            adjustments=(
                *launch.adjustments,
                LaunchAdjustment(
                    field="runtime",
                    value="host",
                    reason=f"{fallback_reason}, so this runs on the host.",
                ),
            ),
        )

    def preview(
        self,
        request: CreateWorkspaceRequest,
        *,
        container_unavailable: str | None,
        host_refused: str | None = None,
    ) -> LaunchPreview:
        """What ``create(request)`` would launch, and every refusal it would raise first.

        The same resolution and the same pre-side-effect checks ``create``
        runs, in the same order, collected as problems instead of raised, so a
        preview and the create it previews cannot disagree about any field.
        Nothing here touches git, tmux, Docker or the network:
        ``container_unavailable`` and ``host_refused`` are readings the caller
        holds (the daemon caches both briefly), and the resolver raises the same
        refusal from them that a create raises from a live probe. So an empty
        ``problems`` means "validation passed", never "provisioning will
        succeed"; the create revalidates live.
        """
        cfg = self.launch_config()
        launch = LaunchResolver.resolve(cfg, request)
        problems = list(launch.problems)
        agent = launch.agent
        runtime = launch.runtime
        fallback_reason: str | None = None
        native = False
        remote_runtime: str | None = None
        if agent is not None:
            decision_problem: LaunchProblem | None = None
            try:
                decision = self._resolver().resolve(
                    requested=runtime,
                    repo_root=self._repo_root,
                    explicit=launch.sources.get("runtime") == "request",
                    unavailable=container_unavailable,
                    host_refused=host_refused,
                )
                runtime = decision.runtime
                fallback_reason = decision.fallback_reason
            except GroveError as exc:
                decision_problem = _refusal(exc, field="runtime")
            if decision_problem is not None:
                problems.append(decision_problem)
            else:
                launch = self._with_runtime_adjustment(launch, fallback_reason)
                remote_runtime = (
                    self._remote_candidate(cfg, request) if runtime is Runtime.REMOTE else None
                )
                launch = self._with_runtime_profile(launch, cfg, request, runtime, remote_runtime)
                agent = launch.agent
                if agent is not None:
                    checked = request.model_copy(
                        update={"agent_name": agent.name, "remote_runtime": remote_runtime}
                    )
                    problem = _launch_problem(
                        lambda: self._admit_effort(agent, checked.effort), field="effort"
                    )
                    if problem is not None:
                        problems.append(problem)
                    if runtime is Runtime.REMOTE:
                        try:
                            remote_runtime = self._admit_remote_offline(agent, checked)
                        except GroveError as exc:
                            problems.append(_refusal(exc, field="remote_runtime"))
                    native = remote_runtime is not None or self._native_for(
                        agent, runtime, request.native
                    )
        subpath = ""
        cwd_problem = _launch_problem(
            lambda: self._project_subpath(request.project_cwd), field="project_cwd"
        )
        if cwd_problem is not None:
            problems.append(cwd_problem)
        else:
            subpath = self._project_subpath(request.project_cwd)
        return LaunchPreview(
            launch=launch,
            runtime=runtime,
            remote_runtime=remote_runtime,
            runtime_fallback_reason=fallback_reason,
            native=native,
            project_subpath=subpath,
            problems=tuple(problems),
            adjustments=launch.adjustments,
        )

    def create(  # noqa: PLR0912, PLR0915
        self,
        request: CreateWorkspaceRequest,
        *,
        created_by: str = LOCAL_SUBJECT,
        created_issuer: str = "",
    ) -> WorkspaceState:
        """Spin up a fresh workspace from a validated client request.

        Validation order (no side effects until all pass):

        1. The requested agent must exist in the merged config.
        2. The resolved ``BranchPlan`` must agree with live git state —
           per-mode rules in ``_validate_branch_plan``: a NEW name must
           not collide with an existing branch and the base ref must
           exist; a CHECKOUT name must exist locally and not already be
           checked out at another worktree.
        3. Worktree → init script → tmux session, in that order, with
           ``_rollback_create`` cleaning up any partial state on
           failure.

        Branch provenance (``GROVE_CREATED`` vs ``USER_ATTACHED``) is
        derived from the resolved plan and persisted on the state, so
        ``kill()`` later knows whether the branch is safe to delete.
        """
        # Every omitted launch field is answered here, once, by the same pure
        # resolver the launch preview and `GET /defaults` read, so what a form
        # showed is what this create does. A conflict refuses before any side
        # effect; the resolved choices are written back onto the request so the
        # rest of this method reads one source.
        launch_cfg = self.launch_config()
        launch = LaunchResolver.resolve(launch_cfg, request)
        launch.raise_first()
        agent = launch.agent
        assert agent is not None and launch.branch_plan is not None  # raise_first guarantees
        request = request.model_copy(update={"branch_plan": launch.branch_plan})
        # Resume-into-workspace is gated + validated HERE, before any side
        # effect, so a bad request fails clean with no rollback work (mint runs
        # post-worktree, too late). Three checks, in order:
        #   1. the kind must carry a launch resume handle (claude_code/codex);
        #   2. the ref (id OR unique prefix) must resolve in this project —
        #      an unknown/ambiguous ref used to run ALL side effects and then
        #      strand a fully-provisioned workspace pinned to a bogus id;
        #   3. the resolved session's adapter kind must equal the agent's
        #      (kind parity) — a cross-kind pin is a permanent dead pointer.
        # The RESOLVED full id (not the raw prefix) is what gets adopted.
        resume_session_id = request.resume_session_id
        seed_from: SessionListing | None = None
        if resume_session_id is not None:
            if agent.kind not in _RESUMABLE_KINDS:
                resumable = ", ".join(sorted(_RESUMABLE_KINDS))
                raise ResumeNotSupported(
                    f"agent kind {agent.kind or 'generic'!r} cannot resume a session by id; "
                    f"resume is supported for {resumable} agents"
                )
            # A fork starts a NEW session, which an owned worker can do.
            if not request.fork_session and agent.native_for(request.native):
                # Refused here, first, so the ref is never resolved for a launch
                # that could not honour it: these owned workers start their own
                # session, and the terminal launch (`native: false`) continues
                # one.
                raise ResumeNotSupported(
                    f"agent {agent.name!r} would own a fresh native session; resume the "
                    "transcript with the terminal launch instead"
                )
            try:
                resume_listing = self._session_explorer().resolve(resume_session_id)
            except GroveError as exc:
                raise AgentSessionNotFound(str(exc)) from exc
            source_kind = resume_listing.summary.adapter_kind
            if source_kind != agent.kind:
                # Continuing another tool's session is a dead pointer. COPYING
                # it is a migration, which the target adapter performs from the
                # source's message spine when its tool has a way in.
                if not request.fork_session:
                    raise AgentSessionNotFound(
                        f"session {resume_listing.summary.session_id} is a "
                        f"{source_kind} session, but agent "
                        f"{request.agent_name!r} is {agent.kind} whose adapter cannot read a "
                        f"{source_kind} transcript"
                    )
                if not isinstance(get_adapter(agent.kind), SeedableAdapter):
                    raise ResumeNotSupported(
                        f"moving a {source_kind} conversation into a {agent.kind!r} agent "
                        "is not implemented"
                    )
                seed_from = resume_listing
            resume_session_id = resume_listing.summary.session_id
            # An empty fork decoration is the adapter saying its tool cannot fork.
            if (
                request.fork_session
                and seed_from is None
                and not get_adapter(agent.kind).fork_decoration(
                    resume_session_id, native=agent.native_for(request.native)
                )
            ):
                raise ResumeNotSupported(
                    f"forking a conversation is not implemented for {agent.kind!r} agents"
                )
        # A fork launches a NEW session from a copy, so from here on only a plain
        # resume continues `resume_session_id`; a fork mints its own id instead.
        # A migration is seeded under that minted id, so it names no fork source.
        fork_from = resume_session_id if request.fork_session and seed_from is None else None
        if request.fork_session:
            resume_session_id = None

        # The runtime decision runs BEFORE any side effect (D5): arm 2 refuses
        # here with no rollback work, and arm 4's fallback is decided while the
        # worktree still doesn't exist. It is resolved from config exactly ONCE
        # in a workspace's life — from here on the persisted value is the answer.
        decision = self._resolver().resolve(
            requested=launch.runtime,
            repo_root=self._repo_root,
            explicit=launch.sources.get("runtime") == "request",
        )
        if decision.notice:
            logger.info("{}", decision.notice)
        if seed_from is not None and decision.runtime is not Runtime.HOST:
            # The seed is written into the tool's store on THIS host, which a
            # container or a remote worker does not read.
            raise ResumeNotSupported(
                f"a conversation can only be moved into a host workspace, not "
                f"{decision.runtime.value}"
            )
        remote_candidate = (
            self._remote_candidate(launch_cfg, request)
            if decision.runtime is Runtime.REMOTE
            else None
        )
        launch = self._with_runtime_profile(
            launch,
            launch_cfg,
            request,
            decision.runtime,
            remote_candidate,
        )
        agent = launch.agent
        assert agent is not None
        request = request.model_copy(
            update={"agent_name": agent.name, "remote_runtime": remote_candidate}
        )
        # Profile selection follows the runtime decision, so admission must read
        # the final profile rather than one selected for a runtime that fell back.
        self._admit_effort(agent, request.effort)
        agent.launch_env(os.environ)
        launch = self._with_runtime_adjustment(launch, decision.fallback_reason)
        remote_runtime = (
            self._admit_remote(agent, request) if decision.runtime is Runtime.REMOTE else None
        )

        # The rest of the saved `defaults` section, resolved once, here, beside
        # the runtime decision that already worked this way — an omitted field
        # means "whatever the cascade says", and the cascade's answer is the one
        # `WorkspaceDefaultsView` shows every create form. Resolving in the
        # engine rather than in each client is what stops a client that trusts
        # this contract (the web composer does, by design: it sends only the
        # fields the user touched) from silently discarding the user's answer.
        model = request.model
        if model is None:
            model = self._promote_default_model(launch.model, agent)
        skip_init = launch.skip_init
        assert launch.branch_plan is not None

        ts = WorkspaceIdentity.timestamp()
        resolved = launch.branch_plan.resolve(self._cfg, request.title, ts)
        resolved = self._apply_ticket_branch(resolved, request)
        self._validate_branch_plan(resolved)

        session = WorkspaceIdentity.session_name(self._cfg, request.title, ts)
        is_root = resolved.placement is Placement.ROOT
        # Root placement runs in the repo root on the live checkout: the worktree
        # IS repo_root and the branch is whatever HEAD points to (a detached HEAD
        # records "HEAD"). Worktree placement keeps the historical derivation.
        if is_root:
            worktree = self._repo_root
            branch = self._git.current_branch() or "HEAD"
        else:
            worktree = WorkspaceIdentity.worktree_path(
                self._cfg, self._repo_root, request.title, ts
            )
            branch = resolved.name
        # Agent cwd vs worktree placement: the worktree (above) and branch
        # always anchor at the repo root; `project_cwd` only moves where the
        # AGENT session starts, into a nested subdir of that worktree. Validated
        # against the repo root before any side effect — an out-of-repo cwd is a
        # loud error here, leaving no rollback work.
        subpath = self._project_subpath(request.project_cwd)
        agent_cwd = worktree / subpath if subpath else worktree
        now = _utcnow()
        # `base_branch` on the persisted record drives the peek's
        # ahead/behind/diff math. For NEW plans it's the explicit base;
        # for TrackRemote it's the upstream we'll set; for CHECKOUT and root
        # there is no base, so we fall back to "HEAD" — peek tolerates
        # a missing-base (returns zeros) when the branch and base agree.
        base_for_peek = resolved.base_ref or resolved.tracks or "HEAD"
        # The creation anchor, resolved from the plan's own START POINT — which
        # is a different ref from `base_for_peek` in exactly the two cases that
        # made the old math degenerate. A CHECKOUT starts at the attached
        # branch's own tip (not the repo root's HEAD), and root placement starts
        # at live HEAD, which `branch` already holds (`current_branch()`, or the
        # literal "HEAD" for a detached checkout). Resolved here, before any side
        # effect: every ref named is one `_validate_branch_plan` just proved
        # exists, and the new branch does not exist yet. `None` (an empty repo,
        # an unreadable git) is recorded as None rather than guessed.
        base_commit = self._git.rev_parse(resolved.base_ref or resolved.tracks or branch)
        # Description normalizes empty string → None so the wire and disk
        # values agree on a single representation of "no description".
        description = (request.description or "").strip() or None
        # Branch name is the source of truth for ticket association: re-parse the
        # FINAL branch (ticket-aware auto, user-named, or an adopted checkout)
        # through every enabled provider. >1 match → each ref ambiguous. Pure, no
        # network — enrichment is the daemon's on-demand job.
        ticket_refs = self.ticket_providers.parse_workspace_refs(branch)
        workspace_id = WorkspaceIdentity.new_id()
        state = WorkspaceState(
            id=workspace_id,
            title=request.title,
            repo_root=str(self._repo_root),
            branch=branch,
            base_branch=base_for_peek,
            base_commit=base_commit,
            worktree_path=str(worktree),
            tmux_session=session,
            agent_name=agent.name,
            status=WorkspaceStatus.RUNNING,
            created_at=now,
            updated_at=now,
            description=description,
            branch_provenance=resolved.provenance,
            placement=resolved.placement,
            project_subpath=subpath,
            agent_session_id=None,  # minted after the worktree exists, below
            agent_kind=agent.kind,
            ticket_refs=ticket_refs,
            runtime=decision.runtime,
            runtime_fallback_reason=decision.fallback_reason,
            # Resolved from the cascade exactly like `runtime` and persisted for
            # the same reason: it is applied at every launch, so the answer has
            # to be the one this workspace was created under.
            brief=launch.brief,
            # Same shape as `brief`: decided by the roster entry at create and
            # persisted, because every steer verb below reads the record, not
            # the config, to know whether a pane or a control channel is there.
            native=(
                remote_runtime is not None
                or self._native_for(agent, decision.runtime, request.native)
            ),
            # A HOST workspace's session gets its own tmux server, so one tmux
            # crash costs one workspace (see `tmux.TmuxServer`). A container's
            # agent tmux runs in-container already, and its degraded no-tmux
            # arm stays on the default server like every pre-isolation record.
            tmux_socket=(
                tmux.TmuxServer.for_workspace(workspace_id)
                if decision.runtime is Runtime.HOST
                else ""
            ),
            created_by=created_by,
            created_issuer=created_issuer,
            # Arm 3, recorded as a create-time fact: the resolver hands back a
            # `config_path` only when it substituted Grove's packaged default
            # for a repo that had no `.devcontainer/`. Persisted rather than
            # re-derived, because a repo that commits one LATER must not
            # retroactively change what this workspace was built from.
            runtime_default_config=decision.is_container and decision.config_path is not None,
            # SKIPPED means "nothing to provision" (a host workspace), the same
            # way the init trio reports a script that never ran — not a failure.
            provision_status=None if decision.is_container else ProvisionStatus.SKIPPED,
        )
        # Each side effect from here is a recorded stage, so a failure unwinds exactly
        # what began and a process killed mid-create is finished at daemon start.
        with Stages.run("create", workspace_id) as stages:
            # Persist before side effects so a crash leaves a recoverable record.
            stages.enter("record")
            self._store.save(state)

            # Root placement creates no worktree and no branch — it adopts the live
            # checkout. Only worktree placement issues `git worktree add`.
            if not is_root:
                stages.enter("worktree")
                try:
                    self._add_worktree(resolved, worktree)
                except Exception as exc:
                    self._record_error(state, f"worktree_add failed: {exc}")
                    self._emit("error", state.id, {"phase": "worktree_add", "error": str(exc)})
                    # The full rollback, not a bare `store.delete`: `git
                    # worktree add -b` creates the REF before it validates the path,
                    # and `_add_worktree` sets an upstream after the add returns, so
                    # a failure here routinely leaves Grove's own branch — and
                    # sometimes the worktree — behind with the record gone. The next
                    # create with the same name then fails `BranchConflict`, blaming
                    # the user for a branch Grove abandoned. Safe to unwind
                    # unconditionally because rollback deletes only a branch
                    # `grove_owns_branch` vouches for.
                    self._rollback_create(state, stages)
                    raise GroveError(f"failed to create worktree: {exc}") from exc

            # The agent's phase file is Grove's plumbing living inside the user's
            # tree, exactly like the container provisioner's generated artifacts —
            # and the exclusion is a CORRECTNESS requirement, not tidiness:
            # `git worktree remove` refuses while untracked files exist, so the
            # first phase an agent ever reports would otherwise break `pause` and
            # `kill` for the rest of the workspace's life. Verified against real
            # git: removal succeeds with an EXCLUDED phase file present and is
            # refused with an unexcluded one.
            #
            # Unconditional, root placement included: there the reason is the other
            # one `ensure_excluded` documents — a root workspace writes into the
            # user's live checkout, where an untracked artifact of ours shows up as
            # their own uncommitted work. Idempotent and best-effort by contract,
            # and it targets the shared common dir, so one call per create is free
            # after the first. BOTH shapes: the per-agent directory every launch
            # now names, and the legacy single file a workspace created before the
            # per-agent layout landed may still be carrying.
            self._git.ensure_excluded(*PhaseFile.EXCLUDES)

            # Attachments land HERE — after the worktree exists and before anything
            # composes the prompt that names them. Both halves of that are forced:
            # the store writes under the worktree, and the launch below turns
            # `request.initial_prompt` into the argv, so a block appended
            # after this point would never reach the agent.
            #
            # Rolled back rather than reported, because the failure is not local to
            # the file: the prompt names every attachment, so a create that stored
            # three of four would launch an agent against a path that is not there.
            # The rollback also takes the stored bytes with the worktree, so there
            # is nothing orphaned to clean up.
            try:
                create_prompt = self._store_create_attachments(state, request)
            except GroveError as exc:
                self._rollback_create(state, stages)
                self._emit("error", state.id, {"phase": "attachments", "error": str(exc)})
                raise

            # `skip_init` is a per-create override of `init_script.enabled`; either
            # one being off — or an `applies_to` that doesn't cover this workspace's
            # runtime — means the script never runs and the outcome is SKIPPED.
            # Gating the call here (rather than relying on run_init_script's internal
            # enabled-check) is what lets a single create opt out without touching
            # config — and keeps the risky "init in the real repo root" path off by
            # default for root workspaces, which auto-check skip in the UI. `state`
            # already carries the resolved runtime (decided above, before any side
            # effect), so the gate sees the EFFECTIVE runtime including a fallback.
            init_enabled = self._init_enabled(state, skip=skip_init)
            init_log = paths.init_log_path(state.id)
            init_started = _utcnow()
            init = _InitRun()
            if init_enabled:
                init = self._run_init_script(state=state, worktree=worktree, log_path=init_log)

            state = _replace(
                state,
                **_init_outcome(init_enabled, init.rc, init_started, init_log),
            )

            # One decision, both failure shapes: a script that exited non-zero and a
            # call that raised are the same "init failed" to fail_fast, so an
            # explicit `fail_fast: false` never destroys the workspace either way.
            abort = self._init_abort_detail(
                init, log_path=init_log, rollback="workspace was rolled back"
            )
            if abort is not None:
                self._rollback_create(state, stages)
                self._emit(
                    "error",
                    state.id,
                    {
                        "phase": "init_script",
                        "exit_code": str(init.rc),
                        "log_path": str(init_log),
                        "error": init.summary,
                    },
                )
                raise GroveError(abort)

            # The container comes up AFTER the init script (which preps the HOST
            # worktree) and before the launch that execs into it. Failure is fatal
            # and transactional exactly like a fail_fast init — but the container
            # itself is kept, so the rolled-back worktree still has a diagnosable
            # environment attached to the log.
            if decision.is_container:
                stages.enter("container")
                try:
                    state = self._provision_container(state, decision, phase="provision")
                except GroveError:
                    self._rollback_create(state, stages)
                    raise
                self._store.save(state)

            # Deterministic session correlation: mint the agent session id
            # AFTER the worktree exists — claude_code ids carry no ordering
            # constraint, but a mewbo create anchors the remote session to the
            # worktree cwd, which the API validates is a real directory. Failure is
            # loud and transactional, exactly like a fail_fast init.
            try:
                agent_session_id = self._mint_agent_session_id(
                    agent,
                    worktree=agent_cwd,
                    title=request.title,
                    model=model,
                    resume_session_id=resume_session_id,
                    fork=fork_from is not None,
                )
            except MewboError as exc:
                self._rollback_create(state, stages)
                self._emit("error", state.id, {"phase": "agent_session", "error": str(exc)})
                raise
            if agent_session_id is not None:
                state = _replace(state, agent_session_id=agent_session_id)
                self._store.save(state)
            if seed_from is not None:
                try:
                    self._seed_agent_session(
                        agent,
                        seed_from,
                        session_id=agent_session_id,
                        cwd=agent_cwd,
                        title=request.title,
                        model=model,
                    )
                except SessionSeedError as exc:
                    self._rollback_create(state, stages)
                    self._emit("error", state.id, {"phase": "agent_session", "error": str(exc)})
                    raise
            # `initial_prompt` is create-only — never threaded into resume/respawn.
            # For claude_code it rides the launch argv (race-free); for mewbo it is
            # delivered after the workspace is persisted (below), so it isn't passed
            # here (mewbo's decoration is empty anyway). `resume` flips the
            # session-id flag to the tool's resume form (`--resume` / `resume <uuid>`).
            # The first-turn brief is NOT folded in here: the `start` trigger rule
            # delivers it once the session is working, through the one channel
            # every agent kind shares (see `trigger_text`).
            initial_prompt = create_prompt
            launch_decoration = self._compose_launch(
                agent,
                agent_session_id,
                state=state,
                initial_prompt=initial_prompt,
                model=model,
                effort=request.effort,
                resume=resume_session_id is not None,
                native=state.native,
                fork_from=fork_from,
            )

            transcript_context: TranscriptContext | None = None
            if remote_runtime is not None:
                # The workload is this runtime's "container": its stage's
                # inverse is the runtime teardown, which removes it by handle.
                stages.enter("container")
                try:
                    state = self._launch_remote(state, agent, launch_decoration, remote_runtime)
                except GroveError as exc:
                    self._rollback_create(state, stages)
                    self._emit("error", state.id, {"phase": "remote", "error": str(exc)})
                    raise
                self._store.save(state)
            else:
                stages.enter("session")
                try:
                    # `state.tmux_session`/`state.agent_cwd` are the `session`/`agent_cwd`
                    # locals above, read back off the record so all three launch verbs
                    # hand `_launch` the identical shape.
                    # A create that resumes a session must tell a native worker so,
                    # or it greets the continued conversation as a fresh one.
                    transcript_context = self._launch(
                        state, agent, launch_decoration, resume=resume_session_id is not None
                    )
                except Exception as exc:
                    self._rollback_create(state, stages)
                    self._emit("error", state.id, {"phase": "tmux", "error": str(exc)})
                    raise GroveError(f"failed to set up tmux session: {exc}") from exc

            # Recorded on the SAME save that already closed create — a launch that
            # raised rolled the whole record away above, so there is no window where
            # a half-written context can survive.
            state = _replace(_touch(state), transcript_context=transcript_context)
            self._store.save(state)
            self._emit(
                "created",
                state.id,
                {
                    "title": request.title,
                    "agent": agent.name,
                    # The runtime facts ride the create event so a subscriber can
                    # surface the fallback (a degradation the user must see) or the
                    # default-config notice (informational) without re-reading the
                    # record. Empty string, not a missing key — the detail map is
                    # `dict[str, str]` and consumers treat blank as "nothing to say".
                    "runtime": state.runtime.value,
                    "runtime_fallback_reason": state.runtime_fallback_reason or "",
                    "runtime_notice": decision.notice or "",
                },
            )
            self._deliver_remote_initial_prompt(state, agent, initial_prompt)
            return state

    def _deliver_remote_initial_prompt(
        self, state: WorkspaceState, agent: AgentSpec, initial_prompt: str | None
    ) -> None:
        """Re-engage a freshly-created remote (mewbo) session with the user's first
        task, where the prompt can't ride a launch argv.

        A mewbo session's launch decoration is empty — the pane runs a bare shell
        and the session lives server-side — so its initial prompt is delivered
        through the SAME remote dispatch send_message uses; `/message` has no boot
        race. Best-effort by design: this runs AFTER the workspace is persisted, so
        a delivery failure must NOT roll back a successfully-created workspace — it
        is logged, and the user steers manually. A no-op for claude_code (the prompt
        already rode the launch) and for the empty-prompt case.
        """
        if not initial_prompt or agent.kind not in _REMOTE_STEERED_KINDS:
            return
        try:
            self._steer_remote(state, "message", initial_prompt)
        except (MewboError, GroveError) as exc:
            logger.warning(
                "initial prompt delivery to remote session for {} failed; "
                "workspace is created, steer manually: {}",
                state.id,
                exc,
            )

    def _admit_remote(self, agent: AgentSpec, request: CreateWorkspaceRequest) -> str:
        """The ``runtimes.<name>`` a remote create runs on, refused before any side effect.

        A remote workload is reachable only through its worker dialling the
        daemon, so a terminal agent, a daemon with no ``mailbox_url`` or a repo
        with no remote to clone from could only ever start a workload nobody can
        reach. Those refuse here, never at launch.
        """
        name = self._admit_remote_offline(agent, request)
        if self._git.origin_url() is None:
            raise CapabilityUnavailable("a remote workspace needs a git remote to clone from")
        self._push_token()
        return name

    def _admit_remote_offline(self, agent: AgentSpec, request: CreateWorkspaceRequest) -> str:
        """The config-only half of :meth:`_admit_remote`: no git, no credential read.

        Split out so the launch preview reports the same refusals per keystroke
        without a git subprocess; ``create`` still runs the whole admission.
        """
        resident = self._cfg.resident_runtimes
        name = request.remote_runtime
        if name is None:
            if len(resident) != 1:
                raise CapabilityUnavailable(
                    "name the remote runtime to create on: "
                    + (", ".join(resident) or "no runtimes are configured")
                )
            name = resident[0]
        if name not in resident:
            raise CapabilityUnavailable(f"runtimes.{name} is not a configured resident runtime")
        if not agent.native_for(request.native):
            raise CapabilityUnavailable(
                f"agent {agent.name!r} cannot run remotely: only a native session dials back"
            )
        if not self._cfg.daemon.mailbox_url:
            raise CapabilityUnavailable(
                "a remote workspace needs daemon.mailbox_url, the address its worker dials"
            )
        return name

    def _push_token(self) -> dict[str, str]:
        """The push credential a remote workload is handed, as its secret env; empty when off.

        Read from this process's environment at the moment of use, by the NAME
        ``worktree.push_token_env`` holds, so a committed config never holds the
        token. Without one, a remote that needs authentication refuses every
        push, which is every freeze, hibernate and stop (#1068).

        Raises:
            ConfigError: the variable is named but unset or empty, naming both
                it and the dotted path, before any side effect.
        """
        name = self._cfg.worktree.push_token_env
        if not name:
            return {}
        value = os.environ.get(name, "")
        if not value:
            raise ConfigError(
                f"worktree.push_token_env names {name}, which is not set in this "
                "process's environment"
            )
        return {PUSH_TOKEN_ENV: value}

    def _launch_remote(
        self,
        state: WorkspaceState,
        agent: AgentSpec,
        decoration: _Argv,
        runtime: str,
        *,
        resume: bool = False,
    ) -> WorkspaceState:
        """Start ``state``'s workload on ``runtime`` and return the record naming it.

        The worker clones the repository's remote and checks out the workspace
        branch (or creates it at ``base_commit``), so that commit must be pushed.
        ``resume`` tells the worker the decoration continues a session, so it
        seeds the transcript from the host before starting the provider.
        """
        spec = self._remote_spec(state, agent, decoration, runtime, resume=resume)
        return _replace(state, remote=self._runtimes.remote.launch(runtime, spec))

    def _remote_spec(
        self,
        state: WorkspaceState,
        agent: AgentSpec,
        decoration: _Argv,
        runtime: str,
        *,
        resume: bool = False,
    ) -> WorkspaceSpec:
        """The workload spec for ``state`` on ``runtime``, with a freshly minted worker bearer."""
        # Deferred like `_launch_spec`'s: the launch module mints credentials.
        from grove.core.native_launch import NativeLaunch  # noqa: PLC0415

        block = self._cfg.runtimes[runtime]
        initial_prompt, *owned = decoration
        # The same composition every host and container launch passes through,
        # so the sandboxed agent gets its provider settings and passthroughs.
        # The phase path is a host path; the worker publishes its own.
        composed = self._launch_env(state, agent)
        composed.pop(PhaseFile.PATH_ENV, None)
        # One rule splits it: a value the operator wrote into `AgentSpec.env` as a
        # literal may appear in the emitted spec; anything resolved from the
        # environment (a `${VAR}` reference in that same map, a `*_env` name,
        # this process's env) rides the private channel only, because it may be
        # a credential nobody chose to publish.
        deferred = agent.deferred_env()
        literal = {k: v for k, v in composed.items() if agent.env.get(k) == v and k not in deferred}
        resolved = {k: v for k, v in composed.items() if k not in literal}
        return NativeLaunch.remote_spec(
            workspace_id=state.id,
            image=block.image,
            provider=agent.kind,
            command=(*shlex.split(agent.command), *owned),
            initial_prompt=initial_prompt,
            mailbox_url=self._cfg.daemon.mailbox_url,
            repo_url=self._git.origin_url() or "",
            branch=state.branch,
            start_commit=state.base_commit,
            timeout_seconds=agent.native_timeout_seconds,
            resume=resume,
            agent_env=literal,
            agent_secret_env={**resolved, **self._push_token()},
        )

    def _add_worktree(self, resolved: ResolvedBranch, worktree: Path) -> None:
        """Issue the `git worktree add` for a worktree-placement create.

        NEW mode creates the branch with `-b` off its base (and sets the
        upstream afterward for a tracking plan); CHECKOUT mode attaches an
        existing branch. Root placement never reaches here — `create()` gates
        the call on placement. Setting upstream after `-b` (rather than
        `--track`) mirrors the most widely-deployed git's behavior, which
        varies across versions and config defaults; a stale remote ref would
        already have failed validation upstream.
        """
        if resolved.mode == BranchMode.NEW:
            self._git.worktree_add(
                worktree,
                new_branch=resolved.name,
                base=resolved.base_ref or "HEAD",
            )
            if resolved.tracks:
                self._git.branch_set_upstream(resolved.name, resolved.tracks)
        else:
            self._git.worktree_add(worktree, existing_branch=resolved.name)

    def _validate_branch_plan(self, resolved: ResolvedBranch) -> None:
        """Reconcile a resolved plan against live git state.

        Raises a typed ``BranchError`` subclass on conflict, returns
        silently when the plan is good. Always called *before* any
        worktree side effect, so a failure here leaves no rollback work.

        Per-mode rules:

        - **NEW** — branch name must not collide with any existing
          branch (local or remote, since a colliding remote would
          create an immediate ambiguity); base ref must resolve to a
          commit (branches, tags, and SHAs all accepted via ``rev-parse``).
        - **CHECKOUT** — branch name must exist locally; must not
          currently be checked out at another worktree (git itself
          would refuse the worktree add, but the typed error gives
          clients a structured way to surface the conflict).
        - **ROOT** — nothing to validate: Grove creates no branch and no
          worktree, it adopts whatever HEAD already points to. (resolved.name
          is the empty sentinel here, which the per-mode rules below would
          wrongly reject — so root short-circuits.)
        """
        if resolved.placement is Placement.ROOT:
            return
        if resolved.mode == BranchMode.NEW:
            if self._git.find_branch(resolved.name) is not None:
                raise BranchConflict(
                    f"branch {resolved.name!r} already exists; "
                    "use Existing to check it out, or pick a different name"
                )
            if resolved.base_ref and self._git.rev_parse(resolved.base_ref) is None:
                raise BranchNotFound(f"base ref {resolved.base_ref!r} does not exist")
        else:  # CHECKOUT
            info = self._git.find_branch(resolved.name)
            if info is None or info.kind != "local":
                raise BranchNotFound(
                    f"local branch {resolved.name!r} does not exist; use Auto or New to create one"
                )
            location = self._git.checkout_location(resolved.name)
            if location is not None:
                raise BranchAlreadyCheckedOut(name=resolved.name, worktree=location)

    # ─── branch read proxies (clients populate dropdowns from these) ───────

    def list_local_branches(self) -> tuple[BranchInfo, ...]:
        """Every local branch in the repo, with HEAD marker, upstream, and checkout site.

        Tuple, not list, because the return is a point-in-time snapshot —
        mutating it after the call would mislead the caller about live
        repo state. A fresh call rebuilds. Same shape for the remote
        helper below.
        """
        return tuple(self._git.list_local_branches())

    def list_remote_branches(self) -> tuple[BranchInfo, ...]:
        """Every remote-tracking branch (excluding ``origin/HEAD`` symref)."""
        return tuple(self._git.list_remote_branches())

    def current_branch(self) -> str | None:
        """The local branch HEAD points to, or ``None`` if HEAD is detached."""
        return self._git.current_branch()

    def default_branch(self) -> str:
        """Best-effort default branch (``origin/HEAD`` → ``init.defaultBranch`` → ``main``)."""
        return self._git.default_branch()

    # ─── post-launch runtime ─────────────────────────────────────────────────

    def git_for(self, state: WorkspaceState, *, runner_timeout: float | None = None) -> GitRepo:
        """The git reads for THIS workspace, run wherever its worktree actually lives.

        Every runtime but REMOTE shares this host's repository; a remote
        workspace's worktree and branch exist only in its workload, so its
        reads go to the worker, and an unreachable one raises ``GitError``
        rather than answering zero. ``runner_timeout`` lets a bounded reader
        tighten only its worker calls without changing lifecycle git work.
        """
        if state.runtime is not Runtime.REMOTE:
            return self._git
        remote = self._runtimes.remote

        def run(argv: list[str], timeout: float) -> WorktreeRead:
            try:
                return remote.run_in_worktree(state, argv, timeout=timeout)
            except GroveError as exc:
                raise GitError(f"workspace {state.id}'s worktree cannot be read: {exc}") from exc

        return GitRepo(Path(state.worktree_path), runner=run, runner_timeout=runner_timeout)

    def _runtime_for(self, state: WorkspaceState) -> WorkspaceRuntime:
        """What *state*'s PERSISTED runtime answers after launch.

        The post-launch twin of `_backend_for`: liveness, teardown, stop and
        attach live on the runtime (`core/workspace_runtime.py`), so the
        manager never names a container itself. Launch and provisioning stay
        here, beside `_backend_for`.
        """
        return self._runtimes.for_state(state)

    def pause(self, workspace_id: str, *, force: bool = False) -> WorkspaceState:
        state = self._store.get(workspace_id)
        if state.native:
            raise WorkspaceStateError(
                "a native session cannot be paused: the owned provider process "
                "holds its conversation; respawn or kill it instead"
            )
        # Asked BEFORE any side effect, which is the entire fix: git's own
        # refusal fires at step three, by which point the session is dead and the
        # container stopped, and neither is undone. `force` means the user has
        # already said discard, so the question is not worth a subprocess.
        clean = True if force else self.git_for(state).is_clean(Path(state.worktree_path))
        ensure_can_pause(state, clean=clean)
        try:
            tmux.kill_session(state.tmux_session, server=self._tmux_server(state))
        except Exception as exc:
            logger.warning("kill_session during pause failed: {}", exc)
        # ── container: stop AFTER the session (the pane's exec dies with
        # it) and BEFORE the worktree goes, since the worktree is the bind mount.
        # Killing that session is NOT what stops the agent — the host
        # pane is only a viewport onto a tmux inside the container, so `pause()`
        # signals the agent in its own namespace and waits for it first.
        # Best-effort: a container that will not stop must not block reclaiming
        # the worktree, which is what the user asked for.
        # Nothing to persist afterwards: a stop leaves the IDENTITY untouched
        # (the id is exactly what has to survive so resume can reuse it), and
        # the container's new substate is a live read, never a stored field.
        try:
            self._runtime_for(state).stop(state)
        except Exception as exc:
            logger.warning("container stop during pause failed: {}", exc)
        # Clear anyone still standing in the worktree before it is unlinked.
        # `tmux kill-session` only SIGHUPs each pane's own process group, which
        # misses a prompt-forked subshell; that survivor keeps the worktree as
        # its cwd, reparents to `systemd --user`, and spins a core forever once
        # the directory goes away.
        reap_cwd_holders(Path(state.worktree_path))
        try:
            self._git.worktree_remove(Path(state.worktree_path), force=force)
        except Exception as exc:
            self._emit("error", state.id, {"phase": "pause.worktree_remove", "error": str(exc)})
            raise GroveError(
                f"could not remove worktree (use force=True to discard changes): {exc}"
            ) from exc

        new_state = _replace(
            state,
            status=WorkspaceStatus.PAUSED,
            paused_at=_utcnow(),
            updated_at=_utcnow(),
            error_detail=None,
        )
        self._store.save(new_state)
        self._emit("paused", state.id)
        return new_state

    def fork(
        self,
        workspace_id: str,
        *,
        agent_name: str | None = None,
        created_by: str = LOCAL_SUBJECT,
        created_issuer: str = "",
    ) -> WorkspaceState:
        """Create a new workspace whose agent starts from a copy of this one's conversation.

        The source workspace and its session are left running. The fork gets
        its own worktree on a new branch cut from the source's branch, the same
        agent and session mode, and the session the source is using right now
        (`_todo_session_id`, so a Codex workspace or a rotated Claude id still
        resolves). Uncommitted changes in the source do not carry over.

        Naming another agent moves the conversation to it. An agent of the same
        kind forks as before. An agent of another kind is seeded from the
        source's message spine, and launches in its own default session mode.

        Args:
            workspace_id: The workspace whose conversation is copied.
            agent_name: The agent the fork runs, or ``None`` for the source's own.
            created_by: The subject recorded as the new workspace's creator.
            created_issuer: The OIDC issuer that vouched for ``created_by``, or
                empty for this host's own user.

        Returns:
            The new workspace.

        Raises:
            AgentSessionNotFound: The source has no session to copy.
            ResumeNotSupported: The source is not on this host, or its agent
                cannot fork (see
                `CreateWorkspaceRequest.fork_session`).
        """
        source = self._store.get(workspace_id)
        if source.runtime is not Runtime.HOST:
            # The provider reads the source transcript, which only a host session keeps here.
            raise ResumeNotSupported(
                f"workspace {source.id} runs on {source.runtime.value}; only a host workspace "
                "can be forked"
            )
        session_id = self._todo_session_id(source)
        if not session_id:
            raise AgentSessionNotFound(f"workspace {source.id} has no agent session to fork")
        subpath = source.project_subpath
        same_agent = agent_name is None or agent_name == source.agent_name
        request = CreateWorkspaceRequest(
            agent_name=source.agent_name if same_agent else agent_name,
            title=f"{source.title[:113]} (fork)",
            description=f"Forked from {source.title} ({source.id})",
            branch_plan=AutoBranch(base_ref=source.branch),
            runtime=Runtime.HOST,
            # The source's session mode belongs to the source's agent.
            native=source.native if same_agent else None,
            brief=source.brief,
            resume_session_id=session_id,
            fork_session=True,
            project_cwd=Path(source.repo_root) / subpath if subpath else None,
        )
        return self.create(request, created_by=created_by, created_issuer=created_issuer)

    def resume(self, workspace_id: str) -> WorkspaceState:
        state = self._store.get(workspace_id)
        ensure_can_resume(state)
        agent = self._cfg.find_agent(state.agent_name)
        if agent is None:
            raise GroveError(
                f"agent {state.agent_name!r} no longer present in config; "
                "edit your config or kill this workspace"
            )
        agent.launch_env(os.environ)  # refuse before the worktree is re-added

        # Resume *continues* the same agent session, so reuse the persisted id —
        # Claude Code re-opens that transcript. respawn() takes the other branch
        # (a fresh id for a brand-new session); this is the one place that choice
        # is made, so the two verbs can't drift.
        #
        # One rule: continue what EXISTS, mint what doesn't. Flip to the
        # tool's resume flag only when the pinned session has ALREADY materialized
        # (a transcript is on disk) and the kind can resume by id — else keep the
        # mint form, so a resume-created codex workspace doesn't relaunch a bare
        # `codex` (new thread, stale pin) and a never-materialized minted claude id
        # keeps `--session-id` so it can still mint fresh. Materialization is
        # checked BEFORE the worktree is recreated; transcripts outlive worktrees
        # (they live under the encoded-cwd projects folder), so the check is valid.
        resume = agent.kind in _RESUMABLE_KINDS and self._pinned_session_materialized(agent, state)
        launch_decoration = self._compose_launch(
            agent, state.agent_session_id, state=state, resume=resume, native=state.native
        )

        worktree = Path(state.worktree_path)
        try:
            self._git.worktree_add(worktree, existing_branch=state.branch)
        except Exception as exc:
            self._emit("error", state.id, {"phase": "resume.worktree_add", "error": str(exc)})
            raise GroveError(f"could not recreate worktree: {exc}") from exc

        init_changes: dict[str, object] = {}
        if self._cfg.init_script.run_on_resume:
            init_enabled = self._init_enabled(state)
            init_log = paths.init_log_path(state.id)
            init_started = _utcnow()
            init = _InitRun()
            if init_enabled:
                init = self._run_init_script(state=state, worktree=worktree, log_path=init_log)
            # Same single decision create makes — a raise from the init call is
            # no longer fatal on its own, so `fail_fast: false` resumes into a
            # workspace whose init failed instead of dropping the worktree.
            abort = self._init_abort_detail(
                init, log_path=init_log, rollback="the recreated worktree was removed on resume"
            )
            if abort is not None:
                self._git.worktree_remove(worktree, force=True)
                raise GroveError(abort)
            init_changes = dict(_init_outcome(init_enabled, init.rc, init_started, init_log))

        # ── container: the worktree (the bind mount) exists again, so the
        # container comes back BEFORE the agent is launched into it, and a
        # failure here is fatal — launching an agent into a container that is
        # not there is not a degraded resume, it is a broken one — unwinding the
        # worktree exactly like a launch failure. The persisted runtime is READ,
        # never re-resolved: flipping the cascade default must not move a paused
        # workspace into a container.
        try:
            state = self._ensure_runtime(state, promote=False)
        except GroveError:
            self._git.worktree_remove(worktree, force=True)
            raise

        try:
            transcript_context = self._launch(state, agent, launch_decoration, resume=resume)
        except Exception as exc:
            # A partially-started launch can already have shells in the
            # worktree; see `pause`.
            reap_cwd_holders(worktree)
            self._git.worktree_remove(worktree, force=True)
            self._emit("error", state.id, {"phase": "resume.tmux", "error": str(exc)})
            raise GroveError(f"could not start tmux session: {exc}") from exc

        new_state = _replace(
            state,  # already carries this launch's container + provision trio
            status=WorkspaceStatus.RUNNING,
            paused_at=None,
            updated_at=_utcnow(),
            error_detail=None,
            transcript_context=transcript_context,
            **init_changes,
        )
        self._store.save(new_state)
        self._emit("resumed", state.id)
        return new_state

    def freeze(self, workspace_id: str) -> WorkspaceState:
        """Suspend an idle RUNNING workspace's runtime in place; the next message thaws it.

        Unlike ``pause`` this keeps the worktree and the agent's process state,
        so a dirty tree is no reason to refuse. Idempotent: freezing a frozen or
        not-running workspace returns it unchanged.

        Raises:
            ContainerError: The runtime could not be suspended; nothing is recorded.
        """
        state = self._store.get(workspace_id)
        if state.status is not WorkspaceStatus.RUNNING or state.frozen_at is not None:
            return state
        self._runtime_for(state).freeze(state)
        frozen = _replace(state, frozen_at=_utcnow(), updated_at=_utcnow())
        self._store.save(frozen)
        self._emit("frozen", state.id)
        return frozen

    def thaw(self, workspace_id: str) -> WorkspaceState:
        """Resume a frozen workspace's runtime. A no-op for one that is not frozen.

        Raises:
            ContainerError: The runtime could not be resumed; it stays frozen.
        """
        state = self._store.get(workspace_id)
        if state.frozen_at is None:
            return state
        if state.hibernated_at is not None:
            return self._wake(state)
        try:
            handle = self._runtime_for(state).thaw(state)
        except ContainerError:
            if not self._workload_gone(state):
                raise
            # The platform lost the frozen workload (a host reboot under a
            # memory-resident pause, an expiry). Its branch was pushed before
            # the freeze, so a fresh workload on it is the whole remedy.
            logger.warning("frozen workload of {} is gone; starting a fresh one", state.id)
            self._store.save(_replace(state, frozen_at=None))
            return self.respawn(workspace_id)
        now = _utcnow()
        thawed = _replace(
            state,
            frozen_at=None,
            thawed_at=now,
            updated_at=now,
            remote=handle if handle is not None else state.remote,
        )
        self._store.save(thawed)
        self._emit("thawed", state.id, {"frozen_at": state.frozen_at.isoformat()})
        return thawed

    def hibernate(self, workspace_id: str) -> WorkspaceState:
        """Release a frozen REMOTE workspace's workload to a stored snapshot.

        A no-op for a workspace that is not frozen, already hibernated, or on a
        runtime that cannot hibernate: those stay frozen, which is the whole
        contract for them.

        Raises:
            ContainerError: A step failed; the workspace stays frozen.
        """
        state = self._store.get(workspace_id)
        if state.frozen_at is None or state.hibernated_at is not None:
            return state
        if state.runtime is not Runtime.REMOTE or state.remote is None:
            return state
        remote = self._runtimes.remote
        try:
            remote.hibernating(state.remote)
        except CapabilityUnavailable:
            return state
        if state.pending_snapshot is not None:
            # This worker is about to produce a newer recovery point. Keeping
            # the older, never-confirmed one would orphan its only reference.
            remote.hibernating(state.pending_snapshot).forget(state.pending_snapshot)
            state = _replace(state, pending_snapshot=None)
        handle = remote.hibernate(state)
        hibernated = _replace(state, remote=handle, hibernated_at=_utcnow(), updated_at=_utcnow())
        self._store.save(hibernated)
        self._emit("hibernated", state.id)
        return hibernated

    def _wake(self, state: WorkspaceState) -> WorkspaceState:
        """Restore a hibernated workspace from its snapshot, continuing its session.

        The snapshot keeps the workload's filesystem, the worker's home and its
        transcript included, so the pinned session is resumed rather than
        minted; the worker finds the worktree already there and skips its clone.
        """
        agent = self._cfg.find_agent(state.agent_name)
        if agent is None or state.remote is None:
            raise GroveError(f"workspace {state.id} cannot be woken: its agent is not configured")
        resume = bool(state.agent_session_id) and agent.kind in _RESUMABLE_KINDS
        decoration = self._compose_launch(
            agent, state.agent_session_id, state=state, native=True, resume=resume
        )
        spec = self._remote_spec(state, agent, decoration, state.remote.runtime, resume=resume)
        handle = self._runtimes.remote.wake(state, spec)
        now = _utcnow()
        woken = _replace(
            state,
            remote=handle,
            frozen_at=None,
            hibernated_at=None,
            thawed_at=now,
            updated_at=now,
            # A create acceptance is not proof that the restored worker reached
            # the daemon. Keep the snapshot until its first owner registration
            # confirms that edge; no timer may discard an unconfirmed recovery.
            pending_snapshot=state.remote,
        )
        self._store.save(woken)
        self._emit("thawed", state.id, {"frozen_at": (state.frozen_at or now).isoformat()})
        return woken

    def confirm_wake(self, workspace_id: str) -> None:
        """Forget a restored snapshot after its worker has registered once.

        A pending snapshot is the only durable copy of a hibernated worker's
        home until this edge arrives. Clearing it only after ``forget`` succeeds
        makes a failed registry delete retryable on a later registration, and a
        daemon restart retains the same obligation.
        """
        state = self._store.get(workspace_id)
        snapshot = state.pending_snapshot
        if snapshot is None:
            return
        self._runtimes.remote.hibernating(snapshot).forget(snapshot)
        # Cleanup runs asynchronously from registration, so a concurrent kill
        # may have removed the record while the registry call was in flight.
        # Re-read before clearing to avoid writing a deleted workspace back.
        current = self._store.get(workspace_id)
        if current.pending_snapshot != snapshot:
            return
        self._store.save(_replace(current, pending_snapshot=None, updated_at=_utcnow()))

    def record_mirrored_transcript(self, workspace_id: str, agent_cwd: str) -> None:
        """Point a REMOTE workspace's transcript reads at the host mirror.

        A remote worker that mirrors its transcript (``transcripts=1`` at
        registration) lays the files out under this workspace's own agent
        config dir, so from its first registration every host reader resolves
        them through the ordinary :class:`TranscriptContext`, the same bridge a
        container's mount table answers. ``agent_cwd`` is the WORKLOAD's cwd,
        the one its provider encoded into the transcript's folder name, which
        only the worker can know. Recorded once; a later registration with the
        same answer is a no-op, and a non-remote workspace is left alone, since
        its context was decided by its launch backend.
        """
        state = self._store.get(workspace_id)
        if state.runtime is not Runtime.REMOTE:
            return
        context = TranscriptContext(
            config_dir=str(paths.agent_workspace_config_dir(state.id)), agent_cwd=agent_cwd
        )
        if state.transcript_context == context:
            return
        self._store.save(_replace(state, transcript_context=context, updated_at=_utcnow()))

    def mirrored_transcripts(
        self, workspace_id: str, session_id: str
    ) -> tuple[tuple[str, int], ...]:
        """``(relative_path, size)`` of every host-mirrored file of a REMOTE session.

        What a fresh workload copies into its home before it resumes the
        session, located the way every host reader locates them (the
        adapter, inside :meth:`transcript_scope`) and placed relative to the
        mirror root. Empty for a non-remote workspace, for any session but the
        record's own, and before anything was mirrored.
        """
        state = self._store.get(workspace_id)
        ctx = state.transcript_context
        if (
            state.runtime is not Runtime.REMOTE
            or ctx is None
            or ctx.config_dir is None
            or not ctx.agent_cwd
            or session_id != state.agent_session_id
        ):
            return ()
        root = Path(ctx.config_dir).resolve()
        with self.transcript_scope(state):
            found = get_adapter(self.effective_kind(state)).locate_transcripts(
                Path(ctx.agent_cwd), session_id
            )
        out: tuple[tuple[str, int], ...] = ()
        for path in found:
            try:
                out += ((path.resolve().relative_to(root).as_posix(), path.stat().st_size),)
            except (OSError, ValueError):
                continue
        return out

    def _workload_gone(self, state: WorkspaceState) -> bool:
        """Whether a REMOTE workspace's platform confidently reports its workload absent."""
        if state.runtime is not Runtime.REMOTE or state.remote is None:
            return False
        try:
            found = self._runtimes.remote.driver(state.remote).status(state.remote)
        except GroveError:
            return False
        return found is RuntimeState.ABSENT

    def kill(self, workspace_id: str, *, delete_branch: bool | None = None) -> None:
        """Tear down the workspace's tmux session (always) and worktree.

        For worktree placement the worktree is always removed; the local
        branch is deleted only when ``delete_branch`` is True. Default
        (``None``) resolves from ``state.branch_provenance``:
        ``GROVE_CREATED`` → True (Grove made the branch; safe to drop),
        ``USER_ATTACHED`` → False (the user's pre-existing branch stays).

        For **root** placement the worktree IS the repo root and the branch is
        the live checkout, so kill never removes the directory and never deletes
        the branch — even if the caller passes ``delete_branch=True``. It only
        stops the session and forgets the record.

        **Remote branches are never touched.** Period — there is no flag
        to opt into remote deletion. That's ``git push --delete``
        territory and stays in the user's shell, with their own
        credentials. Best-effort on each step; a failure on one stage
        does not prevent later stages from running — but it IS reported:
        the ``killed`` event's ``branch_deleted`` is the outcome (not the
        request) and a ``residue`` key names every stage that failed, because
        the record that could otherwise be used to find the leftovers is
        deleted a line later.

        **One failure is not forgiven: a container teardown that did not
        happen**. Every other stage fails toward something the user can
        still see and fix by hand — a worktree on disk, a branch that stayed.
        A container Grove cannot remove is nameable only through this record, so
        deleting the record would leave it running and unreachable forever. The
        workspace is kept as ERROR carrying the reason and this raises instead.
        """
        state = self._store.get(workspace_id)
        ensure_can_kill(state)
        # Recorded so a kill whose process dies is FINISHED at daemon start: a
        # half-killed workspace has already lost the session its user reached it by.
        with Stages.run("kill", workspace_id) as stages:
            stages.enter("teardown")
            self._kill(state, delete_branch=delete_branch)

    def _kill(self, state: WorkspaceState, *, delete_branch: bool | None) -> None:
        """The body of :meth:`kill`, run under its recorded stage."""
        is_root = state.placement is Placement.ROOT
        if delete_branch is None:
            delete_branch = state.grove_owns_branch
        if is_root:
            # Hard override: the repo root is never Grove's to remove and the
            # live branch is never Grove's to delete, whatever the caller asks.
            delete_branch = False

        try:
            tmux.kill_session(state.tmux_session, server=self._tmux_server(state))
        except Exception as exc:
            logger.warning("kill_session during kill failed: {}", exc)
        # ── container: tmux-first, then the container, then the worktree.
        # Removing a container out from under a live `docker exec` wedges the
        # TTY, and the worktree is the container's bind mount — so this is the
        # only correct position for it, not merely a convenient one.
        # Remembered rather than merely logged: the record is the only thing on
        # this host that can still NAME this container, so dropping it below
        # would strand a running container that nothing — no verb, no sweep —
        # can ever find again.
        teardown_error = self._runtime_for(state).teardown(state).failure
        if teardown_error is not None:
            logger.warning("container teardown during kill failed: {}", teardown_error)
        branch_deleted, residue = self._drop_git_artifacts(
            state, is_root=is_root, delete_branch=delete_branch
        )
        if teardown_error is not None:
            # Everything else already ran — this is the one failure that must not
            # end in a forgotten record, so the workspace survives as ERROR
            # carrying the reason, and `kill` (which accepts every status) is the
            # retry. Its logs are kept for the same reason a rolled-back init's
            # are: they are what the failure has to be diagnosed from.
            detail = f"container teardown failed: {teardown_error}"
            self._record_error(state, detail)
            self._emit("error", state.id, {"phase": "kill.container", "error": teardown_error})
            raise GroveError(
                f"{detail}; the workspace record was KEPT so the container can still be "
                "named — fix the cause and run kill again"
            )
        # Only the init log goes: it is the user's own script output, and
        # re-running init regenerates it. The PROVISION log stays — it is the
        # sole record of what the container path decided silently, and a killed
        # container cannot be re-run to produce it again, so dropping it here
        # destroyed the one artifact a user debugging that container needs.
        _drop_init_log(state.id)
        self._revoke_worker_credential(state)
        self._store.delete(state.id)
        self._last_reconciled_status.pop(state.id, None)
        killed_detail = {"branch_deleted": "true" if branch_deleted else "false"}
        if residue:
            # Names the stages that did NOT happen, so a caller can tell a clean
            # teardown from one that left work behind. `branch_deleted` reports
            # the OUTCOME for the same reason: it used to echo the *intent*, so a
            # `git branch -D` that failed still announced a deleted branch and
            # the one surface that could have said otherwise said nothing.
            killed_detail["residue"] = ",".join(residue)
        self._emit("killed", state.id, killed_detail)

    def _drop_git_artifacts(
        self, state: WorkspaceState, *, is_root: bool, delete_branch: bool
    ) -> tuple[bool, Sequence[str]]:
        """Remove `kill`'s git-side leftovers; report what actually went.

        Best-effort by contract — a failed worktree removal must not stop the
        branch delete, since each leaves a different, separately fixable thing
        behind. But best-effort is not the same as unreported: `kill` deletes the
        record right after this, and the record is what a user would otherwise
        use to find the leftovers, so the outcome has to leave here with the
        caller. Returns whether the branch is really gone, plus the names of the
        stages that failed.
        """
        residue: list[str] = []
        branch_deleted = False
        if not is_root:
            # See `pause`: strand nobody on a cwd that is about to be unlinked.
            reap_cwd_holders(Path(state.worktree_path))
            try:
                self._git.worktree_remove(Path(state.worktree_path), force=True)
            except Exception as exc:
                residue.append("worktree")
                logger.warning("worktree_remove during kill failed: {}", exc)
        if delete_branch:
            try:
                self._git.branch_delete(state.branch, force=True)
                branch_deleted = True
            except Exception as exc:
                residue.append("branch")
                logger.warning("branch_delete during kill failed: {}", exc)
        if not is_root:
            try:
                self._git.worktree_prune()
            except Exception as exc:
                residue.append("worktree_prune")
                logger.warning("worktree_prune during kill failed: {}", exc)
        return branch_deleted, residue

    @staticmethod
    def _validated_title(title: str) -> str:
        """A title, stripped and checked. Raises rather than returning a flag —
        an invalid title is a caller error, not a state the record may hold."""
        stripped = title.strip()
        if not stripped:
            raise WorkspaceStateError("title must not be empty")
        if len(stripped) > 120:
            raise WorkspaceStateError("title must be 120 characters or fewer")
        return stripped

    @staticmethod
    def _normalized_description(description: str | None) -> str | None:
        """A description as the record stores it: stripped, with empty and
        ``None`` collapsing to ``None`` so "cleared" has exactly one
        representation and a no-op re-clear compares equal."""
        if description is None:
            return None
        stripped = description.strip()
        if len(stripped) > 2000:
            raise WorkspaceStateError("description must be 2000 characters or fewer")
        return stripped or None

    def update(
        self,
        workspace_id: str,
        *,
        title: str | _Unset = _UNSET,
        description: str | None | _Unset = _UNSET,
        share: bool | _Unset = _UNSET,
        # The daemon resolves the project policy before invoking this manager.
        # A future CLI/MCP sharing entry point must do the same or it deliberately
        # mints a non-expiring link when this remains `_UNSET`.
        share_ttl_seconds: int | None | _Unset = _UNSET,
        share_session_id: str | _Unset = _UNSET,
        worktree: str | None | _Unset = _UNSET,
        base: str | _Unset = _UNSET,
        session: str | _Unset = _UNSET,
    ) -> WorkspaceState:
        """Edit what Grove records about a workspace: the one seam for every correction.

        ``worktree``, ``base`` and ``session`` CORRECT what Grove inferred at
        create and can no longer see for itself. An agent started at the repo
        root routinely runs ``git worktree add`` and carries on there, and from
        then on the changes, the branch and the commits Grove shows describe a
        checkout nobody is working in.

        - ``worktree`` names the worktree the changes now live in. It must be a
          worktree of this repository. ``None`` or ``""`` clears the correction.
          It is stored as ``work_path`` and read by the git-facing reads only;
          ``worktree_path`` is identity and is never rewritten (the phase file,
          the tmux cwd, attachments and kill key on it). The branch shown then
          follows that worktree's live HEAD.
        - ``base`` re-anchors "since created": it sets ``base_branch`` to the
          ref and ``base_commit`` to the commit it resolves to right now.
        - ``session`` pins the primary agent session, exactly as
          :meth:`remap_session` does. It resolves before anything is written.

        Otherwise metadata-only — never touches the worktree, the tmux session, or
        the branch. Title is the slug seed for the worktree path and tmux
        session name *at create time*; both are persisted strings after
        that and renaming the title does NOT rebuild them. The user keeps
        the on-disk worktree dir and the live tmux session they already
        have; only the displayed title changes.

        Sentinel semantics: ``_UNSET`` (the default) means "leave alone".
        ``title="..."`` sets a new title (must be 1..120 chars after
        stripping). ``description=None`` or ``description=""`` clears it
        (stored as None — empty string and None are equivalent and we
        normalize on write). ``description="..."`` sets it.

        ``share=True`` mints a public capability token (and ``share=False``
        clears it), which is what makes the workspace readable through the
        daemon's unauthenticated ``/public`` namespace. It lives here rather
        than on a ``share()`` method of its own because this method already
        owns all four things such a method would need: the ORPHANED gate, the
        read-modify-write against persisted state, the no-op short-circuit, and
        the ``updated`` event. A second copy of those is how two mutation paths
        drift.

        Enabling is IDEMPOTENT — an already-shared workspace keeps the token it
        has, so re-enabling never invalidates a link somebody is already
        holding. Disabling clears it outright, which permanently kills that
        link; a later re-share mints a fresh one rather than resurrecting it.

        **Minting a token also PINS the transcript the link will show**, to the
        workspace's session as resolved at that moment
        (:meth:`_todo_session_id`). A link is a capability handed to somebody
        who cannot see this record, so what it renders must not change identity
        under them — and derived at read time it does, three ways: a respawn
        mints a new session id, adoption can promote a different one, and under
        ROOT placement the scan cwd is the shared repo root holding every other
        workspace's transcript. Revoking clears the pin with the token.

        ``share_session_id`` RE-PINS explicitly, and it is the only way to move
        a live link: enabling is idempotent, so re-sharing an already-shared
        workspace cannot re-pin by itself, and that silence is deliberate —
        clicking "share" twice must not quietly change what a circulated URL
        shows. It resolves through :meth:`_resolve_session_ref` (unique prefix,
        kind-checked, no birth-gate) BEFORE any write, exactly like
        ``remap_session``, and requires ``share=True`` because a pin without a
        link is a claim about nothing.

        Refuses if every arg is unset (nothing to do) and if the workspace is
        ORPHANED (worktree gone; record headed for kill). Emits an ``"updated"``
        event with ``title_changed`` / ``description_changed`` / ``share_changed``
        / ``share_session_changed`` flags so subscribers know what shifted
        without diffing themselves. The event carries only the FLAGS, never the
        token — an event bus fans out to subscribers with no business holding a
        credential. The pinned session id is not a credential and rides the
        ordinary state view, but it is still not on the event: a subscriber that
        needs it re-reads the record, the same rule ``share_changed`` follows.
        """
        if all(
            isinstance(value, _Unset)
            for value in (title, description, share, worktree, base, session)
        ):
            raise WorkspaceStateError(
                "update requires at least one of title, description, share, worktree, base, session"
            )
        if not isinstance(share_ttl_seconds, _Unset) and share is not True:
            raise WorkspaceStateError("share_ttl_seconds requires share=True")
        if not isinstance(share_session_id, _Unset) and share is not True:
            raise WorkspaceStateError("share_session_id requires share=True")
        if (
            not isinstance(share_ttl_seconds, _Unset)
            and share_ttl_seconds is not None
            and share_ttl_seconds <= 0
        ):
            raise WorkspaceStateError("share_ttl_seconds must be positive")
        # Project policy is resolved at the daemon boundary, where the repo-wide
        # policy belongs. The manager only stamps its result onto a newly issued
        # capability, keeping existing links fixed when the policy later changes.
        # Read persisted state for the write path (preserves the persisted
        # intent — RUNNING/PAUSED/ERROR — that the store can round-trip),
        # AND a reconciled view for the validation path so ORPHANED is
        # rejected even though the persisted intent is still RUNNING.
        persisted = self._store.get(workspace_id)
        ensure_can_update(self._reconcile_status(persisted))

        changes: dict[str, object] = {}
        title_changed = False
        if not isinstance(title, _Unset):
            new_title = self._validated_title(title)
            if new_title != persisted.title:
                changes["title"] = new_title
                title_changed = True

        description_changed = False
        if not isinstance(description, _Unset):
            new_description = self._normalized_description(description)
            if new_description != persisted.description:
                changes["description"] = new_description
                description_changed = True

        share_changed = False
        share_session_changed = False
        if not isinstance(share, _Unset):
            share_changes = self._share_changes(
                persisted,
                enabled=share,
                ttl_seconds=share_ttl_seconds,
                session_ref=share_session_id,
            )
            changes.update(share_changes)
            share_changed = "share_token" in share_changes
            share_session_changed = "share_session_id" in share_changes

        changes.update(self._correction_changes(persisted, worktree=worktree, base=base))

        if not isinstance(session, _Unset):
            # Last of the validations and first of the writes: a bad session ref
            # raises here, before any of the changes above is saved.
            persisted = self.remap_session(workspace_id, session)

        if not changes:
            # Nothing actually changed (caller passed the same values).
            # Return current state, do not bump updated_at, do not emit.
            return persisted

        new_state = _replace(persisted, updated_at=_utcnow(), **changes)
        self._store.save(new_state)
        if title_changed:
            self._rename_agent_session(new_state)
        self._emit(
            "updated",
            new_state.id,
            {
                "title_changed": "true" if title_changed else "false",
                "description_changed": "true" if description_changed else "false",
                "share_changed": "true" if share_changed else "false",
                "share_session_changed": "true" if share_session_changed else "false",
                "work_path_changed": "true" if "work_path" in changes else "false",
                "base_changed": "true" if "base_commit" in changes else "false",
            },
        )
        return new_state

    def _correction_changes(
        self,
        state: WorkspaceState,
        *,
        worktree: str | None | _Unset,
        base: str | _Unset,
    ) -> dict[str, object]:
        """The field changes a worktree or base correction amounts to.

        Args:
            state: The workspace as persisted.
            worktree: The corrected worktree, ``None`` / ``""`` to clear it, or
                unset to leave it.
            base: The ref to re-anchor "since created" on, or unset to leave it.

        Returns:
            The fields that differ from ``state``; empty when nothing moves.

        Raises:
            WorkspaceStateError: The worktree is not one of this repository's,
                or the base names no commit.
        """
        changes: dict[str, object] = {}
        if not isinstance(worktree, _Unset):
            work_path = self._resolved_work_path(state, worktree)
            if work_path != state.work_path:
                changes["work_path"] = work_path
        if not isinstance(base, _Unset):
            base_commit = self._git.rev_parse(base)
            if base_commit is None:
                raise WorkspaceStateError(
                    f"base {base!r} does not name a commit in this repository"
                )
            if (base, base_commit) != (state.base_branch, state.base_commit):
                changes["base_branch"] = base
                changes["base_commit"] = base_commit
        return changes

    def _resolved_work_path(self, state: WorkspaceState, worktree: str | None) -> str | None:
        """Validate a corrected worktree and return what to store for it.

        Args:
            state: The workspace being corrected.
            worktree: Any path inside the worktree the changes live in, or
                ``None`` / ``""`` to clear the correction.

        Returns:
            The worktree's canonical top-level path, or ``None`` when cleared or
            when it is the workspace's own ``worktree_path``.

        Raises:
            WorkspaceStateError: The workspace is remote, the path is not in a
                git worktree, or that worktree belongs to another repository.
        """
        if not worktree:
            return None
        if state.runtime is Runtime.REMOTE:
            raise WorkspaceStateError("a remote workspace's worktree is not on this host")
        top = GitRepo.detect_root(Path(worktree).expanduser())
        if top is None:
            raise WorkspaceStateError(f"{worktree} is not inside a git worktree")
        if top not in {path.resolve() for path in self._git.worktree_paths()}:
            raise WorkspaceStateError(f"{top} is not a worktree of {self._repo_root}")
        return None if top == Path(state.worktree_path).resolve() else str(top)

    def _changes_branch(self, state: WorkspaceState) -> str:
        """The branch the workspace's changes are on.

        Args:
            state: The workspace being read.

        Returns:
            The live HEAD of a corrected worktree (``work_path``), else the
            recorded branch. A detached or unreadable worktree keeps the
            recorded name.
        """
        if state.work_path is None:
            return state.branch
        try:
            return GitRepo(state.changes_root).current_branch() or state.branch
        except Exception as exc:
            logger.debug("changes branch({}) failed: {}", state.id, exc)
            return state.branch

    def attach_ticket(self, workspace_id: str, selector: TicketSelector) -> WorkspaceState:
        """Manually associate a ticket with a workspace (the branch-parse override).

        Idempotent by ``(provider, id)``: re-attaching the same ticket is a
        no-op. A pull request is attached the same way, by the same selector
        carrying ``kind="pull_request"`` — one list, no parallel PR surface. The
        key stays ``(provider, id)`` because that is what the forge links on, so
        re-attaching a ref whose ``kind`` was wrong (a branch parse assumed
        ``issue``) CORRECTS it in place rather than silently keeping the stale
        kind or growing a duplicate row.

        The ref is stored bare (provider + id + kind) — display enrichment
        (title/status) is the daemon's on-demand fetch, never persisted here, so
        attach stays pure and offline-safe. Permitted in any status except
        ORPHANED (same gate as ``update`` — a doomed record gains nothing).

        Seeds the phase file with an entry for the newly attached key
        (:meth:`PhaseFile.seed`, best-effort) right after the store save, so an
        agent that attaches a ticket mid-task finds the key already there
        instead of composing it. Deliberately NOT mirrored on
        :meth:`detach_ticket` — see that method's docstring, and
        :meth:`PhaseFile.seed`'s, for why a detached entry is left standing.
        """
        persisted = self._store.get(workspace_id)
        ensure_can_update(self._reconcile_status(persisted))
        key = (selector.provider, selector.id)
        matched = [r for r in persisted.ticket_refs if (r.provider, r.id) == key]
        if matched and all(r.kind == selector.kind for r in matched):
            return persisted
        new_ref = TicketRef(provider=selector.provider, id=selector.id, kind=selector.kind)
        new_refs = [
            *(r for r in persisted.ticket_refs if (r.provider, r.id) != key),
            new_ref,
        ]
        new_state = _replace(persisted, updated_at=_utcnow(), ticket_refs=new_refs)
        self._store.save(new_state)
        PhaseFile.seed(new_state.worktree_path, PhaseFile.key_for(new_state.id), [new_ref.key])
        self._emit(
            "updated",
            new_state.id,
            {"ticket_attached": f"{selector.provider}:{selector.id}"},
        )
        return new_state

    def attach_link(self, workspace_id: str, link: str) -> WorkspaceState:
        """Attach whatever a human typed — a URL, ``#42``, ``42``, ``owner/repo#42``.

        The one seam between raw text and :meth:`attach_ticket`: the repo's
        provider registry resolves the link (inferring provider and issue-vs-PR)
        and the attach itself is unchanged, so every surface that accepts a
        pasted link gets identical parsing, identical ambiguity refusal, and
        identical idempotency. Raises ``TicketLinkError`` /
        ``TicketLinkAmbiguous`` before touching the store.
        """
        return self.attach_ticket(workspace_id, self.ticket_providers.resolve_link(link))

    def detach_ticket(self, workspace_id: str, provider: str, ticket_id: str) -> WorkspaceState:
        """Remove a ticket association. Idempotent — a missing ref is a no-op."""
        persisted = self._store.get(workspace_id)
        ensure_can_update(self._reconcile_status(persisted))
        new_refs = [
            r for r in persisted.ticket_refs if not (r.provider == provider and r.id == ticket_id)
        ]
        if len(new_refs) == len(persisted.ticket_refs):
            return persisted
        new_state = _replace(persisted, updated_at=_utcnow(), ticket_refs=new_refs)
        self._store.save(new_state)
        self._emit("updated", new_state.id, {"ticket_detached": f"{provider}:{ticket_id}"})
        return new_state

    # ─── artifacts ──────────────────────────────────────────────────────────

    def _artifact_files(self, state: WorkspaceState) -> ArtifactFiles:
        """The validator for one workspace: its checkout, the project, the host roots."""
        extra = (Path(root).expanduser() for root in self._cfg.artifacts.roots)
        return ArtifactFiles((Path(state.worktree_path), self._repo_root, *extra))

    def attach_artifact(
        self, workspace_id: str, target: str, title: str | None = None
    ) -> WorkspaceState:
        """Attach a file or a link to a workspace as one of its artifacts.

        Idempotent by target: attaching the same file or URL again changes
        nothing, and attaching it with a different title renames that row
        instead of adding a second one.

        Args:
            workspace_id: The workspace to attach to.
            target: An ``http(s)`` URL or a file path. A relative path
                resolves against the workspace checkout.
            title: Optional label. ``None`` keeps a title already stored.

        Returns:
            The updated workspace state.

        Raises:
            ArtifactInvalid: The target is not an http(s) link, or not a
                regular file under an allowed directory.
            WorkspaceStateError: The workspace is ORPHANED.
        """
        persisted = self._store.get(workspace_id)
        ensure_can_update(self._reconcile_status(persisted))
        ref = self._artifact_files(persisted).resolve(
            target, base=Path(persisted.worktree_path), title=title
        )
        current = next((r for r in persisted.artifact_refs if r.id == ref.id), None)
        if current is not None and (title is None or current.title == title):
            return persisted
        # A rename keeps the row where it is; a new artifact joins the end.
        new_refs = (
            [ref if r.id == ref.id else r for r in persisted.artifact_refs]
            if current is not None
            else [*persisted.artifact_refs, ref]
        )
        new_state = _replace(persisted, updated_at=_utcnow(), artifact_refs=new_refs)
        self._store.save(new_state)
        self._emit("updated", new_state.id, {"artifact_attached": ref.id})
        return new_state

    def detach_artifact(
        self, workspace_id: str, ref: str, *, delete_file: bool = False
    ) -> WorkspaceState:
        """Remove an artifact. Idempotent: an unknown ref changes nothing.

        Args:
            workspace_id: The workspace to detach from.
            ref: The artifact's id, or the target it was attached with (the
                URL, or the file's absolute or checkout-relative path).
            delete_file: Also delete a file artifact's file from disk. A link
                has no file, so it is only detached.

        Returns:
            The updated workspace state.

        Raises:
            ArtifactUnavailable: ``delete_file`` named a file that has left
                the allowed directories. Nothing is deleted or detached.
        """
        persisted = self._store.get(workspace_id)
        ensure_can_update(self._reconcile_status(persisted))
        # No validation on the way out: a file that was deleted or moved must
        # still be detachable, so the path is only normalized, never resolved.
        path = os.path.abspath(Path(persisted.worktree_path) / Path(ref).expanduser())
        names = {ref, path}
        new_refs = [
            r for r in persisted.artifact_refs if r.id not in names and r.target not in names
        ]
        if len(new_refs) == len(persisted.artifact_refs):
            return persisted
        if delete_file:
            files = self._artifact_files(persisted)
            for gone in persisted.artifact_refs:
                if gone not in new_refs and gone.kind == "file":
                    files.delete(gone)
        kept = {r.id for r in new_refs}
        new_state = _replace(
            persisted,
            updated_at=_utcnow(),
            artifact_refs=new_refs,
            # A pin goes with its artifact, so a later attach starts unpinned.
            artifact_pins=[pin for pin in persisted.artifact_pins if pin in kept],
        )
        self._store.save(new_state)
        self._emit("updated", new_state.id, {"artifact_detached": ref})
        return new_state

    def set_artifact_pin(self, workspace_id: str, artifact_id: str, pinned: bool) -> WorkspaceState:
        """Pin an artifact to the top of the workspace's list, or unpin it.

        Idempotent: pinning a pinned artifact, or unpinning one that is not,
        changes nothing. An artifact starts unpinned.

        Args:
            workspace_id: The workspace the artifact is attached to.
            artifact_id: The ref's id.
            pinned: ``True`` to pin, ``False`` to unpin.

        Returns:
            The updated workspace state.

        Raises:
            ArtifactUnavailable: The workspace has no artifact with that id.
            WorkspaceStateError: The workspace is ORPHANED.
        """
        persisted = self._store.get(workspace_id)
        ensure_can_update(self._reconcile_status(persisted))
        if all(r.id != artifact_id for r in persisted.artifact_refs):
            raise ArtifactUnavailable(f"workspace has no artifact {artifact_id!r}")
        if (artifact_id in persisted.artifact_pins) == pinned:
            return persisted
        pins = [pin for pin in persisted.artifact_pins if pin != artifact_id]
        if pinned:
            pins.append(artifact_id)
        new_state = _replace(persisted, updated_at=_utcnow(), artifact_pins=pins)
        self._store.save(new_state)
        self._emit(
            "updated",
            new_state.id,
            {"artifact_pinned" if pinned else "artifact_unpinned": artifact_id},
        )
        return new_state

    def _file_artifact(
        self, workspace_id: str, artifact_id: str
    ) -> tuple[ArtifactFiles, ArtifactRef]:
        """One attached artifact and the validator that may read it.

        Raises:
            ArtifactUnavailable: The workspace has no artifact with that id.
        """
        state = self._store.get(workspace_id)
        ref: ArtifactRef | None = next(
            (r for r in state.artifact_refs if r.id == artifact_id), None
        )
        if ref is None:
            raise ArtifactUnavailable(f"workspace has no artifact {artifact_id!r}")
        return self._artifact_files(state), ref

    def list_artifacts(self, workspace_id: str) -> Sequence[ArtifactView]:
        """Every attached artifact with its file's last-modified time.

        Args:
            workspace_id: The workspace whose artifacts to list.

        Returns:
            The refs in stored order, oldest attachment first. A link, and a
            file that cannot be read, carries no time.
        """
        state = self._store.get(workspace_id)
        files = self._artifact_files(state)
        return [
            ArtifactView(**ref.model_dump(), modified_at=files.modified_at(ref))
            for ref in state.artifact_refs
        ]

    def artifact_version(self, workspace_id: str, artifact_id: str) -> str:
        """The current version of one attached file artifact, without reading it.

        Args:
            workspace_id: The workspace the artifact is attached to.
            artifact_id: The ref's id.

        Returns:
            The token :meth:`read_artifact` reports as ``version`` for the
            file as it is now.

        Raises:
            ArtifactUnavailable: No such artifact, or its file is gone or has
                left the allowed directories.
            ArtifactInvalid: The artifact is a link.
        """
        files, ref = self._file_artifact(workspace_id, artifact_id)
        return files.version(ref)

    def read_artifact(self, workspace_id: str, artifact_id: str) -> ArtifactContent:
        """Read the current bytes of one attached file artifact.

        Args:
            workspace_id: The workspace the artifact is attached to.
            artifact_id: The ref's id. Only an attached artifact can be read,
                so a client can never name a path.

        Returns:
            The file's name and bytes as they are on disk now.

        Raises:
            ArtifactUnavailable: No such artifact, or its file is gone or has
                left the allowed directories.
            ArtifactInvalid: The artifact is a link, or the file is too large.
        """
        files, ref = self._file_artifact(workspace_id, artifact_id)
        return files.read(ref)

    def read_attachment(self, workspace_id: str, attachment_id: str) -> ArtifactContent:
        """Read back one file a person attached to a message in this workspace.

        Args:
            workspace_id: The workspace the file was uploaded to.
            attachment_id: The upload's id. It is pattern-checked before it is
                joined onto a path, so a client can never name one.

        Returns:
            The file's name and bytes as they are on disk now.

        Raises:
            ArtifactUnavailable: No such attachment, its worktree is gone, or
                the entry is a symlink (an agent can write under the root, and
                a link there must not read some other file back to a browser).
        """
        state = self._store.get(workspace_id)
        found = AttachmentStore.resolve(state.worktree_path, attachment_id)
        if found is None or found.path.is_symlink() or found.size > AttachmentStore.MAX_BYTES:
            raise ArtifactUnavailable(f"workspace has no attachment {attachment_id!r}")
        try:
            return ArtifactContent(name=found.name, data=found.path.read_bytes())
        except OSError as exc:
            raise ArtifactUnavailable(f"attachment {attachment_id!r} could not be read") from exc

    def resolve_attachments(self, workspace_id: str, ids: Sequence[str]) -> Sequence[Attachment]:
        """Resolve every upload id in a workspace before mail dispatch.

        Args:
            workspace_id: The destination workspace holding the uploads.
            ids: Upload ids returned by :meth:`add_attachment`.

        Returns:
            The resolved :class:`Attachment` records in request order. Empty
            when ``ids`` is empty.

        Raises:
            WorkspaceNotFound: No persisted workspace has ``workspace_id``.
            AttachmentMissing: ``ids`` is non-empty for a remote workspace whose
                agent cannot open host uploads, or an id does not resolve to a
                regular file within the upload size ceiling.
        """
        if not ids:
            return []
        state = self._store.get(workspace_id)
        if state.runtime is Runtime.REMOTE:
            raise AttachmentMissing(
                f"workspace {workspace_id} runs on a remote runtime; "
                "its agent cannot open files uploaded to this host"
            )
        resolved = []
        for attachment_id in ids:
            found = AttachmentStore.resolve(state.worktree_path, attachment_id)
            if found is None or found.path.is_symlink() or found.size > AttachmentStore.MAX_BYTES:
                raise AttachmentMissing(
                    f"attachment {attachment_id!r} was not found in workspace {workspace_id}"
                )
            resolved.append(found)
        return resolved

    def find_by_ticket(self, provider: str, ticket_id: str) -> WorkspaceState | None:
        """Resolve the workspace tracking ticket ``(provider, ticket_id)``, if any.

        The issue-ops routing seam: "does a workspace already exist for this
        ticket, so steer it instead of creating a new one." Scans ``list()``
        (already reconciled to each workspace's displayed status) for a
        ``ticket_refs`` match — no new persisted state, no separate index.

        ``kill()`` deletes the persisted record outright rather than marking
        it KILLED, so a killed workspace can never surface here — "the newest
        non-killed match" is true of everything ``list()`` returns by
        construction. When more than one live workspace tracks the same
        ticket (hand-attached twice, or a fresh workspace opened for a ticket
        an older one already tracks), the tie-break is the NEWEST by
        ``created_at`` — the most recent workspace is the one issue-ops
        should steer.
        """
        matches = [
            state
            for state in self.list()
            if any(r.provider == provider and r.id == ticket_id for r in state.ticket_refs)
        ]
        if not matches:
            return None
        return max(matches, key=lambda s: s.created_at)

    def remap_session(self, workspace_id: str, session_ref: str) -> WorkspaceState:
        """Manually pin an existing agent session as this workspace's primary.

        The trusted-operator counterpart to the automatic discovery/adoption
        path: when ``/clear`` rotated the id (the minted pointer went dead), or a
        hand-started session should own the card, the user names it and Grove
        records it as ``agent_session_id`` — the very field ``create()`` mints —
        so every read path (the dashboard blend, ``sessions_for``, the CLI
        inspector) tracks it by construction, no discovery heuristic needed.

        Resolution runs through the project's :class:`SessionExplorer`
        (``resolve`` accepts a unique id-prefix, scoped to this repo's worktrees),
        so a typo or a foreign id fails loudly *before* the write — re-raised as
        :class:`AgentSessionNotFound` (404) rather than the bare ``GroveError``
        resolve emits. Idempotent by resolved id, mirroring ``attach_ticket``:
        re-pinning the same session is a no-op (no re-persist, no event).

        Manual pinning is TRUSTED: unlike discovery it applies **no** ``created_at``
        birth-gate — the operator's explicit choice outranks the heuristic,
        exactly as a ``grove_launched`` session is never gated. It DOES enforce
        adapter-kind equality: pinning a codex session onto a claude_code
        workspace would leave the workspace's adapter permanently unable to read
        it (a dead pointer that returns 200) — so a kind mismatch is rejected as
        ``AgentSessionNotFound`` naming both kinds. Permitted in any status except
        ORPHANED (the ``attach_ticket`` gate — a doomed record gains nothing).
        Emits ``updated`` with ``session_remapped: <id>``.
        """
        persisted = self._store.get(workspace_id)
        ensure_can_update(self._reconcile_status(persisted))
        resolved_id = self._resolve_session_ref(persisted, session_ref)
        if persisted.agent_session_id == resolved_id:
            return persisted  # idempotent: already pinned to this session
        new_state = _replace(persisted, updated_at=_utcnow(), agent_session_id=resolved_id)
        self._store.save(new_state)
        self._emit("updated", new_state.id, {"session_remapped": resolved_id})
        return new_state

    def _share_changes(
        self,
        state: WorkspaceState,
        *,
        enabled: bool,
        ttl_seconds: int | None | _Unset,
        session_ref: str | _Unset,
    ) -> dict[str, object]:
        """The field writes one ``share=`` argument implies — token, expiry, pin.

        Split out of :meth:`update` because the three move TOGETHER on rules
        that are not obvious, and a reader auditing "what can change my link"
        should find all of them in one place rather than inferring the coupling
        from three branches interleaved with title and description handling.
        Returns only the fields that actually change, so the caller's no-op
        short-circuit and its per-field event flags both read straight off the
        keys present.
        """
        # Resolve an explicit pin BEFORE anything is written, so a bad ref
        # refuses the whole update rather than half-applying it — the ordering
        # `remap_session` already keeps, for the same reason.
        requested_pin = (
            self._resolve_session_ref(state, session_ref)
            if not isinstance(session_ref, _Unset)
            else None
        )
        changes: dict[str, object] = {}
        # The policy itself lives on `ShareToken.resolve` — enabling an
        # already-shared workspace returns the SAME string, so it falls through
        # this equality check as a genuine no-op.
        new_token = ShareToken.resolve(enabled=enabled, current=state.share_token)
        minted_or_revoked = new_token != state.share_token
        if minted_or_revoked:
            changes["share_token"] = new_token
            seconds = ttl_seconds if isinstance(ttl_seconds, int) else None
            changes["share_expires_at"] = (
                _utcnow() + timedelta(seconds=seconds) if enabled and seconds is not None else None
            )
        # The pin is captured with the MINT and cleared with the revoke — the
        # two edges where the token itself moves — and deliberately NOT on the
        # idempotent re-share, which must leave a circulated link showing what
        # it has always shown. An explicit ref is the one override.
        if requested_pin is not None:
            new_pin = requested_pin
        elif not enabled:
            new_pin = None
        elif minted_or_revoked:
            new_pin = self._todo_session_id(state)
        else:
            new_pin = state.share_session_id
        if new_pin != state.share_session_id:
            changes["share_session_id"] = new_pin
        return changes

    def _resolve_session_ref(self, state: WorkspaceState, session_ref: str) -> str:
        """A caller-supplied session ref → a full id this workspace can read.

        The one resolution shared by every TRUSTED pin — :meth:`remap_session`
        (which session the workspace tracks) and :meth:`update`'s
        ``share_session_id`` (which session its public link shows). Both take a
        string from an authenticated operator, both must fail before any write,
        and both have exactly the same notion of a usable answer, so a second
        copy is how one of them silently loses the kind check.

        Resolution runs through the project's :class:`SessionExplorer`, so a
        unique id-prefix works and a typo or a foreign id raises
        :class:`AgentSessionNotFound` (404) rather than the bare ``GroveError``
        ``resolve`` emits — the ambiguous-prefix message, which lists candidates,
        is preserved so the user can extend the prefix.

        Adapter-kind equality is enforced and the birth-gate is not: an
        operator's explicit choice outranks the adoption heuristic, but a session
        this workspace's adapter can never read is a dead pointer that answers
        200, which is worse than a refusal.
        """
        try:
            listing = self._session_explorer().resolve(session_ref)
        except GroveError as exc:
            raise AgentSessionNotFound(str(exc)) from exc
        resolved_id = listing.summary.session_id
        kind = self.effective_kind(state)
        if listing.summary.adapter_kind != kind:
            raise AgentSessionNotFound(
                f"session {resolved_id} is a {listing.summary.adapter_kind} session, but "
                f"workspace {state.id} runs a {kind} agent whose adapter cannot read a "
                f"{listing.summary.adapter_kind} transcript"
            )
        return resolved_id

    def shared_session_id(self, state: WorkspaceState) -> str | None:
        """Which transcript this workspace's PUBLIC link shows.

        THE SINGLE RESOLVER, and being single is the whole point. The public
        overview names a session and the public turns route serves one; while
        those were two independent derivations they disagreed in production —
        the overview reported the workspace's own session while the transcript
        rendered whichever file in the scan cwd had been touched most recently,
        which under ROOT placement is another workspace's conversation entirely.
        Any future public read that needs a session calls THIS, never a listing
        index.

        The recorded pin wins. ``None`` — a link issued before pinning existed,
        or one whose pin was never captured — falls back to
        :meth:`_todo_session_id`, the same per-request resolution the todo and
        task-text axes use, which is the workspace's own primary session. So an
        unpinned link is not broken, merely un-frozen: it follows the workspace
        the way the authenticated surface does.

        The answer may name a session with no transcript on disk yet (a mint
        inside the STARTING window). That is honest rather than a failure — the
        turns route finds no listing for it and says the workspace has nothing
        readable, which is exactly the state it is in.
        """
        return state.share_session_id or self._todo_session_id(state)

    def _session_explorer(self) -> SessionExplorer:
        """A read-only :class:`SessionExplorer` over this same manager.

        Local import: ``sessions.py`` imports ``manager.py``, so a module-level
        import here would cycle. Construction is cheap (no I/O — the explorer
        only holds the manager); building one per ``remap_session`` call keeps the
        session-ref resolution DRY with ``grove sessions`` instead of duplicating
        the unique-prefix scan.
        """
        from grove.core.sessions import SessionExplorer  # noqa: PLC0415

        return SessionExplorer(self)

    def attach(self, workspace_id: str) -> AttachInstruction:
        """Where the client should attach, and to WHOSE multiplexer.

        Two arms, chosen by the one predicate the launch already branches on —
        whether this workspace's container can run a tmux
        (`_container_tmux`, i.e. `ContainerRuntimeState.tmux_command`):

        * **Container** — the container's own tmux owns the session, so the
          client execs straight into it. There is deliberately no host session
          to target: a host pane running `devcontainer exec … tmux attach` is a
          shadow client that clamps every later client's terminal size to its
          own (measured: a client asking for 200x50 got 161x41).
        * **Host** — every host workspace, and the container that has no tmux
          inside it, where the agent really does run in a host pane.

        The container argv is composed from the SAME
        :class:`~grove.core.container_agent.ContainerAgentEntry` that starts the
        agent, so the way in cannot drift from the way it was launched.

        A NATIVE workspace attaches READ-ONLY on both arms: its pane is Grove's
        worker printing the session's protocol frames, so a person can watch
        the wire but a stray keystroke can never reach — or kill — the one
        process holding the control channel. Steering goes through the verbs.
        """
        state = self._reconcile_status(self._store.get(workspace_id))
        ensure_can_attach(state)
        return self._runtime_for(state).attach_instruction(state)

    # ─── several agents in one container ────────────────────────────────────
    #
    # Opt-in and user-driven by construction: nothing below runs unless a user
    # asks for it, and no create, resume or respawn calls any of it. The design
    # decision — extra agents are in-container tmux SESSIONS with no persisted
    # state, rather than plural `agent_session_id` or a second workspace record
    # — and what it rejected are recorded on `grove.core.container_agent`.

    def container_agents(self, workspace_id: str) -> tuple[ContainerAgent, ...]:
        """Every agent running inside this workspace's container.

        Read live from the container's own tmux server, never from the record:
        that server is the only thing that knows an agent ended on its own, and
        a persisted roster would be a migration plus a way to be wrong. The
        workspace's own agent is included and flagged `primary`, because "what
        is running in here" that omitted the main one would be a trap.

        Raises rather than returning empty when docker cannot be read: an empty
        roster and an unreadable one look identical to a caller and mean
        opposite things — the standing rule that "cannot tell" must never be spelled
        as an answer.
        """
        state = self._reconcile_status(self._store.get(workspace_id))
        reports = self._container_tmux_or_refuse(state).list_sessions()
        if reports is None:
            raise ContainerError(
                f"could not read the tmux server inside workspace {state.id}'s container "
                f"(is {self._cfg.container.docker_bin!r} on this process's PATH?)"
            )
        return ContainerAgent.roster(
            reports,
            primary=self._cfg.container.tmux.session,
            shell=self._cfg.container.tmux.shell_session,
        )

    def add_container_agent(
        self,
        workspace_id: str,
        *,
        agent: str | None = None,
        name: str | None = None,
        model: str | None = None,
        initial_prompt: str | None = None,
    ) -> ContainerAgent:
        """Start ANOTHER agent inside this workspace's container. Returns it.

        The whole of the user's ask: *"multiple Claude Code instances can also
        run within the same container if necessary by the person of choice"*.
        Never automatic — no lifecycle verb calls this.

        The launch is composed through exactly the seams the workspace's own
        agent uses — `_compose_launch` for the decoration (session id, hook
        settings, channels, model, the trailing prompt positional) and
        `_launch_env` for the hermetic env — so the second agent is configured
        identically to the first and the two cannot drift. It differs in three
        things only: its own in-container session name, `-A -d` (start it, do
        not drop the caller into it), and no `remain-on-exit`. That last is
        deliberate and follows the rule story 3 established: keeping a corpse is
        only safe where something owns the clearing, and for the primary agent
        the launch backend owns it. Nothing owns it here, so an additional agent
        that exits leaves no session — which `container_agents` then honestly
        stops listing.

        **Not persisted, and that is the design rather than a shortcut**: the
        agent's transcript reaches the workspace's agent axis on its own, since
        the existing discovery/adoption path adopts any session of the
        workspace's kind born in its cwd after it was created (see
        `ActivityService.sessions_for`). The one honest limitation: an agent of a
        DIFFERENT kind from the workspace's is not surfaced there, because that
        scan is kind-scoped on purpose — it runs, it is listable,
        attachable, peekable and steerable, but the workspace card stays about
        the workspace's own kind.

        A remote-steered kind is refused: a mewbo session runs on a backend, so
        "add one to this container" names nothing.
        """
        state = self._reconcile_status(self._store.get(workspace_id))
        ensure_can_steer(state)
        container_tmux = self._container_tmux_or_refuse(state)
        container = state.container
        if container is None:  # pragma: no cover - `_container_tmux_or_refuse` proved it
            raise CapabilityUnavailable(f"workspace {state.id} has no container")
        spec = self._agent_spec(agent or state.agent_name)
        if spec.kind in _REMOTE_STEERED_KINDS:
            raise CapabilityUnavailable(
                f"agent {spec.name!r} is kind {spec.kind!r}, which runs on a backend rather "
                "than in this container — there is nothing to add here"
            )
        reports = container_tmux.list_sessions()
        if reports is None:
            raise ContainerError(
                f"could not read the tmux server inside workspace {state.id}'s container "
                "to choose a free agent name"
            )
        slot = ContainerAgent.mint_name(
            name,
            base=self._cfg.container.tmux.session,
            taken=frozenset(
                {report.name for report in reports} | {self._cfg.container.tmux.shell_session}
            ),
        )
        worktree = Path(state.worktree_path)
        session_id = self._mint_agent_session_id(spec, worktree=worktree, title=slot)
        code, output = ContainerAgentEntry(
            container=container,
            cfg=self._cfg,
            worktree=worktree,
            cwd=state.agent_cwd,
            session=slot,
            command=spec.command,
            decoration=tuple(
                self._compose_launch(
                    spec,
                    session_id,
                    state=state,
                    model=model,
                    initial_prompt=initial_prompt,
                )
            ),
            # `agent_slot` so this agent reports its task phase to its OWN file
            # rather than overwriting the workspace's — the one field in
            # the launch env that is per-agent rather than per-workspace.
            env=self._launch_env(state, spec, agent_slot=slot),
            cli=self._devcontainer(),
        ).start()
        if code != 0:
            raise ContainerError(
                f"could not start agent {slot!r} in workspace {state.id}'s container "
                f"(exit {code}): {output.strip() or 'no output'}"
            )
        self._assert_agent_started(container_tmux, slot=slot, command=spec.command, state=state)
        self._emit("control_invoked", state.id, {"control": "agent_add", "agent": slot})
        logger.info(
            "workspace {}: started agent {} ({}) in its container", state.id, slot, spec.name
        )
        return ContainerAgent(name=slot, primary=False, attached=False, idle_seconds=0)

    @staticmethod
    def _assert_agent_started(
        container_tmux: ContainerTmux, *, slot: str, command: str, state: WorkspaceState
    ) -> None:
        """Re-read the server, because `new-session -d`'s exit status answers the wrong question.

        Measured on a real container: ``tmux new-session -A -d -s x
        <missing-binary>`` exits **0** — tmux DID create a session — and by the
        time the very next command runs the session is already gone, because the
        pane process could not start and nothing here keeps a corpse. So the
        exit status answers "did tmux create a session", never "is the agent
        running", and reporting success off it hands the user a name that
        addresses nothing (`grove agent list` a second later shows one agent,
        `attach` says there is no such agent, and `add` already said it worked).

        Found by driving a real `grove agent add --agent codex` against an image
        that ships no codex, which is the ordinary case for adding an agent of a
        DIFFERENT kind from the one the image was built for — not an edge.

        The read is deterministic in the direction that matters: an agent that
        cannot start is already gone when this runs, so an absent session means
        it failed rather than that it has not appeared yet. An agent that starts
        and dies a moment LATER still reports started, which is honest — it did
        — and the roster is what tells the truth from then on.
        """
        after = container_tmux.list_sessions()
        if after is None or any(report.name == slot for report in after):
            return
        raise ContainerError(
            f"agent {slot!r} did not stay running in workspace {state.id}'s container: "
            f"tmux started a session and {command!r} exited immediately. Is that command "
            "installed in this image? (`grove shell` to look)"
        )

    def kill_container_agent(self, workspace_id: str, name: str) -> None:
        """End one ADDITIONAL agent's in-container session. Idempotent.

        Refuses the workspace's own agent by name: that one has lifecycle verbs
        of its own (`pause` / `respawn` / `kill`), which also deal with the
        container, the worktree and the record — ending its session from here
        would leave the workspace looking alive with nothing in it, and no verb
        would report why.
        """
        state = self._reconcile_status(self._store.get(workspace_id))
        slot = ContainerAgent.validate_name(name)
        if slot == self._cfg.container.tmux.session:
            raise CapabilityUnavailable(
                f"{slot!r} is workspace {state.id}'s own agent — pause, respawn or kill the "
                "workspace instead; this verb ends the ADDITIONAL agents in its container"
            )
        if slot == self._cfg.container.tmux.shell_session:
            raise CapabilityUnavailable(
                f"{slot!r} is the interactive shell session (`grove shell`), not an agent"
            )
        self._container_tmux_or_refuse(state, session=slot).end_session()
        self._emit("control_invoked", state.id, {"control": "agent_kill", "agent": slot})

    def container_agent_argv(self, workspace_id: str, name: str) -> _Argv:
        """The argv that attaches a terminal to one in-container agent.

        Returned rather than executed for the same reason `attach` returns an
        `AttachInstruction`: the core does not own the caller's process model —
        the CLI `execvp`s this and *becomes* the exec.

        The session is verified to exist first, which is what lets the argv omit
        a command entirely (`-A` ignores one when attaching anyway) instead of
        re-deriving an agent command tmux would throw away — and it turns "that
        agent has ended" into Grove's own sentence rather than tmux's.
        """
        state = self._reconcile_status(self._store.get(workspace_id))
        ensure_can_attach(state)
        slot = ContainerAgent.validate_name(name)
        running = {found.name for found in self.container_agents(workspace_id)}
        if slot not in running:
            raise AgentSessionNotFound(
                f"no agent {slot!r} is running in workspace {state.id}'s container "
                f"(running: {', '.join(sorted(running)) or 'none'})"
            )
        entry = self._runtimes.container.entry(state, session=slot)
        if entry is None:  # pragma: no cover - `container_agents` proved it
            raise CapabilityUnavailable(f"workspace {state.id} has no container")
        return entry.argv(detached=False)

    def _agent_spec(self, name: str) -> AgentSpec:
        """The roster entry called *name*, or a typed refusal listing what exists."""
        spec = self._cfg.find_agent(name)
        if spec is None:
            raise GroveError(
                f"unknown agent {name!r} — configured agents: "
                f"{', '.join(a.name for a in self._cfg.agents) or 'none'}"
            )
        return spec

    def _store_create_attachments(
        self, state: WorkspaceState, request: CreateWorkspaceRequest
    ) -> str | None:
        """Store a create's attachments and return the prompt that names them.

        The create-time twin of :meth:`add_attachment`, and deliberately NOT a
        loop over it: that method resolves a workspace from the store, and this
        one runs mid-create against a record whose reconciled status the store
        would refuse. It shares everything that matters — the same
        :class:`AttachmentStore`, the same namespace translation, the same
        Grove-fenced block — so a file attached at create and one attached to a
        later message are indistinguishable to the agent.

        Returns ``request.initial_prompt`` untouched when there is nothing to
        attach, so a create without files is byte-identical to what it was
        before this existed. **A prompt-less create carrying files still gets
        the block**: the person attached them and asked for a workspace, so the
        files ARE the message, and this is the one place where composing a
        prompt is reporting what happened rather than inventing a task.

        Loud, like the upload route — a create whose files did not land must not
        report success and hand the agent paths to nothing.
        """
        if not request.attachments:
            return request.initial_prompt
        self._git.ensure_excluded(*AttachmentStore.EXCLUDES)
        stored: list[tuple[str, str, int]] = []
        for upload in request.attachments:
            try:
                data = base64.b64decode(upload.content_base64, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise GroveError(f"attachment {upload.name!r} is not valid base64: {exc}") from exc
            try:
                saved = AttachmentStore.store(state.worktree_path, upload.name, data)
            except ValueError as exc:
                raise GroveError(str(exc)) from exc
            except OSError as exc:
                raise GroveError(
                    f"could not store attachment in {state.worktree_path}: {exc}"
                ) from exc
            self._emit("attachment_added", state.id, {"name": saved.name, "bytes": str(len(data))})
            stored.append((saved.name, self._attachment_path(state, saved), saved.size))
        return GroveInstruction.append(
            request.initial_prompt or "", GroveInstruction.attachments(stored)
        )

    def add_attachment(self, workspace_id: str, name: str, data: bytes) -> AttachmentView:
        """Store one file for this workspace and say where the AGENT will find it.

        Attachments land under the worktree (``.grove/attachments/``) for one
        reason that decides everything else: the worktree is the only directory
        a host process and a containerized agent both see, so a host temp
        directory would be an address half the fleet could not open. The
        translation into the agent's namespace is the same re-rooting
        ``GROVE_PHASE_FILE`` gets, and it happens HERE rather than in the store
        because only the workspace record knows whether there is a container to
        translate for.

        The git exclude is re-asserted on every upload rather than only at
        create. That is not defensiveness: a workspace that predates this
        feature has no such exclude, and its first attachment is the moment an
        untracked file starts blocking its own ``pause`` and ``kill``.

        Loud by contract, unlike the read paths: an over-size payload
        (``GroveError``) or an unwritable worktree must never report success and
        leave the agent pointed at a file that is not there.
        """
        state = self._reconcile_status(self._store.get(workspace_id))
        self._git.ensure_excluded(*AttachmentStore.EXCLUDES)
        try:
            stored = AttachmentStore.store(state.worktree_path, name, data)
        except ValueError as exc:
            raise GroveError(str(exc)) from exc
        except OSError as exc:
            raise GroveError(f"could not store attachment in {state.worktree_path}: {exc}") from exc
        self._emit("attachment_added", state.id, {"name": stored.name, "bytes": str(len(data))})
        return AttachmentView(
            id=stored.id, name=stored.name, path=self._attachment_path(state, stored)
        )

    @staticmethod
    def _attachment_path(state: WorkspaceState, attachment: Attachment) -> str:
        """*attachment*'s path as the workspace's own agent would open it.

        The ``_phase_env`` rule, applied to a second artifact under the same
        worktree: a container gets its own re-rooted path off the folder it
        reported, never a host path Grove translated by guesswork. A container
        that reported no workspace folder falls back to the host path here
        rather than to nothing — unlike the phase file, where an unusable path
        would send a WRITE somewhere unread, an unusable path in a prompt is a
        file the agent fails to open and says so.
        """
        container = state.container
        if container is None or not container.remote_workspace_folder:
            return str(attachment.path)
        return container.container_path(worktree=Path(state.worktree_path), path=attachment.path)

    def _attachment_block(self, state: WorkspaceState, ids: Sequence[str]) -> str:
        """The Grove-fenced attachment list for *ids*, or ``""`` if none resolve.

        An id naming nothing is skipped rather than refused: the file may have
        gone with a ``pause`` that removed the worktree, and dropping a message
        a human typed because one of its attachments expired is the worse
        failure. The block states what it found; the agent sees exactly the
        files it can actually open.
        """
        found: list[tuple[str, str, int]] = []
        for attachment_id in ids:
            stored = AttachmentStore.resolve(state.worktree_path, attachment_id)
            if stored is None:
                logger.warning("attachment {} not found for workspace {}", attachment_id, state.id)
                continue
            found.append((stored.name, self._attachment_path(state, stored), stored.size))
        return GroveInstruction.attachments(found)

    def can_receive(self, state: WorkspaceState) -> bool:
        """Whether :meth:`send_message` could deliver to *state* right now.

        The mailbox's whole admission rule, and it is deliberately the same
        predicate steering already enforces rather than a second opinion about
        liveness — a contact the directory advertises must be one the send can
        actually reach. Takes a reconciled state, so a listing pays no second
        reconciliation per row.

        A native workspace whose owner has died still answers True: the steer
        path revives it (``_revive_for_steer``), so refusing here would hide a
        peer that one message brings back.
        """
        try:
            ensure_can_steer(state)
        except WorkspaceStateError:
            return False
        return True

    def send_message(
        self,
        workspace_id: str,
        text: str,
        *,
        agent: str = "",
        attachments: Sequence[str] = (),
        revive: bool = True,
    ) -> None:
        """Type ``text`` into the workspace's agent pane and submit it.

        Grove's follow-up/steer surface for tmux-hosted agents.
        Policy lives here; the literal-safe injection mechanism is
        ``tmux.send_text``. Gates, in order: remote-steered kinds dispatch
        to the adapter arm; the session must be live (OFFLINE/PAUSED →
        typed ``WorkspaceStateError``); a pane must resolve via the same
        ``pane_target`` policy peek captures from (None → ``PaneNotFound``).

        ``attachments`` names files already uploaded through
        :meth:`add_attachment`. They are appended to the human's own text as a
        Grove-fenced block naming each file and its path — the agent reads a
        file with the tools it already has, so an attachment needs an address
        rather than a new capability. The client sends IDS, never paths: a path
        supplied by a caller is a caller choosing what the agent opens.

        ``agent`` names one of the ADDITIONAL agents a container may host;
        empty is the workspace's own agent and every gate below is
        unchanged. A named agent takes the container arm and only that arm: a
        remote (mewbo) session and a paneless runtime have no container tmux to
        hold a second agent, so naming one there is refused rather than
        misdelivered to the primary — which would be exactly the "silently pick
        one and pretend" this story is not allowed to do.

        The ``message_sent`` audit event carries the resolved target and
        the text *length*, never the content — steering text can hold
        secrets and events fan out to every subscriber and log sink.

        ``revive=False`` is for text nobody asked to deliver (a daemon
        reminder): it must reach a running session or nothing, so a dead
        native owner is refused rather than respawned to receive it.
        """
        if not agent and not attachments and text.strip().startswith(MACRO_PREFIX):
            # A Grove command is never agent input, so every surface that types
            # into a session (web composer, `grove message`, MCP) inherits it here.
            self.run_macro(workspace_id, text)
            return
        # A frozen workspace is woken before anything reads its liveness: the
        # message is the activity that ends the idle spell (the revive precedent).
        thawed = self._store.get(workspace_id).frozen_at is not None
        if thawed:
            self.thaw(workspace_id)
        state = self._reconcile_status(self._store.get(workspace_id))
        text = GroveInstruction.append(text, self._attachment_block(state, attachments))
        if agent:
            self._container_tmux_or_refuse(state, session=agent)
        elif state.agent_kind is not None and state.agent_kind in _REMOTE_STEERED_KINDS:
            self._steer_remote(state, "message", text)
            return
        if not agent and self._steers_natively(state):
            # No tmux pane to type into (a native session's pane shows the
            # worker's output; a paneless runtime has none), so deliver over
            # the agent's native channel instead of raising. Same
            # dispatch-point pattern as the remote arm — one seam, not a fork.
            if thawed:
                # The workload this call just thawed or woke is booting, so a
                # missing owner is expected, whatever its status reads. Reviving
                # would respawn it and discard the session the wake restored
                # (#1076), so deliver if the worker is already here, else refuse.
                self._steer_woken(state, text)
                return
            if revive:
                state = self._revive_for_steer(state)
            else:
                ensure_can_steer(state)
            self._steer_native(state, "message", text)
            return
        ensure_can_steer(state)
        pane = self._agent_pane(state, session=agent)
        if pane is None:
            raise PaneNotFound(
                f"no tmux pane resolved for workspace {state.id} "
                f"(session {state.tmux_session!r} reports no windows)"
            )
        pane.send_text(text, settle_ms=self._cfg.tmux.steer_settle_ms)
        self._emit(
            "message_sent",
            state.id,
            {"target": pane.display, "text_length": str(len(text))},
        )

    def _steer_woken(self, state: WorkspaceState, text: str) -> None:
        """Deliver a message to a workspace the same call just thawed or woke.

        Args:
            state: The reconciled workspace, its workload freshly resumed.
            text: The message, attachments already appended.

        Raises:
            PaneNotFound: Its worker has not connected yet; retrying shortly
                delivers to the same workload.
        """
        try:
            self._steer_native(state, "message", text)
        except PaneNotFound as exc:
            raise PaneNotFound(
                f"workspace {state.id} is waking; its worker has not connected yet, "
                "so retry the message shortly"
            ) from exc

    def _revive_for_steer(self, state: WorkspaceState) -> WorkspaceState:
        """Respawn a native workspace whose owner is gone, so a message lands.

        A native session's owner is an ordinary process: a reboot, an OOM kill
        or a crashed worker takes it, and every steer verb then answers "no
        connected native owner" (409) until somebody runs `respawn` by hand.
        That refusal is honest and it is a dead end for the one action a person
        actually wants — the conversation is intact on disk, `respawn` now
        CONTINUES it (see `respawn`), so the remedy is mechanical and Grove can
        simply take it.

        Scoped deliberately narrow. **Only a message**, never `interrupt` or
        `set_model`: those name something the dead session was doing, so
        reviving to deliver them would answer a question about a process that
        no longer exists. **Only when OFFLINE and no owner is connected** —
        a disconnected worker may simply be reconnecting. Explicit respawn also
        permits runtime promotion, which must never be triggered by a lost link.
        And **best-effort**: a
        respawn that fails leaves the original refusal to be raised by the
        steer itself, which is a better error than whatever went wrong here.
        """
        if (
            not state.native
            or state.status is not WorkspaceStatus.OFFLINE
            or self._native_owner_connected(state)
        ):
            return state
        if not self._revive_breaker.allows(state.id):
            return state
        logger.info("workspace {} has no native owner; respawning to steer", state.id)
        try:
            revived = self.respawn(state.id)
        except GroveError as exc:
            self._revive_breaker.record_failure(state.id)
            logger.warning("auto-respawn for {} failed: {}", state.id, exc)
            return state
        self._revive_breaker.record_success(state.id)
        self._emit("respawned", state.id, {"reason": "steer_revived"})
        return revived

    def _native_owner_connected(self, state: WorkspaceState) -> bool:
        """Whether a native owner is reachable for ``state`` right now.

        Asked of the steer client rather than of the record, because the record
        cannot know: `WorkspaceState.native` says what this workspace IS, and
        the question here is whether its worker is still on the other end. A
        client with no such probe answers ``True`` so nothing is ever restarted
        on a capability Grove could not check.
        """
        probe = getattr(self._native_steer(), "owner_connected", None)
        return True if probe is None else bool(probe(state))

    def send_keys(self, workspace_id: str, key: tmux.SendKey) -> None:
        """Deliver one named key, without interpreting what the application does.

        Unlike interrupt's provider-level intent, this requires a live terminal.
        The caller names only a workspace and a closed enum member: pane and
        server resolution stay identical to peek and ordinary message delivery.
        Remote agents must not receive keys in an unrelated local shell.
        """
        if not isinstance(key, tmux.SendKey):
            raise SteeringUnsupported("send keys requires a SendKey enum member")
        state = self._reconcile_status(self._store.get(workspace_id))
        if state.agent_kind in _REMOTE_STEERED_KINDS or self._steers_natively(state):
            raise SteeringUnsupported("send keys requires the agent's live terminal")
        ensure_can_steer(state)
        pane = self._agent_pane(state)
        if pane is None:
            raise PaneNotFound(
                f"no tmux pane resolved for workspace {state.id} "
                f"(session {state.tmux_session!r} reports no windows)"
            )
        pane.send_keys((key,), settle_ms=self._cfg.tmux.steer_settle_ms)
        self._emit(
            "control_invoked",
            state.id,
            {"control": "send_keys", "target": pane.display, "key": key.value},
        )

    def interrupt(self, workspace_id: str) -> None:
        """Interrupt one supported agent without sending a process signal.

        Claude Code's REPL routes Escape to its abort controller, the same path
        its native remote-control interrupt frame uses. A pending permission
        prompt instead takes its ``onAbort()`` path, so Escape's effect is
        deliberately state-dependent. SIGINT is never used: Claude Code has no
        interactive SIGINT handler and the signal can kill the session. Other
        tmux-hosted kinds retain ``SteeringUnsupported`` rather than receiving a
        guessed cancel key.
        """
        state = self._reconcile_status(self._store.get(workspace_id))
        if state.agent_kind is not None and state.agent_kind in _REMOTE_STEERED_KINDS:
            self._steer_remote(state, "interrupt")
            return
        if self._steers_natively(state):
            self._steer_native(state, "interrupt")
            return
        if self.effective_kind(state) != "claude_code":
            raise SteeringUnsupported(
                f"agent kind {state.agent_kind or 'generic'!r} has no safe interrupt: "
                "injecting a cancel keystroke into an arbitrary CLI is not a contract"
            )
        ensure_can_steer(state)
        pane = self._agent_pane(state)
        if pane is None:
            raise PaneNotFound(
                f"no tmux pane resolved for workspace {state.id} "
                f"(session {state.tmux_session!r} reports no windows)"
            )
        pane.press_escape()

    def _steer_remote(
        self,
        state: WorkspaceState,
        op: Literal["message", "interrupt"],
        text: str | None = None,
    ) -> None:
        """THE single dispatch point for remote-steered (mewbo) agents.

        Deliberately no tmux/liveness gate: the remote session outlives the
        pane, and ``POST /message`` re-engages an idle or finished session by
        design — only a terminated one rejects, surfacing as the typed
        ``MewboError``. The audit event mirrors the tmux arm's shape (target +
        text length, never content).
        """
        session_id = state.agent_session_id
        if not session_id:
            raise AgentSessionNotFound(
                f"workspace {state.id} has no recorded mewbo session to steer"
            )
        if op == "message":
            self._mewbo().send_message(session_id, text or "")
            self._emit(
                "message_sent",
                state.id,
                {"target": f"mewbo:{session_id}", "text_length": str(len(text or ""))},
            )
        else:
            self._mewbo().interrupt(session_id)

    def _steers_natively(self, state: WorkspaceState) -> bool:
        """Does steering for ``state`` go to a control channel rather than a pane?

        Two runtimes answer yes: a native workspace (Grove owns the session and
        a worker relays controls to the provider) and a paneless launch backend.
        Every pane-shaped verb reads this one predicate, so the two cannot be
        gated differently by accident.
        """
        return state.native or not self._launch_backend.provides_pane

    def _question_session_id(self, state: WorkspaceState) -> str | None:
        """The session whose standing ask `answer_question` may address.

        The minted id for a Claude workspace; for a native CODEX workspace —
        which mints nothing — the discovered primary, resolved the way the
        per-request todo read resolves it, so the id the activity stream
        published beside the question is the one the answer is checked against.
        """
        if state.agent_session_id or not state.native:
            return state.agent_session_id
        return self._todo_session_id(state)

    def _steer_native(
        self,
        state: WorkspaceState,
        op: Literal[
            "message", "interrupt", "set_model", "set_effort", "answer", "compact", "command"
        ],
        text: str | None = None,
    ) -> None:
        """THE single dispatch point for agents steered over a native channel.

        The ``_steer_remote`` mirror for a workspace with no pane to type into:
        a native session (the worker holds the provider's control channel) or a
        paneless runtime (the Grove channel receiver). Messages are best-effort
        like the client they delegate to; ``interrupt`` and ``set_model`` raise
        the client's typed refusal, because a control that silently did nothing
        is the bug this arm replaced. The audit event mirrors the tmux/remote
        arms (target + text length, never content).
        """
        target = f"native:{state.id}"
        if op == "message":
            self._native_steer().send_message(state, text or "")
            self._emit(
                "message_sent", state.id, {"target": target, "text_length": str(len(text or ""))}
            )
        elif op == "interrupt":
            self._native_steer().interrupt(state)
        elif op == "answer":
            self._native_steer().answer(state, text or "")
        elif op == "set_effort":
            self._native_steer().set_effort(state, text or "")
            self._emit("control_invoked", state.id, {"control": "effort", "target": target})
        elif op == "compact":
            self._native_steer().compact(state)
        elif op == "command":
            self._native_steer().invoke_control(state, text or "")
        else:
            self._native_steer().set_model(state, text or "")
            self._emit("control_invoked", state.id, {"control": "model", "target": target})

    def answer_question(self, workspace_id: str, request: QuestionAnswerRequest) -> None:
        """Answer a pending question by DISMISSING it and restating the batch as text.

        Grove used to drive the provider's own question widget by keystroke, and
        the cost of that was structural rather than incidental. A picker is a
        stateful TUI, so a digit's meaning depends on what is currently painted;
        every provider paints something different; and a batch of four questions
        with a tab strip and one shared Submit has no keystroke grammar that a
        second provider shares. The measured failure was the worst possible
        shape — answers silently mapped onto the *wrong* questions while the
        request reported success.

        So the widget is not driven at all. Escape takes the provider's own
        cancel route, the whole batch is rendered into one Grove-fenced message,
        and that message goes down the ordinary steering path. What is left is
        provider-neutral by construction: every agent Grove can steer can be
        sent Escape and a line of text, which is why this now works for Codex
        and for whatever ships next, where the keystroke grammar worked for
        exactly one build of one tool.

        Dispatch semantics, like ``send_message``: this returns once the message
        is delivered, and the agent's actual response lands later on the
        transcript. Gates, in order: the workspace must exist
        (``WorkspaceNotFound`` → 404); ``session_id`` must be the session Grove
        minted for this workspace's pane (``QuestionNotPending`` → 409, else a
        foreign session_id could steer into the wrong pane); a captured question
        for ``session_id`` must still match ``tool_use_id``
        (``QuestionNotPending`` → 409, the human may have answered in the
        terminal); the plan must fit the captured questions
        (``QuestionAnswerInvalid`` → 422); a pane must resolve
        (``PaneNotFound`` → 409).

        The capture is re-checked immediately before the send to *shrink* — never
        close — the terminal race. Losing that race is now benign in a way it
        never was under keystrokes: if the human answered a moment earlier, the
        Escape hits a composer that has nothing to cancel and the text arrives as
        an ordinary steering message, which is a duplicate answer rather than a
        wrong one.
        """
        state = self._reconcile_status(self._store.get(workspace_id))
        if request.session_id != self._question_session_id(state):
            raise QuestionNotPending(
                f"session {request.session_id!r} is not the agent session bound to "
                f"workspace {state.id}'s pane (expected {state.agent_session_id!r})"
            )
        pending = self._pending_capture(request.session_id, request.tool_use_id)
        questions = AgentQuestion.from_tool_call(
            pending.tool_name, pending.tool_input, pending.tool_use_id
        )
        selections = [
            AnswerSelection(indexes=tuple(a.selected_indexes or ()), text=a.text)
            for a in request.answers
        ]
        mismatch = AgentQuestion.plan_mismatch(questions, selections)
        if mismatch is not None:
            raise QuestionAnswerInvalid(mismatch)
        if state.native:
            # The owner holds the provider's own ask (a `can_use_tool`, a
            # `requestUserInput`, an approval), so the answer is delivered as
            # STRUCTURE — the provider's answer frame — never as prose: the
            # tool's result IS the human's choice, and restating it as a
            # message would leave the ask standing.
            self._steer_native(
                state,
                "answer",
                json.dumps(
                    {
                        "session_id": request.session_id,
                        "tool_use_id": pending.tool_use_id,
                        "answers": [
                            {"indexes": list(a.indexes), "text": a.text} for a in selections
                        ],
                    }
                ),
            )
            self._emit(
                "question_answered",
                state.id,
                {
                    "target": f"native:{request.session_id}",
                    "tool_use_id": pending.tool_use_id,
                    "answers": str(len(selections)),
                },
            )
            return
        if any(question.selects_a_mode for question in questions):
            self._answer_by_selection(state, pending, request.session_id, selections)
            return
        message = GroveInstruction.answers(questions, selections)
        if self._steers_natively(state):
            # No pane: nothing to dismiss and nowhere to type, so the same
            # rendered message goes over the agent's native channel.
            # One renderer, two transports — which is the point of rendering at
            # all rather than driving a widget.
            self._steer_native(state, "message", message)
            self._emit(
                "question_answered",
                state.id,
                {
                    "target": f"native:{request.session_id}",
                    "tool_use_id": pending.tool_use_id,
                    "answers": str(len(selections)),
                },
            )
            return
        ensure_can_steer(state)
        pane = self._agent_pane(state)
        if pane is None:
            raise PaneNotFound(
                f"no tmux pane resolved for workspace {state.id} "
                f"(session {state.tmux_session!r} reports no windows)"
            )
        self._pending_capture(request.session_id, request.tool_use_id)
        pane.press_escape()
        # `settle_before` is load-bearing rather than defensive: the composer
        # that receives this text does not exist until the question widget above
        # it has finished tearing down, and text typed into that gap is dropped.
        pane.send_text(
            message,
            settle_ms=self._cfg.tmux.steer_settle_ms,
            settle_before=True,
        )
        self._emit(
            "question_answered",
            state.id,
            {
                "target": pane.display,
                "tool_use_id": pending.tool_use_id,
                "answers": str(len(selections)),
            },
        )

    def _answer_by_selection(
        self,
        state: WorkspaceState,
        pending: PendingQuestion,
        session_id: str,
        selections: Sequence[AnswerSelection],
    ) -> None:
        """Answer a plan approval by LANDING ON ITS ROW, never by prose.

        The measured reason this exists (Claude Code 2.1.270, 2026-09-13):
        approving a plan is a *mode transition*, performed inside
        ``ExitPlanMode``'s own body, whose destination is whichever row the
        human selects. Nothing outside the dialog can perform it — a
        ``PreToolUse`` or ``PermissionRequest`` hook returning ``allow`` fires
        correctly and is then ignored, leaving the dialog up and the session in
        plan mode. Worse, the prose path *actively rejects*: its opening Escape
        records ``User rejected Claude's plan`` and the sentence after it is read
        as a brand-new task, while the daemon answered 204.

        So Grove drives the one control that works, and does it the narrowest way
        that can be right:

        - **Position, never label.** ``Down`` per index then ``Enter``, counting
          from the dialog's first row. The rendered text is not a contract (it
          moved between two builds one version apart); the row order is the part
          that holds, and Grove never reads the pane to find a row.
        - **No Escape.** Escape is this dialog's *reject*, so the dismissal that
          every other answer opens with would destroy the thing being approved.
        - **Nothing typed.** A row is chosen with arrows, so no text enters a
          modal composer and the whole paste/vim-mode hazard is absent.
        - **One re-check, then commit.** The capture is re-read immediately
          before the keys go out to shrink the terminal race. It cannot close it:
          if the human answers in the terminal first, these keys land on whatever
          replaced the dialog. That is the honest residual cost of driving a
          widget, and it is why this path is confined to the one question that
          has no other channel.

        Delivered is not answered, exactly like steering: the agent's own
        ``tool_result`` (``User has approved your plan.``) is the confirmation,
        and it arrives on the transcript.
        """
        if self._steers_natively(state):
            raise SteeringUnsupported(
                "approving a plan needs the agent's own dialog, which this "
                "runtime has no pane to display — answer it in the session itself"
            )
        ensure_can_steer(state)
        pane = self._agent_pane(state)
        if pane is None:
            raise PaneNotFound(
                f"no tmux pane resolved for workspace {state.id} "
                f"(session {state.tmux_session!r} reports no windows)"
            )
        # `plan_mismatch` has already refused anything but exactly one index on a
        # mode-selecting question, so this is a total read rather than a guess.
        chosen = selections[0].indexes[0]
        keys: list[tmux.SendOp] = [tmux.SendKey.DOWN] * (chosen - PLAN_APPROVAL_FIRST_ROW)
        keys.append(tmux.SendKey.ENTER)
        self._pending_capture(session_id, pending.tool_use_id)
        pane.send_keys(keys, settle_ms=self._cfg.tmux.steer_settle_ms, settle_before=True)
        self._emit(
            "question_answered",
            state.id,
            {
                "target": pane.display,
                "tool_use_id": pending.tool_use_id,
                "answers": str(len(selections)),
                "option": str(chosen + 1),
                "delivery": "selection",
            },
        )

    def session_controls(self, workspace_id: str) -> SessionControls:
        """Enumerate the input controls available to this workspace's session.

        The read behind the webapp's control panel: TIER 1 filesystem scan via the
        workspace's adapter (slash commands / skills / MCP servers — cheap, works
        with NO running session), plus the config-derived model catalog
        (``resolve_models`` — the single catalog seam every surface shares) and
        the Grove-hosted permission posture. ``current_model`` is a best-effort
        transcript read (the running session's model), guarded so a parse hiccup
        just leaves it ``None``.

        Best-effort by contract — it feeds a render panel, so a scan/parse failure
        degrades the surface rather than raising (the ``peek`` discipline). The
        workspace must exist (``store.get`` raises ``WorkspaceNotFound``); past
        that, everything is guarded.
        """
        state = self._reconcile_status(self._store.get(workspace_id))
        kind = self.effective_kind(state)
        adapter = get_adapter(kind)
        agent = self._cfg.find_agent(state.agent_name)
        session_id = state.agent_session_id or ""
        try:
            # Scoped: the TIER 1 scan reads user-level commands/skills out
            # of the adapter's config-dir cascade, so an unscoped read lists the
            # READER's profile — wrong content, not missing content, which is the
            # harder failure to notice. try/except stays outermost so the panel
            # still degrades rather than raises, scope or no scope.
            with self.transcript_scope(state):
                scanned = adapter.session_controls(state.transcript_scan_cwds[0], session_id)
        except Exception as exc:  # best-effort panel read, must never raise
            logger.debug("session_controls scan failed for {}: {}", state.id, exc)
            scanned = SessionControls.empty()
        models = resolve_models(
            kind=kind,
            command=agent.command if agent is not None else "",
            configured=agent.models if agent is not None else (),
        )
        permission_mode = self._cfg.permission.default if self._cfg.permission.enabled else None
        # Grove commands lead the list: they are what this host's operator
        # declared. Only a native session whose owner reports step completion
        # can run them, and a command scoped to other kinds is not offered.
        grove_commands = (
            tuple(
                SessionControl(name=f"grove:{name}", scope="grove", detail=spec.description or None)
                for name, spec in sorted(self._cfg.macros.items())
                if not spec.kinds or kind in spec.kinds
            )
            if kind in _MACRO_KINDS and self._steers_natively(state)
            else ()
        )
        return _dc_replace(
            scanned,
            commands=grove_commands + scanned.commands,
            models=models,
            current_model=self._current_model(adapter, state, session_id),
            permission_mode=permission_mode,
            efforts=adapter.efforts if self._steers_natively(state) else (),
        )

    def _current_model(
        self, adapter: AgentAdapter, state: WorkspaceState, session_id: str
    ) -> str | None:
        """The model the running session is on, from a best-effort activity parse
        (the transcript records it). ``None`` when sessionless or on any read
        failure — never raises into the controls read."""
        if not session_id:
            return None
        try:
            with self.transcript_scope(state):
                return adapter.parse_activity(state.transcript_scan_cwds[0], session_id).model
        except Exception as exc:  # best-effort; a parse miss is not fatal
            logger.debug("current-model read failed for {}: {}", state.id, exc)
            return None

    def latest_todo(self, workspace_id: str) -> TodoList | None:
        """The workspace's current todo/checklist state — the engine
        seam both the issueops sticky-comment publisher (in-process) and the
        ``GET /workspaces/{id}/todo`` daemon route read.

        Resolves the workspace's session through :meth:`_todo_session_id` —
        which is NOT ``agent_session_id`` alone: a codex workspace mints
        no id at all and a rotated/ended claude id is a dead pointer, so keying
        the axis on the mint made it blank for a whole provider. RAISES
        ``AgentSessionNotFound`` only when neither the mint nor discovery names
        a session — the same convention ``_steer_remote``/``_steer_native``
        use, so a caller can tell "no session yet" (404) apart from "a session
        exists but no todo tool has been called yet" (``None``, a real
        answer). The adapter read itself stays best-effort (never raises) like
        every projection here.
        """
        state = self._reconcile_status(self._store.get(workspace_id))
        session_id = self._todo_session_id(state)
        if not session_id:
            raise AgentSessionNotFound(f"workspace {state.id} has no recorded agent session")
        return self.latest_todo_for(state, session_id=session_id)

    def _todo_session_id(self, state: WorkspaceState) -> str | None:
        """Which session the per-REQUEST derived reads take for ``state`` —
        the todo axis and :meth:`latest_task` — deliberately not the poll
        path's resolution.

        ``agent_session_id`` answers this only for a claude_code workspace whose
        mint is alive. Two shipped populations it gets wrong, both reproduced
        before this existed: **codex mints nothing** (no launch flag exists, so
        `_mint_agent_session_id` returns ``None`` and the field stays empty for
        the workspace's whole life), and a **rotated or ended claude id is a
        dead pointer** while the live conversation runs under another id in the
        same cwd. Either way the adapter can read the todo perfectly and the
        engine was handing it the wrong key.

        The rule is the one :meth:`resume` already uses to decide whether a
        pinned session is real — did it MATERIALIZE (``locate_transcripts``
        non-empty across ``scan_cwds``, a glob, no parse) — and only otherwise
        does it pay :meth:`SessionExplorer.for_workspace`, the bounded one-cwd
        scan that is already adoption-gated, kind-scoped and newest-first. An
        unmaterialized mint with nothing discovered keeps the mint, so the
        STARTING window still answers ``None`` rather than 404.

        **Do not "DRY" this into** :meth:`latest_todo_for`. That seam runs per
        workspace per ~1 Hz tick, where a discovery scan reproduces the daemon
        CPU bug a full transcript re-parse causes; its caller
        (``ActivityService``) has already resolved the very same session by
        the full adoption path and passes it in. Two resolutions with the same
        OUTCOME and opposite cost profiles — the ``discover_paths``/
        ``discover_all`` shape, one layer up.
        """
        session_id = state.agent_session_id
        adapter = get_adapter(self.effective_kind(state))
        with self.transcript_scope(state):
            if session_id and any(
                adapter.locate_transcripts(cwd, session_id) for cwd in state.transcript_scan_cwds
            ):
                return session_id
        listings = self._session_explorer().for_workspace(state.id)
        return listings[0].summary.session_id if listings else session_id or None

    def latest_todo_for(
        self, state: WorkspaceState, *, session_id: str | None = None
    ) -> TodoList | None:
        """:meth:`latest_todo` for a state a caller ALREADY holds reconciled.

        The ``pane_target``/``pane_target_for`` split, for the same
        reason: the activity poll hands every read its own tick-reconciled
        ``WorkspaceState``, and an id-taking sibling would re-fetch it from the
        store and re-run ``_reconcile_status`` — per workspace, per tick — for
        an answer the caller already has. Degrades to ``None`` for a sessionless
        workspace rather than raising: the 404-vs-``None`` distinction is the
        *id* seam's contract (a caller that named a workspace is owed the
        difference), whereas a render path enumerating every workspace only ever
        wants "nothing to show".

        ``session_id`` is the session a caller has ALREADY resolved, and passing
        it is what keeps this seam cheap AND correct. ``ActivityService``
        hands over the primary its own tick just adopted — which is the codex /
        dead-pointer answer :meth:`_todo_session_id` reaches by scanning, for
        free and one step more accurate (it carries the tick's dead-mint
        promotion). Omitted, this falls back to ``agent_session_id`` and does NO
        discovery of its own: a scan per workspace per ~1 Hz tick is the
        daemon-CPU bug the incremental transcript cache exists to prevent, so
        the expensive arm lives only on the per-request id seam.

        The ``cwd`` handed to the adapter stays ``transcript_scan_cwds[0]``, and
        iterating the union here would be inert surface: both filesystem
        adapters resolve a transcript by GLOBBING the session id (Claude across
        every projects folder, Codex across the date-partitioned tree) and use
        ``cwd`` only to break a tie between files claiming the same id — so a
        session recorded at the worktree root of a nested workspace already
        resolves from the first entry. The union matters where the SESSION is
        being found rather than read, which is ``_scan_workspace``'s job.

        Scoped. This seam has THREE consumers now — the daemon route, the
        issueops sticky-comment publisher in-process, and the dashboard card — so
        an unscoped read here doesn't just blank a panel, it posts an empty
        checklist into a real issue comment. The adapter read stays best-effort
        on its own.
        """
        session_id = session_id or state.agent_session_id
        if not session_id:
            return None
        adapter = get_adapter(self.effective_kind(state))
        with self.transcript_scope(state):
            return adapter.latest_todo(state.transcript_scan_cwds[0], session_id)

    def queue_supported(self, workspace_id: str) -> bool:
        """Whether this workspace's provider can report an empty queue honestly."""
        state = self._reconcile_status(self._store.get(workspace_id))
        return get_adapter(self.effective_kind(state)).reports_queue

    def pending_queue(self, workspace_id: str) -> tuple[QueuedMessage, ...]:
        """What the harness is holding for this workspace but has not delivered
        — the engine seam ``GET /workspaces/{id}/queue`` reads.

        The :meth:`latest_todo` sibling in every respect that matters, and for
        the same reasons. Resolution is :meth:`_todo_session_id`, NOT
        ``agent_session_id``: codex mints no id at all and a rotated claude id
        is a dead pointer, so keying on the mint would exclude a whole provider
        by construction — the exact bug the todo route already documents.
        ``AgentSessionNotFound`` is raised only when neither the mint nor
        discovery names a session, so a caller that NAMED a workspace can tell
        404 from "a session exists and nothing is queued" (an empty tuple, a
        real answer). The adapter read stays best-effort on its own.
        """
        state = self._reconcile_status(self._store.get(workspace_id))
        session_id = self._todo_session_id(state)
        if not session_id:
            raise AgentSessionNotFound(f"workspace {state.id} has no recorded agent session")
        queued = self.pending_queue_for(state, session_id=session_id)
        # Only the daemon's in-process client saw the sends; never build one here.
        recent = getattr(self._native_steer_client, "recent_inputs", None)
        if recent is None or all(m.text for m in queued):
            return queued
        return label_queue(queued, recent(state))

    def pending_queue_for(
        self, state: WorkspaceState, *, session_id: str | None = None
    ) -> tuple[QueuedMessage, ...]:
        """:meth:`pending_queue` for a state a caller ALREADY holds reconciled —
        the :meth:`latest_todo_for` split, for the identical reason.

        Degrades to ``()`` for a sessionless workspace rather than raising (the
        404-vs-empty distinction is the *id* seam's contract), does NO discovery
        of its own (a scan per workspace per ~1 Hz tick is the daemon-CPU bug the
        transcript cache exists to prevent), and reads
        ``transcript_scan_cwds[0]`` because a filesystem adapter resolves a
        session by globbing its id — and because the codex arm ignores ``cwd``
        outright, its queue being keyed by thread id in a config-root-global
        store.

        Scoped, like every adapter read here: an unscoped read on a
        profile-pinned workspace resolves the wrong config dir and answers
        empty, which on this axis is indistinguishable from "nothing queued".
        """
        session_id = session_id or state.agent_session_id
        if not session_id:
            return ()
        adapter = get_adapter(self.effective_kind(state))
        with self.transcript_scope(state):
            return adapter.pending_queue(state.transcript_scan_cwds[0], session_id)

    def latest_task(self, workspace_id: str) -> str | None:
        """The workspace's current task text, UNCAPPED — the engine seam the
        issueops sticky-comment publisher reads in-process.

        The :meth:`latest_todo` sibling in every respect: same
        :meth:`_todo_session_id` resolution (NOT ``agent_session_id`` alone —
        codex mints no id and a rotated claude id is a dead pointer), same
        ``AgentSessionNotFound`` on a genuinely sessionless workspace so a
        caller that NAMED a workspace can tell 404 from "a session exists and
        carries no task text yet" (``None``), same best-effort adapter read.

        The text is the one ``AgentActivity.current_task`` carries, minus the
        adapters' ``_TASK_TEXT_CAP`` truncation. **The wire field stays
        capped**: it rides the ~1 Hz activity delta for every workspace on the
        host plus every TUI row and webapp card, where an arbitrarily large
        pasted prompt is a real cost. A reader that renders the text ONCE per
        flush — the sticky comment, inside a collapsed ``<details>`` — pays
        nothing for the whole text, so it reads it here instead of re-deriving
        a truncated one.
        """
        state = self._reconcile_status(self._store.get(workspace_id))
        session_id = self._todo_session_id(state)
        if not session_id:
            raise AgentSessionNotFound(f"workspace {state.id} has no recorded agent session")
        return self.latest_task_for(state, session_id=session_id)

    def latest_task_for(
        self, state: WorkspaceState, *, session_id: str | None = None
    ) -> str | None:
        """:meth:`latest_task` for a state a caller ALREADY holds reconciled —
        the :meth:`latest_todo_for` split, for the identical reason.

        Degrades to ``None`` for a sessionless workspace rather than raising
        (the 404-vs-``None`` distinction is the *id* seam's contract), does NO
        discovery of its own (a scan per workspace per tick is the daemon-CPU
        bug the transcript cache exists to prevent), and reads
        ``transcript_scan_cwds[0]`` because both filesystem adapters resolve a
        transcript by globbing the session id. Scoped, like every transcript
        read here: an unscoped read on a profile-pinned workspace answers
        ``None`` and the sticky comment silently drops the task line.
        """
        session_id = session_id or state.agent_session_id
        if not session_id:
            return None
        adapter = get_adapter(self.effective_kind(state))
        with self.transcript_scope(state):
            return adapter.latest_task(state.transcript_scan_cwds[0], session_id)

    # ─── task phase (the third status axis, see grove.core.phase) ──────────

    def phase_for(
        self, state: WorkspaceState, *, timeout: float | None = None, strict: bool = False
    ) -> PhaseReport | None:
        """The agent's own claim about how far through its task it is, or ``None``.

        Read from ``<worktree>/.grove/phase/<workspace id>.json`` — **the
        worktree root, never ``agent_cwd``**, and the two differ for a nested
        ``project_subpath``. Three reasons, in ascending order of how
        expensive getting it wrong would be:

        1. ``.grove/`` is already a worktree-root concept (it holds the
           project's committed ``config.json``); a second ``.grove`` inside a
           subdirectory would be a new location a user has to learn.
        2. The worktree root is the one directory that is unique per workspace
           AND is the bind-mount root inside a container, so host and
           containerized agents name the same file.
        3. **The git exclude that keeps ``pause``/``kill`` working is
           ANCHORED.** A pattern containing a slash in ``info/exclude`` matches
           only relative to the working-tree root, so ``.grove/phase/`` excludes
           ``<worktree>/.grove/phase/`` and NOT ``<worktree>/sub/.grove/phase/``
           (verified against real git). Anchoring at ``agent_cwd``
           would therefore leave every nested-project workspace's phase file
           untracked, and ``git worktree remove`` refuses on untracked files —
           pause and kill would break for exactly the workspaces the subpath
           feature exists to serve.

        The per-workspace key is what stops two ROOT workspaces (whose worktree
        IS the shared repo root) from overwriting each other — and it is also
        why the pre-per-agent single file is NOT read as a fallback. Under ROOT
        placement that file belongs to whichever workspace last wrote it, so a
        fallback hands every newcomer a stranger's claim until its own agent
        reports; measured on the reference host, a 42-day-old ``scoping`` note
        was inherited by each new root workspace and recorded into the durable
        history under the newcomer's id. A claim with no per-agent key has no
        owner, and ``None`` is the honest answer for one.

        Best-effort by contract, like ``peek``: a paused workspace whose
        worktree is gone, an unreadable file, or an agent's typo yields ``None``
        rather than breaking a caller's snapshot.
        """
        if state.runtime is Runtime.REMOTE:
            return self._remote_phase(state, timeout=timeout, strict=strict)
        attached = [ref.key for ref in state.ticket_refs]
        return PhaseFile.read(
            state.worktree_path, PhaseFile.key_for(state.id), attached_tickets=attached
        )

    def _remote_phase(
        self, state: WorkspaceState, *, timeout: float | None = None, strict: bool = False
    ) -> PhaseReport | None:
        """The phase claim in a remote worktree, read by its worker; ``None`` on any failure."""
        rel = PhaseFile.relpath(PhaseFile.key_for(state.id))
        remote = self._runtimes.remote
        try:
            bound = timeout if timeout is not None else GitRepo.TIMEOUT_SECONDS
            stamp = remote.run_in_worktree(state, ["stat", "-c", "%Y", rel], timeout=bound)
            body = remote.run_in_worktree(state, ["cat", rel], timeout=bound)
        except GroveError as exc:
            if strict:
                raise
            logger.debug("remote phase read for {} failed: {}", state.id, exc)
            return None
        if stamp.returncode != 0 or body.returncode != 0:
            return None
        try:
            updated_at = datetime.fromtimestamp(int(stamp.output.strip()), tz=UTC)
        except ValueError:
            return None
        attached = [ref.key for ref in state.ticket_refs]
        return PhaseFile.from_text(body.output, updated_at, attached_tickets=attached)

    def phase(self, workspace_id: str) -> PhaseReport | None:
        """:meth:`phase_for` by workspace id — the CLI/MCP read seam."""
        return self.phase_for(self._store.get(workspace_id))

    def set_phase(
        self,
        workspace_id: str,
        phase: TaskPhase,
        note: str | None = None,
        *,
        blocked: bool = False,
        ticket: str | None = None,
    ) -> PhaseReport:
        """Record a phase claim for a workspace, or for one of its tickets —
        the CLI verb / MCP tool seam.

        The in-workspace agent never comes through here; it writes the file
        directly (that is the whole point of the file channel). This is for an
        orchestrator or a human setting or correcting a claim from outside, so
        it is LOUD where :meth:`phase_for` is best-effort — a caller that asked
        to write is entitled to know it did not happen.

        ``ticket``, when given, MUST be one of ``state.ticket_refs``' own
        ``.key`` — never validated against free text, because a key this
        workspace never attached would seed a per-ticket claim the store, the
        sticky publisher and every other joiner can never reach. Checked
        against a FRESH read of the store (never a caller-cached list), so a
        detach that raced this call is honoured rather than silently
        overwritten. Raises :class:`TicketNotAttached`, naming both the
        rejected key and the workspace's actual attached keys, before touching
        the file. Omit it to set the workspace's own claim, unchanged from
        before.

        No event is emitted: the phase is derived per poll tick from the file
        rather than persisted on the record, so the existing
        ``session_activity`` delta already streams it (the fingerprint carries
        it). A ``workspace_changed`` wake-up would only tell clients to re-fetch
        a record that does not carry the phase at all.
        """
        state = self._store.get(workspace_id)
        if ticket is not None:
            attached = {ref.key for ref in state.ticket_refs}
            if ticket not in attached:
                raise TicketNotAttached(
                    f"ticket {ticket!r} is not attached to workspace {workspace_id!r}; "
                    f"attached: {', '.join(sorted(attached)) or 'none'}"
                )
        return PhaseFile.write(
            state.worktree_path,
            PhaseFile.key_for(state.id),
            phase,
            note,
            blocked=blocked,
            ticket=ticket,
            attached_tickets=[ref.key for ref in state.ticket_refs],
        )

    def invoke_control(self, workspace_id: str, name: str) -> None:
        """Invoke a named session control — a slash command or a skill.

        Thin trigger: composes the tool's ``/name`` invocation and delivers it
        through the EXISTING steer path (:meth:`send_message` → tmux keystroke /
        native channel / remote), so it reuses the whole dispatch, the settle
        window, and the audit trail rather than adding a second delivery
        mechanism. Kind-gated to the tools that actually expose a slash-control
        surface (``_CONTROL_KINDS``); a generic shell or a remote orchestrator
        raises ``CapabilityUnavailable`` (well-formed, but the runtime can't act
        on it). Best-effort dispatch semantics like ``send_message`` — 204/return
        is "delivered", not "ran"."""
        if f"/{name.strip().lstrip('/')}".startswith(MACRO_PREFIX):
            self.run_macro(workspace_id, name)
            return
        state = self._reconcile_status(self._store.get(workspace_id))
        cleaned = name.strip().lstrip("/").strip()
        if not cleaned:
            raise CapabilityUnavailable("cannot invoke an empty control")
        if state.native:
            control = "compact" if cleaned == "compact" else "command"
            supported = get_adapter(self.effective_kind(state)).native_controls
            if control not in supported:
                # Refused HERE, before dispatch: a native control crosses the
                # daemon fire-and-forget, so an owner's refusal would reach the
                # caller as "delivered" while nothing happened.
                raise CapabilityUnavailable(f"{state.agent_name} has no native {control} control")
            if control == "compact":
                self._steer_native(state, "compact")
            else:
                self._steer_native(state, "command", cleaned)
            self._emit("control_invoked", state.id, {"control": cleaned.split(" ", 1)[0]})
            return
        self._deliver_control(workspace_id, cleaned)

    def run_macro(self, workspace_id: str, invocation: str) -> None:
        """Run the Grove command ``/grove:<name>`` declared in ``cfg.macros``.

        The steps go to the native worker as ONE frame and it runs them in
        order, each after the provider reports the previous one finished — the
        owned stream is the only place that completion is observable, so a
        terminal workspace (no completion signal) and a provider whose owner
        cannot report one both refuse rather than fire the steps back to back.
        Dispatch semantics like every steer: returning means the worker has the
        command, not that it ran; progress lands in the workspace's stream pane.
        """
        name = invocation.strip().lstrip("/").removeprefix(MACRO_PREFIX.lstrip("/")).strip()
        macro = self._cfg.macros.get(name)
        if macro is None:
            raise MacroNotFound(
                f"no Grove command /grove:{name}; declare it under `macros` in config"
                + (f" (known: {', '.join(sorted(self._cfg.macros))})" if self._cfg.macros else "")
            )
        state = self._reconcile_status(self._store.get(workspace_id))
        kind = self.effective_kind(state)
        if kind not in _MACRO_KINDS or not self._steers_natively(state):
            raise CapabilityUnavailable(
                "Grove commands run on native Claude Code and OpenCode sessions, the "
                "runtimes that report when each step finishes"
            )
        if macro.kinds and kind not in macro.kinds:
            raise CapabilityUnavailable(
                f"Grove command /grove:{name} is declared for {', '.join(macro.kinds)} "
                f"sessions, and this one is {kind}"
            )
        self._native_steer().run_macro(
            state, json.dumps({"name": name, "steps": list(macro.steps)})
        )
        self._emit("control_invoked", state.id, {"control": f"grove:{name}"})

    def switch_model(self, workspace_id: str, model: str) -> None:
        """Switch the running session's model where the agent exposes a switch
        control.

        A native session takes the provider's own control verb. A claude_code or
        codex terminal takes the interactive ``/model <id>`` slash command,
        delivered through the same steer path as :meth:`invoke_control` (the
        provider boundary — the command shape is the tool's, the id forwarded
        verbatim, never interpreted). A kind with no model-switch channel (a bare
        shell, a remote session whose model is fixed at create, an OpenCode
        terminal) raises ``CapabilityUnavailable``."""
        cleaned = model.strip()
        if not cleaned:
            raise CapabilityUnavailable("cannot switch to an empty model id")
        state = self._reconcile_status(self._store.get(workspace_id))
        if self.effective_kind(state) in _CONTROL_KINDS and self._steers_natively(state):
            # A native session takes the provider's own control verb
            # (stream-json `set_model` / app-server `thread/settings/update`)
            # rather than a slash command typed as prose — same id, forwarded
            # verbatim, but acknowledged by the protocol instead of the screen.
            self._steer_native(state, "set_model", cleaned)
            return
        if self.effective_kind(state) not in _TERMINAL_MODEL_SWITCH_KINDS:
            raise CapabilityUnavailable(
                f"{state.agent_name} takes no model switch from outside its terminal; "
                "switch inside the agent's own UI"
            )
        self._deliver_control(workspace_id, f"model {cleaned}")

    def switch_effort(self, workspace_id: str, effort: str) -> None:
        """Change a running native session's reasoning effort over its control channel.

        Unlike the model id, the level IS validated here, against the adapter's
        ``efforts``: Claude acknowledges any string at all, so without this a
        typo reads as applied. Only a native session has a live control
        channel; a terminal one would need the tool's interactive ``/effort``
        typed into its pane, which cannot report back, so it is refused rather
        than guessed at.

        Args:
            workspace_id: The workspace whose session to change.
            effort: One of the agent kind's ``efforts``.

        Raises:
            EffortNotSupported: The kind lists no such level, or the workspace
                has no native control channel to carry it.
        """
        state = self._reconcile_status(self._store.get(workspace_id))
        offered = get_adapter(self.effective_kind(state)).efforts
        if effort not in offered:
            accepted = ", ".join(offered) if offered else "none"
            raise EffortNotSupported(
                f"workspace {state.id} cannot change effort to {effort!r}; "
                f"accepted levels: {accepted}"
            )
        if not self._steers_natively(state):
            raise EffortNotSupported(
                f"workspace {state.id} is not a native session; effort can only be "
                "changed live over the native control channel"
            )
        self._steer_native(state, "set_effort", effort)

    def _deliver_control(self, workspace_id: str, invocation: str) -> None:
        """Deliver a ``/invocation`` slash control through the steer path —
        the one dispatch both ``invoke_control`` and ``switch_model`` share, so
        they can't drift on gating or event shape. ``/`` is the slash-control
        syntax both enabled tools use; a future tool with a different prefix would
        move this to an adapter seam (YAGNI: two real impls, one prefix)."""
        state = self._reconcile_status(self._store.get(workspace_id))
        kind = self.effective_kind(state)
        cleaned = invocation.strip().lstrip("/").strip()
        if kind not in _CONTROL_KINDS:
            raise CapabilityUnavailable(
                f"agent kind {kind!r} exposes no in-session slash-control surface"
            )
        if not cleaned:
            raise CapabilityUnavailable("cannot invoke an empty control")
        # Reuse send_message wholesale (pane/native/remote dispatch + settle +
        # message_sent audit); add a distinct control_invoked event carrying only
        # the control NAME (its first token) — never trailing args, mirroring the
        # never-log-content rule the steer events already hold.
        self.send_message(workspace_id, f"/{cleaned}")
        self._emit("control_invoked", state.id, {"control": cleaned.split(" ", 1)[0]})

    def _pending_capture(self, session_id: str, tool_use_id: str) -> PendingQuestion:
        """The standing captured question for ``session_id``, or raise.

        Reads the hook sidecar and requires a captured question whose
        ``tool_use_id`` still matches. Raises ``QuestionNotPending`` with a reason
        that distinguishes *absent* (nothing captured — already answered/cleared)
        from *stale* (a different question is now pending)."""
        record = ClaudeHook.read(session_id, sidecar_dir=paths.agent_sidecar_dir())
        pending = record.question if record is not None else None
        if pending is None:
            raise QuestionNotPending(
                f"no pending question for session {session_id!r} "
                "(already answered, cancelled, or never asked)"
            )
        if pending.tool_use_id != tool_use_id:
            raise QuestionNotPending(
                f"pending question for session {session_id!r} is {pending.tool_use_id!r}, "
                f"not the requested {tool_use_id!r} (already answered or superseded)"
            )
        return pending

    def respawn(self, workspace_id: str) -> WorkspaceState:  # noqa: PLR0912, PLR0915
        """Recover a missing session or explicitly restart a host-native owner.

        OFFLINE means the persisted intent is RUNNING but the tmux session
        has vanished externally (the Grove user closed it, the host rebooted,
        a peer killed it). The worktree is intact, so we don't touch git —
        we only spin up a fresh session in the existing worktree and restart
        the agent. Init script is NOT re-run by default (the worktree was
        already initialized at create time); set `init_script.run_on_resume`
        to opt in for parity with `resume`. Root placement never re-runs init
        on respawn even with `run_on_resume` — init for a root workspace is a
        deliberate create-time choice and must not fire unattended in the user's
        real repo root.
        """
        raw = self._store.get(workspace_id)
        if self._launch_backend.provides_pane:
            state = self._reconcile_status(raw)
            ensure_can_respawn(
                state,
                promotable=self._is_promotable(state),
                # A container workspace whose agent outlived its host session
                # reads ACTIVE/IDLE but has exactly the missing viewport
                # this gate exists to rebuild — and rebuilding it now REATTACHES
                # the same agent rather than starting a new one (tmux's `-A`),
                # so the verb is cheap where it used to be destructive.
                sessionless=not tmux.has_session(state.tmux_session, self._tmux_server(state)),
            )
        else:
            # Headless: no tmux session can vanish to OFFLINE, so the
            # OFFLINE gate doesn't apply — respawn simply relaunches the detached
            # process. Only a live record (RUNNING intent, worktree recreated at
            # create) qualifies; a PAUSED (no worktree) / ERROR one has no runtime
            # to restart, same spirit as `ensure_can_respawn`.
            if raw.status != WorkspaceStatus.RUNNING:
                raise WorkspaceStateError(
                    f"cannot respawn headless workspace {raw.id}: status is "
                    f"{raw.status}, expected running"
                )
            state = raw
        agent = self._cfg.find_agent(state.agent_name)
        if agent is None:
            raise GroveError(
                f"agent {state.agent_name!r} no longer present in config; "
                "edit your config or kill this workspace"
            )
        agent.launch_env(os.environ)  # refuse before the old session is torn down
        worktree = Path(state.worktree_path)
        if not worktree.is_dir():
            # Defensive: reconcile should already have flagged this as
            # ORPHANED, not OFFLINE. Treat as a hard error.
            raise GroveError(
                f"worktree {worktree} is missing; cannot respawn — "
                "use kill to clean up the stranded record"
            )

        # Respawn CONTINUES a session whose transcript already exists, and mints
        # a fresh one only when there is nothing to continue.
        #
        # The old shape always minted, on the reasoning that "the old process
        # vanished". That is true of the PROCESS and false of the CONVERSATION:
        # the session lives in the transcript file, not in the dead child, and
        # `claude -p --resume <id>` / `codex app-server` + `thread/resume` both
        # continue it — measured on 2.1.270 and 0.154.0, a resumed session
        # recalls a codeword set before its owner exited, and Claude's resume
        # keeps the same id and file. So a respawn after a crashed worker,
        # a reboot or a `kill -9` now picks the work back up where it stopped
        # instead of starting an amnesiac agent in the same worktree.
        #
        # `_pinned_session_materialized` is the same predicate `resume()` gates
        # on, for the same reason: a pinned id with no transcript is a dead
        # pointer, and asking a provider to resume one fails the launch where
        # minting simply starts.
        respawn_session_id: str | None = state.agent_session_id or None
        resume = bool(
            respawn_session_id
            and agent.kind in _RESUMABLE_KINDS
            and self._pinned_session_materialized(agent, state)
        )
        if state.agent_session_id and not resume:
            try:
                respawn_session_id = self._mint_agent_session_id(
                    agent, worktree=state.agent_cwd, title=state.title
                )
            except MewboError as exc:
                self._emit("error", state.id, {"phase": "respawn.agent_session", "error": str(exc)})
                raise
        launch_decoration = self._compose_launch(
            agent, respawn_session_id, state=state, native=state.native, resume=resume
        )

        init_changes: dict[str, object] = {}
        if state.placement is Placement.WORKTREE and self._cfg.init_script.run_on_resume:
            # Gated on the persisted runtime, which respawn re-resolves only
            # AFTER this block (`_ensure_runtime(promote=True)`) — so a promotion
            # takes effect from the NEXT init, never retroactively deciding that
            # this run's script was for the other runtime.
            init_enabled = self._init_enabled(state)
            init_log = paths.init_log_path(state.id)
            init_started = _utcnow()
            init = _InitRun()
            if init_enabled:
                init = self._run_init_script(state=state, worktree=worktree, log_path=init_log)
            abort = self._init_abort_detail(
                init, log_path=init_log, rollback="the respawn stopped before relaunching"
            )
            if abort is not None:
                self._emit("error", state.id, {"phase": "respawn.init_script"})
                raise GroveError(abort)
            init_changes = dict(_init_outcome(init_enabled, init.rc, init_started, init_log))

        # Respawn is the promotion verb: a workspace that fell back to
        # the host re-evaluates the decision tree here, and only here.
        state = self._ensure_runtime(state, promote=True)

        # Respawn's OFFLINE gate normally guarantees the session is already
        # gone, so the launch below could just create one. A fallback workspace
        # breaks that assumption: it is ALIVE on the host, and promoting it is
        # precisely a respawn from a live state — so the stale session has to go
        # first, or `create_session` refuses with "session already exists" and
        # the promotion the user was told to run dies after the container is up.
        # Best-effort: a session that is already gone is the normal case.
        if self._launch_backend.provides_pane:
            # Stop the old writer before another process resumes its transcript.
            # An absent session is already a no-op; a failed stop must be loud.
            tmux.kill_session(
                state.tmux_session, wait_for_exit=state.native, server=self._tmux_server(state)
            )
        if state.native and state.agent_session_id:
            # The old native process is gone; drop any ask it left in the sidecar.
            sidecar_dir = paths.agent_sidecar_dir()
            prior = ClaudeHook.read(state.agent_session_id, sidecar_dir=sidecar_dir)
            if prior is not None and prior.question is not None:
                ClaudeHook.record_native_question(
                    state.agent_session_id, None, sidecar_dir=sidecar_dir
                )

        transcript_context: TranscriptContext | None = None
        if state.runtime is Runtime.REMOTE:
            state = self._respawn_remote(state, agent, launch_decoration, resume=resume)
        else:
            try:
                transcript_context = self._launch(state, agent, launch_decoration, resume=resume)
            except Exception as exc:
                self._emit("error", state.id, {"phase": "respawn.tmux", "error": str(exc)})
                raise GroveError(f"could not start tmux session: {exc}") from exc

        # Persisted intent is already RUNNING; refresh the timestamp, the freshly
        # minted session id, the launch-derived transcript context, and any init
        # changes. Status stays RUNNING; the next list()/peek() promotes it to
        # ACTIVE.
        new_state = _replace(
            self._store.get(workspace_id),
            status=WorkspaceStatus.RUNNING,
            updated_at=_utcnow(),
            error_detail=None,
            agent_session_id=respawn_session_id,
            transcript_context=transcript_context,
            # Re-read from the store above, so the runtime fields this respawn
            # just resolved (a promotion, a re-provisioned container) have to be
            # carried across explicitly or the promotion silently reverts.
            runtime=state.runtime,
            runtime_fallback_reason=state.runtime_fallback_reason,
            container=state.container,
            remote=state.remote,
            provision_status=state.provision_status,
            provision_duration_ms=state.provision_duration_ms,
            provision_log_path=state.provision_log_path,
            **init_changes,
        )
        self._store.save(new_state)
        self._emit("respawned", state.id)
        return new_state

    def _respawn_remote(
        self, state: WorkspaceState, agent: AgentSpec, decoration: _Argv, *, resume: bool
    ) -> WorkspaceState:
        """Replace a remote workload with a fresh one on the pushed branch.

        The session CONTINUES when its transcript is mirrored on this host
        (``resume``, the same answer respawn gives every runtime): the new
        worker seeds its home from the host copy before it starts the provider,
        and mints the pinned id fresh only if that copy cannot be fetched. The
        branch is pushed first while the worker still answers; a failed push
        refuses unless the platform says the old workload is already gone, since
        then there is nothing left to lose.
        """
        remote = self._runtimes.remote
        if state.remote is None:
            raise GroveError(f"workspace {state.id} has no remote workload to respawn")
        try:
            remote.push(state)
        except ContainerError:
            if remote.liveness(state) is not False:
                raise
            logger.warning("respawning {} from its last pushed branch", state.id)
        residue = remote.teardown(state).failure
        if residue is not None:
            raise GroveError(f"the old workload of {state.id} was not removed: {residue}")
        try:
            return self._launch_remote(
                state, agent, decoration, state.remote.runtime, resume=resume
            )
        except GroveError as exc:
            self._emit("error", state.id, {"phase": "respawn.remote", "error": str(exc)})
            raise

    def provision_progress(self, workspace_id: str) -> ProvisionProgress:
        """How far along this workspace's container provision is.

        The id seam over :meth:`ProvisionProgress.read`, which is the state
        seam a caller holding a reconciled state should use instead — the
        ``pane_target_for`` / ``latest_todo_for`` split, for the same reason:
        this one re-fetches from the store.

        Answers for a FINISHED provision too, and deliberately so: a user who
        arrives late still wants the log of the build they waited through, and
        a failed one is exactly when its tail is worth reading.
        """
        return ProvisionProgress.read(self._store.get(workspace_id))

    def peek(self, workspace_id: str) -> WorkspacePeek:
        """Rich snapshot for the rail: branch metrics, recent commits, and a
        one-shot agent-pane capture. Recompute it whenever you want a fresh
        frame; nothing here is cached or animated.

        Failures in the underlying git/tmux helpers degrade to zeros / empty
        rather than raise — peek must never break a render loop. Status
        reconciliation (RUNNING → ACTIVE/IDLE/OFFLINE/ORPHANED, see
        `_reconcile_status`) is applied to the returned `state` but never
        persisted — `list()` does the same promotion for the table.
        """
        state = self._reconcile_status(self._store.get(workspace_id))

        try:
            git = self.git_for(state)
            branch = self._changes_branch(state)
            ahead, behind = git.ahead_behind(branch, state.base_branch)
            added, removed = git.diff_stats(branch, state.diff_base)
            commits = git.recent_commits(branch, limit=3)
        except Exception as exc:  # peek is best-effort; never raise
            logger.debug("peek({}) git stats failed: {}", workspace_id, exc)
            ahead = behind = added = removed = 0
            commits = ()

        try:
            dirty = self.git_for(state).dirty_file_count(state.changes_root)
        except Exception as exc:
            logger.debug("peek({}) dirty count failed: {}", workspace_id, exc)
            dirty = 0

        snapshot, snap_at = self._capture_pane(state)

        return WorkspacePeek(
            state=state,
            base_ahead=ahead,
            base_behind=behind,
            diff_added=added,
            diff_removed=removed,
            dirty_files=dirty,
            recent_commits=commits,
            agent_snapshot=snapshot,
            snapshot_taken_at=snap_at,
        )

    def commits(self, workspace_id: str) -> tuple[CommitSummary, ...]:
        """Comprehensive commit history for a workspace, newest first.

        ``git log <diff_base>..branch`` — every commit made in this workspace
        since it was created. The anchor is the commit recorded at create
        (``WorkspaceState.diff_base``), NOT the base branch: for a ROOT
        workspace the branch and the base branch are the same ref, so the
        branch-derived range collapsed to empty however much work was done.
        Distinct from ``peek.recent_commits`` which walks all of branch history
        (no fork-point filter) and is capped at 3 for the TUI's tight rail.

        **A record with no recorded anchor is answered by TIME, not by a ref.**
        ``diff_base``'s fallback is `base_branch`, and this is the one consumer
        for which that degradation does not survive contact with ROOT placement:
        a root workspace's `base_branch` is the literal ``"HEAD"``, so the range
        collapses to empty however much work happened, and the card then prints
        a confident false claim ("no commits on this branch yet") rather than a
        degraded one. Reproduced on this repo's own root workspace: **0 commits
        from the ref range against 106 from the ``--since`` form**. So a null
        anchor takes ``branch_commits_since(branch, created_at)`` — a recorded
        fact answering a different, well-posed question — and the answer says
        which question it was via `CommitScope`, because the count errs high.
        With an anchor present nothing changes: `diff_base` IS `base_commit`
        there, so the call is byte-identical to what it always was.

        A merge-base backfill stays refused, for the reason this module already
        records: it would be indistinguishable on the wire from a recorded fact.
        A timestamp is not, and never claims to be the anchor.

        **The window is taken only where the ref range CANNOT answer, which is
        a property of the refs and not of the record's shape.** On a legacy
        Grove-created branch ``base_branch`` is a real, different ref and the
        range is exact, so trading it for a window that can over-report would
        lose precision this method already had. The test is therefore whether
        the two ends resolve to the same commit — true for root placement (where
        `base_branch` is the literal ``"HEAD"``), and the one condition under
        which the answer is *structurally* zero rather than measured. An
        unresolvable base is degenerate for the same reason: `branch_commits`
        could only raise on it.

        Best-effort: degrades to ``()`` on git failure, mirroring the
        peek-helpers' never-raise contract for read paths. The daemon's
        ``GET /workspaces/{id}/commits`` is the wire shape consumers
        receive; the TUI doesn't call this method today (its rail keeps
        the truncated summary).
        """
        state = self._reconcile_status(self._store.get(workspace_id))
        try:
            branch = self._changes_branch(state)
            if state.base_commit is None and self._range_is_degenerate(state):
                return self.git_for(state).branch_commits_since(branch, state.created_at)
            return self.git_for(state).branch_commits(branch, state.diff_base)
        except Exception as exc:
            logger.debug("commits({}) git failed: {}", workspace_id, exc)
            return ()

    def _range_is_degenerate(self, state: WorkspaceState) -> bool:
        """Whether ``diff_base..branch`` can only ever be empty, refs aside.

        Two ends that resolve to one commit describe an empty range by
        construction, so a zero from it is a property of the record rather than
        a measurement of the work. That is the single condition under which
        `commits` prefers a time window — narrower than "has no anchor", which
        would also demote the legacy records whose `base_branch` is exact.

        An unresolvable end counts as degenerate: `branch_commits` has nothing
        to walk from there either.
        """
        base = self._git.rev_parse(state.diff_base)
        return base is None or base == self._git.rev_parse(self._changes_branch(state))

    def working_diff(
        self,
        workspace_id: str,
        *,
        path: str | None = None,
        max_bytes: int = WORKING_DIFF_MAX_BYTES,
    ) -> WorkspaceDiff:
        """Every file this workspace has changed since it was created.

        **Scope is the worktree against the recorded creation anchor
        (``WorkspaceState.base_commit``), INCLUDING untracked files** — so a
        file the agent committed an hour ago is still in the answer. Anchoring
        on `HEAD` instead made the patch go blank the moment the agent
        committed, which is precisely when a reviewer wants it, and it is the
        *only* axis a ROOT workspace has: there the branch IS the base branch,
        so the committed-vs-base stats collapse to zero.

        The anchor is a fact recorded once, never a range re-derived here — the
        base branch moving on afterwards must not change what this workspace is
        credited with. A record written before the anchor existed falls back to
        `HEAD`, i.e. exactly the historical uncommitted-only patch; that is the
        honest degradation, not a fabricated baseline. **This is why the patch's
        file count no longer matches `peek`'s `dirty_files`** once anything has
        been committed: that counter deliberately stays the *uncommitted* churn
        signal the activity stream fingerprints.

        Untracked files are appended as individual all-additions patches
        because `git diff` omits them entirely (see `untracked_patch` for why
        the index is never touched to get them).

        Bounded by `max_bytes`, cut at a whole-file boundary so the result is
        always a parseable patch, with `truncated` saying so. A caller wanting
        one file passes `path` — the per-file form is what lets a client read a
        big tree one file at a time instead of raising the cap.

        Never raises: an unreadable worktree is `available=False` with a
        reason, which is a materially different answer from an empty patch.
        """
        state = self._reconcile_status(self._store.get(workspace_id))
        worktree = state.changes_root
        # A remote worktree is never on this disk; its worker answers or the
        # read fails below as `git_failed`, never as a confident empty patch.
        if state.runtime is not Runtime.REMOTE:
            if not worktree.exists():
                return WorkspaceDiff.unavailable("worktree_missing")
            if GitRepo.detect_root(worktree) is None:
                return WorkspaceDiff.unavailable("not_a_repo")
        try:
            return self._compose_working_diff(
                self.git_for(state),
                worktree,
                base=state.base_commit or "HEAD",
                path=path,
                max_bytes=max_bytes,
            )
        except Exception as exc:  # a read must never break the caller
            logger.debug("working_diff({}) failed: {}", workspace_id, exc)
            return WorkspaceDiff.unavailable("git_failed")

    def _compose_working_diff(
        self, git: GitRepo, worktree: Path, *, base: str, path: str | None, max_bytes: int
    ) -> WorkspaceDiff:
        """Concatenate the tracked patch and each untracked file's, under the cap.

        The only structure this imposes on git's output is finding the
        `diff --git ` file headers — a cut point, not a parse. Splitting there
        is what makes truncation safe; counting them is what makes `files`
        describe the patch actually returned rather than the one git offered.
        """
        chunks: list[str] = []
        tracked = git.tracked_patch(worktree, base=base, path=path)
        if tracked:
            chunks.extend(_split_file_patches(tracked))
        untracked = git.untracked_files(worktree)
        for rel in untracked if path is None else [p for p in untracked if p == path]:
            chunk = git.untracked_patch(worktree, rel)
            if chunk:
                chunks.append(chunk)

        kept: list[str] = []
        size = 0
        for chunk in chunks:
            if size + len(chunk) > max_bytes and kept:
                return WorkspaceDiff(patch="".join(kept), files=len(kept), truncated=True)
            kept.append(chunk)
            size += len(chunk)
        # A single file over the cap is kept WHOLE rather than cut mid-hunk:
        # the client's remedy is the per-file form, and a corrupt patch would
        # be worse than a large one.
        return WorkspaceDiff(
            patch="".join(kept), files=len(kept), truncated=len(kept) < len(chunks)
        )

    def peek_pane(
        self, workspace_id: str, *, agent: str = ""
    ) -> tuple[str | None, datetime | None]:
        """Tmux-only fast path: just the agent-pane snapshot. Used by the
        rail's fast pane-tick (~250 ms) so we don't redo git ahead/behind
        and diff stats — those move at human pace, the pane moves at agent
        pace. Best-effort: returns (None, None) on any failure or for
        non-live workspaces.

        ``agent`` names one of the ADDITIONAL agents a container may host;
        empty is the workspace's own agent and is unchanged. Naming one
        on a workspace that cannot host several is a typed refusal rather than a
        silent empty snapshot — this is the one place best-effort would be
        actively misleading, because "that agent printed nothing" and "there is
        no such agent" are different answers a user acts on differently.

        A workspace that no longer exists is one of those failures, and it is
        the ordinary one on this path: the ~250 ms tick fires against whatever
        the rail last selected, so a `kill` between two ticks leaves the next
        one asking about a deleted record. Only the lookup is guarded — the
        typed refusal above still raises, for the reason its own paragraph
        gives.
        """
        try:
            record = self._store.get(workspace_id)
        except WorkspaceNotFound:
            return None, None
        state = self._reconcile_status(record)
        if agent:
            self._container_tmux_or_refuse(state, session=agent)
        return self._capture_pane(state, session=agent)

    def primary_transcript(self, workspace_id: str) -> tuple[Path, ...]:
        """Transcript file(s) for the workspace's agent session, or ``()`` if untracked.

        Resolves the adapter from the agent's ``kind`` and the persisted session
        id, then asks it to locate the file(s) under the worktree cwd. Read-only
        and best-effort — the adapter never raises. Empty for a generic/shell
        agent (no session id), a legacy record, or before the transcript is first
        written (the STARTING window). The ``ActivityService`` builds on
        this to parse activity.

        A tuple (point-in-time snapshot), matching ``list_local_branches`` — the
        files on disk may change after the call, so an immutable return can't
        mislead the caller about live state.

        Honors ``state.transcript_context``: a session launched under
        a different runtime context records a cwd/config dir the host reader
        can't guess, so an override substitutes that recorded cwd and scopes the
        adapter's config-dir env var for this one call. No override (the default)
        is byte-for-byte the behavior that predates the override.

        Kind comes from ``effective_kind`` — the persisted-``agent_kind``-wins
        rule every other read path follows. A bare ``find_agent`` lookup fell to
        ``"generic"`` (blank result) whenever the agent wasn't in this manager's
        config, which ``builtin_agents: false`` and repo-scoped rosters make far
        more reachable than the legacy-record case it was written for.
        """
        state = self._store.get(workspace_id)
        if not state.agent_session_id:
            return ()
        kind = self.effective_kind(state)
        ctx = state.transcript_context
        cwd = Path(ctx.agent_cwd) if ctx is not None else Path(state.worktree_path)
        with self.transcript_config_dir_scope(kind, ctx.config_dir if ctx is not None else None):
            return tuple(get_adapter(kind).locate_transcripts(cwd, state.agent_session_id))

    def final_result(self, workspace_id: str) -> FinalResult | None:
        """The primary session's latest assistant reply and whether its turn is over.

        Resolved exactly like :meth:`primary_transcript` (persisted session id,
        effective kind, recorded transcript context), so the reply read here is
        the one the transcript view shows. Best-effort like the adapter itself.

        Returns:
            The reply, or ``None`` before the agent has answered, for an agent
            with no session id (a bare shell), or for a remote workspace, whose
            transcript lives on its worker.
        """
        state = self._store.get(workspace_id)
        if not state.agent_session_id or state.runtime is Runtime.REMOTE:
            return None
        kind = self.effective_kind(state)
        ctx = state.transcript_context
        cwd = Path(ctx.agent_cwd) if ctx is not None else Path(state.worktree_path)
        with self.transcript_config_dir_scope(kind, ctx.config_dir if ctx is not None else None):
            return get_adapter(kind).final_result(cwd, state.agent_session_id)

    def transcript_tail(self, workspace_id: str, lines: int) -> str:
        """The newest ``lines`` of the workspace's primary transcript, as text.

        Read where the transcript lives: this host's file, or for a REMOTE
        workspace its worker's, located by the worker in its own namespace.
        Empty means no transcript has been written yet.

        Raises:
            CapabilityUnavailable: A remote workspace read from a process with
                no channel to its worker.
            PaneNotFound: A remote worker that is not connected or did not
                answer: unreachable, never an empty transcript.
        """
        state = self._store.get(workspace_id)
        if state.runtime is Runtime.REMOTE:
            answered = self._runtimes.remote.transcript_tail(
                state, lines, timeout=GitRepo.TIMEOUT_SECONDS
            )
            if answered.returncode != 0:
                raise PaneNotFound(f"workspace {state.id}'s transcript: {answered.output.strip()}")
            return answered.output
        files = self.primary_transcript(workspace_id)
        if not files:
            return ""
        try:
            text = files[-1].read_text(errors="replace")
        except OSError:
            return ""
        return "".join(text.splitlines(keepends=True)[-lines:])

    @staticmethod
    def transcript_config_dir_scope(
        kind: str, config_dir: str | None
    ) -> contextlib.AbstractContextManager[None]:
        """Apply ``kind``'s root override for one adapter read.

        Filesystem adapters resolve their roots from the task-local helper
        before consulting ``os.environ``.  This preserves the established
        signature and ``None`` no-op behavior without process-global mutation:
        executor workers reading different workspace profiles cannot cross-read
        each other's transcripts.  An empty string remains an explicit clearing
        override, matching the existing scope contract.
        """
        return config_dir_scope(TranscriptContext.CONFIG_DIR_ENV.get(kind), config_dir)

    def transcript_scope(self, state: WorkspaceState) -> contextlib.AbstractContextManager[None]:
        """THE scope every adapter read for ``state`` must run inside.

        Wrap each adapter call that resolves a transcript, a rollout, or a
        config-dir-derived surface in this. The workspace's agent may have been
        launched under a pinned ``CLAUDE_CONFIG_DIR``/``CODEX_HOME`` that
        this process — the daemon, the TUI — does not share, and every
        filesystem adapter resolves that env *ambiently* at call time. An
        unscoped read therefore searches the reader's own profile and finds
        nothing.

        **Resolves the kind itself** rather than taking one, so no caller can
        scope a read with a kind that disagrees with the workspace's own
        (``effective_kind`` is already the single answer to "which adapter is
        this workspace's"). Pass the state; there is nothing else to get wrong.

        Returns a context manager instead of being one so the unpinned case —
        no ``transcript_context``, the overwhelming majority — is a bare
        ``nullcontext``: the hot poll path allocates nothing else and behaves
        byte-for-byte as it did before any of this existed. The env it mutates
        is **process-global**, so hold the returned scope around the adapter
        call ONLY, never across a whole request or a whole workspace.

        Why this is a public seam rather than four inline ``with`` blocks: the
        invariant was independently forgotten at four separate read sites
        (the fleet drill-in 404, an empty todo posted to a Gitea issue,
        the wrong profile's slash commands, a blank ``current_model``). Four
        bespoke blocks would distribute the same forgettable rule four more
        ways; one named seam gives it a home a new read path can find.
        """
        ctx = state.transcript_context
        if ctx is None:
            return contextlib.nullcontext()
        return self.transcript_config_dir_scope(self.effective_kind(state), ctx.config_dir)

    def _pinned_session_materialized(self, agent: AgentSpec, state: WorkspaceState) -> bool:
        """Whether ``state``'s pinned session already has a transcript on disk.

        The materialization test the unpause path gates its resume-vs-mint choice
        on: a session is materialized when the adapter locates at least one
        transcript for the pinned id, scanning the ``transcript_scan_cwds`` union
        so a nested project's root-recorded transcript still counts — or,
        with a ``transcript_context`` override, the one recorded cwd it
        names instead, under its scoped config dir. No pinned id → not
        materialized (nothing to continue). Best-effort like every adapter read.
        """
        if not state.agent_session_id:
            return False
        adapter = get_adapter(agent.kind)
        ctx = state.transcript_context
        config_dir = ctx.config_dir if ctx is not None else None
        with self.transcript_config_dir_scope(agent.kind, config_dir):
            return any(
                adapter.locate_transcripts(cwd, state.agent_session_id)
                for cwd in state.transcript_scan_cwds
            )

    def effective_kind(self, state: WorkspaceState) -> AgentKind:
        """The adapter kind for ``state`` — persisted at create, else config.

        Prefers the kind persisted at create (resolves a repo-scoped agent the
        daemon's global config never loaded); falls back to a config lookup for
        legacy records written before ``agent_kind`` existed, then ``generic``.
        THE single definition, so the remap/create kind gate and the dashboard
        can't disagree about what a workspace runs. ``ActivityService`` used to
        carry a verbatim copy (``_effective_kind``); it was deleted in favour of
        calling this, because two implementations of "which adapter reads this
        workspace" is exactly the drift that kind-scoping was cleaning up.
        Public because ``SessionExplorer`` also restricts its per-workspace scan
        to this one kind, so the picker never offers a foreign-kind session
        the remap gate below would reject.
        """
        if state.agent_kind is not None:
            return state.agent_kind
        agent = self._cfg.find_agent(state.agent_name)
        return agent.kind if agent is not None else "generic"

    def _mint_agent_session_id(
        self,
        agent: AgentSpec,
        *,
        worktree: Path,
        title: str,
        model: str | None = None,
        resume_session_id: str | None = None,
        fork: bool = False,
    ) -> str | None:
        """Mint the session id for a NEW agent run — the single fork create()
        and respawn() share so the verbs can't drift; resume() deliberately
        skips it (continue = keep the persisted id; mewbo re-engagement is a
        follow-up surface).

        Two opposite minting directions, worth naming:

        - **claude_code / opencode**: CLIENT-minted — the adapter mints an id in
          its tool's own format (``mint_session_id``) and Grove launches with
          it, so the session is known by construction. Codex and generic agents
          mint nothing.
        - **mewbo**: SERVER-minted — ``POST /api/sessions`` creates the remote
          session anchored to the worktree ``cwd`` (which the API validates is
          an existing directory — callers therefore invoke this only after the
          worktree is on disk) and the RETURNED id is what Grove persists.

        ``fork`` says the launch copies another session; an adapter whose fork
        mints the copy's id itself (OpenCode) then pins nothing.

        ``resume_session_id`` short-circuits both: adopt the chosen id
        verbatim, no mint. The kind-support check already ran at create()'s gate
        (before any side effect), so reaching here means a resumable kind. This
        is why even codex — which normally mints nothing and relies on fs
        discovery — becomes tracked by construction on a resume: its returned id
        is persisted as ``agent_session_id``.

        Local kinds never raise; the remote kind raises the typed ``MewboError``
        and the caller treats it like a fail_fast init (loud, transactional).
        """
        if resume_session_id is not None:
            return resume_session_id
        if agent.kind == "mewbo":
            # `model` (create-only) forwards to the remote session-create —
            # mewbo has no launch `--model` flag (the model is server-side), so
            # this is the one place a per-create model choice can reach it.
            return self._mewbo().create_session(cwd=str(worktree), title=title, model=model)
        return get_adapter(agent.kind).mint_session_id(fork=fork)

    def _rename_agent_session(self, state: WorkspaceState) -> None:
        """Carry a workspace's new title to its agent's own session, where the tool has names.

        A workspace usually starts under a generated id and is named a minute
        later, by its agent. Without this the tool's own apps keep the first name.
        Best-effort: the workspace is already renamed, and a failed call here
        costs a label.

        Args:
            state: The workspace as just saved, carrying its new title.
        """
        adapter = get_adapter(self.effective_kind(state))
        session_id = self._todo_session_id(state)
        agent = self._cfg.find_agent(state.agent_name)
        if (
            not isinstance(adapter, TitledAdapter)
            or not session_id
            or agent is None
            or state.runtime is not Runtime.HOST
        ):
            return
        try:
            renamed = adapter.rename_session(session_id, state.title, command=agent.command)
        except Exception as exc:
            logger.debug("renaming the agent session of {} failed: {}", state.id, exc)
            return
        if not renamed:
            logger.debug("the agent session of {} did not take its new title", state.id)

    def _seed_agent_session(
        self,
        agent: AgentSpec,
        source: SessionListing,
        *,
        session_id: str | None,
        cwd: Path,
        title: str,
        model: str | None,
    ) -> None:
        """Start the new agent's session from another agent's conversation.

        The source adapter reads its own transcript and the target adapter
        writes its own session, so neither learns the other's format.

        Args:
            agent: The agent the new workspace launches.
            source: The session whose conversation is moved.
            session_id: The id minted for the new session.
            cwd: The directory the new agent runs in.
            title: The new workspace's title, which names the session in the
                target tool. Left unnamed, the tool titles it after Grove's own
                first prompt and every moved session reads the same.
            model: The model the new session continues on, or ``None`` for the
                agent's default.

        Raises:
            SessionSeedError: The source has no readable conversation, the
                agent minted no id to seed, or its tool refused the conversation.
        """
        adapter = get_adapter(agent.kind)
        messages = self._session_explorer().messages_for(source)
        if not messages or session_id is None or not isinstance(adapter, SeedableAdapter):
            raise SessionSeedError(
                f"session {source.summary.session_id} has no conversation that can be "
                f"moved into a {agent.kind!r} agent"
            )
        adapter.seed_session(
            SessionSeed(
                session_id=session_id,
                cwd=cwd,
                messages=messages,
                source_kind=source.summary.adapter_kind,
                title=title,
                model=model,
            ),
            command=agent.command,
        )

    def _devcontainer(self) -> DevcontainerCli:
        """The devcontainer CLI: injected (tests) or built once — the `_mewbo` shape.

        Needed because the multi-agent verbs reach the CLI
        DIRECTLY rather than through the provisioner or the launch backend, both
        of which already tolerate a `None` and build their own.
        """
        if self._devcontainer_cli is None:
            self._devcontainer_cli = DevcontainerCli()
        return self._devcontainer_cli

    def _mewbo(self) -> MewboClient:
        """The Mewbo REST client: injected (tests) or built once from config."""
        if self._mewbo_client is None:
            self._mewbo_client = MewboClient(self._cfg.mewbo)
        return self._mewbo_client

    def _native_steer(self) -> native.NativeSteerClient:
        """The pane-less steering client: injected, or built once per process shape.

        The daemon injects its coordinator-backed client so a route reaches the
        owner worker in-process. Any other process (CLI, TUI) has no road to
        the worker except the daemon, so the default is
        :class:`~grove.core.native.DaemonSteerClient` at the configured hook
        URL — the ``_mewbo`` pattern for the native delivery path.
        """
        if self._native_steer_client is None:
            self._native_steer_client = native.DaemonSteerClient(
                self._cfg.hooks.daemon_url or DEFAULT_DAEMON_LOOPBACK_URL
            )
        return self._native_steer_client

    def _launch(
        self,
        state: WorkspaceState,
        agent: AgentSpec,
        decoration: _Argv,
        *,
        resume: bool = False,
    ) -> TranscriptContext | None:
        """Start the agent for ``state`` and return the transcript context to persist.

        The single launch site all three verbs (create/resume/respawn) go
        through, so the persisted context is written ONCE and can't drift — the
        reason it lives here rather than at each call site. Persisting on every
        launch (not just create) is what keeps the context honest: an operator
        who adds, changes, or removes an ``AgentSpec.env`` config-dir pin has it
        picked up at the next relaunch, including the clear-back-to-``None``
        case. Raises whatever the backend raises — each caller keeps its own
        error phase and rollback around this.

        The context itself is the BACKEND's answer, stored verbatim: only
        the runtime that launched the agent knows how its namespace maps onto
        this host's filesystem, so any post-processing here would be the
        manager re-acquiring policy it cannot hold correctly. ``None`` — a
        runtime with nothing reachable to record — persists as ``None``, exactly
        as the old ``host_namespace=False`` gate did, because the read side acts
        on whatever is stored and a wrong context is worse than none.
        """
        backend = self._backend_for(state)
        spec = self._launch_spec(state, agent, decoration, resume=resume)
        # So the path this launch is about to NAME in the agent's env is a plain
        # file write, with no `mkdir` step to spend a line of the instructions
        # string on. Best-effort, and free after the first launch.
        PhaseFile.ensure_dir(state.worktree_path)
        # Seed one entry per already-attached ticket so the agent finds the
        # keys already there and edits them, rather than composing
        # `f"{provider}:{id}"` from prose it may have skimmed (PhaseFile.seed).
        # Best-effort like `ensure_dir` just above — a seed failure costs a
        # convenience, never the launch.
        PhaseFile.seed(
            state.worktree_path,
            PhaseFile.key_for(state.id),
            [ref.key for ref in state.ticket_refs],
        )
        # Before the agent runs, never after: a stale record from the
        # PREVIOUS launch would make the relaunched agent read as dead the
        # instant it started — and `respawn` is the documented remedy for
        # exactly the failure this records, so poisoning it would take the fix
        # and the way out with the same stone.
        if spec.exit_record is not None:
            AgentExit.prepare(spec.exit_record)
        backend.launch(spec)
        return backend.transcript_context(spec)

    def _launch_spec(
        self,
        state: WorkspaceState,
        agent: AgentSpec,
        decoration: _Argv,
        *,
        resume: bool = False,
    ) -> LaunchSpec:
        """Assemble the `LaunchSpec` handed to the launch backend.

        One builder for all three launch sites (create/resume/respawn) so the
        spec can't drift between them. `agent_cwd` roots both the session and the
        layout windows: the worktree/branch anchor at the repo root, the agent
        session only *starts* here (the nested-cwd split). The composed
        `decoration` comes from `_compose_launch` + the adapter — this only
        packages the assembled command as structured data for the backend.
        """
        env = self._launch_env(state, agent)
        command = agent.command
        if state.native:
            # Deferred: the launch module mints credentials through the auth
            # store, which a manager that only ever reads never needs.
            from grove.core.native_launch import NativeLaunch  # noqa: PLC0415

            share = self._share_plan(state, agent)
            # Mailbox decoration carries its initial prompt separately; the
            # native owner receives provider argv without a trailing task.
            initial_prompt, *native_decoration = decoration
            mailbox = NativeLaunch.prepare(
                workspace_id=state.id,
                provider=agent.kind,
                command=(*shlex.split(agent.command), *native_decoration),
                initial_prompt=initial_prompt,
                # The verb's own decision, never re-derived from the prompt: a
                # promptless create and a resume both carry an empty one.
                resume=resume,
                container=state.runtime is Runtime.CONTAINER,
                config_root=share.host_config_dir if share else None,
                container_config_root=str(share.container_config_dir) if share else None,
                # The hook spool, at its HOST path: the same directory a
                # containerized hook spools into, bind-mounted at its own
                # absolute path, so one string resolves on both sides.
                ask_spool_dir=paths.agent_hook_spool_dir(),
                timeout_seconds=agent.native_timeout_seconds,
                mailbox_url=self._cfg.daemon.mailbox_url,
            )
            command = shlex.join(mailbox.command)
            decoration = list(mailbox.decoration)
        return LaunchSpec(
            session_name=state.tmux_session,
            tmux_socket=state.host_tmux_socket,
            cwd=state.agent_cwd,
            command=command,
            decoration=tuple(decoration),
            env=env,
            # The inherited half of the telemetry reservation. `_launch_env`
            # can only correct what Grove composes, and a pane inherits the
            # tmux server's environment — the same road `CLAUDE_CONFIG_DIR`
            # travels — so a reserved name Grove does not set has to be cleared
            # here or it reaches the agent anyway. Deduped because `env_unset`
            # renders one `unset` statement per name.
            env_unset=tuple(
                dict.fromkeys(
                    (*agent.env_unset, *self._cfg.telemetry.reserved_unset(agent.kind, env))
                )
            ),
            cfg=self._cfg,
            # The worktree ROOT, distinct from the agent cwd for a nested
            # project. Passing the cwd for both collapses every nested project
            # to the mount root: a container backend derives the in-container
            # path from the offset between them, and equal values make that
            # offset zero. Host backends root their windows at `cwd`.
            worktree=Path(state.worktree_path),
            kind=agent.kind,
            container=state.container,
            share_plan=self._share_plan(state, agent),
            # A HOST path even for a container launch: the pane runs
            # `devcontainer exec` on this machine and that propagates the
            # in-container exit code, so the record lands where the read side
            # already looks and needs no mount of its own.
            exit_record=paths.agent_exit_path(state.id),
        )

    def _launch_env(
        self, state: WorkspaceState, agent: AgentSpec, *, agent_slot: str | None = None
    ) -> dict[str, str]:
        """The hermetic env an agent of this workspace launches under.

        Split out of `_launch_spec` because it has a SECOND consumer that is not
        a workspace launch: an additional agent started inside an existing
        workspace's container must cross the boundary under
        exactly the same env — the same config-dir pointer, the same
        instrumentation passthroughs, the same user dotenv — or it writes its
        transcript somewhere the read side never looks and reports to nowhere.
        One definition, two callers, no way for them to disagree.

        *agent_slot* names that second consumer's in-container tmux session, and
        it exists for exactly one field: the phase file is per AGENT, not per
        workspace, and this is the one composition both launch roads pass
        through — so publishing it here is what makes a container's extra agents
        report independently, and a container inherits the value through
        `--remote-env` with nothing else to wire.
        """
        # Compose the launch env: the agent's own `env` plus the opt-in
        # instrumentation passthroughs derived at the boundary. Telemetry
        # contributes the generic OTLP endpoint/headers (LangFuse), and —
        # only when that endpoint actually resolves — the adapter's OWN native
        # telemetry switch (`telemetry_env`; provider boundary: Claude Code flips
        # its exporter on, Codex/mewbo/generic no-op), so the tool streams its own
        # usage/cost to LangFuse with no per-agent hand-wiring. Gating the switch
        # on a resolved endpoint means a tool never enables an exporter pointed at
        # nowhere. The gateway proxy points the tool at Grove's loopback
        # proxy. All derive from config + the process env, never stored pre-built;
        # a disabled knob yields `{}` (no-op default). Agent `env` wins any
        # collision (the explicit user override). Its `${VAR}` references resolve
        # here first, so a missing one refuses before anything below runs.
        agent_env = agent.launch_env(os.environ)
        telemetry = (
            self._cfg.telemetry.derive_env(os.environ)
            if agent.kind in self._cfg.telemetry.passthrough_kinds
            else {}
        )
        # Where Grove owns the content, Grove's replay IS the trace, so the
        # runtime's own exporter is not switched on beside it — the interim
        # answer until Grove's OTLP receiver stands in the agent's data path and
        # can ingest that stream rather than suppress it. The known cost, stated
        # rather than hidden: Claude Code's beta `llm_request` span is the only
        # place `ttft_ms` exists — it is in no transcript — so a suppressed
        # native exporter means no time-to-first-token for that runtime, and a
        # deployment that needs TTFT more than it needs one tree names the kind
        # `external` until ingestion lands.
        if not self._cfg.telemetry.owns_content(agent.kind) and telemetry.get(
            "OTEL_EXPORTER_OTLP_ENDPOINT"
        ):
            # The adapter's switch is a DEFAULT, not an override: it says what
            # this runtime needs in order to export at all, while the telemetry
            # env source says what the operator's own working pipeline actually
            # uses. Merged under, so a deployment that has proved a
            # configuration keeps it — the adapter turning an exporter back on
            # here would silently re-point a stream the operator had aimed
            # somewhere else, which is the one failure this whole seam exists
            # to stop being possible.
            telemetry = {**get_adapter(agent.kind).telemetry_env(), **telemetry}
        share = self._share_plan(state, agent)
        # Identity stamping, deliberately independent of the telemetry gate
        # above: it costs nothing when Grove exports nothing itself, and an
        # agent's own standalone OTel export should still carry it. Merged
        # with whatever the ambient env already names (never clobbered) —
        # `compose_resource_attributes` documents the collision rule.
        # The agent's version can only be answered by the agent, so it is read
        # here — at the launch boundary, where side effects belong — and handed
        # to the pure composer. `AgentVersionProbe` memoizes it for the process
        # lifetime (a new build means a reinstall, which means a new process),
        # so a fleet of launches costs one bounded subprocess per binary, and a
        # tool that cannot answer costs an omitted attribute and nothing else.
        resource_attrs = compose_resource_attributes(
            state,
            agent,
            existing=os.environ.get("OTEL_RESOURCE_ATTRIBUTES"),
            agent_version=get_adapter(agent.kind).tool_version(agent.command),
        )
        resource_env = {"OTEL_RESOURCE_ATTRIBUTES": resource_attrs} if resource_attrs else {}
        # Grove reserves the telemetry env for the agents it launches, so this
        # is the one seam where `agent.env` does NOT get the last word. The
        # decision itself is pure (`TelemetryConfig.reserve`); the two side
        # effects belong here — reading the environment Grove runs under, and
        # saying out loud that a destination somebody else configured is being
        # taken over. A user who wired their own agent telemetry must be told,
        # once per launch, in a line that names variables and never values.
        reservation = self._cfg.telemetry.reserve(
            agent.kind, grove=telemetry, claimed={**os.environ, **agent_env}
        )
        if reservation.displaced:
            logger.warning(
                "workspace {}: Grove owns the telemetry environment of the agents it "
                "launches, so {} will not reach {!r} as configured — name the destination "
                "under telemetry.env_file / telemetry.env_command instead",
                state.id,
                ", ".join(f"'{name}'" for name in reservation.displaced),
                agent.name,
            )
        return reservation.apply(
            {
                # Lowest precedence deliberately: this is a convenience Grove offers
                # the agent, not an isolation contract like the config-dir pointer
                # below, so an operator who names it explicitly wins.
                **self._phase_env(state, agent_slot),
                **telemetry,
                **resource_env,
                **self._cfg.proxy.proxy_env(agent.kind),
                # A container's agent inherits no shell, so anything the host
                # exports for free has to be named. Placed BELOW the share
                # env deliberately: the share's config-dir pointer is Grove's
                # isolation contract and a user's dotenv must not be able to
                # redirect it, while `agent.env` stays the most specific override
                # and still wins. Empty for a host workspace.
                **self._container_env(state).values,
                # The other half of the agent-config share: the provisioner
                # bind-mounts the host's settings/skills/credentials into Grove's
                # per-workspace config dir, and this points the agent's own
                # config-dir env var at it. Mount without env is a share the agent
                # never looks at; env without mount points it at an empty directory
                # — so both come from ONE `share_plan` call, never two derivations.
                # Only for a container workspace: on the host that var would
                # redirect the agent away from the user's real config.
                **(dict(share.env) if share is not None else {}),
                **agent_env,
            }
        )

    @staticmethod
    def _revoke_worker_credential(state: WorkspaceState) -> None:
        """End the bearer a container worker was launched with, best-effort.

        Revocation is the workspace's last edge; a failure to rewrite
        `auth.json` must not stop the record going, and the session still
        expires on its own TTL.
        """
        if not (state.native and state.runtime in (Runtime.CONTAINER, Runtime.REMOTE)):
            return
        from grove.core.auth import SessionStore  # noqa: PLC0415
        from grove.core.native_launch import worker_label  # noqa: PLC0415

        try:
            SessionStore().revoke_label(worker_label(state.id))
        except GroveError as exc:
            logger.warning("worker credential for {} not revoked: {}", state.id, exc)

    def _native_for(self, agent: AgentSpec, runtime: Runtime, choice: bool | None = None) -> bool:
        """Can THIS create own the session natively, given where it will run?

        ``choice`` is the request's per-launch answer (``None`` = the roster
        entry's own ``native``), resolved through `AgentSpec.native_for` so the
        kind gate is applied in exactly one place. A container's worker cannot
        reach the host's loopback, so it needs a reachable daemon address: the
        configured `daemon.mailbox_url`, or the private socket the daemon mounts
        (`GROVE_MAILBOX_SOCKET`). Without either the worker would boot, fail to
        register, and the workspace would sit with no agent at all, after a
        minutes-long provision. The terminal launch is the honest degrade, said
        once here rather than failing at launch.
        """
        if not agent.native_for(choice):
            return False
        if runtime is Runtime.CONTAINER and not (
            self._cfg.daemon.mailbox_url or os.environ.get("GROVE_MAILBOX_SOCKET")
        ):
            logger.warning(
                "agent {!r} is native but neither daemon.mailbox_url nor "
                "GROVE_MAILBOX_SOCKET is set; a container cannot reach the daemon, "
                "so this workspace runs the interactive terminal",
                agent.name,
            )
            return False
        return True

    @staticmethod
    def _admit_effort(agent: AgentSpec, effort: str | None) -> None:
        """Refuse a reasoning effort the agent's tool cannot be launched with.

        Checked before any side effect. Dropping an unsupported level instead
        would create a workspace that reads as configured and runs on the tool's
        default.

        Args:
            agent: The agent the create will launch.
            effort: The requested level, or ``None`` for the tool's default.

        Raises:
            EffortNotSupported: The kind has no effort setting, or does not list
                this level.
        """
        if effort is None:
            return
        offered = get_adapter(agent.kind).efforts
        if effort not in offered:
            accepted = ", ".join(offered) if offered else "none"
            raise EffortNotSupported(
                f"agent {agent.name!r} cannot launch with effort {effort!r}; "
                f"accepted levels: {accepted}"
            )

    def trigger_text(self, state: WorkspaceState, rule: TriggerRule, text: str) -> str:
        """The instruction a trigger rule puts into this workspace's session, fenced.

        Every rule is Grove's voice, so every one is fenced as a reminder the
        transcript readers classify as a notice, never a human turn. A rule that
        asks for it (the built-in ``start``) also carries the operator's
        ``brief.instructions`` and this workspace's own record, because a claim
        that the agent is in a Grove workspace is one it cannot check without
        the facts beside it. A workspace created with ``brief`` off gets no
        ``start`` rule at all, so that choice still means what it always meant.
        """
        if not rule.include_instructions:
            return GroveInstruction.reminder(text)
        appended = self._cfg.brief.instructions.strip()
        body = f"{text.strip()}\n\n{appended}" if appended else text
        return GroveInstruction.workspace(body, self._brief_facts(state))

    @staticmethod
    def _brief_facts(state: WorkspaceState) -> tuple[tuple[str, str], ...]:
        """This workspace's own specification, as label/value pairs for the brief.

        Every value is read off the persisted record, never re-derived: the
        point is to tell the agent what Grove BELIEVES about it, which is what
        every dashboard, ticket comment and sibling agent is also reading. A
        fact Grove does not hold renders as nothing rather than as a guess —
        ``GroveInstruction.workspace`` drops an empty value.

        Placement carries a sentence rather than a word because it is the fact
        that was being misread: "root" alone reads as a directory layout detail,
        where the sentence says outright that an ordinary-looking checkout is
        still a Grove workspace.
        """
        placement = (
            "the repository root itself — Grove created no separate worktree, so this is a "
            "Grove workspace even though the path looks like an ordinary checkout"
            if state.placement is Placement.ROOT
            else f"a dedicated worktree at {state.worktree_path}"
        )
        return (
            ("id", state.id),
            ("title", state.title),
            ("description", (state.description or "").strip()),
            ("repository", str(state.repo_root)),
            ("branch", f"{state.branch} (from {state.base_branch})"),
            ("placement", placement),
            ("runtime", state.runtime.value),
            ("agent", state.agent_name),
            # Through `_phase_env` rather than `PhaseFile.path_for`, so the brief
            # names the same path the agent's own environment does — including a
            # container's re-rooted one, and including the deliberate silence
            # when a container reported no workspace folder to re-root against.
            ("phase file", WorkspaceManager._phase_env(state, None).get(PhaseFile.PATH_ENV, "")),
            ("attached tickets", ", ".join(ref.key for ref in state.ticket_refs)),
        )

    @staticmethod
    def _phase_env(state: WorkspaceState, agent_slot: str | None) -> dict[str, str]:
        """Where THIS agent reports its task phase, absolute, in its own namespace.

        Grove knows the workspace and
        the agent slot at launch, so it composes the path and the agent
        interprets nothing — which is what makes two ROOT workspaces (one shared
        repo root) and two agents in one container report independently, and
        what removes the nested-``project_subpath`` ambiguity that a
        cwd-relative instruction can never lose.

        The path stays under the worktree, so a containerized agent's write is
        bind-mount visible on the host with no new mount; only the ROOT is
        re-anchored, off the container's own reported workspace folder rather
        than a mount root Grove guessed. A container that never reported
        one gets NO variable at all rather than a host path: a foreign-namespace
        path is worse than none, because the agent would act on it, and
        the documented fallback still names a file Grove reads.
        """
        path = PhaseFile.path_for(
            state.worktree_path, PhaseFile.key_for(state.id, agent=agent_slot)
        )
        container = state.container
        if container is None:
            return {PhaseFile.PATH_ENV: str(path)}
        if not container.remote_workspace_folder:
            return {}
        return {
            PhaseFile.PATH_ENV: container.container_path(
                worktree=Path(state.worktree_path), path=path
            )
        }

    def _compose_launch(  # noqa: PLR0912 — provider launch modes remain explicit
        self,
        agent: AgentSpec,
        session_id: str | None,
        *,
        state: WorkspaceState,
        initial_prompt: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        resume: bool = False,
        native: bool = False,
        fork_from: str | None = None,
    ) -> _Argv:
        """Full argv appended to the agent command at launch, for a known session id.

        `native` (the persisted `WorkspaceState.native`, passed by the three
        PRIMARY launch sites and never by an added container agent) selects the
        owned-session shape: the prompt rides first as the worker's own task and
        no Grove control file follows, because the worker holds the control
        channel itself.

        `state` is here for the control files alone: every Grove-written
        control path is resolved through the workspace's OWN launch backend, so
        a flag can only ever name a file the launched agent can actually open.
        Read from the persisted runtime like every other runtime-shaped decision
        (`_backend_for` / `_share_plan`), never from `cfg.container.enabled`.

        Composes the adapter's base decoration (`--session-id <uuid>` for Claude
        Code) with the opt-in status hook: when `cfg.hooks.enabled` and the agent
        is `claude_code`, append `--settings <grove-hooks-settings>` so the hook
        pushes precise lifecycle status into a sidecar — additive, never
        touching the user's own `.claude/settings.json`. Empty for a generic/shell
        agent or a legacy record with no session id. Centralizes the composition so
        create/resume/respawn can't drift.

        `model` (create-only) appends the adapter's model flag
        (`--model <id>` for claude_code / codex; `[]` for mewbo / generic) so a
        per-create model choice reaches the tool — forwarded verbatim, never
        interpreted (the provider boundary). It rides even when `session_id` is
        None (codex mints no id but still honors `--model`).

        `initial_prompt` (create-only) rides the launch in the adapter's own
        grammar (`prompt_decoration`): a trailing positional for claude_code,
        `--prompt <text>` for opencode, so the tool boots already working on it —
        race-free, unlike post-boot pane typing. It is appended last so a
        positional stays after every flag, and goes through the SAME
        `shlex.quote` path in `tmux.build_workspace_layout` as the rest of the
        decoration — no second quoting site. An adapter answering `[]` drops it:
        a generic shell has no prompt concept, and mewbo is re-engaged through
        its API instead (manager `create()`).

        `resume` (create-only) flips the base decoration to the tool's
        resume form (`claude --resume <id>` / `codex resume <id>`) — the id is an
        existing session to CONTINUE, not a fresh one to mint. Everything after
        the base decoration (hooks `--settings`, `--model`, the trailing prompt
        positional) is unchanged, so a resume launch composes identically bar the
        one flag.

        `fork_from` (create-only) appends the adapter's fork decoration in both
        shapes, so the launch starts from a copy of that session under
        `session_id` (Claude) or a provider-minted id (Codex). A native Codex
        worker turns the same tokens into `thread/fork`.

        `agent.tools_offline` appends the adapter's network-tool-gating
        flags (`--disallowedTools WebFetch,WebSearch` for claude_code; a
        no-network sandbox for codex). Unlike `model`/`initial_prompt` it is not
        a per-create request field but a persisted `AgentSpec` toggle, so it
        rides every launch path (create/resume/respawn) uniformly.
        """
        adapter = get_adapter(agent.kind)
        if native:
            # Explicitly separate the task from provider argv at the launch seam.
            # No Channels or permission-relay flags enter this owned input path.
            owned: _Argv = list(adapter.model_decoration(model, native=True)) if model else []
            if isinstance(adapter, TitledAdapter):
                # The tool's own apps then list the session under the name the
                # workspace has here.
                owned = [*owned, *adapter.title_decoration(state.title, native=True)]
            if effort:
                owned = [*owned, *adapter.effort_decoration(effort)]
            if fork_from is not None:
                owned = [*adapter.fork_decoration(fork_from, native=True), *owned]
            if agent.kind in _CLIENT_MINTED_KINDS and session_id is not None:
                # `--resume <id>` on the owned `claude -p` stream CONTINUES the
                # same session and file (measured 2.1.270: a codeword set before
                # the owner exited is recalled after it), which is what lets
                # `respawn` pick a crashed native session back up instead of
                # starting an amnesiac one in the same worktree. A CREATE still
                # refuses to resume, and that gate stays in `create()` where the
                # request is: there the choice is a caller's, here it is the
                # engine's own recovery and the transcript is already on disk.
                owned = [*adapter.launch_decoration(session_id, resume=resume), *owned]
            if agent.tools_offline:
                owned = [*owned, *adapter.offline_decoration()]
            return [initial_prompt or "", *owned]
        decoration: _Argv = []
        # Every Grove control file below crosses into the runtime's namespace
        # through ONE seam. Resolved once here, per launch: the backend
        # knows how its namespace maps onto this host, and the share plan is the
        # mount table it answers from. `_share_plan` is pure and deterministic,
        # so asking it here as well as in `_launch_spec` is cheaper and safer
        # than threading one instance through all three verbs (its own docstring
        # makes that call).
        backend = self._backend_for(state)
        share_plan = self._share_plan(state, agent)
        if session_id is not None:
            decoration = adapter.launch_decoration(session_id, resume=resume)
            if decoration and agent.kind == "claude_code" and self._cfg.hooks.enabled:
                settings = self._control_flag(
                    self._settings_file(share_plan), backend=backend, share_plan=share_plan
                )
                if settings is not None:
                    decoration = [*decoration, "--settings", settings]
        if fork_from is not None:
            decoration = [*decoration, *adapter.fork_decoration(fork_from)]
        # `model` rides the launch INDEPENDENTLY of session correlation:
        # Codex mints no id (empty `launch_decoration`) yet still honors
        # `--model`, so it's appended whether or not a session id exists. Adapters
        # with no launch-time model flag (mewbo, generic) return [] — a no-op.
        if model:
            decoration = [*decoration, *adapter.model_decoration(model)]
        # `effort` rides beside `model` for the same reason: create-only, the
        # tool's own flag, and before the trailing prompt positional.
        if effort:
            decoration = [*decoration, *adapter.effort_decoration(effort)]
        # `--channels` declares Grove as a native Claude Code channel so a
        # RUNNING session can act on messages Grove delivers (and relay a
        # permission decision). Opt-in + auth-gated research preview, claude_code
        # only, mirroring the hook `--settings` append above — additive, never
        # touching the user's own config, a no-op when `cfg.channels.enabled` is
        # False. Appended BEFORE the initial-prompt positional so that stays last.
        if agent.kind == "claude_code" and session_id is not None and self._cfg.channels.enabled:
            channel_settings = self._control_flag(
                self._ensure_channel_settings(), backend=backend, share_plan=share_plan
            )
            if channel_settings is not None:
                decoration = [*decoration, "--channels", channel_settings]
        # `tools_offline` is a persisted per-agent policy, not a per-create
        # request field like `model` — it rides every launch (create/resume/
        # respawn) whenever the configured agent opts in, forwarded verbatim
        # (provider boundary: Grove never decides which tools are "network").
        if agent.tools_offline:
            decoration = [*decoration, *adapter.offline_decoration()]
        # `--permission-prompt-tool` routes Claude Code's "allow this tool
        # call?" gate to a Grove-hosted MCP tool that answers allow/deny JSON — the
        # native replacement for a human typing a permission answer into the pane,
        # essential for a paneless/headless session with no TTY to block on. Opt-in
        # + claude_code only, mirroring the hook `--settings` / channel `--channels`
        # appends above: additive, never touching the user's own config, a no-op
        # when `cfg.permission.enabled` is False. Appended BEFORE the initial-prompt
        # positional so that stays last.
        if agent.kind == "claude_code" and session_id is not None and self._cfg.permission.enabled:
            perm_config = self._control_flag(
                self._ensure_permission_settings(), backend=backend, share_plan=share_plan
            )
            if perm_config is not None:
                decoration = [
                    *decoration,
                    "--mcp-config",
                    perm_config,
                    "--permission-prompt-tool",
                    permission.permission_tool_ref(),
                ]
        # The first prompt rides the launch in the adapter's own grammar, after
        # every flag (incl. --model): race-free, unlike typing it after boot.
        if initial_prompt:
            decoration = [*decoration, *adapter.prompt_decoration(initial_prompt)]
        return decoration

    def _control_flag(
        self,
        path: Path | None,
        *,
        backend: LaunchBackend,
        share_plan: AgentSharePlan | None,
    ) -> str | None:
        """A Grove control file as the launched agent will see it, or ``None``.

        ``None`` means OMIT the flag: for a container runtime an untranslated
        host path names a file the agent cannot open, and Claude Code treats a
        missing ``--settings`` as fatal — so emitting it costs the whole
        workspace, while dropping it costs only the feature that file carries.

        The one place a control path crosses into a launch argv, which is what
        makes the fix GENERAL rather than a patch for ``--settings``: the two
        opt-in flags (``--channels``, ``--mcp-config``) are off by default and
        would otherwise each have become the same bug the first time an operator
        enabled one in a container. A `None` input (the writer failed, already
        best-effort) short-circuits to `None` so callers keep one check, not two.
        """
        if path is None:
            return None
        return backend.control_path(path, share_plan=share_plan)

    def _ensure_control_files(self) -> None:
        """Render every Grove control file BEFORE a mount plan can name it.

        A sequencing fix, not a relaxation of the mount rule. ``AgentSharePlan``
        drops a bind source that does not exist, and it is right to: Docker
        would materialize a missing one as a **root-owned directory at the exact
        host path Grove's own writer later needs**, poisoning that path for
        every future launch on the machine. But the writers below run at LAUNCH
        while the plan is built at PROVISION, and on ``create`` provision comes
        first — so on a machine where no launch had ever written these, the very
        first container create planned nothing, and the workspace came up with
        no hooks, no channel, no permission tool. It self-heals on the second
        create, which is precisely why no developer machine ever saw it and a
        fresh install, a CI runner or a container-only user hits it immediately.

        Rendering here rather than moving the writers is what keeps ONE
        definition of each file: the launch still rewrites them (so a Grove
        upgrade self-heals a stale render), and it rewrites them **in place**
        via ``write_text``, so a container already bound to that inode sees the
        new content rather than a stale file behind a broken mount.

        Gated on the same config switches the launch composes on, so a disabled
        feature still writes nothing and mounts nothing. Best-effort like each
        writer: a failure logs and costs that one feature, never the workspace.
        """
        if self._cfg.hooks.enabled:
            self._ensure_hook_settings()
            self._ensure_container_settings()
        if self._cfg.channels.enabled:
            self._ensure_channel_settings()
        if self._cfg.permission.enabled:
            self._ensure_permission_settings()

    def _decor_plan(self) -> DecorPlan:
        """Grove's container decor, resolved from config against what is on disk.

        Pure enough to call from either side of a provision: resolving a payload
        is a handful of `exists` probes, and an absent bundle plans nothing. Both
        callers need the same answer for different halves of it — the control
        file wants the statusline command, the provisioner wants the mount and
        the tmux config path — so it is resolved once here rather than twice
        with two chances to disagree.
        """
        decor = self._cfg.container.decor
        return DecorPlan.from_config(
            enabled=decor.enabled,
            statusline=decor.statusline,
            tmux_conf=decor.tmux_conf,
            payload=DecorPayload.resolve(decor.payload),
            user_tmux_conf=paths.tmux_user_conf_path(),
        )

    def _settings_file(self, share_plan: AgentSharePlan | None) -> Path | None:
        """Which rendered settings file this launch should be handed.

        A container gets the merged variant; a host launch gets the file it has
        always got, byte-identical. The two are rendered by separate writers on
        purpose — sharing one would put a container-only path in front of a host
        agent, silently replacing whatever statusline that user configured.

        The discriminator is the SHARE PLAN, which the caller already holds and
        which already means exactly this: `_share_plan` returns `None` on the
        host and a plan for a container, gated on the persisted runtime rather
        than on `container.enabled` — so a container workspace that fell back to
        the host answers correctly here for free. No new capability sentinel: a
        boolean could only say "my paths are meaningless to you", which is the
        very reason the old one was replaced by `control_path`, and this needs no
        second way to ask a question the manager can already answer.
        """
        if share_plan is None:
            return self._ensure_hook_settings()
        return self._ensure_container_settings()

    def _ensure_container_settings(self) -> Path | None:
        """Write the CONTAINER variant of the hook settings; return its path.

        Not a second feature — the same hook payload plus the one key that
        cannot live in the shared file. ``--settings`` is single-valued (the CLI
        keeps the last occurrence), so Grove cannot pass a container-only layer
        alongside the hook layer; and the hook file is deliberately
        namespace-agnostic, which is exactly what a ``statusLine`` naming a path
        under ``/grove`` is not. Merging here keeps the host file byte-identical
        to what it has always been, so a user's own statusline is never touched.

        Written unconditionally under ``hooks.enabled`` rather than under the
        decor switches, because the mount table names its sources at PROVISION
        while these run at LAUNCH, and on `create` provision comes first: a file
        that does not exist yet is dropped from the plan, and a dropped control
        file is a silently missing feature. With decor off the payload is simply
        the hook settings, which is correct and inert.

        Best-effort like every other control writer: a failure logs and costs
        the statusline, never the workspace.
        """
        path = paths.agent_container_settings_path()
        daemon_url = self._cfg.hooks.daemon_url or DEFAULT_DAEMON_LOOPBACK_URL
        payload: dict[str, object] = dict(ClaudeHook.settings(daemon_url=daemon_url))
        statusline = self._decor_plan().statusline_command
        if statusline:
            payload["statusLine"] = {"type": "command", "command": statusline}
        try:
            paths.ensure_dir(path.parent)
            path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except OSError as exc:
            logger.warning("could not write container settings; launching without decor: {}", exc)
            return None
        return path

    def _ensure_hook_settings(self) -> Path | None:
        """Write Grove's hook-only Claude Code settings file; return its path.

        Best-effort: a write failure logs and returns `None` so the agent still
        launches (just without push status — graceful degradation). Rewritten each
        launch so a Grove upgrade that changes the hook set self-heals.

        `cfg.hooks.daemon_url` overrides where the hook's http handler POSTs;
        unset falls back to the built-in loopback, so the rendered file is
        byte-identical to before the knob existed.
        """
        path = paths.agent_hooks_settings_path()
        daemon_url = self._cfg.hooks.daemon_url or DEFAULT_DAEMON_LOOPBACK_URL
        # The statusLine arm rides the SAME file: it is the one channel on which
        # Claude Code states the context window, and it replaces the user's own
        # statusline for this launch only — `--settings` scopes it to the pane
        # Grove opened, never to the user's `settings.json`.
        settings = ClaudeHook.settings(daemon_url=daemon_url, statusline=True)
        try:
            paths.ensure_dir(path.parent)
            path.write_text(json.dumps(settings, indent=2), encoding="utf-8")
        except OSError as exc:
            logger.warning("could not write hook settings; launching without push status: {}", exc)
            return None
        return path

    def _ensure_channel_settings(self) -> Path | None:
        """Write Grove's channel settings file; return its path.

        The channel counterpart of `_ensure_hook_settings`: rendered fresh each
        launch (so a Grove upgrade self-heals the declaration) and best-effort —
        a write failure logs and returns `None`, so the agent still launches,
        just without the channel (graceful degradation, exactly like the hook).
        The rendered shape (`channel.channel_settings`) declares Grove's channel
        MCP server; the manager only owns *when* to write + append the flag.
        """
        path = channel.channel_settings_path()
        try:
            paths.ensure_dir(path.parent)
            path.write_text(json.dumps(channel.channel_settings(), indent=2), encoding="utf-8")
        except OSError as exc:
            logger.warning("could not write channel settings; launching without channel: {}", exc)
            return None
        return path

    def _ensure_permission_settings(self) -> Path | None:
        """Write Grove's permission MCP-config file; return its path.

        The permission counterpart of `_ensure_channel_settings`: rendered fresh
        each launch (so a Grove upgrade self-heals the registration) and
        best-effort — a write failure logs and returns `None`, so the agent still
        launches, just without the prompt tool (graceful degradation, exactly like
        the hook/channel writes). The rendered shape
        (`permission.permission_mcp_config`) registers Grove's permission MCP
        server; the manager only owns *when* to write + append the flags.
        """
        path = permission.permission_mcp_config_path()
        try:
            paths.ensure_dir(path.parent)
            path.write_text(
                json.dumps(permission.permission_mcp_config(), indent=2), encoding="utf-8"
            )
        except OSError as exc:
            logger.warning(
                "could not write permission config; launching without prompt tool: {}", exc
            )
            return None
        return path

    def pane_target(self, workspace_id: str) -> str | None:
        """Resolve the tmux target the rail should capture / resize for `workspace_id`.

        Fetches and reconciles fresh from the store — the right call when a
        caller has only an id. A caller that already holds a `WorkspaceState`
        reconciled THIS tick (`ActivityService.poll_once`/`snapshot`, off
        `mgr.list()`) must use `pane_target_for` instead: re-reconciling here
        redid a full `_reconcile_status` (has_session + list_windows +
        pane_activity_seconds_ago) that `list()` had just paid for one line
        earlier — 3 redundant tmux forks per workspace per poll, ~4 once the
        target resolution's own `list_windows` call is added, at fleet
        scale (24 workspaces, every poll).

        Policy (in order):
        1. Workspace not RUNNING → ``None``.
        2. The agent runs under a tmux INSIDE its container → that
           session, reached through the container. It is the agent's OWN pane
           rather than the host viewport onto it.
        3. Configured ``agent_window_name`` exists → ``"<session>:agent"``.
        4. Any non-``shell`` window exists → ``"<session>:<first-non-shell>"``
           (a renamed agent, an init window, etc. — usually where the live work is).
        5. Only ``shell`` exists → ``"<session>:shell"`` (last-resort fallback
           so the rail at least shows the bare prompt).
        6. Session reports no windows at all → ``None``.

        Best-effort: ``tmux.list_windows`` never raises, so this is safe to
        call from the peek hot path. Returning ``None`` is the contract for
        "no live pane to look at"; callers should render the empty state.
        """
        state = self._reconcile_status(self._store.get(workspace_id))
        return self._pane_target(state)

    def pane_target_for(self, state: WorkspaceState) -> str | None:
        """Resolve the tmux target for a `WorkspaceState` ALREADY reconciled this
        tick — the `pane_target(workspace_id)` sibling for a caller
        (`ActivityService._workspace_activity`) that got its state from `list()`
        and would otherwise pay for a second full reconciliation to ask the
        same question `list()` already answered.
        """
        return self._pane_target(state)

    def pane_for(self, state: WorkspaceState) -> tmux.TmuxPane | None:
        """Resolve the shared pane identity and transport for event observation."""
        return self._agent_pane(state)

    def _pane_target(self, state: WorkspaceState) -> str | None:
        pane = self._agent_pane(state)
        return pane.display if pane is not None else None

    def _agent_pane(self, state: WorkspaceState, *, session: str = "") -> tmux.TmuxPane | None:
        """THE pane-resolution policy site — where the agent's pane is, and how to reach it.

        *session* names an ADDITIONAL in-container agent; empty —
        every caller for the workspace's own agent — resolves the workspace's
        own agent and behaves exactly as it did. A named session is meaningful
        only inside a container, so it never reaches the host arm below: the
        callers that accept a name gate on `_container_tmux_or_refuse` first,
        which is where "this workspace has no container to hold a second
        agent" is phrased.

        For a container workspace whose agent runs under a tmux inside the
        container, the HOST pane is a viewport onto that pane, not the pane
        itself — so every read and every steer addresses the in-container
        session directly. Three consequences, the first of which is a
        regression this closes rather than a preference:

        * **Scrollback.** The host pane holds a tmux *client*, which repaints a
          viewport and keeps no history of its own, so peek's ``-S`` capture
          (the "only ever shows the bottom of the session" fix) returned
          about one screen — measured 22 lines of an agent's 120, plus the
          in-container status bar — while the in-container pane returns all 120
          and no chrome.
        * **Detachment.** Reading and steering no longer need a host pane to
          exist at all, which is the capability stories 1-2 created and could
          not yet use.
        * **Cost.** It is a ``docker exec`` (60 ms measured) rather than a tmux
          fork (3.5 ms). Nothing on the poll path pays it: resolution here is
          pure — the target is config, the argv is the persisted container
          identity — and only an actual capture or steer executes anything.

        This is derivation only, never a probe: a live in-container session is
        NOT verified here, because `peek` must stay cheap and a capture of a
        session that is gone already degrades to the empty snapshot.
        """
        if state.status not in LIVE_STATUSES:
            return None
        container_tmux = self._container_tmux(state, session=session)
        if container_tmux is not None:
            return container_tmux.pane
        host_session = state.tmux_session
        server = self._tmux_server(state)
        windows = tmux.list_windows(host_session, server)
        if not windows:
            return None
        preferred = self._cfg.tmux.agent_window_name
        shell = self._cfg.tmux.shell_window_name
        non_shell = [w for w in windows if w != shell]
        candidate = preferred if preferred in windows else (non_shell or windows)[0]
        return tmux.TmuxPane(target=f"{host_session}:{candidate}", command=server.command)

    @staticmethod
    def _tmux_server(state: WorkspaceState) -> tmux.TmuxServer:
        """The HOST tmux server *state*'s session lives on — its own, or the default.

        The one place a record's socket becomes a server, so no host tmux read,
        steer or teardown can address the shared default for a workspace that
        was started on its own (that mismatch reads as a dead session).
        """
        return tmux.TmuxServer(socket=state.host_tmux_socket)

    def _container_tmux(self, state: WorkspaceState, *, session: str = "") -> ContainerTmux | None:
        """The in-container tmux reader for *state*, or ``None`` if it has none.

        The single host/container branch for reading and steering, and the
        counterpart to `_runtime_for` on the lifecycle side.
        ``None`` for a host workspace, for a fallback workspace, and for a
        container whose image had no tmux (`tmux_command` empty, the honest
        degradation) — so a host workspace never constructs a reader
        and never reaches for docker, which is what keeps its cost identical.

        *session* selects one of the SEVERAL agents a container may host;
        empty means the workspace's own.
        """
        if state.runtime is not Runtime.CONTAINER:
            return None
        return ContainerTmux.for_container(
            state.container, cfg=self._cfg.container, session=session
        )

    def _container_tmux_or_refuse(
        self, state: WorkspaceState, *, session: str = ""
    ) -> ContainerTmux:
        """`_container_tmux`, but a typed refusal instead of ``None``.

        The gate every multi-agent verb opens with, because those verbs are the
        only ones for which "there is no in-container tmux" is a REFUSAL rather
        than a fall-through: reading and steering the primary agent degrade
        gracefully to the host pane, but "start a second agent in this
        container" has nowhere to degrade to. Phrased once here so five verbs
        cannot phrase it five ways.
        """
        container_tmux = self._container_tmux(state, session=session)
        if container_tmux is not None:
            return container_tmux
        if state.runtime is not Runtime.CONTAINER:
            raise CapabilityUnavailable(
                f"workspace {state.id} runs on the host, so it has no container to hold "
                "several agents — one host workspace hosts one agent; create another "
                "workspace for another agent"
            )
        raise CapabilityUnavailable(
            f"workspace {state.id}'s container has no reachable tmux, so it cannot host "
            "more than the one agent its launch started (see `grove doctor` for Grove's "
            "tmux bundle, or set container.tmux.enabled)"
        )

    def _pane_reading(self, state: WorkspaceState) -> PaneReading | None:
        """Is the agent alive in its container pane? Memoized, ``None`` if unreadable.

        The poll path's only container-pane read, shared by `_reconcile_status`
        (the host session is a viewport, so its absence no longer means
        the agent is gone) and `agent_exit` (a dead pane carries the
        agent's exit status). One memo for both, because they ask one question
        of one boundary and paying twice per tick for it would double the
        subsystem's most expensive read — see
        :class:`~grove.core.container_tmux.ContainerPaneLiveness` for the
        window and the arithmetic behind it.
        """
        container_tmux = self._container_tmux(state)
        if container_tmux is None:
            return None
        if self._pane_liveness is None:
            self._pane_liveness = ContainerPaneLiveness()
        return self._pane_liveness.reading_for(container_tmux)

    def agent_exit(self, state: WorkspaceState) -> AgentExit | None:
        """How this workspace's agent command exited, or ``None`` if it has not.

        THE dead-agent seam the activity blend reads, with one answer per
        runtime because the two record the fact in different places:

        * A pane-hosted agent on this host writes its status into a file the
          launch installed a recorder for.
        * A containerized agent under an in-container tmux is the pane's OWN
          process, so tmux itself holds the fact: ``remain-on-exit`` keeps the
          dead pane, and ``#{pane_dead_status}`` is the code. The shell
          recorder cannot see this — it captures the exit of what the HOST pane
          ran, which under tmux is the tmux *client*, so an agent dying inside a
          live session recorded nothing. That narrowing is what this restores.

        Absence keeps meaning "the agent has not exited" on both roads, which is
        what keeps a slow start from ever reading as a failure: an unreadable
        docker, a session that is simply gone, and a healthy agent all answer
        ``None``. Never raises — the caller is a per-tick render path.
        """
        if self._container_tmux(state) is None:
            return AgentExit.read(paths.agent_exit_path(state.id))
        reading = self._pane_reading(state)
        if reading is None or reading.report is None or not reading.report.dead:
            return None
        return AgentExit(code=reading.report.exit_status or 0)

    def _capture_pane(
        self, state: WorkspaceState, *, session: str = ""
    ) -> tuple[str | None, datetime | None]:
        """Single source of truth for pane capture. Called by both `peek()`
        and `peek_pane()` so the "what counts as a snapshot" rule lives in
        exactly one place. Target resolution is delegated to `_agent_pane`
        so capture and steering always address the same pane.

        Headless workspaces have no pane: return the empty snapshot
        without touching tmux. peek()/peek_pane() stay best-effort (they never
        raise), so a headless card renders its transcript-derived state with no
        pane preview — the loud typed ``CapabilityUnavailable`` is reserved for
        the write path (send_message/interrupt), not this render helper.
        """
        if not self._launch_backend.provides_pane:
            return (None, None)
        pane = self._agent_pane(state, session=session)
        if pane is None:
            return (None, None)
        snap = pane.capture(history_lines=self._cfg.tmux.peek_history_lines)
        if not snap:
            return (None, None)
        return (snap, _utcnow())

    # ─── internal ──────────────────────────────────────────────────────────

    def _reconcile_status(self, state: WorkspaceState) -> WorkspaceState:  # noqa: PLR0911
        """Promote a persisted intent into the user-visible status.

        Policy (in order):
          * ``PAUSED`` / ``ERROR`` → returned as-is (terminal user-visible
            statuses; nothing to derive from live signals).
          * ``RUNNING`` intent: drives a small derivation tree
              ─ worktree dir missing on disk     → ``ORPHANED``
              ─ container provision in flight    → ``PROVISIONING``
              ─ container runtime, container not RUNNING
                                                 → ``OFFLINE``
              ─ tmux session missing             → ``OFFLINE``
              ─ session present + pane activity within threshold
                                                 → ``ACTIVE``
              ─ session present + pane quiet     → ``IDLE``
          * Already a computed status (caller passed an already-promoted
            state, or `respawn` round-tripped one) → returned as-is.

        Pure dispatch over side-effecting helpers — manager is the policy
        layer; tmux.py supplies mechanism. Returns a fresh state with the
        promoted ``status``; never mutates the input.

        **Why the container is a signal here at all, and why it maps onto
        OFFLINE rather than a fifth computed status.** For a container
        workspace the host pane runs ``devcontainer exec``, so the pane outlives
        the thing it is a window onto: a container stopped or removed behind
        Grove's back left the workspace reading ACTIVE and then decaying to IDLE
        while nothing was running in it, and no verb would take it —
        ``resume`` wants PAUSED, ``respawn`` wanted OFFLINE. OFFLINE already
        means exactly this: *the runtime that hosts the agent is gone, the
        worktree is intact, respawn is the remedy* — and respawn re-provisions
        the container before relaunching, so reusing it makes the recovery path
        work with no new vocabulary for any client to learn. A distinct status
        would have to be taught to every surface and would offer the user the
        same single action: visibility that changes no remedy is
        not worth the surface.
        """
        if state.status != WorkspaceStatus.RUNNING:
            # Not a live RUNNING intent: PAUSED/ERROR are terminal user-visible
            # statuses, and an already-computed one (ACTIVE/IDLE/OFFLINE/ORPHANED,
            # e.g. a respawn round-trip) passes through unchanged. Either way
            # there is nothing to derive from live signals.
            return state

        if not Path(state.worktree_path).is_dir():
            return _with_status(state, WorkspaceStatus.ORPHANED)
        if state.provision_status is ProvisionStatus.PROVISIONING:
            # BEFORE the container read, and that ordering is the whole point:
            # during a provision the container legitimately does not exist yet,
            # so the runtime's liveness answers ABSENT and the next branch would
            # demote a workspace that is building normally to OFFLINE — the
            # status whose advertised remedy is `respawn`, i.e. destroy this
            # build and start it again. It also saves the `docker inspect`,
            # which has nothing to inspect.
            return _with_status(state, WorkspaceStatus.PROVISIONING)
        if self._runtime_for(state).liveness(state) is False:
            if state.frozen_at is not None:
                # A `docker pause`d container reads as not running, which would
                # advertise `respawn` for a workspace the next message simply
                # wakes. IDLE carries that remedy already. Only the negative
                # answer is overridden, so a frozen host workspace whose tmux
                # died still falls through to OFFLINE below.
                return _with_status(state, WorkspaceStatus.IDLE)
            # Everything that is not RUNNING is a workspace the agent cannot be
            # alive in, and every one of them is respawn's job: ABSENT/STOPPED
            # need the container back, MISSING_IMAGE needs a rebuild, and
            # UNPROVISIONED is running but never reported its lifecycle hooks —
            # the one that looks healthy to the engine while the egress firewall
            # is down, so it must not read as attachable or steerable.
            # `None` is "could not read the engine" and deliberately changes
            # nothing.
            return _with_status(state, WorkspaceStatus.OFFLINE)
        if state.runtime is Runtime.REMOTE:
            # No host tmux exists for a workload elsewhere; the runtime's
            # liveness (platform plus a connected worker) is the whole answer,
            # and the activity blend derives the agent axis.
            return _with_status(state, WorkspaceStatus.ACTIVE)
        if not self._launch_backend.provides_pane:
            # Headless runtime: there is deliberately no tmux session, so
            # `has_session` (→ OFFLINE) and pane activity (→ ACTIVE/IDLE) probe a
            # pane that doesn't exist. Mark the workspace operational (ACTIVE) and
            # let the activity blend derive the live agent state from the
            # transcript/adapter — the remote-adapter precedent where the pane is
            # not authoritative. The worktree/ORPHANED check above still applies.
            return _with_status(state, WorkspaceStatus.ACTIVE)
        # The maintained cache SUPPLEMENTS the probe; it does not replace it.
        # A fact is present only for a session currently in the runtime source's
        # scope, and a workspace is out of scope for a real interval after its
        # own create (the lifecycle edge crosses a thread-safe inbox). Treating
        # that absence as an answer froze every such workspace at its persisted
        # intent, so it never reached a LIVE status and every steer against it
        # was refused as pane_not_found. `None` means "no event coverage for
        # this session", which is exactly when the direct probe must still run.
        session_alive = (
            self._runtime_host_tmux_liveness(self._tmux_server(state).handle(state.tmux_session))
            if self._runtime_host_tmux_liveness is not None
            else None
        )
        # A NEGATIVE witness is a claim about the PAST, so it is confirmed
        # rather than believed. The witness is an observation from a moment that
        # has passed, and a tmux session can be created again under the same
        # name — which `respawn` and a create reusing a freed name both do. So
        # `False` reported a workspace whose session is alive right now as
        # OFFLINE, and every steer against it was refused `pane_not_found`
        # until some unrelated event happened to refresh the witness.
        #
        # Both branches now agree with the rule this block already stated: the
        # cache SUPPLEMENTS the probe, it does not replace it. The cost is one
        # `has_session` on the path that was about to report a dead workspace,
        # never on the healthy one — a live witness still short-circuits.
        if session_alive is not True and not tmux.has_session(
            state.tmux_session, self._tmux_server(state)
        ):
            return self._status_without_a_viewport(state)
        if self._native_owner_exited(state):
            return _with_status(state, WorkspaceStatus.OFFLINE)

        threshold = self._cfg.tmux.activity_threshold_seconds
        # Same supplement-not-replace rule as the liveness read above: an
        # absent activity instant means this session has produced no output
        # EVENT yet, which is true of every session between its create and its
        # first frame — so fall through to the direct probe rather than
        # reporting a fresh, working agent as IDLE.
        activity = (
            self._runtime_host_tmux_activity(self._tmux_server(state).handle(state.tmux_session))
            if self._runtime_host_tmux_activity is not None
            else None
        )
        if activity is not None:
            age: float | None = (_utcnow() - activity).total_seconds()
        else:
            target = self._pane_target_for_running(state)
            age = (
                tmux.pane_activity_seconds_ago(target, self._tmux_server(state)) if target else None
            )
        if age is not None and age <= threshold:
            return _with_status(state, WorkspaceStatus.ACTIVE)
        return _with_status(state, WorkspaceStatus.IDLE)

    def _native_owner_exited(self, state: WorkspaceState) -> bool:
        """Whether a NATIVE workspace's owner process has died in a live session.

        A live tmux session is evidence about the SESSION, not about what runs
        inside it — and for a native workspace those are different processes.
        The worker exits (a crash, an OOM kill, a daemon that revoked its
        credential) and tmux keeps the session, so the pane falls back to a
        shell and the workspace reconciled ACTIVE, then decayed to IDLE. That
        was wrong in the one direction that costs a user something: `respawn`
        is gated on OFFLINE, so the one verb that rebuilds the session was
        hidden by the one status a dead worker could not produce, and the
        Controls card offered Pause and Kill for a session that was already
        gone.

        OFFLINE is reused rather than a new status for the reason the container
        arm already reuses it (see :meth:`_reconcile_status`): it means *the
        runtime hosting the agent is gone, the worktree is intact, respawn is
        the remedy*, which is exactly true here — and since `respawn` now
        CONTINUES a native session, that remedy also keeps the conversation.

        Gated on `native` so a terminal workspace is untouched, and read from
        the SAME `agent_exit` seam the activity blend uses, so "the agent died"
        has one definition. Absence means "has not exited", so a slow start
        takes this branch never rather than rarely.
        """
        if not state.native:
            return False
        exit_record = self.agent_exit(state)
        return exit_record is not None

    def _status_without_a_viewport(self, state: WorkspaceState) -> WorkspaceState:
        """The status of a workspace whose HOST tmux session is gone.

        For a runtime where the agent runs directly in the host pane this was
        one line — no session, no agent, OFFLINE — because the host pane owned
        the agent's lifetime. Once the agent moves under a tmux inside its
        container, the host session is a *viewport*: killing it (a `tmux
        kill-server`, the documented KillMode incident, a user tidying up)
        leaves the agent running and reattachable,
        and reporting that workspace OFFLINE is not a cosmetic error — OFFLINE
        is refused by `ensure_can_attach`/`ensure_can_steer`, so it made a live
        agent unreachable through every verb a user has.

        So the liveness question moves to where the agent now lives, and the
        answer costs one memoized read (see `_pane_reading`) that only a
        viewport-less container workspace ever pays: a host workspace, a
        fallback workspace and a container with no in-container tmux all take
        the unchanged OFFLINE line, having constructed nothing.

        Three answers, and OFFLINE deliberately keeps two of them. A pane whose
        process has DIED is not a workspace to attach to or steer — it is
        exactly what respawn exists for, and respawn requires OFFLINE — while
        the agent's own death is reported on the agent axis (`agent_exit`), the
        two-axis split this design established. And "could not read docker"
        changes nothing, which here means it keeps the pre-existing OFFLINE: a
        reconcile that cannot see must never invent liveness.
        """
        reading = self._pane_reading(state)
        if reading is None or not reading.alive:
            return _with_status(state, WorkspaceStatus.OFFLINE)
        age = reading.age_seconds()
        if age is not None and age <= self._cfg.tmux.activity_threshold_seconds:
            return _with_status(state, WorkspaceStatus.ACTIVE)
        return _with_status(state, WorkspaceStatus.IDLE)

    def _pane_target_for_running(self, state: WorkspaceState) -> str | None:
        """Pane target resolution that ignores reconciled status.

        ``_pane_target`` rejects non-LIVE statuses, but reconciliation runs
        *before* a status is LIVE — chicken/egg. This variant assumes the
        caller has already established the session is up and just needs the
        agent-window target spec.
        """
        session = state.tmux_session
        windows = tmux.list_windows(session, self._tmux_server(state))
        if not windows:
            return None
        preferred = self._cfg.tmux.agent_window_name
        if preferred in windows:
            return f"{session}:{preferred}"
        shell = self._cfg.tmux.shell_window_name
        non_shell = [w for w in windows if w != shell]
        candidate = non_shell[0] if non_shell else windows[0]
        return f"{session}:{candidate}"

    def _maybe_emit_status_drift(
        self,
        before: WorkspaceState,
        after: WorkspaceState,
    ) -> None:
        """Emit one-shot drift events for transitions the TUI cares about.

        Today the TUI flashes a hint when reconciliation surfaces a problem
        (workspace went OFFLINE between renders, or worktree was deleted
        externally). Active↔Idle is *not* surfaced — the badge change is
        sufficient and a flash on every idle would be noisy.

        Idempotent across consecutive ``list()`` calls: each workspace's
        last reconciled status is cached, so a workspace that's already
        known-OFFLINE doesn't re-fire on the next reconciliation. This is
        load-bearing — TUI subscribers refresh by re-calling ``list()``
        from inside their event handler, and re-emitting drift on every
        call would recurse until ``RecursionError`` (surfaced to the user
        as "subscriber raised on offline detected event" on every kill).
        """
        if before.status != WorkspaceStatus.RUNNING:
            # Persisted intent isn't RUNNING (PAUSED / ERROR / already a
            # computed view). Drop any cached drift state so a future
            # promotion back to RUNNING starts clean.
            self._last_reconciled_status.pop(before.id, None)
            return

        previous = self._last_reconciled_status.get(before.id)
        self._last_reconciled_status[before.id] = after.status
        if previous == after.status:
            return  # no change since last reconciliation — skip re-emit

        if after.status == WorkspaceStatus.OFFLINE:
            logger.debug("workspace {} flagged OFFLINE (tmux session missing)", before.id)
            self._emit("offline_detected", before.id)
        elif after.status == WorkspaceStatus.ORPHANED:
            logger.debug("workspace {} flagged ORPHANED (worktree missing)", before.id)
            self._emit("orphaned_detected", before.id)

    def _rollback_create(self, state: WorkspaceState, stages: Stages) -> Sequence[str]:
        """Undo the stages a failed create entered, newest first; return what stayed.

        Driven by what actually BEGAN rather than by re-deriving it from the
        record, so a create that failed at its worktree never touches a tmux
        session it did not start. Root placement never enters ``worktree``,
        which is what keeps a failed root create from removing the repo or
        deleting the live branch. The branch has a second gate,
        ``state.grove_owns_branch``: create did not create a branch it merely
        checked out.

        The init log is deliberately kept: rollback fires exactly when a failed
        init needs diagnosing, and ``kill`` remains its cleanup point.
        """
        return stages.unwind(self._create_inverses(state))

    def _create_inverses(self, state: WorkspaceState) -> dict[str, Callable[[], None]]:
        """The undo for each ``create`` stage, shared by a rollback and by start-up recovery."""

        def session() -> None:
            tmux.kill_session(state.tmux_session, server=self._tmux_server(state))

        def container() -> None:
            # A create that failed AFTER `up` still left a container, including an
            # `outcome:error` one whose id the create path persisted for this.
            # The worker bearer is minted before the workload starts, so a
            # refused start leaves a live credential nothing will ever use; it
            # goes with the workload, exactly as `kill` revokes it.
            self._revoke_worker_credential(state)
            failure = self._runtime_for(state).teardown(state).failure
            if failure is not None:
                raise GroveError(failure)

        def worktree() -> None:
            # See `pause`: strand nobody on a cwd that is about to be unlinked.
            reap_cwd_holders(Path(state.worktree_path))
            removal: Exception | None = None
            try:
                self._git.worktree_remove(Path(state.worktree_path), force=True)
            except Exception as exc:
                removal = exc
            if state.grove_owns_branch:
                self._git.branch_delete(state.branch, force=True)
            if removal is not None:
                raise removal

        def record() -> None:
            self._store.delete(state.id)

        return {"session": session, "container": container, "worktree": worktree, "record": record}

    def resume_interrupted(self, workspace_id: str, stages: Stages) -> Sequence[str]:
        """Finish a verb whose process died mid-run: unwind a create, complete a kill.

        Args:
            workspace_id: the workspace the verb was acting on.
            stages: what it had entered when it died.

        Returns:
            The stages that could not be undone or finished; empty when clean.
        """
        try:
            state = self._store.get(workspace_id)
        except WorkspaceNotFound:
            return []
        if stages.verb == "create":
            # A create that died never reached its `created` event, so nothing has
            # claimed this workspace; undo what began rather than guess the rest.
            residue = stages.unwind(self._create_inverses(state))
            stages.path.unlink(missing_ok=True)
        else:
            # `kill` records its own run, which replaces and then removes this file.
            self.kill(workspace_id)
            residue = []
        logger.warning(
            "workspace {}: {} was interrupted; finished at start (residue: {})",
            workspace_id,
            stages.verb,
            ",".join(residue) or "none",
        )
        return residue

    def _record_error(self, state: WorkspaceState, detail: str) -> None:
        errored = _replace(
            state,
            status=WorkspaceStatus.ERROR,
            error_detail=detail,
            updated_at=_utcnow(),
        )
        try:
            self._store.save(errored)
        except Exception as exc:
            logger.warning("could not persist error state: {}", exc)

    def _emit(
        self,
        kind: EventKindStr,
        workspace_id: str,
        detail: dict[str, str] | None = None,
    ) -> None:
        event = WorkspaceEvent(
            kind=kind,
            workspace_id=workspace_id,
            detail=dict(detail) if detail else {},
        )
        for cb in list(self._subs):
            try:
                cb(event)
            except Exception as exc:  # subscriber bugs must not break the manager
                logger.warning("subscriber raised on {} event: {}", kind, exc)


# ─── module-level factory ───────────────────────────────────────────────────


def build(
    repo_root: Path | None = None,
    *,
    cli_overrides: dict[str, object] | None = None,
    store: JsonWorkspaceStore | None = None,
) -> WorkspaceManager:
    """Build a manager bound to `repo_root` (or the cwd's repo if not given).

    With no ``repo_root``, binds to the cwd repo's MAIN worktree root — the
    key the workspace store uses. From inside a *linked* worktree,
    ``detect_root`` returns that worktree's own root, and a manager keyed by
    it would list zero workspaces. The rule lives here so every
    cwd-bound caller (CLI verbs, ``grove ls``, the TUI entry) inherits it.
    """
    resolved: Path
    if repo_root is None:
        detected = GitRepo.detect_root(Path.cwd())
        if detected is None:
            raise GroveError(
                "Grove must be run from inside a git repository "
                "(no repo found at or above the current directory)."
            )
        resolved = GitRepo(detected).worktree_paths()[0]
    else:
        resolved = repo_root
    cfg = load_config(resolved, cli_overrides=cli_overrides)
    return WorkspaceManager(
        repo_root=resolved,
        cfg=cfg,
        store=store if store is not None else JsonWorkspaceStore(),
    )


# ─── helpers ────────────────────────────────────────────────────────────────


def _utcnow() -> datetime:
    return datetime.now(tz=UTC)


def _replace(state: WorkspaceState, **changes: object) -> WorkspaceState:
    """Return a copy of `state` with selected fields replaced."""
    return _dc_replace(state, **changes)  # type: ignore[arg-type]


def _init_outcome(
    enabled: bool,
    rc: int,
    started: datetime,
    log_path: Path,
) -> dict[str, object]:
    """Build the init_* fields written onto WorkspaceState after a script run.

    Same shape used by both create() and resume() — defined once so they
    can't drift. Returns a dict to pass directly into `_replace(**...)`.
    """
    if not enabled:
        return {
            "init_status": InitStatus.SKIPPED,
            "init_duration_ms": None,
            "init_log_path": None,
        }
    duration_ms = int((_utcnow() - started).total_seconds() * 1000)
    return {
        "init_status": InitStatus.OK if rc == 0 else InitStatus.FAILED,
        "init_duration_ms": duration_ms,
        "init_log_path": str(log_path) if log_path.exists() else None,
    }


def _provision_outcome(
    provisioned: bool,
    started: datetime,
    log_path: Path,
) -> dict[str, object]:
    """The provision_* fields written after a container provision attempt.

    The deliberate twin of `_init_outcome` — same trio, same shape, same
    `_replace(**...)` call convention — because "did this workspace's
    preparation step succeed, how long did it take, and where is its log" is one
    question asked of two steps, not two different questions.
    """
    duration_ms = int((_utcnow() - started).total_seconds() * 1000)
    return {
        "provision_status": ProvisionStatus.OK if provisioned else ProvisionStatus.FAILED,
        "provision_duration_ms": duration_ms,
        "provision_log_path": str(log_path) if log_path.exists() else None,
    }


def _drop_init_log(workspace_id: str) -> None:
    """Best-effort delete of the per-workspace init log file."""
    log = paths.init_log_path(workspace_id)
    try:
        log.unlink(missing_ok=True)
    except OSError as exc:
        logger.debug("could not unlink init log {}: {}", log, exc)


# How much of the init log a fail_fast error carries. Enough to show the
# stderr of the failing command; small enough for a TUI toast / SSE detail.
_INIT_LOG_TAIL_LINES = 20


def _log_failure_detail(prefix: str, log_path: Path) -> str:
    """Build a self-diagnosing init-failure message: prefix + log path + log tail.

    Every fail_fast init raise goes through here so a user (or the rail) sees
    *what* failed without reopening a shell — rollback used to
    delete the log at exactly the moment it was needed. stderr is the last
    section run_init_script writes, so the file tail doubles as the stderr
    tail. Best-effort: an unreadable log degrades to just the path; this must
    never mask the original failure.
    """
    try:
        lines = log_path.read_text(encoding="utf-8", errors="replace").strip().splitlines()
    except OSError:
        lines = []
    message = f"{prefix} — init log kept at {log_path}"
    if lines:
        tail = "\n".join(lines[-_INIT_LOG_TAIL_LINES:])
        message = f"{message}\n--- init log tail ---\n{tail}"
    return message


def _touch(state: WorkspaceState) -> WorkspaceState:
    return _replace(state, updated_at=_utcnow())


def _with_status(state: WorkspaceState, status: WorkspaceStatus) -> WorkspaceState:
    return _replace(state, status=status)


_STATUS_RANK = {
    # Live workspaces first — currently doing work or waiting at the agent.
    WorkspaceStatus.ACTIVE: 0,
    WorkspaceStatus.IDLE: 1,
    # `RUNNING` is the unpromoted intent; should rarely surface, but if a
    # caller bypasses the manager's promotion it sorts alongside its kind.
    WorkspaceStatus.RUNNING: 1,
    WorkspaceStatus.PAUSED: 2,
    WorkspaceStatus.OFFLINE: 3,
    WorkspaceStatus.ORPHANED: 4,
    WorkspaceStatus.ERROR: 5,
}


def _list_sort_key(state: WorkspaceState) -> tuple[int, float]:
    rank = _STATUS_RANK.get(state.status, 99)
    # Negative timestamp so newer first within a rank tier.
    return (rank, -state.updated_at.timestamp())


@dataclass(frozen=True, slots=True)
class LaunchPreview:
    """What ``WorkspaceManager.preview`` found: the resolution plus the create's own checks."""

    launch: LaunchResolution
    runtime: Runtime
    remote_runtime: str | None
    runtime_fallback_reason: str | None
    native: bool
    project_subpath: str
    problems: tuple[LaunchProblem, ...]
    adjustments: tuple[LaunchAdjustment, ...] = ()


#: The stable code a refusal crosses the wire with, by the exception ``create``
#: raises. The daemon's create route answers these same exceptions with these
#: same codes, which a test holds equal, so a preview and the create it
#: previews name one refusal one way.
_REFUSAL_CODES: tuple[tuple[type[GroveError], str], ...] = (
    (EffortNotSupported, "effort_not_supported"),
    (CapabilityUnavailable, "capability_unavailable"),
)


def _refusal(exc: GroveError, *, field: str) -> LaunchProblem:
    if isinstance(exc, InvalidLaunch):
        return LaunchProblem(exc.field, exc.error, str(exc))
    code = next((c for cls, c in _REFUSAL_CODES if isinstance(exc, cls)), "grove_error")
    return LaunchProblem(field, code, str(exc))


def _launch_problem(check: Callable[[], object], *, field: str) -> LaunchProblem | None:
    """Run one of ``create``'s pre-side-effect checks and report its refusal, if any."""
    try:
        check()
    except GroveError as exc:
        return _refusal(exc, field=field)
    return None


__all__ = [
    "AttachInstruction",
    "WorkspaceEvent",
    "WorkspaceManager",
    "build",
]
