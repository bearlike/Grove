"""Server-Sent-Events fan-out for the activity stream.

One ``_SseHub`` bridges the **synchronous** ``ActivityService`` delta bus to the
**async** world of many concurrent ``GET /events`` connections. The service emits
``DashboardDelta`` from whichever thread did the work (a ``poll_once`` running in
an executor, or an HTTP handler on the loop); the hub marshals each one onto the
event loop with ``call_soon_threadsafe`` and fans it out to every connected
client's bounded queue.

Two invariants keep a slow browser from ever hurting the engine (CLAUDE.md's
"best-effort side effects isolate their failures"):

- **Per-connection queues are bounded and drop-oldest.** A client that can't keep
  up loses its stalest buffered event, never back-pressures the publisher.
- **A shared ring buffer holds the last N events** so a brief reconnect can replay
  from ``Last-Event-ID`` instead of re-downloading a full snapshot.

We deliberately format SSE frames by hand with a ``StreamingResponse`` rather than
add ``sse-starlette``: the dependency lockfile can't be regenerated in this
environment (the docs wheel is unreachable), and the framing is a few lines. The
hub owns no formatting — it traffics ``DashboardEvent`` objects; the route turns
them into wire frames.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections import deque
from collections.abc import Callable

from grove.core.activity import ActivityService, DashboardDelta, DashboardSnapshot
from grove.core.admission import Admission, AdmissionLimits, BoundedInbox, InboxClosed
from grove.core.contracts.activity import DashboardEvent, DashboardSnapshotView
from grove.daemon._audience import _PollAudience

# Per-connection queue depth. Generous — one event per workspace per tick is tiny;
# the bound only matters for a wedged client, where drop-oldest kicks in.
_QUEUE_SIZE = 256
# Shared replay window. Covers a reconnect gap of this many events before we fall
# back to a full snapshot.
_RING_SIZE = 512
# The same window bounded by payload, because a count alone is not a bound:
# one workspace row measured 2.67 MB (3,245 fleet sessions, 2026-10-29), and
# 512 of those is 1.4 GB of retained pydantic models for a replay nobody asks
# for. Matches the intake budget, so the ring can never outgrow what it feeds.
_RING_MAX_BYTES = 16 * 1024 * 1024


class _SseHub:
    """Fan-out + replay buffer for one ``ActivityService``'s delta stream."""

    def __init__(
        self,
        service: ActivityService,
        *,
        queue_size: int = _QUEUE_SIZE,
        ring_size: int = _RING_SIZE,
        audience: _PollAudience | None = None,
    ) -> None:
        self._service = service
        # Each live connection is one activity-poll consumer. Injected so the
        # daemon's always-on consumers (notification broker, status publisher)
        # share the same room; a hub built without one still counts, it just
        # gates nothing else.
        self._audience = audience if audience is not None else _PollAudience()
        self._queue_size = queue_size
        self._ring: deque[DashboardEvent] = deque(maxlen=ring_size)
        # Parallel to ``_ring``: the serialized size of each held event, so the
        # byte bound evicts without re-serializing anything.
        self._ring_sizes: deque[int] = deque(maxlen=ring_size)
        self._ring_bytes = 0
        self._queues: set[asyncio.Queue[DashboardEvent]] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._unsub: Callable[[], None] | None = None
        self._intake = BoundedInbox[DashboardEvent](
            AdmissionLimits(max_items=queue_size, max_bytes=16 * 1024 * 1024)
        )
        self._drain_task: asyncio.Task[None] | None = None
        self._overflowed = False
        self._merge: Callable[[DashboardSnapshotView], DashboardSnapshotView] | None = None

    # ─── lifecycle ─────────────────────────────────────────────────────────

    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        """Bind the loop and subscribe to the service. Call once, at lifespan-entry."""
        self._loop = loop
        self._intake.bind()
        self._drain_task = asyncio.create_task(self._drain(), name="grove-sse-delivery")
        self._unsub = self._service.subscribe(self._on_delta)

    def stop(self) -> None:
        """Unsubscribe and forget all state. Call at lifespan-exit."""
        if self._unsub is not None:
            self._unsub()
        self._unsub = None
        self._intake.close()
        if self._drain_task is not None:
            self._drain_task.cancel()
            self._drain_task = None
        self._loop = None
        for queue in list(self._queues):
            self.unregister(queue)
        self._clear_ring()

    # ─── the snapshot every client is handed ───────────────────────────────

    def set_merge(self, merge: Callable[[DashboardSnapshotView], DashboardSnapshotView]) -> None:
        """Pass every snapshot this hub hands out through ``merge`` first.

        A federation hub joins its nodes' rows here. Set once at wiring, by the
        daemon that holds both objects: the relay publishes into this hub, so
        neither can be built from the other.

        Args:
            merge: Returns the snapshot a client should see for a local one.
        """
        self._merge = merge

    def view(self, snapshot: DashboardSnapshot) -> DashboardSnapshotView:
        """The fleet a client is shown for ``snapshot``.

        The one seam ``GET /activity`` and every ``snapshot`` frame share, so
        the read and the stream cannot name different fleets.
        """
        view = DashboardSnapshotView.from_snapshot(snapshot)
        return view if self._merge is None else self._merge(view)

    def snapshot_event(self) -> DashboardEvent:
        """A fresh ``snapshot`` frame, stamped with the service's current cursor."""
        snapshot, cursor = self._service.snapshot_with_cursor()
        return self._frame(snapshot, cursor)

    def _frame(self, snapshot: DashboardSnapshot, cursor: int) -> DashboardEvent:
        return DashboardEvent(kind="snapshot", seq=cursor, snapshot=self.view(snapshot))

    # ─── per-connection registration ───────────────────────────────────────

    def register(self) -> asyncio.Queue[DashboardEvent]:
        queue: asyncio.Queue[DashboardEvent] = asyncio.Queue(maxsize=self._queue_size)
        self._queues.add(queue)
        self._audience.join()
        return queue

    def unregister(self, queue: asyncio.Queue[DashboardEvent]) -> None:
        # `discard` is idempotent but `leave()` is not, so the count only moves
        # when a queue was actually removed — otherwise a double-unregister on a
        # torn-down connection would evict a consumer that is still connected.
        if queue in self._queues:
            self._queues.discard(queue)
            self._audience.leave()

    # ─── replay ────────────────────────────────────────────────────────────

    def can_replay(self, last_event_id: int) -> bool:
        """True if the ring still holds the event right after ``last_event_id``.

        When the gap is wider than the buffer (or the buffer is empty), the caller
        should send a fresh full snapshot instead of a partial replay.
        """
        return bool(self._ring) and self._ring[0].seq <= last_event_id + 1 <= self._ring[-1].seq + 1

    def replay_since(self, last_event_id: int) -> list[DashboardEvent]:
        return [event for event in self._ring if event.seq > last_event_id]

    # ─── publish (loop thread) ─────────────────────────────────────────────

    def _on_delta(self, delta: DashboardDelta) -> None:
        """Subscriber callback — runs on whatever thread emitted the delta.

        Never touch the queues here: hop to the loop thread first so all queue
        mutation is single-threaded.
        """
        loop = self._loop
        if loop is None:
            return
        event = DashboardEvent.from_delta(delta)
        result = self._intake.offer(event, size_bytes=_event_size(event))
        if result in (Admission.FULL, Admission.TOO_LARGE):
            self._overflowed = True

    async def _drain(self) -> None:
        while True:
            try:
                delivery = await self._intake.take()
            except InboxClosed:
                return
            try:
                if self._overflowed:
                    self._overflowed = False
                    self._clear_ring()
                    self._publish(self.snapshot_event())
                else:
                    self._publish(delivery.value)
            finally:
                self._intake.complete(delivery)

    def publish(self, event: DashboardEvent) -> None:
        """Publish a daemon-owned small event on the loop."""
        self._publish(event)

    def resync(self, snapshot: DashboardSnapshot | None = None, cursor: int = 0) -> None:
        """Hand every client a fresh full snapshot, on the loop.

        For a change no row delta can carry — a project list that moved under a
        fleet whose rows did not, or a node's rows joining or leaving a hub's.
        Same repair as an overflow: the ring is cleared so a reconnect is
        answered with a snapshot, never a replay across the change.

        Args:
            snapshot: The fleet to send, or ``None`` to read the service's now.
            cursor: The sequence ``snapshot`` was read at; unused without one.
        """
        self._clear_ring()
        self._publish(self.snapshot_event() if snapshot is None else self._frame(snapshot, cursor))

    def _clear_ring(self) -> None:
        self._ring.clear()
        self._ring_sizes.clear()
        self._ring_bytes = 0

    def _remember(self, event: DashboardEvent) -> None:
        """Hold ``event`` for replay, within both the count and the byte bound.

        The two deques share one ``maxlen`` and are only ever appended and
        popped together, so an index into one names the same event in the other.
        """
        size = _event_size(event)
        if len(self._ring) == self._ring.maxlen:
            # ``deque.append`` would drop the head silently; account for it first.
            self._ring_bytes -= self._ring_sizes[0]
        self._ring.append(event)
        self._ring_sizes.append(size)
        self._ring_bytes += size
        while self._ring_bytes > _RING_MAX_BYTES and len(self._ring) > 1:
            self._ring.popleft()
            self._ring_bytes -= self._ring_sizes.popleft()

    def _publish(self, event: DashboardEvent) -> None:
        self._remember(event)
        for queue in list(self._queues):
            if queue.full():
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait(self.snapshot_event())
            else:
                _offer(queue, event)


def _event_size(event: DashboardEvent) -> int:
    """The event's wire size in bytes — the unit both the intake and the ring budget in."""
    return len(event.model_dump_json().encode())


def _offer(queue: asyncio.Queue[DashboardEvent], event: DashboardEvent) -> None:
    """Enqueue, dropping the oldest buffered event if the consumer is full.

    A wedged browser must never back-pressure the publisher, so we evict rather
    than block. The suppressions guard the unavoidable races between ``full()``
    and the put — losing the evict is fine, the next event tries again.
    """
    if queue.full():
        with contextlib.suppress(asyncio.QueueEmpty):
            queue.get_nowait()
    with contextlib.suppress(asyncio.QueueFull):
        queue.put_nowait(event)
