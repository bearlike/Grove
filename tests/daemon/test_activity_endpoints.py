"""GET /activity snapshot + GET /events SSE stream, and the _SseHub fan-out.

Endpoint shape/framing/auth/OpenAPI go through TestClient; the bounded-queue
drop-oldest, the Last-Event-ID replay window, and the sync->async delta bridge
are unit-tested on the hub directly (the deterministic seam for those).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient
from starlette.middleware.gzip import GZipMiddleware

from grove.core.activity import ActivityService, DashboardDelta
from grove.core.activity_runtime import ActivityRuntime
from grove.core.config import GroveConfig
from grove.core.contracts.activity import DashboardEvent
from grove.core.contracts.views import WorkspacePaneView
from grove.core.pane_events import PaneSnapshot
from grove.core.registry import RepoRegistry
from grove.core.store import JsonWorkspaceStore
from grove.core.workspace import WorkspaceState, WorkspaceStatus
from grove.daemon import app as daemon_app
from grove.daemon import build_app
from grove.daemon._pane_stream import _PaneStreamer
from grove.daemon._sse import _SseHub
from tests.daemon.conftest import daemon_test_config


def _state(ws_id: str, repo_root: str) -> WorkspaceState:
    now = datetime.now(tz=UTC)
    return WorkspaceState(
        id=ws_id,
        title=f"t-{ws_id}",
        repo_root=repo_root,
        branch=f"b-{ws_id}",
        base_branch="main",
        worktree_path=f"{repo_root}/.grove/worktrees/{ws_id}",
        tmux_session=f"grove-{ws_id}",
        agent_name="claude",
        status=WorkspaceStatus.PAUSED,  # PAUSED → reconcile is trivial, no tmux
        created_at=now,
        updated_at=now,
    )


@pytest.fixture
def client(tmp_state_dir: Path) -> Iterator[TestClient]:
    store = JsonWorkspaceStore()
    store.save(_state("a1", str(tmp_state_dir / "repo-a")))
    store.save(_state("b1", str(tmp_state_dir / "repo-b")))
    app = build_app(cfg=daemon_test_config(), store=store)
    with TestClient(app) as test_client:
        yield test_client


def _service(tmp_path: Path) -> ActivityService:
    store = JsonWorkspaceStore(path=tmp_path / "state.json")
    cfg = GroveConfig.model_validate({"auth": {"enabled": False}})
    return ActivityService(registry=RepoRegistry(cfg=cfg, store=store))


def _event(seq: int, kind: str = "workspace_changed") -> DashboardEvent:
    return DashboardEvent(kind=kind, seq=seq, workspace_id="w")  # type: ignore[arg-type]


# ─── GET /activity ──────────────────────────────────────────────────────────


def test_activity_returns_snapshot_shape(client: TestClient) -> None:
    resp = client.get("/activity")
    assert resp.status_code == 200
    body = resp.json()
    assert body["total_workspaces"] == 2
    assert "needs_attention" in body
    assert "generated_at" in body
    assert {p["repo_name"] for p in body["projects"]} == {"repo-a", "repo-b"}


# ─── GET /workspaces/{id}/activity ──────────────────────────────────────────


def test_workspace_activity_returns_one_row(client: TestClient) -> None:
    resp = client.get("/workspaces/a1/activity")
    assert resp.status_code == 200
    body = resp.json()
    assert body["state"]["id"] == "a1"
    assert "sessions" in body
    assert "observed_at" in body


def test_workspace_activity_row_matches_the_snapshot_row(client: TestClient) -> None:
    """The per-workspace read and the fleet snapshot must answer identically.

    The whole point of the route is that a client can hold ONE shape whether the
    row arrived here or on the stream. Two seams building "the same" row is
    exactly how a page comes to render something the stream then contradicts, so
    pin them against each other rather than each against a literal.
    """
    one = client.get("/workspaces/a1/activity").json()
    snapshot = client.get("/activity").json()
    rows = [w for p in snapshot["projects"] for w in p["workspaces"] if w["state"]["id"] == "a1"]
    assert len(rows) == 1
    # `observed_at` is stamped per read and legitimately differs between two
    # calls; everything else describes the workspace and must agree.
    assert {k: v for k, v in one.items() if k != "observed_at"} == {
        k: v for k, v in rows[0].items() if k != "observed_at"
    }


def test_workspace_activity_never_builds_the_fleet_snapshot(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The route must cost ONE workspace, not the host.

    This is the entire story: a first reader after a daemon start paid for a
    fleet bootstrap merely to learn one session id. Asserting by READ rather
    than by timing — this host is contended, so a millisecond assertion is
    noise, while a call that must never happen is a counting question with a
    definite answer.
    """

    def _boom(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("per-workspace activity must not scan the fleet")

    monkeypatch.setattr(ActivityService, "snapshot", _boom)
    monkeypatch.setattr(ActivityService, "bootstrap", _boom)
    assert client.get("/workspaces/a1/activity").status_code == 200


def test_workspace_activity_reuses_the_maintained_row(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A warm route is a projection lookup, never another workspace refresh.

    The first implementation correctly avoided the FLEET and still took 1.4 s:
    it bypassed the maintained row and recomputed one workspace from scratch on
    every request, while `/activity` answered in 2 ms from the projection. This
    guard pins the positive half — use the row the poll already paid for — so a
    later refactor cannot reintroduce that N=1 overwork while keeping the
    snapshot/bootstrap guards green.
    """

    def _boom(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("maintained activity must not be recomputed")

    # The daemon serves before its first projection is built, and a row that is
    # not built yet is rightly computed. Without this wait the request raced the
    # bootstrap, and lost whenever git ran slowly late in a long test process.
    assert client.portal is not None
    runtime: ActivityRuntime = cast(FastAPI, client.app).state.activity_runtime
    client.portal.call(runtime.wait_ready)
    monkeypatch.setattr(ActivityService, "_workspace_activity", _boom)
    assert client.get("/workspaces/a1/activity").status_code == 200


def test_workspace_activity_404s_for_an_unknown_workspace(client: TestClient) -> None:
    resp = client.get("/workspaces/nope/activity")
    assert resp.status_code == 404
    assert resp.json()["detail"]["error"] == "workspace_not_found"


# ─── GET /events framing ────────────────────────────────────────────────────


async def _first_sse_frame(
    app: FastAPI, path: str, *, accept_encoding: str | None = None
) -> tuple[dict[str, Any], str]:
    """Drive the ASGI app directly, capture the first SSE body chunk, disconnect.

    An infinite SSE stream deadlocks the sync TestClient and buffers under httpx's
    ASGI transport, so we speak ASGI by hand: feed the request, let the response
    start + first ``http.response.body`` arrive, then return ``http.disconnect`` so
    Starlette cancels the generator and ``app(...)`` returns. Deterministic, with a
    timeout backstop.
    """
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": (
            [(b"accept-encoding", accept_encoding.encode())] if accept_encoding is not None else []
        ),
        "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 80),
    }
    start: dict[str, Any] = {}
    chunks: list[bytes] = []
    got_first = asyncio.Event()
    request_delivered = False

    async def receive() -> dict[str, Any]:
        nonlocal request_delivered
        if not request_delivered:
            request_delivered = True
            return {"type": "http.request", "body": b"", "more_body": False}
        # Starlette's disconnect watcher polls here; once the first frame is out we
        # report the client as gone so the stream tears down promptly.
        await got_first.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            start.update(message)
        elif message["type"] == "http.response.body" and message.get("body"):
            chunks.append(message["body"])
            got_first.set()

    async with app.router.lifespan_context(app):
        await asyncio.wait_for(app(scope, receive, send), timeout=10)
    text = b"".join(chunks).decode()
    return start, text.split("\n\n", 1)[0]


def test_pane_endpoint_shape(client: TestClient) -> None:
    resp = client.get("/workspaces/a1/pane")
    assert resp.status_code == 200
    body = resp.json()
    assert body["workspace_id"] == "a1"
    assert body["ansi"] is None  # PAUSED fixture → no live pane (best-effort, no raise)
    assert "taken_at" in body


def test_pane_endpoint_unknown_workspace_404(client: TestClient) -> None:
    assert client.get("/workspaces/nope/pane").status_code == 404


# ─── GET /workspaces/{id}/pane/stream (the live focused-pane push) ───────────


async def test_pane_stream_refuses_workspace_without_live_pane(tmp_state_dir: Path) -> None:
    store = JsonWorkspaceStore()
    store.save(_state("a1", str(tmp_state_dir / "repo-a")))
    app = build_app(cfg=daemon_test_config(), store=store)

    start, frame_text = await _first_sse_frame(app, "/workspaces/a1/pane/stream")

    assert start["status"] == 409
    assert json.loads(frame_text)["detail"]["error"] == "pane_not_found"


def test_pane_stream_unknown_workspace_404(client: TestClient) -> None:
    # Resolution (404) happens before streaming begins, so TestClient is fine here.
    assert client.get("/workspaces/nope/pane/stream").status_code == 404


def test_pane_stream_requires_auth(tmp_state_dir: Path) -> None:
    store = JsonWorkspaceStore()
    store.save(_state("a1", str(tmp_state_dir / "repo-a")))
    app = build_app(cfg=GroveConfig(), store=store)  # auth enabled (default)
    with TestClient(app) as authed:
        assert authed.get("/workspaces/a1/pane/stream").status_code == 401


async def test_pane_streamer_diff_guards_and_keepalives() -> None:
    """Changed pane → a pane_snapshot event; unchanged → None (keepalive beat)."""
    t = datetime.now(tz=UTC)

    class Subscription:
        async def events(self):
            for ansi, at in (("frame-1", t), ("frame-1", t), ("frame-2", t), (None, None)):
                yield PaneSnapshot(ansi, at)

        async def aclose(self):
            pass

    seqs = iter([10, 11, 12])
    streamer = _PaneStreamer(
        workspace_id="w", subscription=Subscription(), next_seq=lambda: next(seqs)
    )
    gen = streamer.events()
    e1, e2, e3, e4 = [await anext(gen) for _ in range(4)]
    await gen.aclose()

    assert e1 is not None and e1.kind == "pane_snapshot" and e1.pane is not None
    assert e1.pane.ansi == "frame-1" and e1.seq == 10 and e1.workspace_id == "w"
    assert e2 is None  # unchanged → keepalive, no new seq consumed
    assert e3 is not None and e3.pane is not None and e3.pane.ansi == "frame-2" and e3.seq == 11
    assert e4 is not None and e4.pane is not None and e4.pane.ansi is None and e4.seq == 12


async def test_events_emits_snapshot_first(tmp_state_dir: Path) -> None:
    store = JsonWorkspaceStore()
    store.save(_state("a1", str(tmp_state_dir / "repo-a")))
    store.save(_state("b1", str(tmp_state_dir / "repo-b")))
    app = build_app(cfg=daemon_test_config(), store=store)

    start, frame_text = await _first_sse_frame(app, "/events")

    assert start["status"] == 200
    headers = {k.decode(): v.decode() for k, v in start["headers"]}
    assert headers["content-type"].startswith("text/event-stream")
    assert headers["x-accel-buffering"] == "no"

    frame = frame_text.splitlines()
    event_line = next(item for item in frame if item.startswith("event:"))
    data_line = next(item for item in frame if item.startswith("data:"))
    assert event_line == "event: snapshot"
    payload = json.loads(data_line[len("data:") :].strip())
    assert payload["kind"] == "snapshot"
    assert payload["snapshot"]["total_workspaces"] == 2


async def test_events_are_never_gzipped_even_when_the_client_accepts_gzip(
    tmp_state_dir: Path,
) -> None:
    """SSE stays uncompressed: proxies buffer compressed streams before forwarding."""
    store = JsonWorkspaceStore()
    store.save(_state("a1", str(tmp_state_dir / "repo-a")))
    app = build_app(cfg=daemon_test_config(), store=store)

    assert any(
        middleware.cls is GZipMiddleware and middleware.kwargs == {"minimum_size": 1024}
        for middleware in app.user_middleware
    )
    start, _frame_text = await _first_sse_frame(app, "/events", accept_encoding="gzip")

    headers = {key.decode(): value.decode() for key, value in start["headers"]}
    assert headers["content-type"].startswith("text/event-stream")
    assert headers["x-accel-buffering"] == "no"
    assert "content-encoding" not in headers


async def test_gzip_middleware_excludes_sse_even_when_the_client_accepts_gzip() -> None:
    """The actual middleware's media-type exclusion protects live streams."""
    app = FastAPI()
    app.add_middleware(GZipMiddleware, minimum_size=1024)

    @app.get("/events")
    async def events() -> StreamingResponse:
        async def stream() -> AsyncIterator[str]:
            yield "event: snapshot\\ndata: {}\\n\\n"

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
        )

    start, _frame_text = await _first_sse_frame(app, "/events", accept_encoding="gzip")

    headers = {key.decode(): value.decode() for key, value in start["headers"]}
    assert headers["content-type"].startswith("text/event-stream")
    assert headers["x-accel-buffering"] == "no"
    assert "content-encoding" not in headers


# ─── the heartbeat producer ───────────────────────────────────────────────────
#
# The quiet-stream beat must be a NAMED `EventSource` frame, not a bare
# `: keepalive` comment — a comment keeps a proxy's connection open but fires
# no listener, so the webapp's `lastEventAt` would never advance on a quiet
# fleet and its stale-tab self-heal would reconnect against a perfectly
# healthy stream. The two frame-level properties below are what make the named
# frame work at all, and both were verified against a real browser.


async def _sse_frames(app: FastAPI, path: str, count: int) -> list[str]:
    """Drive the ASGI app directly and capture the first ``count`` SSE frames.

    The wider sibling of ``_first_sse_frame`` — same hand-rolled ASGI dance and
    the same reason for it, but it keeps reading until enough frames have
    arrived, which is the only way to observe a beat (it is by definition the
    frame AFTER the snapshot).
    """
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [],
        "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 80),
    }
    buffer = ""
    frames: list[str] = []
    got_enough = asyncio.Event()
    request_delivered = False

    async def receive() -> dict[str, Any]:
        nonlocal request_delivered
        if not request_delivered:
            request_delivered = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await got_enough.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        nonlocal buffer
        if message["type"] != "http.response.body" or not message.get("body"):
            return
        buffer += message["body"].decode()
        # A chunk boundary is not a frame boundary, so re-split the whole buffer
        # rather than treating each write as one frame.
        while "\n\n" in buffer and len(frames) < count:
            frame, buffer = buffer.split("\n\n", 1)
            frames.append(frame)
        if len(frames) >= count:
            got_enough.set()

    await asyncio.wait_for(app(scope, receive, send), timeout=10)
    return frames


