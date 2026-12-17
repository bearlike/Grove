"""A hub's fleet spans its nodes: named requests, creates the hub keeps, relayed rows.

Two halves. The proxy half runs two stub apps in one process, as
``test_federation`` does, because the contract is the routing and not any one
verb. The relay half feeds :class:`NodeFleet` a node's event stream through a
mock transport: httpx's ASGI transport buffers a body that never ends, so a
real app cannot stand in for a stream here.
"""

from __future__ import annotations

import asyncio
import dataclasses
import itertools
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi import Depends, FastAPI, Request

from grove.core.activity import DashboardSnapshot
from grove.core.auth import SessionStore
from grove.core.config import FederationConfig
from grove.core.contracts.activity import (
    DashboardEvent,
    DashboardSnapshotView,
    ProjectGroupView,
    WorkspaceActivityView,
)
from grove.core.contracts.federation import RegisterRequest
from grove.core.contracts.views import WorkspaceStateView
from grove.core.federation import Hub, NodeCatalogFile, NodeClient, NodeKey, NodeRecord
from grove.daemon._node_fleet import NodeFleet
from grove.daemon._sse import _SseHub
from grove.daemon.auth import make_require_session
from grove.daemon.federation import Federation
from grove.daemon.sidebar_pins import SidebarPinRouter
from tests.daemon.test_federation import _CREATED, _link, _one_beat, _resolve_create

_NOW = datetime(2026, 11, 26, tzinfo=UTC)
_HELD = "a" * 32
_NEW = "d" * 32


# ─── the proxy: a request that names its node ───────────────────────────────


def _hub_cfg(*, runs_workspaces: bool) -> FederationConfig:
    node = {"role": "hub", "name": "hub", "runs_workspaces": runs_workspaces}
    return FederationConfig.model_validate({"enabled": True, "node": node})


def _stub(sessions: SessionStore, who: str) -> FastAPI:
    """A daemon reduced to the routes a create form and a create touch."""
    app = FastAPI()
    gate = [Depends(make_require_session(auth_store=sessions, enabled=True))]

    @app.get("/agents", dependencies=gate)
    async def agents(request: Request) -> dict[str, str]:
        return {"answered_by": who, "q": request.url.query}

    @app.post("/workspaces", dependencies=gate)
    async def create(request: Request) -> dict[str, object]:
        return {"id": _CREATED, "answered_by": who, "received": await request.json()}

    return app


def _pair(tmp_path: Path, *, runs_workspaces: bool) -> tuple[Hub, FastAPI, dict[str, str], NodeKey]:
    hub_sessions = SessionStore(path=tmp_path / "hub-auth.json")
    node_sessions = SessionStore(path=tmp_path / "node-auth.json")
    hub = Hub(
        NodeCatalogFile(tmp_path / "nodes.json"),
        unreachable_after_seconds=60,
        max_clock_skew_seconds=60,
        join_token_ttl=timedelta(minutes=5),
    )
    node_key = NodeKey(tmp_path / "node-key")
    node_app = _stub(node_sessions, "node")
    node_cfg = FederationConfig.model_validate(
        {
            "enabled": True,
            "node": {"role": "node", "hub_url": "http://localhost", "advertise_url": "http://node"},
        }
    )
    node_gate = make_require_session(auth_store=node_sessions, enabled=True)
    Federation.mount(
        Federation(node_cfg, hub=None, link=None, node_key=node_key, auth_dep=node_gate),
        node_app,
        session_store=node_sessions,
        authenticate_caller=node_gate,
        resolve_create=_resolve_create,
    )
    hub_app = _stub(hub_sessions, "hub")
    hub_gate = make_require_session(auth_store=hub_sessions, enabled=True)
    Federation.mount(
        Federation(
            _hub_cfg(runs_workspaces=runs_workspaces),
            hub=hub,
            link=None,
            node_key=None,
            auth_dep=hub_gate,
            transport=httpx.ASGITransport(app=node_app),
        ),
        hub_app,
        session_store=hub_sessions,
        authenticate_caller=hub_gate,
        resolve_create=_resolve_create,
    )
    caller = {"Authorization": f"Bearer {hub_sessions.mint_local('test-human')}"}
    return hub, hub_app, caller, node_key


