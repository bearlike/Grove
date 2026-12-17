"""Tool handlers — one method per MCP tool.

``GroveTools`` is the seam tests pin: handlers in, contract Views out,
with the injected ``GroveClient`` as the authority for workspace operations.
The one local exception reads this server's bundled skill package data; the
daemon owns every workspace decision (placement gates, provenance defaults,
status reconciliation). This layer only shapes requests and bounds responses.

Method docstrings double as the MCP tool descriptions an agent reads
when deciding what to call — keep them action-first and explicit about
side effects.
"""

from __future__ import annotations

import base64
import json
import shlex
from pathlib import Path

from grove._skills import SkillLibrary, SkillSummary
from grove.client import GroveClient, ProtocolError
from grove.core.contracts import (
    AgentSummaryView,
    BranchPlan,
    CreateWorkspaceRequest,
    DiagramDocumentView,
    DiagramOpenRequest,
    DiagramPreviewView,
    DiagramStopRequest,
    DiagramUpdateRequest,
    HostAttachView,
    ProjectView,
    SessionQueryView,
    SessionSummaryView,
    TicketProviderName,
    WorkspacePeekView,
    WorkspaceStateView,
)
from grove.core.contracts.activity import DashboardSnapshotView
from grove.core.contracts.fleet import (
    FleetDigestView,
    MailboxBatchReceipt,
    MailboxBatchRequest,
)
from grove.core.contracts.mailboxes import (
    MailboxDirectory,
    MailboxReceipt,
    MailboxSendRequest,
)
from grove.core.contracts.phase import PhaseView
from grove.core.contracts.sessions import TodoListView
from grove.core.contracts.watches import (
    WatchList,
    WatchRegistration,
    WatchView,
)
from grove.core.phase import normalize_phase
from grove.mcp.models import (
    AttachInstructionResult,
    KillWorkspaceResult,
    SendMessageResult,
)