async def test_quiet_events_stream_beats_with_a_named_heartbeat_frame(
    tmp_state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A quiet stream emits `event: heartbeat`, not a comment a listener can't see."""
    monkeypatch.setattr(daemon_app, "_HEARTBEAT_INTERVAL_SECONDS", 0.01)
    store = JsonWorkspaceStore()
    store.save(_state("a1", str(tmp_state_dir / "repo-a")))
    app = build_app(cfg=daemon_test_config(), store=store)

    snapshot_frame, beat = await _sse_frames(app, "/events", 2)

    assert "event: snapshot" in snapshot_frame
    lines = beat.splitlines()
    assert "event: heartbeat" in lines, f"quiet stream did not beat by name: {beat!r}"
    # A comment frame would fire no listener at all — this is the regression.
    assert not beat.startswith(":"), f"beat is still an SSE comment: {beat!r}"


async def test_heartbeat_frame_carries_data_so_the_browser_dispatches_it(
    tmp_state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The dispatch algorithm returns early on an empty data buffer.

    So an `event: heartbeat` frame with no `data:` line is delivered to the
    browser and silently dropped — the same "no listener fires" outcome the
    comment had, which is exactly how this fix could have shipped inert.
    """
    monkeypatch.setattr(daemon_app, "_HEARTBEAT_INTERVAL_SECONDS", 0.01)
    store = JsonWorkspaceStore()
    store.save(_state("a1", str(tmp_state_dir / "repo-a")))
    app = build_app(cfg=daemon_test_config(), store=store)

    _, beat = await _sse_frames(app, "/events", 2)

    data_line = next((item for item in beat.splitlines() if item.startswith("data:")), None)
    assert data_line is not None, f"heartbeat has no data line, so nothing dispatches: {beat!r}"
    assert json.loads(data_line[len("data:") :].strip())["kind"] == "heartbeat"


async def test_heartbeat_carries_no_id_so_the_resume_point_stays_put(
    tmp_state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A beat must not move `Last-Event-ID` onto a frame the replay ring never held.

    The browser's last-event-ID buffer is not reset between events, so omitting
    `id:` leaves the resume point at the last REAL event — here, the snapshot.
    """
    monkeypatch.setattr(daemon_app, "_HEARTBEAT_INTERVAL_SECONDS", 0.01)
    store = JsonWorkspaceStore()
    store.save(_state("a1", str(tmp_state_dir / "repo-a")))
    app = build_app(cfg=daemon_test_config(), store=store)

    snapshot_frame, beat = await _sse_frames(app, "/events", 2)

    assert not any(item.startswith("id:") for item in beat.splitlines()), (
        f"heartbeat stamped an id, moving the client's resume point: {beat!r}"
    )
    # It still REPORTS the resume point in its body, so a beat is diagnosable.
    snapshot_id = next(item for item in snapshot_frame.splitlines() if item.startswith("id:"))
    beat_data = next(item for item in beat.splitlines() if item.startswith("data:"))
    payload = json.loads(beat_data[len("data:") :].strip())
    assert str(payload["seq"]) == snapshot_id[len("id:") :].strip()


def test_events_and_activity_require_auth(tmp_state_dir: Path) -> None:
    store = JsonWorkspaceStore()
    store.save(_state("a1", str(tmp_state_dir / "repo-a")))
    app = build_app(cfg=GroveConfig(), store=store)  # auth enabled (default)
    with TestClient(app) as authed:
        assert authed.get("/activity").status_code == 401
        assert authed.get("/events").status_code == 401


def test_openapi_documents_activity_routes_and_views(client: TestClient) -> None:
    spec = client.get("/openapi.json").json()
    assert "/activity" in spec["paths"]
    assert "/events" in spec["paths"]
    # The pane stream must be documented so the webapp codegen picks up the path.
    assert "/workspaces/{ws_id}/pane/stream" in spec["paths"]
    schemas = spec["components"]["schemas"]
    # Both must appear so the webapp codegen picks the wire types up.
    assert "DashboardSnapshotView" in schemas
    assert "DashboardEvent" in schemas


# ─── _SseHub fan-out / replay (deterministic, no event loop needed) ─────────


def test_hub_fanout_resnapshots_when_queue_full(tmp_path: Path) -> None:
    hub = _SseHub(_service(tmp_path), queue_size=2)
    queue = hub.register()
    for seq in (1, 2, 3):
        hub._publish(_event(seq))
    assert queue.qsize() == 1
    assert queue.get_nowait().kind == "snapshot"


def test_hub_replay_window(tmp_path: Path) -> None:
    hub = _SseHub(_service(tmp_path), ring_size=3)
    for seq in (1, 2, 3, 4, 5):
        hub._publish(_event(seq))  # ring keeps 3, 4, 5
    # A small gap is replayable; a gap wider than the buffer is not (→ full snapshot).
    assert hub.can_replay(4) is True
    assert [e.seq for e in hub.replay_since(4)] == [5]
    assert hub.can_replay(1) is False


async def test_hub_bridges_poll_deltas_to_queue(tmp_path: Path) -> None:
    """poll_once emits on the caller's thread; the hub marshals onto the loop."""
    store = JsonWorkspaceStore(path=tmp_path / "state.json")
    store.save(_state("p1", str(tmp_path / "repo-p")))
    cfg = GroveConfig.model_validate({"auth": {"enabled": False}})
    service = ActivityService(registry=RepoRegistry(cfg=cfg, store=store))

    hub = _SseHub(service)
    hub.start(asyncio.get_running_loop())
    queue = hub.register()

    service.poll_once()  # first poll: fingerprint changed from empty → emits a delta
    event = await asyncio.wait_for(queue.get(), timeout=1)
    assert event.kind in ("session_activity", "workspace_changed")
    assert event.seq >= 1
    hub.stop()


def test_event_from_delta_carries_workspace_none_for_lifecycle() -> None:
    delta = DashboardDelta(
        kind="workspace_changed", seq=3, workspace_id="x", detail={"event": "killed"}
    )
    event = DashboardEvent.from_delta(delta)
    assert event.kind == "workspace_changed"
    assert event.workspace is None
    assert event.detail["event"] == "killed"


def test_pane_event_carries_pane_payload() -> None:
    pane = WorkspacePaneView.from_capture("w7", "hello\n", datetime.now(tz=UTC))
    event = DashboardEvent.pane_event(pane, seq=9)
    assert event.kind == "pane_snapshot"
    assert event.seq == 9
    assert event.workspace_id == "w7"
    assert event.pane is not None and event.pane.ansi == "hello\n"
    # Activity-shaped payloads stay empty on a pane frame.
    assert event.workspace is None and event.snapshot is None