def _client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://hub")


async def test_a_request_naming_a_node_is_answered_by_that_node(tmp_path: Path) -> None:
    hub, hub_app, caller, node_key = _pair(tmp_path, runs_workspaces=False)
    await _one_beat(_link(hub_app, node_key, hub.mint_join_token(), []))
    async with _client(hub_app) as client:
        there = await client.get("/agents?repo=/node/only/path&node=node-a", headers=caller)
        # The query crosses whole: the path means something only on that host.
        assert there.json() == {"answered_by": "node", "q": "repo=/node/only/path&node=node-a"}
        # The hub's own name, and no name at all, are the hub's own routes.
        assert (await client.get("/agents?node=hub", headers=caller)).json()["answered_by"] == "hub"
        assert (await client.get("/agents", headers=caller)).json()["answered_by"] == "hub"

        unknown = await client.get("/agents?node=nope", headers=caller)
        assert unknown.status_code == 404
        assert unknown.json()["detail"]["error"] == "node_not_found"
        # Which nodes exist is not an anonymous caller's to learn.
        assert (await client.get("/agents?node=nope")).status_code == 401
        assert (await client.get("/agents?node=node-a")).status_code == 401


async def test_a_create_naming_a_node_lands_there_whole_and_its_owner_is_known(
    tmp_path: Path,
) -> None:
    hub, hub_app, caller, node_key = _pair(tmp_path, runs_workspaces=False)
    await _one_beat(_link(hub_app, node_key, hub.mint_join_token(), []))
    create = {"agent_name": "claude", "title": "there", "repo_root": "/node/only/path"}
    async with _client(hub_app) as client:
        made = await client.post("/workspaces?node=node-a", json=create, headers=caller)
        assert made.status_code == 200, made.text
        # Forwarded as sent: the node answers for its own checkout, so the path
        # is not translated into a project name the way a placed create's is.
        assert made.json()["answered_by"] == "node"
        assert made.json()["received"] == create
        # Known before the next heartbeat, so the redirect to it does not 404.
        assert hub.owner(_CREATED) is not None


async def test_a_node_out_of_sight_refuses_a_named_request_with_a_typed_503(
    tmp_path: Path,
) -> None:
    hub, hub_app, caller, node_key = _pair(tmp_path, runs_workspaces=False)
    await _one_beat(_link(hub_app, node_key, hub.mint_join_token(), []))
    hub._unreachable_after = -1
    async with _client(hub_app) as client:
        gone = await client.get("/agents?node=node-a", headers=caller)
    assert gone.status_code == 503
    assert gone.json()["detail"]["error"] == "owner_unreachable"


async def test_a_hub_that_runs_workspaces_keeps_a_create_that_names_no_node(
    tmp_path: Path,
) -> None:
    hub, hub_app, caller, node_key = _pair(tmp_path, runs_workspaces=True)
    await _one_beat(_link(hub_app, node_key, hub.mint_join_token(), []))
    create = {"agent_name": "claude", "title": "here", "repo_root": "/hub/only/path"}
    async with _client(hub_app) as client:
        unnamed = await client.post("/workspaces", json=create, headers=caller)
        assert unnamed.json()["answered_by"] == "hub"
        by_name = await client.post("/workspaces?node=hub", json=create, headers=caller)
        assert by_name.json()["answered_by"] == "hub"
        in_body = await client.post("/workspaces", json={**create, "node": "hub"}, headers=caller)
        assert in_body.json()["answered_by"] == "hub"
        # Asking for placement still places: a selector is that ask.
        placed = await client.post("/workspaces", json={**create, "selector": {}}, headers=caller)
        assert placed.json()["answered_by"] == "node"


