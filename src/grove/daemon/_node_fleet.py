"""A hub's live copy of its nodes' dashboard rows.

The dashboard reads one fleet: ``GET /activity`` and the ``/events`` stream.
Both are local to a daemon, so a hub that forwards every verb on a node's
workspace still listed none of them. ``NodeFleet`` closes that gap from the hub
side alone. It follows each reachable node's own ``/events`` over the forward
prefix, keeps that node's latest snapshot, and republishes each delta into the
hub's stream under the hub's own sequence, so a browser holds one stream, one
cursor and one replay ring whatever the number of hosts.

A node stays unaware of it. The hub adds the host column: every group and row
it relays names its node, and nothing on the node changes.

**The copy is kept exact with one rule, not a reducer per event kind.** A row
the copy already holds is replaced by id. Anything else (a lifecycle change, a
row it has never seen) rereads that node's ``/activity``, which is the only
place a row's group is decided. Measured 2026-11-26 on a host with 18
workspaces: that read is 78 KB in 4.6 ms, and lifecycle changes are rare.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import suppress

import httpx
from loguru import logger
from pydantic import ValidationError

from grove.core.contracts.activity import DashboardEvent, DashboardSnapshotView
from grove.core.federation import Hub, NodeClient, NodeRecord
from grove.daemon._sse import _SseHub

_EVENTS_PATH = "/events"
_ACTIVITY_PATH = "/activity"
# The kinds a hub's clients act on for a node's workspace. A node's own
# `heartbeat` says nothing about the hub's stream, and its `catalog_changed`
# is about that host's session catalog, which no hub read spans.
_RELAYED_KINDS = frozenset({"session_activity", "workspace_changed", "workspace_source_changed"})
# One frame's ceiling, matching the stream's own intake budget. A row has
# measured 2.67 MB (3,245 fleet sessions, 2026-10-29), so a count is no bound.
_MAX_FRAME_BYTES = 16 * 1024 * 1024
_RECONNECT_FLOOR_SECONDS = 1.0


class NodeFleet:
    """Follow every reachable node's event stream and join its rows to the hub's.

    Args:
        hub: Which nodes exist and are in sight; told which workspaces a node
            was just seen to own.
        nodes: The signed calls to a node.
        name: The hub's own listed name, stamped on the joined snapshot.
        stream: The hub's own event stream, which relayed deltas are published
            into and which is resynced when a node's rows join or leave.
        next_seq: Mints the hub's next event sequence.
        reconnect_ceiling_seconds: Longest wait between attempts to reopen a
            node's stream; the backoff starts at one second and doubles.
    """

    def __init__(
        self,
        hub: Hub,
        nodes: NodeClient,
        *,
        name: str,
        stream: _SseHub,
        next_seq: Callable[[], int],
        reconnect_ceiling_seconds: float,
    ) -> None:
        self._hub = hub
        self._nodes = nodes
        self._name = name
        self._stream = stream
        self._next_seq = next_seq
        self._ceiling = reconnect_ceiling_seconds
        # Both keyed by node id and touched only on the event loop.
        self._held: dict[str, DashboardSnapshotView] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}

    def watch(self, node: NodeRecord) -> None:
        """Follow ``node`` until it goes out of sight; idempotent, so every beat may call it."""
        running = self._tasks.get(node.node_id)
        if running is None or running.done():
            self._tasks[node.node_id] = asyncio.create_task(
                self._follow(node.node_id), name=f"grove-node-fleet-{node.name}"
            )

    def merged(self, local: DashboardSnapshotView) -> DashboardSnapshotView:
        """The hub's own snapshot joined with every followed node's rows."""
        return local.spanning(self._name, [self._held[key] for key in sorted(self._held)])

    async def forget(self, node_id: str) -> None:
        """Stop following a node the hub no longer admits, and unlist its rows."""
        task = self._tasks.pop(node_id, None)
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if self._held.pop(node_id, None) is not None:
            self._stream.resync()

    async def close(self) -> None:
        """Stop following every node; their rows are not announced as gone."""
        tasks = list(self._tasks.values())
        self._tasks.clear()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _follow(self, node_id: str) -> None:
        """Hold ``node_id``'s stream open, reconnecting while the hub can see the node."""
        delay = _RECONNECT_FLOOR_SECONDS
        while (node := await asyncio.to_thread(self._hub.reachable, node_id)) is not None:
            try:
                async with self._nodes.events(node, _EVENTS_PATH) as frames:
                    async for data in frames:
                        delay = _RECONNECT_FLOOR_SECONDS
                        await self._absorb(node, data)
            except (httpx.HTTPError, OSError) as exc:
                logger.info("federation: node {} event stream dropped: {}", node.name, exc)
            await asyncio.sleep(min(delay, self._ceiling))
            delay = min(delay * 2, self._ceiling)
        # Out of sight is a state on the hub, never an action on the node: its
        # workspaces keep running, and they are listed again on its next beat.
        if self._held.pop(node_id, None) is not None:
            self._stream.resync()

    async def _absorb(self, node: NodeRecord, data: str) -> None:
        """Fold one of ``node``'s frames into the copy and pass it to the hub's clients."""
        if len(data) > _MAX_FRAME_BYTES:
            logger.warning(
                "federation: node {} sent a {} byte frame; rereading", node.name, len(data)
            )
            await self._reread(node)
            return
        try:
            event = await asyncio.to_thread(DashboardEvent.model_validate_json, data)
        except ValidationError as exc:
            logger.warning("federation: node {} sent an unreadable frame: {}", node.name, exc)
            return
        if event.kind == "snapshot" and event.snapshot is not None:
            self._adopt(node, event.snapshot)
            self._stream.resync()
        elif event.kind in _RELAYED_KINDS:
            await self._relay(node, event)

    async def _relay(self, node: NodeRecord, event: DashboardEvent) -> None:
        """Republish one delta under the hub's sequence, its row naming ``node``."""
        row = event.workspace and event.workspace.model_copy(update={"node": node.name})
        held = self._held.get(node.node_id)
        updated = held.with_row(row) if held is not None and row is not None else None
        if updated is not None:
            self._held[node.node_id] = updated
        elif row is not None or event.kind == "workspace_changed":
            await self._reread(node)
        self._stream.publish(event.model_copy(update={"seq": self._next_seq(), "workspace": row}))

    async def _reread(self, node: NodeRecord) -> None:
        """Replace ``node``'s copy with its current fleet; a failed read keeps the old one."""
        body = await self._nodes.read(node, _ACTIVITY_PATH)
        with suppress(ValidationError):
            self._adopt(node, DashboardSnapshotView.model_validate(body))

    def _adopt(self, node: NodeRecord, snapshot: DashboardSnapshotView) -> None:
        """Hold ``snapshot`` as ``node``'s rows and tell the hub which workspaces it owns."""
        groups = [group.on_node(node.name) for group in snapshot.projects]
        self._held[node.node_id] = snapshot.model_copy(update={"projects": groups})
        self._hub.claim(node.node_id, (w.state.id for g in groups for w in g.workspaces))


__all__ = ["NodeFleet"]