class GroveTools:
    """The MCP tool surface, bound to one ``GroveClient``."""

    SNAPSHOT_CAP = 4096
    """Max chars of pane snapshot returned by peek — mirrors the contracts
    package's ~4 KB bounded-text rule (trailing ellipsis is the trim signal),
    so one busy pane can never flood an MCP client's context window."""

    def __init__(self, client: GroveClient) -> None:
        self._client = client

    # ─── read tools ──────────────────────────────────────────────────────────

    async def get_fleet_digest(
        self,
        since: str | None = None,
        page: str | None = None,
        workspaces: list[str] | None = None,
    ) -> FleetDigestView:
        """Read the fleet in ONE bounded call: a page of small rows,
        one per workspace, plus counts over the whole selection. Start here, and
        drill into a single workspace only when a row says it needs you.

        The result is bounded and paged: if ``next_page`` is set, pass it back
        as ``page`` to continue the same read. ``cursor`` names this read;
        pass it as ``since`` next time to receive only rows that changed after
        it, plus ``removed`` ids that left the fleet. ``resync_required`` means
        the cursor is stale (daemon restarted, or the selection changed):
        discard what you held and read again with no ``since``. ``workspaces``
        narrows to explicit ids.

        Keep two kinds of fact apart. ``phase`` and ``phase_note`` are CLAIMS the
        worker made about itself; ``status`` and ``agent`` are what Grove
        OBSERVED. A missing value means "not reported", never zero. Neither
        is verified evidence: a PR, CI result or commit is. Read-only.
        """
        return await self._client.get_fleet_digest(since=since, page=page, workspaces=workspaces)

    async def list_workspaces(
        self,
        repo_root: str | None = None,
        ticket_provider: TicketProviderName | None = None,
        ticket_id: str | None = None,
    ) -> list[WorkspaceStateView]:
        """List Grove workspaces the daemon knows. With no filters, every
        workspace across all repos. `repo_root` scopes to one repo (like
        `grove_list_agents`). `ticket_provider`/`ticket_id` (give both
        together) narrow to the single workspace already tracking that
        ticket — use this to check "does a workspace exist for this ticket"
        before creating a new one — scoped to `repo_root` when given, else
        across every repo.

        Each entry carries the stable workspace id, title, repo root,
        branch and base branch, worktree path, tmux session, agent name,
        lifecycle status, and timestamps.
        """
        return await self._client.list_workspaces(
            repo=Path(repo_root) if repo_root is not None else None,
            ticket_provider=ticket_provider,
            ticket_id=ticket_id,
        )

    async def get_workspace(self, workspace_id: str) -> WorkspaceStateView:
        """Get the full state of one workspace by its id, including
        ``owner_id`` and ``artifact_refs``."""
        return await self._client.get_workspace(workspace_id)

    async def get_skill(
        self, name: str | None = None, details: bool = False
    ) -> tuple[str, ...] | tuple[SkillSummary, ...] | str:
        """Read an installed skill, or discover workflows with details=True.

        Omit name for the legacy names-only catalog; details=True adds purpose,
        triggers and CLI/resource learning links. Named reads always return the
        complete source, without daemon access or mailbox credentials.

        Use ``collaborating-on-diagrams`` for managed draw.io collaboration and
        ``using-grove`` for workspace attachment and fleet orchestration. This
        server's own installed bundle is authoritative, so the call works without
        reaching the daemon and returns text matching its advertised tools.
        """
        if name is None:
            return SkillLibrary.catalog() if details else SkillLibrary.names()
        return SkillLibrary.read(name)

    async def read_diagram(self, workspace_id: str) -> DiagramDocumentView:
        """Read a workspace's managed diagram and acknowledged revision.

        The returned XML is saved state, not a browser's pending draft. Use its
        ``diagram.session_id`` and ``revision`` unchanged for an update or stop.
        Follow the ``collaborating-on-diagrams`` skill for XML and conflict
        recovery rules.
        """
        return await self._client.read_diagram(workspace_id)

    async def read_diagram_preview(self, workspace_id: str) -> list[object]:
        """Read the current revision's rendered first-page diagram image.

        Returns native image content plus revision, page, and attachment-path
        metadata. It is only page 1 and never an automated correctness verdict.
        If unavailable, open the Diagram tab, wait for its saved render, then
        retry. Follow ``grove_get_skill(name='collaborating-on-diagrams')`` for
        the inspect-correct-repeat workflow.
        """
        preview = await self._client.read_diagram_preview(workspace_id)
        return self._preview_content(preview)

    @staticmethod
    def _preview_content(preview: DiagramPreviewView) -> list[object]:
        """Preserve the image as MCP image content rather than text base64."""
        from mcp.server.fastmcp import Image  # noqa: PLC0415

        return [
            Image(data=base64.b64decode(preview.content_base64), format="png"),
            json.dumps(
                {
                    "session_id": preview.session_id,
                    "revision": preview.revision,
                    "page_index": preview.page_index,
                    "mime_type": preview.mime_type,
                    "attachment": preview.attachment.model_dump(mode="json"),
                },
                separators=(",", ":"),
            ),
        ]

    async def list_projects(self) -> list[ProjectView]:
        """List every project Grove is configured to work in. Start here when
        you have no repo path yet: each row's `repo_root` is the value
        grove_list_agents, grove_list_workspaces, and grove_create_workspace
        take. `repo_name` is for display, and `cwd` differs from `repo_root`
        only for a nested project inside a larger repo. Read-only."""
        return await self._client.list_projects()

    async def list_sessions(
        self, repo_root: str | None = None, limit: int = 50
    ) -> list[SessionSummaryView]:
        """List coding-agent sessions newest-first — with no arguments, every
        session on this host, including ones no Grove workspace ever launched
        and repos Grove does not manage. Use it to answer "what has been running
        on this machine, and where". `repo_root` narrows to one project.

        Each row carries the session id, agent kind, the directory it ran in,
        the repo that directory belongs to, its git branch, when it was created
        and last written, whether a matching agent process is running in that
        directory right now (`live`), and the Grove workspace that owns it (or
        null). Host-scoped rows are metadata-only: `activity`, `size_bytes`, and
        the prompt/title fields are null there — narrow with `repo_root` to get
        them. Read-only.
        """
        return await self._client.list_sessions(
            repo=Path(repo_root) if repo_root is not None else None, limit=limit
        )

    async def recollect_session(
        self,
        session_id: str,
        kind: str,
        cwd: str,
        last: int | None = None,
    ) -> list[SessionQueryView]:
        """Recover every direct user query from one session, oldest first.

        Use ``grove_list_sessions`` to obtain the exact ``session_id``,
        ``adapter_kind`` (pass as ``kind``), and ``cwd`` coordinates. This reads
        the full transcript so it can recover instructions predating a context
        compaction; ``last`` is only an opt-in tail of the recovered query list.
        Query text is deliberately uncapped — unlike a transcript turn, this
        response grows with human instructions, typically dozens rather than
        thousands of records. Read-only.
        """
        return await self._client.session_queries(session_id, kind=kind, cwd=cwd, last=last)

    async def list_agents(self, repo_root: str) -> list[AgentSummaryView]:
        """List the agents available for a repo — the valid `agent_name`
        values for grove_create_workspace — each with its offered `models`
        (up to 10) for the optional `model` argument. `model` is a hint, not a
        whitelist: any id the tool understands is accepted. `efforts` lists
        the reasoning-effort levels the optional `effort` argument accepts,
        and that list IS enforced. Read-only."""
        return await self._client.list_agents(Path(repo_root))

    async def peek_workspace(self, workspace_id: str) -> WorkspacePeekView:
        """Get a bounded snapshot of a workspace: git ahead/behind vs base,
        diff added/removed lines, dirty file count, recent commits, and the
        agent pane's recent terminal output (capped, read-only)."""
        peek = await self._client.peek(workspace_id)
        snap = peek.agent_snapshot
        if snap is not None and len(snap) > self.SNAPSHOT_CAP:
            peek = peek.model_copy(update={"agent_snapshot": snap[: self.SNAPSHOT_CAP - 1] + "…"})
        return peek

    async def get_fleet_status(self) -> DashboardSnapshotView:
        """Get the live status of EVERY workspace in one call — the read to poll
        when you are supervising more than one at a time. Per workspace it
        carries the full state, the reported task-phase, todo counts, git
        ahead/behind and diff counts, recent commits, and — per agent session —
        what the agent is doing right now: working / waiting / idle / blocked,
        `needs_attention`, the current task, any question it is asking you, and
        token counts. Read-only.

        Prefer this over calling grove_get_workspace_phase or grove_peek_workspace
        once per workspace: those answer for one workspace, this answers for all
        of them, and it is the only read that reports whether an agent is waiting
        on you. It returns every project the daemon serves, so a large fleet
        returns a large result — for a single workspace, keep using the
        per-workspace tools."""
        return await self._client.get_activity()

    async def get_workspace_phase(self, workspace_id: str) -> PhaseView | None:
        """Get a workspace's reported task-phase: how far through its task the
        agent says it is (scope, plan, build, verify, deliver, handoff), plus
        an optional one-line note and when it was last updated. ``handoff``
        means the agent has transferred the finished work to the user in the
        form they asked for, with nothing left to do. Returns null when the
        agent has not reported a phase yet — a fleet-health signal distinct
        from "reported scope"."""
        return await self._client.get_phase(workspace_id)

    async def get_workspace_todo(self, workspace_id: str) -> TodoListView:
        """Get a workspace's current todo/checklist list, as driven by the
        agent's own TodoWrite/update_plan tool calls. An empty list means no
        todo tool has been called yet, not an error. Read-only."""
        return await self._client.get_todo(workspace_id)

    async def list_mailbox_contacts(self) -> MailboxDirectory:
        """List every Grove agent and person you can write to right now.

        Each contact carries the address a message is sent to (either
        ``{"workspace_id": ..., "agent": ...}`` for an agent or
        ``{"user_id": "usr_..."}`` for a person), plus display name, provider
        and runtime (``host``, ``container``, ``remote``, or ``human``).
        ``live`` false means an agent cannot be delivered to right now because
        it is paused, offline, or still building; people are always live because
        their mail is kept in their Inbox. Zero arguments, read-only.
        """
        return await self._client.list_mailbox_contacts()

    async def register_watch(self, request: WatchRegistration) -> WatchView:
        """Wait for something slow WITHOUT polling: register a watch and stop.

        Use this instead of sleeping in a loop or re-running a status command.
        You name what to wait for (``ci`` on a commit, a ``timer``, or a
        ``command`` that exits when it is done) and who to tell — normally your
        own workspace. Then END YOUR TURN. When it settles, or when your
        deadline passes, Grove delivers the outcome to you as a message and you
        continue from there.

        Every watch you register has a deadline, and you are messaged when it passes even if
        the condition was never met ("deadline reached, condition NOT met"), so
        halting is always safe — a watch can never stall your session. Set
        ``deadline`` to the longest you are willing to wait (up to one day);
        omit it and an open-ended watch gives up after 15 minutes, while a
        timer defaults to its own time. ``every`` is seconds between checks
        (minimum 15).

        A watch Grove could never observe is refused here with
        ``watch_unobservable``, before anything is recorded: a ``ci`` watch on a
        forge the daemon has not enabled or holds no token for. Read the message,
        which names the setting to change, and do not halt on a refusal.
        """
        return await self._client.register_watch(request)

    async def list_watches(self, workspace_id: str | None = None) -> WatchList:
        """Every watch on this host — still pending, and recently settled.

        Pass ``workspace_id`` for only the watches that call back into that
        workspace; in a federation they are read from whichever host holds
        it, which is how to find a watch registered for a workspace on
        another host. Read-only. ``state`` says what happened: ``pending`` is
        still waiting, ``fired`` settled and the callback was handed to a
        transport, ``expired`` hit its deadline, ``undeliverable`` settled but
        the recipient was no longer live to be told.
        """
        return await self._client.list_watches(workspace_id)

    async def cancel_watch(self, watch_id: str) -> WatchView:
        """Withdraw a watch you no longer need. Already-settled ones are returned as-is."""
        return await self._client.cancel_watch(watch_id)

    async def send_mailbox_message(self, request: MailboxSendRequest) -> MailboxReceipt:
        """Send one message to another Grove agent or to a person's Inbox.

        Name ``sender`` (your workspace address) and ``recipient`` (another
        agent slot, or ``{"user_id": "usr_..."}`` from ``grove_get_workspace``'s
        ``owner_id`` or ``grove_list_mailbox_contacts``), plus ``subject`` and
        ``body``. A reply is this same tool with the two addresses swapped and
        ``in_reply_to`` set so the conversation stays threaded.

        When mailing a person, optional ``inbox`` carries ``questions`` (up to
        5), ``artifacts`` (up to 10 ids registered on the sending workspace),
        and ``labels`` (up to 10 lowercase tags on the first letter only). The
        body renders as Markdown (including fenced ``mermaid`` blocks) in the
        web Inbox; keep subject, question prompts, option labels and answers
        plain text. To send a file or link, call ``grove_attach_artifact`` on
        the sending workspace first and pass only the matching
        ``artifact_refs[].id`` values in ``inbox.artifacts``. Never pass raw
        paths, URLs, bytes, or ``inbox.attachments``, and never send with a
        person as ``sender``.

        A ``delivered`` receipt means Grove handed the text to an agent's
        session or stored it in the person's Inbox. It is not evidence that a
        model read, agreed or acted, nor that a person read it. ``rejected``
        names an actionable reason (``not_live``, ``too_large``,
        ``invalid_reference``) and ``unknown`` means delivery was unconfirmed.
        Do not retry automatically.
        """
        return await self._client.send_mailbox_message(request)

    async def send_mailbox_batch(self, request: MailboxBatchRequest) -> MailboxBatchReceipt:
        """Send the SAME message to an explicit list of agents in one call.

        Name the ``recipients`` yourself: the list is frozen when you call, there
        is no "everyone" wildcard, and duplicates collapse. Each recipient gets
        its own receipt, in order, and partial success is normal: read every
        receipt, not just the first. ``delivered`` means Grove handed the text
        to that session, never that the agent read, agreed or acted; write what
        outcome you expect and ask for evidence back.

        ``request_id`` makes a retry safe: reuse the SAME id with the SAME
        payload after a timeout and Grove returns the recorded receipts
        (``replayed=true``) instead of delivering twice. A new payload needs a
        new id. Use ``grove_send_mailbox_message`` for a single recipient.
        """
        return await self._client.send_mailbox_batch(request)

    async def attach_instruction(self, workspace_id: str) -> AttachInstructionResult:
        """Get the command a human runs to attach to a workspace's agent
        session — for handing live control of an agent over to a person.
        Containerized workspaces return the command that enters the
        container's own tmux, and no host session name. A native workspace's
        command is read-only (``read_only``): its pane is the protocol event
        log, not a terminal to type into."""
        instr = await self._client.get_attach(workspace_id)
        host = instr if isinstance(instr, HostAttachView) else None
        return AttachInstructionResult(
            workspace_id=workspace_id,
            tmux_session=host.tmux_session if host is not None else None,
            command=shlex.join(instr.attach_argv()),
            inside_outer_tmux=host is not None and host.inside_outer_tmux,
            read_only=instr.read_only,
        )

    # ─── lifecycle tools ─────────────────────────────────────────────────────

    async def create_workspace(
        self,
        repo_root: str,
        title: str | None,
        agent_name: str | None = None,
        description: str | None = None,
        branch_plan: BranchPlan | None = None,
        skip_init: bool | None = None,
        initial_prompt: str | None = None,
        resume_session_id: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        runtime: str | None = None,
        brief: bool | None = None,
        native: bool | None = None,
        project_cwd: str | None = None,
        node: str | None = None,
    ) -> WorkspaceStateView:
        """Create a Grove workspace: a git worktree plus a tmux session
        running the named agent. ``title`` may be null: Grove then names the
        workspace ``wk-`` plus random hex, and asks the agent to rename it once
        it knows the task. Omit any launch field (``agent_name``,
        ``branch_plan``, ``runtime``, ``skip_init``…) to take the project's
        saved default, then the user's, then Grove's built-in: the first agent,
        on the host, in the current checkout. ``branch_plan`` kinds: ``auto``
        (an isolated worktree on a fresh branch named from the title),
        ``new_named``, ``existing_local``, ``track_remote``, or ``root`` (the
        repo root on the current branch, no worktree). ``initial_prompt`` is the
        agent's first task, delivered race-free as the session boots so the
        workspace starts working immediately instead of idling at the prompt —
        omit it to boot the agent idle (then drive it with
        ``grove_send_workspace_message``). ``resume_session_id`` continues an
        EXISTING agent session in the new workspace instead of starting fresh
        (claude launches ``--resume``, codex ``resume <id>``); only claude_code
        and codex agents support it, and it accepts a full session id or a
        unique id prefix scoped to the project (an unknown/ambiguous/wrong-kind
        ref fails before any side effect). ``model`` is forwarded VERBATIM to
        the agent tool — claude/codex receive it as ``--model <id>``, mewbo
        applies it server-side, and a generic agent ignores it; Grove never
        interprets the id, so ANY value the tool understands is accepted, not
        just a fixed list. Omit it to use the tool's own default model. Call
        ``grove_list_agents`` to see each agent's offered models (up to 10) as
        a hint before choosing one. ``effort`` sets the reasoning effort for
        the launch (claude ``--effort``, codex ``model_reasoning_effort``);
        it must be one of the agent's ``efforts`` from ``grove_list_agents``,
        and an agent that lists none refuses any value. Omit it for the
        tool's own default. ``runtime`` is ``"host"``, ``"container"``, or the
        name of a configured remote runtime (a ``runtimes.<name>`` block; an
        unknown name is refused before any side effect, naming the configured
        ones); omit it to use the configured default (``container.enabled``).
        ``node`` names the connected node a federation hub creates on; omit it
        to let the hub pick. Create-time only, never editable — a workspace
        that falls back from container to host names the reason on
        ``WorkspaceStateView.runtime_fallback_reason``; promote it later with
        ``grove_respawn_workspace``. ``brief`` hands the new agent Grove's
        first-turn brief, a short note pointing it at the ``working-in-grove``
        skill so it reports its task phase and keeps its attached tickets
        current; omit it to use the configured default (on). ``native`` runs
        the agent as a Grove-owned native session (headless: Claude Code
        stream-json / Codex app-server, so interrupt, model switch and answers
        go to its own protocol) when ``true``, or in its interactive terminal
        when ``false``; omit it to use the roster entry's own default, and it
        is ignored for a kind with no native protocol. ``project_cwd``
        starts the agent in a SUBDIRECTORY instead of the worktree root — give
        it relative to the repo root (e.g. ``"webapp"``); an absolute path is
        taken as-is and anything outside the repo is refused before any side
        effect. The worktree, the branch and the init script still anchor at the
        root, so this is how two subdirectories of one repo become distinct
        projects sharing one worktree family. Returns the created workspace's
        state including its stable id.
        """
        req = CreateWorkspaceRequest(
            agent_name=agent_name,
            **({"title": title} if title else {}),
            description=description,
            branch_plan=branch_plan,
            skip_init=skip_init,
            initial_prompt=initial_prompt,
            resume_session_id=resume_session_id,
            model=model,
            effort=effort,
            **CreateWorkspaceRequest.runtime_fields(runtime),
            node=node,
            brief=brief,
            native=native,
            repo_root=Path(repo_root),
            project_cwd=Path(project_cwd) if project_cwd is not None else None,
        )
        return await self._client.create_workspace(req)

    async def open_diagram(self, workspace_id: str, path: str) -> DiagramDocumentView:
        """Open an existing workspace-relative ``.drawio`` file for managed editing.

        This starts or returns the current active collaboration only for the
        requested path; an active collaboration on another path must be stopped
        first. The document response contains the persisted session id and
        current revision needed to save safely. Follow the
        ``collaborating-on-diagrams`` skill for the managed XML workflow.
        """
        return await self._client.open_diagram(workspace_id, DiagramOpenRequest(path=path))

    async def update_diagram(
        self,
        workspace_id: str,
        session_id: str,
        expected_revision: str,
        xml: str,
    ) -> DiagramDocumentView:
        """Conditionally save XML to the active managed diagram.

        ``expected_revision`` and ``session_id`` must come from the last
        acknowledged read/open/update response. A conflict means the saved
        document or collaboration generation changed; read again and preserve
        any local draft rather than blindly retrying. Follow the
        ``collaborating-on-diagrams`` skill for conflict recovery.
        """
        return await self._client.update_diagram(
            workspace_id,
            DiagramUpdateRequest(
                session_id=session_id, expected_revision=expected_revision, xml=xml
            ),
        )

    async def stop_diagram(
        self,
        workspace_id: str,
        session_id: str,
        expected_revision: str,
    ) -> DiagramDocumentView:
        """Stop the active collaboration generation and retain the document read-only.

        A stop is conditional on both the session identity and current revision,
        so a late save from an older collaboration cannot stop or overwrite a
        newer one. The response is the persisted read-only document, not a
        pending browser draft. Follow the ``collaborating-on-diagrams`` skill
        before discarding an unacknowledged local draft.
        """
        return await self._client.stop_diagram(
            workspace_id,
            DiagramStopRequest(session_id=session_id, expected_revision=expected_revision),
        )

    async def remap_workspace_session(
        self, workspace_id: str, session_ref: str
    ) -> WorkspaceStateView:
        """Pin an existing agent session as a workspace's tracked primary session.
        Use this to correct which session the dashboard follows — e.g. after
        ``/clear`` rotated the agent's session id, or to adopt a hand-started
        session as the workspace's own. ``session_ref`` is a session id or a
        unique id-prefix within the workspace's project (see
        ``grove sessions list``). Trusted and idempotent; returns the updated
        workspace state.
        """
        return await self._client.remap_session(workspace_id, session_ref)

    async def update_workspace(
        self,
        workspace_id: str,
        title: str | None = None,
        description: str | None = None,
        worktree: str | None = None,
        base: str | None = None,
        session: str | None = None,
    ) -> WorkspaceStateView:
        """Edit what Grove records about a workspace. Every correction goes through here.

        **If you moved your work to another worktree or branch, say so here.**
        Grove recorded the checkout you were started in. After a ``git worktree
        add`` and a move there, the changes, branch and commits it shows people
        still describe the old checkout until you correct it:

        - ``worktree``: any path inside the worktree your changes now live in.
          It must be a worktree of the same repository. ``""`` clears the
          correction. The branch shown then follows that worktree's HEAD.
        - ``base``: the ref your work should be compared against (for example
          ``origin/main``), when "since created" is measured from the wrong
          commit.
        - ``session``: the agent session to pin as this workspace's primary, as
          a unique id-prefix (the same operation as
          ``grove_remap_workspace_session``).

        Renaming is the other half:

        The write half of ``grove_get_workspace``. Use it to give a workspace a
        name that says what the work turned out to be: a workspace created
        without a title carries a generated short id, and that id is what every
        fleet listing, dashboard and ticket comment renders until somebody
        replaces it. An agent working inside a workspace is the one caller that
        knows what to call it.

        ``title=None`` (the default) leaves the title alone; a non-empty string
        renames. ``description=None`` leaves the description alone; ``""``
        clears it. At least one argument must be given — an update naming
        nothing is refused rather than reported as a no-op success.

        The worktree path, the tmux session and the branch are derived from the
        title once, at create, and are NEVER re-derived: renaming changes the
        displayed name and nothing a client is already attached to. Refused for
        an ORPHANED workspace, whose worktree is gone.
        """
        return await self._client.update_workspace(
            workspace_id,
            title=title,
            description=description,
            worktree=worktree,
            base=base,
            session=session,
        )

    async def attach_ticket(self, workspace_id: str, ref: str) -> WorkspaceStateView:
        """Attach an issue or pull request to a workspace — the one-call verb
        for an agent that just opened a PR and wants to link it to the
        workspace that made it. ``ref`` is whatever you already have: a pasted
        URL (``.../owner/repo/pull/42`` or ``.../owner/repo/issues/42``), a
        bare ``#42``/``42``, or ``owner/repo#42``. You never need to know or
        guess which tracker (Gitea/GitHub/Linear) the repo uses — provider AND
        issue-vs-PR are both inferred from ``ref``, server-side. If a bare,
        unqualified id could belong to more than one enabled tracker, this
        raises asking you to qualify with a full URL or ``owner/repo#id``
        instead of guessing. Idempotent: attaching the same ticket again, or
        re-attaching to correct a wrong issue/PR kind, is a no-op / in-place
        fix, never a duplicate. While the workspace runs, Grove then mails its
        agent whenever a person changes the ticket; no watch is needed.
        Returns the workspace's updated state, including ``ticket_refs``
        (also visible via ``grove_get_workspace``).
        """
        return await self._client.attach_ticket_by_ref(workspace_id, ref)

    async def detach_ticket(self, workspace_id: str, ref: str) -> WorkspaceStateView:
        """Remove an issue/PR association from a workspace. ``ref`` accepts
        the same shapes as ``grove_attach_ticket`` (URL / ``#42`` /
        ``owner/repo#42``) and resolves the same way, so whatever reference
        you attached with also detaches it. Idempotent — detaching a ticket
        that was never attached is a no-op. Returns the workspace's updated
        state."""
        return await self._client.detach_ticket_by_ref(workspace_id, ref)

    async def attach_artifact(
        self, workspace_id: str, target: str, title: str | None = None
    ) -> WorkspaceStateView:
        """Attach a deliverable to a workspace so a person can open it from
        the dashboard: a plan or report file, a ``.drawio`` diagram, or a link
        to an external document. ``target`` is an ``http(s)`` URL or a file
        path; a relative path resolves against the workspace checkout. A file
        must exist and sit under the workspace checkout, the project root or
        an allowed host directory (``/tmp`` by default). Grove stores only the
        pointer, so keep editing the file and the dashboard shows the current
        content. ``title`` is an optional label. Idempotent: the same target
        again is a no-op, and a new title renames it. Returns the workspace's
        updated state, including ``artifact_refs``. To include a file or link
        in mail to a person's Inbox, attach it on the sending workspace here
        first and pass only the matching ``artifact_refs[].id`` in
        ``inbox.artifacts`` to ``grove_send_mailbox_message``.
        """
        return await self._client.attach_artifact(workspace_id, target, title)

    async def detach_artifact(self, workspace_id: str, ref: str) -> WorkspaceStateView:
        """Remove an artifact from a workspace. ``ref`` is the artifact's id
        or the same URL or path it was attached with. Idempotent. Returns the
        workspace's updated state."""
        return await self._client.detach_artifact(workspace_id, ref)

    async def set_workspace_phase(
        self,
        workspace_id: str,
        phase: str,
        note: str | None = None,
        *,
        blocked: bool = False,
        ticket: str | None = None,
    ) -> PhaseView:
        """Set or correct a workspace's task-phase claim from outside the
        agent — one of ``scope``, ``plan``, ``build``, ``verify``,
        ``deliver``, ``handoff``. ``handoff`` means the finished work has been
        transferred to the user in the form they asked for, with nothing left
        for the agent to do. The agent working inside the
        workspace normally reports its own phase by writing the file named
        in its ``GROVE_PHASE_FILE`` environment variable (the one channel
        that reaches it in every runtime, including a container, and keyed
        per agent so co-resident agents never overwrite each other); use
        this tool to set or fix the claim as an outside operator instead.
        ``note`` is an optional one-line detail, capped at 200 characters.
        ``ticket`` names one attached ticket to report against, e.g.
        ``"gitea:498"`` — omit it to target the workspace's own claim.
        ``blocked`` means you cannot finish this yourself; say why in
        ``note``."""
        return await self._client.set_phase(
            workspace_id, normalize_phase(phase), note, blocked=blocked, ticket=ticket
        )

    async def pause_workspace(self, workspace_id: str, force: bool = False) -> WorkspaceStateView:
        """Pause a workspace: remove its worktree and tmux session but keep
        the branch. Refuses a dirty worktree unless ``force`` is true —
        Grove never auto-commits, so uncommitted work would be lost."""
        return await self._client.pause(workspace_id, force=force)

    async def resume_workspace(self, workspace_id: str) -> WorkspaceStateView:
        """Resume a paused workspace: recreate the worktree from its branch
        and relaunch the tmux session and agent."""
        return await self._client.resume(workspace_id)

    async def respawn_workspace(self, workspace_id: str) -> WorkspaceStateView:
        """Recreate the tmux session of an offline workspace whose worktree
        still exists — the recovery verb for a vanished tmux session. Use
        resume for paused workspaces instead."""
        return await self._client.respawn(workspace_id)

    async def kill_workspace(self, workspace_id: str, delete_branch: bool) -> KillWorkspaceResult:
        """Destroy a workspace: tmux session and worktree are removed.
        ``delete_branch`` is required and explicit — true also deletes the
        local branch (never remote ones); false keeps it. The engine always
        preserves the branch for root-placement and user-attached branches
        regardless of this flag.
        """
        # No default on delete_branch by design: a destructive tool must
        # never guess. The daemon accepts null (provenance decides); the MCP
        # surface forces the caller to state intent.
        await self._client.kill(workspace_id, delete_branch=delete_branch)
        return KillWorkspaceResult(workspace_id=workspace_id, delete_branch_requested=delete_branch)

    # ─── steering ────────────────────────────────────────────────────────────

    async def send_workspace_message(self, workspace_id: str, text: str) -> SendMessageResult:
        """Send a natural-language steering message to the workspace's agent
        (typed into its tmux pane). Returns ``status="sent"`` on success or
        ``status="unavailable"`` when the connected Grove daemon does not
        support messaging yet — treat that as a missing capability, not an
        error. Any other failure raises with the reason in its message; a
        **timeout means delivery is UNKNOWN, not failed** — the daemon may
        still deliver it, so peek at the workspace before re-sending rather
        than blind-retrying a message the agent may already have."""
        try:
            await self._client.send_message(workspace_id, text)
        except ProtocolError as exc:
            # 404 is ambiguous: an envelope code like "workspace_not_found"
            # is a real caller error and must propagate; a bare framework
            # 404/405 (code "http_error") means the route itself is absent —
            # the daemon predates the message endpoint.
            if exc.code == "http_error" and exc.status in (404, 405):
                return SendMessageResult(
                    status="unavailable",
                    workspace_id=workspace_id,
                    detail=(
                        "this Grove daemon does not support workspace messaging; "
                        "upgrade the daemon to a version with POST /workspaces/{id}/message"
                    ),
                )
            raise
        return SendMessageResult(status="sent", workspace_id=workspace_id)


__all__ = ["GroveTools"]