async def test_a_hub_that_runs_none_places_an_unnamed_create_and_refuses_its_own_name(
    tmp_path: Path,
) -> None:
    hub, hub_app, caller, node_key = _pair(tmp_path, runs_workspaces=False)
    await _one_beat(_link(hub_app, node_key, hub.mint_join_token(), []))
    create = {"agent_name": "claude", "title": "t", "repo_root": "/hub/only/path"}
    async with _client(hub_app) as client:
        placed = await client.post("/workspaces", json=create, headers=caller)
        assert placed.json()["answered_by"] == "node"
        refused = await client.post("/workspaces?node=hub", json=create, headers=caller)
        assert refused.status_code == 409
        assert refused.json()["detail"]["error"] == "placement_refused"
        assert "runs_workspaces" in refused.json()["detail"]["message"]


# ─── the relay: a node's rows in the hub's fleet ────────────────────────────


def _row(workspace_id: str, title: str, *, attention: bool = False) -> WorkspaceActivityView:
    state = WorkspaceStateView(
        id=workspace_id,
        title=title,
        repo_root="/node/repo",
        branch="grove/x",
        base_branch="main",
        worktree_path="/node/repo/.grove/x",
        tmux_session=f"grove-{title}",
        agent_name="claude",
        status="active",
        created_at=_NOW,
        updated_at=_NOW,
    )
    return WorkspaceActivityView(
        state=state,
        sessions=[],
        base_ahead=0,
        base_behind=0,
        diff_added=0,
        diff_removed=0,
        dirty_files=0,
        pane_target=None,
        needs_attention=attention,
        recent_commits=[],
        observed_at=_NOW,
    )


def _fleet_of(*rows: WorkspaceActivityView) -> DashboardSnapshotView:
    group = ProjectGroupView(
        repo_root="/node/repo", repo_name="repo", cwd="/node/repo", workspaces=list(rows)
    )
    return DashboardSnapshotView(
        projects=[group],
        generated_at=_NOW,
        total_workspaces=len(rows),
        needs_attention=sum(row.needs_attention for row in rows),
    )


class _Service:
    """What the stream reads off an activity service: an empty local fleet and a sequence."""

    def __init__(self) -> None:
        self._seq = itertools.count(1)
        self._last = 0

    def subscribe(self, _callback: Callable[..., None]) -> Callable[[], None]:
        return lambda: None

    def next_seq(self) -> int:
        self._last = next(self._seq)
        return self._last

    def snapshot_with_cursor(self) -> tuple[DashboardSnapshot, int]:
        return DashboardSnapshot(projects=(), generated_at=_NOW), self._last


class _Node:
    """A node as the hub's transport sees it: a stream it is fed and a fleet it serves."""

    def __init__(self, fleet: DashboardSnapshotView) -> None:
        self.fleet = fleet
        self.reads = 0
        self._frames: asyncio.Queue[str | None] = asyncio.Queue()

    def send(self, event: DashboardEvent) -> None:
        self._frames.put_nowait(f"event: {event.kind}\ndata: {event.model_dump_json()}\n\n")

    def hang_up(self) -> None:
        self._frames.put_nowait(None)

    async def _stream(self) -> AsyncIterator[bytes]:
        while (frame := await self._frames.get()) is not None:
            yield frame.encode()

    async def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/events"):
            return httpx.Response(200, content=self._stream())
        self.reads += 1
        return httpx.Response(200, json=self.fleet.model_dump(mode="json"))


class _World:
    """One hub following one node, with a client's queue on the hub's stream."""

    def __init__(self, tmp_path: Path) -> None:
        self.clock = [1000.0]
        self.hub = Hub(
            NodeCatalogFile(tmp_path / "nodes.json"),
            unreachable_after_seconds=60,
            max_clock_skew_seconds=60,
            join_token_ttl=timedelta(minutes=5),
            clock=lambda: self.clock[0],
        )
        self.record: NodeRecord = self.hub.join(
            self.hub.mint_join_token(), name="node-a", advertise_url="http://node"
        )[0]
        self.hub.register(self.record, RegisterRequest(name="node-a", advertise_url="http://node"))
        self.node = _Node(_fleet_of(_row(_HELD, "held")))
        self.service = _Service()
        self.stream = _SseHub(self.service)  # type: ignore[arg-type]
        self.fleet = NodeFleet(
            self.hub,
            NodeClient(timeout_seconds=5, transport=httpx.MockTransport(self.node.handle)),
            name="hub",
            stream=self.stream,
            next_seq=self.service.next_seq,
            reconnect_ceiling_seconds=0.01,
        )
        self.stream.set_merge(self.fleet.merged)

    def rows(self) -> list[tuple[str, str | None, bool]]:
        """Every listed row as ``(title, node, needs_attention)``."""
        seen = self.stream.snapshot_event().snapshot
        assert seen is not None
        return [
            (row.state.title, row.node, row.needs_attention)
            for group in seen.projects
            for row in group.workspaces
        ]


