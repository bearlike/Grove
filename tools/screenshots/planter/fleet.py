"""Build the canonical demo fleet on disk from the declared world.

The primary repo is the one the TUI opens on; its top (most recent) workspace is
a live session mid-task, so the peek rail, the steer modal and the sessions
browser all render against real content. The secondary repo gives the project
switcher and the dashboard a second repo to show. Both carry a Codex workspace,
so the Codex vendor mark is visible in the flat sidebar list. One workspace is
taken OFFLINE by killing its tmux session, so the status palette is visible at a
glance.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from PIL import Image, ImageDraw
from tools.screenshots.fixture import DEMO_PATH, DemoInboxFile, DemoWorkspace, DemoWorld

from grove.core import tmux as tmux_mod
from grove.core.attachments import AttachmentStore
from grove.core.auth import LOCAL_SUBJECT
from grove.core.config import GroveConfig
from grove.core.contracts.branch_plan import NewNamedBranch
from grove.core.contracts.diagrams import DiagramOpenRequest
from grove.core.contracts.inbox import InboxModifyRequest
from grove.core.contracts.mailboxes import (
    HumanMailboxAddress,
    InboxPayload,
    MailboxAddress,
    MailboxFile,
    MailboxSendRequest,
)
from grove.core.contracts.requests import CreateWorkspaceRequest
from grove.core.contracts.tickets import TicketRef
from grove.core.mailbox_store import MailboxStore
from grove.core.manager import WorkspaceManager
from grove.core.phase import PhaseFile
from grove.core.store import JsonWorkspaceStore
from grove.core.workspace import WorkspaceState

from .claude import ClaudeTranscriptPlanter
from .codex import CodexRolloutPlanter
from .config import DemoConfig
from .history import HistoryPlanter
from .repo import GitTree
from .tmux import DemoTmux
from .usage import UsageCacheWarmer

DIAGRAM_DIR = "arch-diagram"
"""The attachments subdirectory a seeded diagram is seated in, mirroring the
path the mockup skill tells an agent to draw under."""


@dataclass(slots=True)
class Fleet:
    """The seeded demo fleet handed back to a capture tool."""

    primary: WorkspaceManager
    secondary: WorkspaceManager
    store: JsonWorkspaceStore

    def managers(self) -> tuple[WorkspaceManager, WorkspaceManager]:
        return self.primary, self.secondary

    def teardown(self) -> None:
        DemoTmux.teardown(*self.managers())


class FleetPlanter:
    """Turns a `DemoWorld` into real repos, worktrees, sessions and transcripts.

    Collaborators are injected rather than resolved here: a caller supplies the
    store (the TUI capture seeds into a non-default path) and, through it, the
    config every manager is built from.
    """

    SETTLE_SECONDS = 3
    """Long enough for the stub agents to start, print, and reach `sleep`, so
    `capture-pane` returns the printed content rather than an empty pane."""

    def __init__(
        self, world: DemoWorld, *, store: JsonWorkspaceStore, daemon_url: str = ""
    ) -> None:
        self._world = world
        self._store = store
        self._config = DemoConfig(world, daemon_url=daemon_url)
        self._cfg: GroveConfig = self._config.resolve()
        self._claude = ClaudeTranscriptPlanter.from_env(tempo=world.tempo)
        self._codex = CodexRolloutPlanter.from_env(tempo=world.tempo)

    def manager(self, repo: Path) -> WorkspaceManager:
        """A real-tmux manager bound to ``repo``, sharing the store with peers."""
        return WorkspaceManager(repo_root=repo, cfg=self._cfg, store=self._store)

    def plant(self, work: Path) -> Fleet:
        repos = {name: GitTree.init_repo(work, name).path for name in self._world.repos.names}
        managers = {name: self.manager(path) for name, path in repos.items()}

        created = [
            (self._create(managers[entry.repo], entry), entry) for entry in self._world.workspaces
        ]
        self._describe(created)

        # Backdated, non-workspace history for the usage page. Planted BEFORE
        # the live sessions, and the order is load-bearing: `CodexQuotaProvider`
        # reads the newest rollout files by mtime, so whichever rollout is
        # written last is the one the subscription card reports from — and only
        # a live session's windows have a reset in the future. Planted the other
        # way round, the card reads `stale`.
        history = HistoryPlanter(
            corpus=self._world.history,
            tempo=self._world.tempo,
            claude=self._claude,
            codex=self._codex,
        )
        history.plant(work)

        self._git_shape(created)
        self._transcripts(created, history)
        self._phases(created)
        self._diagrams(created, managers)
        self._inbox(created, managers)

        self._config.publish()
        UsageCacheWarmer(cfg=self._cfg, store=self._store).warm()
        time.sleep(self.SETTLE_SECONDS)
        self._take_offline(created)

        return Fleet(
            primary=managers[self._world.repos.primary],
            secondary=managers[self._world.repos.secondary],
            store=self._store,
        )

    def _create(self, manager: WorkspaceManager, entry: DemoWorkspace) -> WorkspaceState:
        return manager.create(
            CreateWorkspaceRequest(
                agent_name=entry.agent,
                title=entry.title,
                branch_plan=NewNamedBranch(name=entry.branch),
            )
        )

    def _describe(self, created: list[tuple[WorkspaceState, DemoWorkspace]]) -> None:
        """Give every workspace its description and attached tickets.

        Ticket refs land pre-enriched (title/url/status/assignee) rather than
        through `attach_ticket` (which stores the bare selector only) — the
        daemon's own on-demand fetch is what fills those fields for real, and
        there is no ticket provider configured here to fetch from.
        """
        for state, entry in created:
            self._store.save(
                replace(
                    state,
                    description=entry.description,
                    ticket_refs=[TicketRef(**ticket.model_dump()) for ticket in entry.tickets],
                )
            )

    @staticmethod
    def _git_shape(created: list[tuple[WorkspaceState, DemoWorkspace]]) -> None:
        for state, entry in created:
            tree = GitTree(path=Path(state.worktree_path))
            if entry.working:
                tree.leave_dirty()
            if entry.ahead:
                tree.commit_ahead(entry.title)

    def _transcripts(
        self, created: list[tuple[WorkspaceState, DemoWorkspace]], history: HistoryPlanter
    ) -> None:
        """Plant every Claude and Codex session's recorded turns.

        Codex mints no session id of its own (see
        ``src/grove/core/agents/codex.py``), so Grove finds it purely through
        discovery — the rollout's birth just has to postdate `created_at`, which
        a fresh `datetime.now()` plus a small safety margin guarantees.

        A turn's declared ``burst`` is filled from the history corpus here, by
        the same planter that draws the backfill, so a live session's call mix
        matches the year of history behind it.
        """
        for state, entry in created:
            if entry.transcript is None:
                continue
            if state.agent_kind == "claude_code" and state.agent_session_id:
                self._claude.plant(
                    cwd=Path(state.worktree_path),
                    session_id=state.agent_session_id,
                    transcript=history.burst(entry.transcript, seed=state.agent_session_id),
                    model=self._world.models["claude_code"],
                    base=self._world.base_time,
                )
            elif state.agent_kind == "codex":
                self._codex.plant(
                    cwd=Path(state.worktree_path),
                    session_id=str(uuid.uuid4()),
                    branch=state.branch,
                    transcript=entry.transcript,
                    model=self._world.models["codex"],
                    base=datetime.now(tz=UTC) + timedelta(seconds=2),
                )

    @staticmethod
    def _phases(created: list[tuple[WorkspaceState, DemoWorkspace]]) -> None:
        """Write each workspace's task-phase claim, plus any per-ticket claims.

        Stands in for the agent that would otherwise write this file itself (see
        `grove.core.phase` and the `working-in-grove` skill). The
        workspace-level claim is written first — a per-ticket write leaves the
        held workspace phase alone, so order here only matters for readability.
        """
        for state, entry in created:
            worktree = Path(state.worktree_path)
            key = PhaseFile.key_for(state.id)
            PhaseFile.write(worktree, key, entry.phase.phase, entry.phase.note)
            for claim in entry.phase.tickets:
                PhaseFile.write(worktree, key, claim.phase, claim.note, ticket=claim.ticket)

    def _diagrams(
        self,
        created: list[tuple[WorkspaceState, DemoWorkspace]],
        managers: dict[str, WorkspaceManager],
    ) -> None:
        """Seat each declared diagram and open it through the engine.

        The file goes where the `mocking-up-in-grove` skill draws one, under
        the untracked attachments directory, so the Diagram tab shows the path
        a real mockup carries. Opening through `open_diagram` rather than
        writing the descriptor by hand is what makes the tab live: the daemon
        serves the same session id and revision a browser would autosave
        against, so the capture exercises the real collaboration loop.
        """
        for state, entry in created:
            if entry.diagram is None:
                continue
            source = DEMO_PATH.with_name(entry.diagram)
            relative = f"{AttachmentStore.RELDIR}/{DIAGRAM_DIR}/{source.name}"
            target = Path(state.worktree_path) / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.read_bytes())
            managers[entry.repo].open_diagram(state.id, DiagramOpenRequest(path=relative))
            # `open_diagram` bumps `updated_at`, and `list()` sorts newest-first
            # within a status tier, so the diagram workspace floated above the
            # fixture's declared newest entry and became the TUI's default
            # selection — every TUI shot changed subject. Pin the timestamp
            # back to creation so declaration order stays the fleet order.
            opened = self._store.get(state.id)
            self._store.save(replace(opened, updated_at=state.updated_at))

    def _inbox(
        self,
        created: list[tuple[WorkspaceState, DemoWorkspace]],
        managers: dict[str, WorkspaceManager],
    ) -> None:
        """Plant personal mail conversations and their workspace artifacts.

        Artifacts are written under ``.grove/attachments/inbox/`` so git's
        common ``info/exclude`` ignores them (keeping ``dirty_files`` and
        worktree teardown unaffected), and ``updated_at`` is pinned back to the
        workspace's creation timestamp after ``attach_artifact`` for the same
        reason ``_diagrams`` pins it.
        """
        if not self._world.inbox:
            return
        by_title = {entry.title: (state, managers[entry.repo]) for state, entry in created}
        owner = HumanMailboxAddress.of("", LOCAL_SUBJECT)
        mail_store = MailboxStore()
        now = datetime.now(tz=UTC)

        for thread in self._world.inbox:
            state, manager = by_title[thread.workspace]
            held_updated_at = self._store.get(state.id).updated_at
            ws_addr = MailboxAddress(workspace_id=state.id, agent="")
            parent_id: str | None = None
            thread_id: str | None = None
            last_read_id: str | None = None
            any_unread = False

            for index, letter in enumerate(thread.messages):
                msg_id = (
                    f"mbx_{uuid.uuid5(uuid.NAMESPACE_DNS, f'{thread.workspace}:{thread.subject}:{index}').hex}"
                )
                files = [self._inbox_file(state, manager, spec) for spec in letter.files]
                labels = list(thread.labels) if index == 0 and thread.labels else []
                payload = (
                    InboxPayload(
                        labels=labels,
                        questions=list(letter.questions),
                        artifacts=[file.id for file in files],
                    )
                    if (labels or letter.questions or files)
                    else None
                )
                request = MailboxSendRequest(
                    sender=ws_addr if letter.direction == "in" else owner,
                    recipient=owner if letter.direction == "in" else ws_addr,
                    subject=thread.subject,
                    body=letter.body,
                    in_reply_to=parent_id,
                    inbox=payload,
                )
                thread_id = mail_store.add(
                    msg_id,
                    request,
                    files=files,
                    workspace_title=state.title,
                    at=now - timedelta(minutes=letter.minutes_ago),
                )
                if letter.read:
                    if not any_unread:
                        last_read_id = msg_id
                else:
                    any_unread = True
                parent_id = msg_id

            assert thread_id is not None
            read_flag = True if (not any_unread or last_read_id is not None) else None
            read_through = last_read_id if any_unread and last_read_id is not None else None
            if read_flag is not None or thread.pinned:
                mail_store.modify(
                    owner.user_id,
                    InboxModifyRequest(
                        thread_ids=[thread_id],
                        read=read_flag,
                        read_through=read_through,
                        pinned=True if thread.pinned else None,
                    ),
                )
            self._store.save(replace(self._store.get(state.id), updated_at=held_updated_at))

    @staticmethod
    def _inbox_file(
        state: WorkspaceState, manager: WorkspaceManager, spec: DemoInboxFile
    ) -> MailboxFile:
        relative = f"{AttachmentStore.RELDIR}/inbox/{spec.name}"
        target = Path(state.worktree_path) / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if spec.chart:
            FleetPlanter._write_latency_chart(target)
        else:
            target.write_text(spec.content or "", encoding="utf-8")
        updated = manager.attach_artifact(state.id, relative, title=spec.title)
        ref = next(r for r in updated.artifact_refs if Path(r.target).name == spec.name)
        return MailboxFile(id=ref.id, name=spec.name, source="artifact")

    @staticmethod
    def _write_latency_chart(target: Path) -> None:
        """Render a clean grouped latency comparison plot for Inbox card previews."""
        width, height = 560, 320
        image = Image.new("RGB", (width, height), (248, 250, 252))
        draw = ImageDraw.Draw(image)
        # Subtle gridlines and baseline
        left, right, top, bottom = 52, width - 28, 44, height - 48
        for step in range(5):
            y = top + round((bottom - top) * step / 4)
            draw.line([(left, y), (right, y)], fill=(226, 232, 240), width=1)
        # Header legend swatches: baseline slate vs request-scope blue
        draw.rounded_rectangle([(left, 14), (left + 14, 26)], radius=3, fill=(148, 163, 184))
        draw.text((left + 20, 14), "main (cookie-jar)", fill=(71, 85, 105))
        draw.rounded_rectangle([(left + 160, 14), (left + 174, 26)], radius=3, fill=(37, 99, 235))
        draw.text((left + 180, 14), "PR #478 (request-scope)", fill=(30, 64, 175))
        # Grouped p50 / p95 / p99 bars (max 16 ms scale)
        series = [("p50", 3.1, 2.2), ("p95", 8.4, 5.7), ("p99", 14.2, 9.8)]
        span = (right - left) // len(series)
        scale = (bottom - top) / 16.0
        for idx, (label, before, after) in enumerate(series):
            cx = left + idx * span + span // 2
            b_top = bottom - round(before * scale)
            a_top = bottom - round(after * scale)
            draw.rounded_rectangle([(cx - 38, b_top), (cx - 4, bottom)], radius=4, fill=(148, 163, 184))
            draw.rounded_rectangle([(cx + 4, a_top), (cx + 38, bottom)], radius=4, fill=(37, 99, 235))
            draw.text((cx - 34, b_top - 15), f"{before:.1f}ms", fill=(100, 116, 139))
            draw.text((cx + 6, a_top - 15), f"{after:.1f}ms", fill=(29, 78, 216))
            draw.text((cx - 10, bottom + 12), label, fill=(51, 65, 85))
        draw.line([(left, bottom), (right, bottom)], fill=(148, 163, 184), width=2)
        image.save(target, format="PNG")

    @staticmethod
    def _take_offline(created: list[tuple[WorkspaceState, DemoWorkspace]]) -> None:
        """Kill the marked session out from under the reconciler, so the list
        shows an offline row and the respawn key."""
        for state, entry in created:
            if entry.offline:
                tmux_mod.kill_session(state.tmux_session)
