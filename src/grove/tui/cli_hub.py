"""A node's workspace, reached from the hub's command line.

Every workspace verb in this CLI runs the engine in process, against this
host's own store. A workspace that lives on a federation node is in no store
here, and only the hub daemon knows which node owns it. ``NodeWorkspaces`` is
the engine's verbs spoken to that daemon, which forwards each one to the owner.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from grove.client import GroveClient, GroveClientError
from grove.core.config import FederationConfig, load_config
from grove.core.contracts.activity import DashboardSnapshotView, SessionActivityView
from grove.core.contracts.diagrams import (
    DiagramDocumentView,
    DiagramOpenRequest,
    DiagramPreviewView,
    DiagramStopRequest,
    DiagramUpdateRequest,
)
from grove.core.contracts.phase import PhaseView
from grove.core.contracts.requests import CreateWorkspaceRequest
from grove.core.contracts.sessions import SessionControlsView, SessionTurnView, TodoListView
from grove.core.contracts.views import WorkspacePeekView, WorkspaceStateView
from grove.core.errors import GroveError, WorkspaceNotFound
from grove.core.workspace import WorkspaceRef, WorkspaceState
from grove.tui.cli_node import daemon_request

type Workspace = WorkspaceState | WorkspaceStateView
"""A workspace as a verb reports it: this host's record, or a node's wire view."""


@dataclass(frozen=True, slots=True)
class NodeWorkspaces:
    """The workspace verbs for one federation node, sent through this hub's daemon.

    Method names and arguments mirror ``WorkspaceManager``, so a command body
    runs the same lines whichever one it was handed. Each returns the daemon's
    wire view where the engine returns its own record.

    Attributes:
        node: The owning node's listed name, used in every refusal.
    """

    node: str

    # ─── finding and placing ────────────────────────────────────────────────

    @staticmethod
    def federation() -> FederationConfig:
        """This host's federation block, read from the user config its daemon reads."""
        return load_config(repo_root=None).federation

    @classmethod
    def places(cls, node: str | None) -> bool:
        """Whether the hub daemon, not this process, must run a create.

        The CLI's copy of the hub proxy's own rule: a hub keeps a create only
        when it runs workspaces and the create names it or names no node.

        Args:
            node: The node the create names, or ``None``.

        Returns:
            ``True`` when the create goes to the daemon to be placed.

        Raises:
            GroveError: ``node`` is named and this host is not a hub.
        """
        federation = cls.federation()
        if federation.status != "hub":
            if node is not None:
                raise GroveError(
                    f"--node needs a federation hub; federation here is {federation.status}"
                )
            return False
        here = federation.node
        return not (here.runs_workspaces and node in (None, here.listed_name))

    @staticmethod
    def create(request: CreateWorkspaceRequest) -> WorkspaceStateView:
        """Have the hub daemon place a create on a node and run it there.

        Args:
            request: The create, carrying the repository it is for.

        Returns:
            The new workspace as the node reports it.

        Raises:
            GroveError: The hub refused the placement, or the node the create.
        """
        try:
            return daemon_request(lambda client: client.create_workspace(request))
        except GroveClientError as exc:
            raise GroveError(str(exc)) from exc

    @classmethod
    def find(cls, ref: str) -> tuple[NodeWorkspaces, WorkspaceStateView]:
        """The node workspace ``ref`` names, among every node this hub can see.

        Args:
            ref: A full workspace id or an id prefix.

        Returns:
            The verbs bound to the owning node, and the workspace as it lists it.

        Raises:
            WorkspaceNotFound: This host is not a hub, or no node lists a match.
            GroveError: Several node workspaces match, or the daemon could not
                be asked.
        """
        if cls.federation().status != "hub":
            raise WorkspaceNotFound(f"no workspace matches {ref!r}")
        try:
            fleet = cls._fleet()
        except GroveError as exc:
            raise GroveError(f"no workspace matches {ref!r} on this host, and {exc}") from exc
        owners = {
            row.state.id: (row.node, row.state)
            for group in fleet.projects
            for row in group.workspaces
            if row.node is not None
        }
        state = WorkspaceRef.resolve([view for _, view in owners.values()], ref)
        return cls(owners[state.id][0]), state

    @classmethod
    def joined(cls, local: DashboardSnapshotView) -> DashboardSnapshotView:
        """``local`` with every reachable node's projects appended, on a hub.

        Args:
            local: This host's own fleet.

        Returns:
            The union a hub's dashboard shows, or ``local`` unchanged off a hub.

        Raises:
            GroveError: This host is a hub and its daemon could not be asked.
        """
        if cls.federation().status != "hub":
            return local
        groups = [group for group in cls._fleet().projects if group.node is not None]
        rows = [row for group in groups for row in group.workspaces]
        return local.model_copy(
            update={
                "projects": [*local.projects, *groups],
                "total_workspaces": local.total_workspaces + len(rows),
                "needs_attention": local.needs_attention + sum(row.needs_attention for row in rows),
            }
        )

    @staticmethod
    def _fleet() -> DashboardSnapshotView:
        """The hub's own fleet read, node rows included."""
        try:
            return daemon_request(lambda client: client.get_activity())
        except GroveClientError as exc:
            raise GroveError(f"the hub daemon could not list its nodes: {exc}") from exc

    def _ask[T](self, operation: Callable[[GroveClient], Awaitable[T]]) -> T:
        """Run one verb on the node, with a refusal that names it.

        Raises:
            GroveError: The hub or the node refused, or neither answered.
        """
        try:
            return daemon_request(operation)
        except GroveClientError as exc:
            raise GroveError(f"node {self.node}: {exc}") from exc

    # ─── steer and lifecycle ────────────────────────────────────────────────

    def send_message(self, workspace_id: str, text: str) -> None:
        """Send a follow-up message to the workspace's agent."""
        self._ask(lambda client: client.send_message(workspace_id, text))

    def pause(self, workspace_id: str, *, force: bool = False) -> WorkspaceStateView:
        """Pause the workspace; ``force`` discards uncommitted changes."""
        return self._ask(lambda client: client.pause(workspace_id, force=force))

    def resume(self, workspace_id: str) -> WorkspaceStateView:
        """Resume a paused workspace."""
        return self._ask(lambda client: client.resume(workspace_id))

    def respawn(self, workspace_id: str) -> WorkspaceStateView:
        """Restart the workspace's vanished agent session."""
        return self._ask(lambda client: client.respawn(workspace_id))

    def fork(self, workspace_id: str, *, agent_name: str | None = None) -> WorkspaceStateView:
        """Fork the conversation into a new workspace on the same node.

        Args:
            workspace_id: The workspace to fork.
            agent_name: The agent the copy runs; ``None`` keeps the source's own.

        Returns:
            The new workspace.
        """
        return self._ask(lambda client: client.fork(workspace_id, agent_name=agent_name))

    def kill(self, workspace_id: str, *, delete_branch: bool | None = None) -> None:
        """Kill the workspace; ``delete_branch=None`` follows the branch's provenance."""
        self._ask(lambda client: client.kill(workspace_id, delete_branch=delete_branch))

    def update(
        self,
        workspace_id: str,
        *,
        title: str | None = None,
        description: str | None = None,
        worktree: str | None = None,
        base: str | None = None,
        session: str | None = None,
    ) -> WorkspaceStateView:
        """Edit what the node records about the workspace; ``None`` leaves a field alone.

        ``worktree`` is a path on the node, never on this host.
        """
        return self._ask(
            lambda client: client.update_workspace(
                workspace_id,
                title=title,
                description=description,
                worktree=worktree,
                base=base,
                session=session,
            )
        )

    def remap_session(self, workspace_id: str, session_ref: str) -> WorkspaceStateView:
        """Pin an agent session, by id or prefix, as the workspace's primary."""
        return self._ask(lambda client: client.remap_session(workspace_id, session_ref))

    # ─── reads ──────────────────────────────────────────────────────────────

    def peek(self, workspace_id: str) -> WorkspacePeekView:
        """The workspace's git counts, recent commits and agent pane."""
        return self._ask(lambda client: client.peek(workspace_id))

    def latest_todo(self, workspace_id: str) -> TodoListView:
        """The agent's current todo list; empty when it has written none."""
        return self._ask(lambda client: client.get_todo(workspace_id))

    def session_tail(
        self, workspace_id: str, *, last: int
    ) -> tuple[SessionActivityView | None, tuple[SessionTurnView, ...]]:
        """The primary agent session and its most recent turns.

        Args:
            workspace_id: The workspace to read.
            last: How many turns to keep from the tail.

        Returns:
            The session with its live state, then its turns oldest first.
            ``(None, ())`` when the workspace has no agent session.
        """
        row = self._ask(lambda client: client.workspace_activity(workspace_id))
        if not row.sessions:
            return None, ()
        primary = row.sessions[0]
        detail = self._ask(
            lambda client: client.workspace_session_turns(
                workspace_id, primary.session.session_id, last=last
            )
        )
        return primary, tuple(detail.turns)

    # ─── phase, tickets, artifacts ──────────────────────────────────────────

    def phase(self, workspace_id: str) -> PhaseView | None:
        """The agent's task phase claim, or ``None`` when it has reported none."""
        return self._ask(lambda client: client.get_phase(workspace_id))

    def set_phase(
        self,
        workspace_id: str,
        phase: str,
        note: str | None = None,
        *,
        blocked: bool = False,
        ticket: str | None = None,
    ) -> PhaseView:
        """Record a phase claim for the workspace, or for one attached ``ticket``."""
        return self._ask(
            lambda client: client.set_phase(
                workspace_id, phase, note, blocked=blocked, ticket=ticket
            )
        )

    def attach_link(self, workspace_id: str, link: str) -> WorkspaceStateView:
        """Attach an issue or pull request; the node's own trackers resolve ``link``."""
        return self._ask(lambda client: client.attach_ticket_by_ref(workspace_id, link))

    def detach_link(self, workspace_id: str, link: str) -> WorkspaceStateView:
        """Detach an issue or pull request by the reference it was attached with."""
        return self._ask(lambda client: client.detach_ticket_by_ref(workspace_id, link))

    def attach_artifact(
        self, workspace_id: str, target: str, title: str | None = None
    ) -> WorkspaceStateView:
        """Attach a link, or a file path on the node, as an artifact."""
        return self._ask(lambda client: client.attach_artifact(workspace_id, target, title))

    def detach_artifact(self, workspace_id: str, ref: str) -> WorkspaceStateView:
        """Detach an artifact by its id or its original target."""
        return self._ask(lambda client: client.detach_artifact(workspace_id, ref))

    # ─── session controls ───────────────────────────────────────────────────

    def session_controls(self, workspace_id: str) -> SessionControlsView:
        """What the session can be sent: commands, skills and its model catalog."""
        return self._ask(lambda client: client.session_controls(workspace_id))

    def invoke_control(self, workspace_id: str, name: str) -> None:
        """Trigger one named control in the running session."""
        self._ask(lambda client: client.invoke_control(workspace_id, name))

    def switch_model(self, workspace_id: str, model: str) -> None:
        """Switch the running session's model; the id is forwarded verbatim."""
        self._ask(lambda client: client.switch_model(workspace_id, model))

    # ─── diagrams ───────────────────────────────────────────────────────────

    def open_diagram(self, workspace_id: str, request: DiagramOpenRequest) -> DiagramDocumentView:
        """Open one of the workspace's ``.drawio`` files for managed editing."""
        return self._ask(lambda client: client.open_diagram(workspace_id, request))

    def read_diagram(self, workspace_id: str) -> DiagramDocumentView:
        """The diagram's current XML, session and revision."""
        return self._ask(lambda client: client.read_diagram(workspace_id))

    def read_diagram_preview(self, workspace_id: str) -> DiagramPreviewView:
        """The diagram's current first page preview; its path is on the node."""
        return self._ask(lambda client: client.read_diagram_preview(workspace_id))

    def update_diagram(
        self, workspace_id: str, request: DiagramUpdateRequest
    ) -> DiagramDocumentView:
        """Save XML against the revision ``request`` names."""
        return self._ask(lambda client: client.update_diagram(workspace_id, request))

    def stop_diagram(self, workspace_id: str, request: DiagramStopRequest) -> DiagramDocumentView:
        """Stop collaboration and return the retained document."""
        return self._ask(lambda client: client.stop_diagram(workspace_id, request))


__all__ = ["NodeWorkspaces", "Workspace"]