@pytest.fixture
async def world(tmp_path: Path) -> AsyncIterator[_World]:
    made = _World(tmp_path)
    made.stream.start(asyncio.get_running_loop())
    yield made
    made.node.hang_up()
    await made.fleet.close()
    made.stream.stop()


async def _until(condition: Callable[[], bool]) -> None:
    for _ in range(400):
        if condition():
            return
        await asyncio.sleep(0.005)
    raise AssertionError("condition never held")


async def test_a_nodes_rows_join_the_hubs_fleet_naming_their_node(world: _World) -> None:
    client = world.stream.register()
    world.fleet.watch(world.record)
    world.node.send(DashboardEvent(kind="snapshot", seq=7, snapshot=world.node.fleet))
    await _until(lambda: world.rows() == [("held", "node-a", False)])

    announced = await asyncio.wait_for(client.get(), 1)
    assert announced.kind == "snapshot" and announced.snapshot is not None
    # The hub names itself, which is how a client knows the fleet spans hosts.
    assert announced.snapshot.node == "hub"
    assert announced.snapshot.projects[0].node == "node-a"
    assert announced.snapshot.total_workspaces == 1
    # A workspace the relay has seen is forwarded at once, ahead of a heartbeat.
    assert world.hub.owner(_HELD) is not None


async def test_a_held_rows_delta_is_relayed_under_the_hubs_sequence_with_no_reread(
    world: _World,
) -> None:
    world.fleet.watch(world.record)
    world.node.send(DashboardEvent(kind="snapshot", seq=7, snapshot=world.node.fleet))
    await _until(lambda: world.rows() != [])
    client = world.stream.register()

    world.node.send(
        DashboardEvent(
            kind="session_activity", seq=900, workspace=_row(_HELD, "held", attention=True)
        )
    )
    relayed = await asyncio.wait_for(client.get(), 1)
    assert relayed.kind == "session_activity" and relayed.workspace is not None
    assert relayed.workspace.node == "node-a"
    # The node's sequence would break the hub's one replay ring.
    assert relayed.seq != 900 and relayed.seq == world.service.next_seq() - 1
    assert world.rows() == [("held", "node-a", True)]
    assert world.node.reads == 0
    merged = world.stream.snapshot_event().snapshot
    assert merged is not None and merged.needs_attention == 1


async def test_a_row_the_copy_has_never_seen_rereads_the_nodes_fleet(world: _World) -> None:
    world.fleet.watch(world.record)
    world.node.send(DashboardEvent(kind="snapshot", seq=7, snapshot=world.node.fleet))
    await _until(lambda: world.rows() != [])

    # A row alone cannot be placed in a group; only the node's fleet decides that.
    world.node.fleet = _fleet_of(_row(_HELD, "held"), _row(_NEW, "new"))
    world.node.send(DashboardEvent(kind="session_activity", seq=8, workspace=_row(_NEW, "new")))
    await _until(lambda: len(world.rows()) == 2)
    assert world.node.reads == 1
    assert world.hub.owner(_NEW) is not None


async def test_a_lifecycle_change_rereads_and_only_workspace_kinds_are_relayed(
    world: _World,
) -> None:
    world.fleet.watch(world.record)
    world.node.send(DashboardEvent(kind="snapshot", seq=7, snapshot=world.node.fleet))
    await _until(lambda: world.rows() != [])
    client = world.stream.register()

    world.node.fleet = _fleet_of()
    world.node.send(DashboardEvent.heartbeat(seq=8))
    world.node.send(DashboardEvent(kind="catalog_changed", seq=9))
    world.node.send(
        DashboardEvent(
            kind="workspace_changed", seq=10, workspace_id=_HELD, detail={"event": "killed"}
        )
    )
    relayed = await asyncio.wait_for(client.get(), 1)
    # The node's own beat and its host's catalog say nothing about this stream.
    assert relayed.kind == "workspace_changed" and relayed.detail == {"event": "killed"}
    assert world.rows() == []
    assert world.node.reads == 1


async def test_a_node_out_of_sight_leaves_the_fleet_and_clients_are_told(world: _World) -> None:
    world.fleet.watch(world.record)
    world.node.send(DashboardEvent(kind="snapshot", seq=7, snapshot=world.node.fleet))
    await _until(lambda: world.rows() != [])
    client = world.stream.register()

    world.clock[0] += 3600
    world.node.hang_up()
    resync = await asyncio.wait_for(client.get(), 2)
    assert resync.kind == "snapshot" and resync.snapshot is not None
    assert resync.snapshot.projects == []
    # Its next registration follows it again; nothing is remembered against it.
    world.clock[0] += 1
    world.hub.register(world.record, RegisterRequest(name="node-a", advertise_url="http://node"))
    world.fleet.watch(world.record)
    world.node.send(DashboardEvent(kind="snapshot", seq=1, snapshot=world.node.fleet))
    await _until(lambda: world.rows() == [("held", "node-a", False)])


async def test_a_forgotten_nodes_rows_are_unlisted_at_once(world: _World) -> None:
    world.fleet.watch(world.record)
    world.node.send(DashboardEvent(kind="snapshot", seq=7, snapshot=world.node.fleet))
    await _until(lambda: world.rows() != [])
    client = world.stream.register()

    # Its stream is still open, so nothing but the revocation ends the listing.
    await world.fleet.forget(world.record.node_id)
    resync = await asyncio.wait_for(client.get(), 1)
    assert resync.kind == "snapshot" and world.rows() == []


async def test_a_silent_node_stream_times_out_so_the_follow_reconnects(world: _World) -> None:
    """A half-open connection sends nothing and never resets; the read bound ends it.

    A real socket, because httpx's mock transport enforces no timeout.
    """

    async def silent(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\ncontent-type: text/event-stream\r\n\r\n")
        await writer.drain()
        await asyncio.sleep(1)

    server = await asyncio.start_server(silent, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    record = dataclasses.replace(world.record, advertise_url=f"http://127.0.0.1:{port}")
    try:
        # The outer bound fails an unbounded read fast instead of hanging the suite.
        async with asyncio.timeout(3):
            with pytest.raises(httpx.ReadTimeout):
                async with NodeClient(timeout_seconds=0.2).events(record, "/events") as frames:
                    async for _ in frames:
                        pass
    finally:
        server.close()


# ─── pins ───────────────────────────────────────────────────────────────────


async def test_a_hub_can_pin_a_workspace_its_node_owns(tmp_path: Path) -> None:
    from grove.core.sidebar_pins import SidebarPinStore  # noqa: PLC0415
    from grove.core.store import JsonWorkspaceStore  # noqa: PLC0415

    app = FastAPI()
    app.include_router(
        SidebarPinRouter(
            pins=SidebarPinStore(path=tmp_path / "pins.json"),
            workspaces=JsonWorkspaceStore(path=tmp_path / "state.json"),
            elsewhere=lambda: frozenset({_HELD}),
            auth_dep=lambda: None,
        ).router()
    )
    async with _client(app) as client:
        assert (await client.put(f"/sidebar/pins/{_HELD}")).json() == [_HELD]
        assert (await client.get("/sidebar/pins")).json() == [_HELD]
        # Neither this daemon nor a node holds it.
        assert (await client.put(f"/sidebar/pins/{_NEW}")).status_code == 404
