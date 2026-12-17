"""Two daemons in one process: join, register, and a verb forwarded to its owner.

The node's workspace route is a stub behind its own session gate, because the
contract under test is the federation hop, not any one verb. Real routes reach
the forward exactly the same way, since the proxy rewrites before routing.
"""

from __future__ import annotations

import asyncio
import time
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from fastapi import Depends, FastAPI, HTTPException, Request

from grove.core.auth import SessionStore
from grove.core.config import FederationConfig, GroveConfig
from grove.core.contracts.mailboxes import (
    HumanMailboxAddress,
    MailboxAddress,
    MailboxSendRequest,
)
from grove.core.contracts.project_identity import ProjectIdentity
from grove.core.contracts.requests import CreateWorkspaceRequest
from grove.core.federation import Hub, NodeBearer, NodeCatalogFile, NodeKey, PeerLink
from grove.core.native_owners import NativeOwnerRegistry
from grove.core.notes import NoteStore
from grove.core.registry import RepoRegistry
from grove.core.store import JsonWorkspaceStore
from grove.daemon._lifecycle import _LifecycleRunner
from grove.daemon.auth import make_require_principal, make_require_session, principal_of
from grove.daemon.federation import PERSON_HEADER, Federation, _merge_contacts, _recipient
from grove.daemon.mailboxes import MailboxRouter
from grove.daemon.notes import NoteRouter

_WS = "a" * 32
_STRANGER = "b" * 32
_CREATED = "c" * 32
# A real name: `ping`'s first hop resolves it. The ASGI transports ignore hosts.
_HUB_URL = "http://localhost"
_PROJECT = ProjectIdentity(remote="git.example.com/org/repo", default_branch="main")
# The one watch each stand-in daemon holds, and an id nobody holds.
_HELD = {"hub": "wch_" + "1" * 32, "node": "wch_" + "2" * 32}
_NO_WATCH = "wch_" + "3" * 32
_NODE_REALM = "cafe0123"


def _to(workspace_id: str, **more: object) -> dict[str, object]:
    """An addressed write's body: who it is for, plus whatever else the route reads."""
    return {"recipient": {"workspace_id": workspace_id, "agent": ""}, **more}


def _by(response: httpx.Response) -> tuple[str, str]:
    """Which stand-in daemon delivered a message, and to whom."""
    receipt = response.json()
    return receipt["detail"], receipt["recipient"]["workspace_id"]


def _mail(workspace_id: str) -> MailboxSendRequest:
    address = MailboxAddress(workspace_id=workspace_id)
    return MailboxSendRequest(sender=address, recipient=address, subject="s", body="b")


def _resolve_create(request: CreateWorkspaceRequest) -> tuple[ProjectIdentity, dict[str, str]]:
    """The hub's resolver without a registry: the request's project and selector."""
    return request.project or _PROJECT, dict(request.selector or {})


def _cfg(role: str) -> FederationConfig:
    node = {"role": role}
    if role == "node":
        node |= {"hub_url": _HUB_URL, "advertise_url": "http://node"}
    return FederationConfig.model_validate({"enabled": True, "node": node})


def _app(federation: Federation, sessions: SessionStore, *, routes: bool) -> FastAPI:
    app = FastAPI()
    require_session = make_require_session(auth_store=sessions, enabled=True)
    if routes:

        @app.get("/workspaces/{ws_id}/peek", dependencies=[Depends(require_session)])
        async def peek(ws_id: str, request: Request) -> dict[str, str]:
            return {"answered_by": "node", "ws": ws_id, "q": request.url.query}

        @app.post("/workspaces", dependencies=[Depends(require_session)])
        async def create(request: Request) -> dict[str, object]:
            return {"id": _CREATED, "received": await request.json()}

    Federation.mount(
        federation,
        app,
        session_store=sessions,
        authenticate_caller=require_session,
        resolve_create=_resolve_create,
    )
    return app


@pytest.fixture
def pair(tmp_path: Path):
    hub_sessions = SessionStore(path=tmp_path / "hub-auth.json")
    node_sessions = SessionStore(path=tmp_path / "node-auth.json")
    # The hub's liveness clock; a test moves it to put a node out of sight.
    clock = [time.time()]
    hub = Hub(
        NodeCatalogFile(tmp_path / "nodes.json"),
        unreachable_after_seconds=60,
        max_clock_skew_seconds=60,
        join_token_ttl=timedelta(minutes=5),
        clock=lambda: clock[0],
    )
    node_key = NodeKey(tmp_path / "node-key")
    node_fed = Federation(
        _cfg("node"), hub=None, link=None, node_key=node_key, auth_dep=lambda: None
    )
    node_app = _app(node_fed, node_sessions, routes=True)
    hub_fed = Federation(
        _cfg("hub"),
        hub=hub,
        link=None,
        node_key=None,
        auth_dep=make_require_session(auth_store=hub_sessions, enabled=True),
        transport=httpx.ASGITransport(app=node_app),
    )
    hub_app = _app(hub_fed, hub_sessions, routes=False)
    return hub, hub_app, hub_sessions, node_key, node_sessions, clock


def _link(hub_app: FastAPI, key: NodeKey, token: str | None, workspaces: list[str]) -> PeerLink:
    return PeerLink(
        hub_url=_HUB_URL,
        name="node-a",
        advertise_url="http://node",
        key=key,
        join_token=lambda: token,
        workspaces=lambda: workspaces,
        projects=lambda: [_PROJECT],
        labels={"residency": "eu"},
        capacity=None,
        runtimes=("sbx",),
        heartbeat_seconds=60,
        reconnect_ceiling_seconds=1,
        timeout_seconds=5,
        transport=httpx.ASGITransport(app=hub_app),
    )


async def _one_beat(link: PeerLink) -> None:
    task = asyncio.create_task(link.run())
    for _ in range(200):
        if link.status.state in ("connected", "refused"):
            break
        await asyncio.sleep(0.01)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def test_join_register_and_forward_a_verb_to_its_owner(pair) -> None:
    hub, hub_app, hub_sessions, node_key, _, _clock = pair
    link = _link(hub_app, node_key, hub.mint_join_token(), [_WS])
    await _one_beat(link)
    assert link.status.state == "connected"
    assert node_key.load() is not None

    caller = hub_sessions.mint_local("test-human")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=hub_app), base_url="http://hub"
    ) as client:
        listed = (await client.get("/nodes", headers={"Authorization": f"Bearer {caller}"})).json()
        assert [(n["name"], n["state"], n["workspaces"]) for n in listed] == [
            ("node-a", "reachable", 1)
        ]
        forwarded = await client.get(
            f"/workspaces/{_WS}/peek?x=1", headers={"Authorization": f"Bearer {caller}"}
        )
        assert forwarded.status_code == 200
        assert forwarded.json() == {"answered_by": "node", "ws": _WS, "q": "x=1"}
        # The hub's own gate runs before anything is sent on.
        anonymous = await client.get(f"/workspaces/{_WS}/peek")
        assert anonymous.status_code == 401
        # A workspace no node owns is the hub's own business (here: no route).
        assert (
            await client.get(
                f"/workspaces/{_STRANGER}/peek", headers={"Authorization": f"Bearer {caller}"}
            )
        ).status_code == 404


async def test_notes_on_a_nodes_workspace_stay_on_the_hub(pair, tmp_path: Path) -> None:
    hub, hub_app, _hub_sessions, node_key, _, _clock = pair
    notes = NoteStore(path=tmp_path / "notes.sqlite3")
    hub_app.include_router(NoteRouter(notes=notes, auth_dep=lambda: None).router())
    await _one_beat(_link(hub_app, node_key, hub.mint_join_token(), [_WS]))
    assert hub.owner(_WS) is not None

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=hub_app), base_url="http://hub"
    ) as client:
        made = await client.post(f"/notes/{_WS}", json={"body": "mine"})
    # The node serves no /notes route, so a forwarded request could only be a 404.
    assert made.status_code == 200
    assert [note.body for note in notes.notes(_WS)] == ["mine"]


async def test_a_node_without_a_key_cannot_register_and_a_hub_without_it_refuses(
    pair,
) -> None:
    hub, hub_app, _, node_key, _, _clock = pair
    keyless = _link(hub_app, node_key, None, [_WS])
    await _one_beat(keyless)
    assert keyless.status.state == "joining"
    assert hub.nodes() == []

    link = _link(hub_app, node_key, hub.mint_join_token(), [_WS])
    await _one_beat(link)
    node_id = (node_key.load() or ("", ""))[0]
    assert hub.forget(node_id)
    refused = _link(hub_app, node_key, None, [_WS])
    await _one_beat(refused)
    # A key refusal ENDS the link; a transport failure never does.
    assert refused.status.state == "refused"
    assert "hub:" in (refused.status.last_error or "")


async def test_a_forward_without_the_hubs_signature_is_refused_by_the_node(pair) -> None:
    hub, hub_app, _, node_key, _, _clock = pair
    await _one_beat(_link(hub_app, node_key, hub.mint_join_token(), [_WS]))
    assert hub.owner(_WS) is not None
    # Straight at the node, bypassing the hub, with no hub-signed bearer.
    federation_node_app = _app(
        Federation(_cfg("node"), hub=None, link=None, node_key=node_key, auth_dep=lambda: None),
        SessionStore(path=node_key.path.parent / "x-auth.json"),
        routes=True,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=federation_node_app), base_url="http://node"
    ) as client:
        response = await client.get(f"/federation/forward/workspaces/{_WS}/peek")
    assert response.status_code == 401
    assert response.json()["detail"]["message"].startswith("node:")


async def test_a_known_node_id_with_the_wrong_key_cannot_register(pair) -> None:
    """Knowing a node's id is not holding its key: the signature is what admits."""
    hub, hub_app, _, node_key, _, _clock = pair
    await _one_beat(_link(hub_app, node_key, hub.mint_join_token(), [_WS]))
    node_id = (node_key.load() or ("", ""))[0]
    forged = NodeBearer.sign(node_id, "not-the-key", audience="hub")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=hub_app), base_url="http://hub"
    ) as client:
        response = await client.post(
            "/federation/register",
            json={"name": "evil", "advertise_url": "http://evil", "workspaces": [_STRANGER]},
            headers={"Authorization": f"Bearer {forged}"},
        )
    assert response.status_code == 401
    assert response.json()["detail"]["message"].startswith("hub:")
    assert hub.owner(_STRANGER) is None


def _node_app_with_link(link: PeerLink, key: NodeKey, sessions: SessionStore) -> FastAPI:
    require_session = make_require_session(auth_store=sessions, enabled=True)
    federation = Federation(
        _cfg("node"), hub=None, link=link, node_key=key, auth_dep=require_session
    )
    return _app(federation, sessions, routes=False)


async def test_node_self_service_join_status_and_hop_by_hop_ping(pair) -> None:
    """The routes `grove node join|status|ping` are shells over."""
    hub, hub_app, _, node_key, node_sessions, _clock = pair
    link = _link(hub_app, node_key, None, [_WS])
    node_app = _node_app_with_link(link, node_key, node_sessions)
    caller = {"Authorization": f"Bearer {node_sessions.mint_local('test-human')}"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=node_app), base_url="http://node"
    ) as client:
        before = (await client.post("/nodes/self/ping", headers=caller)).json()
        assert [(h["hop"], h["ok"]) for h in before["hops"]] == [
            ("resolve", True),
            ("connect", True),
            ("auth", False),
        ]
        assert before["hops"][-1]["detail"].startswith("node: no key")

        joined = await client.post(
            "/nodes/self/join", json={"token": hub.mint_join_token()}, headers=caller
        )
        assert joined.status_code == 200, joined.text
        assert joined.json()["node_id"] == (node_key.load() or ("",))[0]

        after = (await client.post("/nodes/self/ping", headers=caller)).json()
        assert all(h["ok"] for h in after["hops"]), after
        hub.forget(joined.json()["node_id"])
        refused = (await client.post("/nodes/self/ping", headers=caller)).json()
        assert (refused["hops"][-1]["hop"], refused["hops"][-1]["ok"]) == ("auth", False)
        assert refused["hops"][-1]["detail"].startswith("hub:")

        status = (await client.get("/nodes/self", headers=caller)).json()
        assert status["role"] == "node" and status["hub_url"] == _HUB_URL


def _routes_for_mail_and_digest(app: FastAPI, sessions: SessionStore, who: str) -> None:
    """Stand-ins for the real mailbox/watch/digest routes, behind the same session gate."""
    require_session = make_require_session(auth_store=sessions, enabled=True)
    gate = [Depends(require_session)]

    @app.get("/mailboxes/contacts", dependencies=gate)
    async def contacts() -> dict[str, object]:
        limit = 1000 if who == "hub" else 500
        return {"protocol_version": 2, "body_limit_bytes": limit, "contacts": [{"who": who}]}

    @app.post("/mailboxes/messages", dependencies=gate)
    async def send(request: Request) -> dict[str, object]:
        # A receipt whose `detail` names the daemon that delivered.
        return {
            "recipient": (await request.json())["recipient"],
            "stage": "delivered",
            "detail": who,
            "created_at": "2026-10-21T00:00:00Z",
        }

    @app.post("/watches", dependencies=gate)
    async def watch(request: Request) -> dict[str, object]:
        return {"registered_by": who}

    @app.get("/watches", dependencies=gate)
    async def watches() -> dict[str, object]:
        # The hub's was registered later, so a merged list puts it first.
        second = 2 if who == "hub" else 1
        return {"watches": [{"id": _HELD[who], "created_at": f"2026-10-21T00:00:0{second}Z"}]}

    @app.delete("/watches/{watch_id}", dependencies=gate)
    async def cancel(watch_id: str) -> dict[str, object]:
        if watch_id != _HELD[who]:
            raise HTTPException(status_code=404, detail={"error": "watch_not_found"})
        return {"cancelled_by": who}

    @app.post("/workspaces", dependencies=gate)
    async def create() -> dict[str, object]:
        return {"created_by": who}

    @app.get("/fleet/digest", dependencies=gate)
    async def digest() -> dict[str, object]:
        return {
            "observed_at": "2026-10-21T00:00:00Z",
            "totals": {"workspaces": 1, "by_status": {"active": 1}},
            "rows": [{"who": who}],
            "removed": [],
            "degraded_repos": [],
            "cursor": f"{who}-cursor",
            "next_page": f"{who}-page",
            "resync_required": False,
        }


@pytest.fixture
def wired(tmp_path: Path):
    """A hub and one joined node, both serving the mail/watch/digest stand-ins."""
    hub_sessions = SessionStore(path=tmp_path / "hub-auth.json")
    node_sessions = SessionStore(path=tmp_path / "node-auth.json")
    hub = Hub(
        NodeCatalogFile(tmp_path / "nodes.json"),
        unreachable_after_seconds=60,
        max_clock_skew_seconds=60,
        join_token_ttl=timedelta(minutes=5),
    )
    node_key = NodeKey(tmp_path / "node-key")
    node_app = FastAPI()
    _routes_for_mail_and_digest(node_app, node_sessions, "node")
    hub_app = FastAPI()
    _routes_for_mail_and_digest(hub_app, hub_sessions, "hub")
    hub_gate = make_require_session(auth_store=hub_sessions, enabled=True)
    # Kept on each app so a test can call what a daemon does outside the proxy.
    hub_app.state.federation = Federation(
        _cfg("hub"),
        hub=hub,
        link=None,
        node_key=None,
        auth_dep=hub_gate,
        transport=httpx.ASGITransport(app=node_app),
    )
    Federation.mount(
        hub_app.state.federation,
        hub_app,
        session_store=hub_sessions,
        authenticate_caller=hub_gate,
        resolve_create=_resolve_create,
    )
    link = _link(hub_app, node_key, hub.mint_join_token(), [_WS])
    node_gate = make_require_session(auth_store=node_sessions, enabled=True)
    node_app.state.federation = Federation(
        _cfg("node"), hub=None, link=link, node_key=node_key, auth_dep=node_gate
    )
    Federation.mount(
        node_app.state.federation,
        node_app,
        session_store=node_sessions,
        authenticate_caller=node_gate,
        resolve_create=_resolve_create,
        # The node's own identity provider signs in the people of one realm.
        keeps_person=lambda user_id: user_id.startswith(f"usr_{_NODE_REALM}"),
    )
    caller = {"Authorization": f"Bearer {hub_sessions.mint_local('test-human')}"}
    node_caller = {"Authorization": f"Bearer {node_sessions.mint_local('test-human')}"}
    return hub_app, node_app, link, caller, node_caller


async def test_mail_and_watches_reach_the_owner_and_reads_are_a_union(wired) -> None:
    hub_app, _, link, caller, _ = wired
    await _one_beat(link)
    to, stranger = _to(_WS), _to(_STRANGER)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=hub_app), base_url="http://hub"
    ) as client:
        sent = await client.post("/mailboxes/messages", json=to, headers=caller)
        assert _by(sent) == ("node", _WS)
        local = await client.post("/mailboxes/messages", json=stranger, headers=caller)
        assert _by(local) == ("hub", _STRANGER)
        watched = (await client.post("/watches", json=to, headers=caller)).json()
        assert watched == {"registered_by": "node"}
        # A hub caller's command watch is the owning node's to admit or refuse.
        command = _to(_WS, predicate={"kind": "command"})
        forwarded = (await client.post("/watches", json=command, headers=caller)).json()
        assert forwarded == {"registered_by": "node"}

        contacts = (await client.get("/mailboxes/contacts", headers=caller)).json()
        assert contacts["contacts"] == [{"who": "hub"}, {"who": "node"}]
        assert contacts["body_limit_bytes"] == 500

        digest = (await client.get("/fleet/digest", headers=caller)).json()
        assert digest["rows"] == [{"who": "hub"}, {"who": "node"}]
        assert digest["totals"]["workspaces"] == 2
        assert digest["totals"]["by_status"] == {"active": 2}
        # A cursor names ONE daemon's projection, so a union answers whole and says so.
        assert digest["next_page"] is None and digest["resync_required"] is False
        resumed = (await client.get("/fleet/digest?since=x", headers=caller)).json()
        assert resumed["resync_required"] is True

        anonymous = await client.get("/mailboxes/contacts")
        assert anonymous.status_code == 401


def _client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://daemon")


async def test_a_nodes_session_lists_the_federation_and_mails_another_host(wired) -> None:
    _, node_app, link, _, node_caller = wired
    own, elsewhere = _to(_WS), _to(_STRANGER)
    async with _client(node_app) as client:
        # A node that has not joined yet is a plain daemon: nothing goes up.
        alone = (await client.get("/mailboxes/contacts", headers=node_caller)).json()
        assert alone["contacts"] == [{"who": "node"}]
        unjoined = await client.post("/mailboxes/messages", json=elsewhere, headers=node_caller)
        assert _by(unjoined) == ("node", _STRANGER)

        await _one_beat(link)
        contacts = (await client.get("/mailboxes/contacts", headers=node_caller)).json()
        # Its own, then the hub's. The hub does not ask the asker back, or it is listed twice.
        assert contacts["contacts"] == [{"who": "node"}, {"who": "hub"}]
        assert contacts["body_limit_bytes"] == 500
        sent = await client.post("/mailboxes/messages", json=elsewhere, headers=node_caller)
        assert _by(sent) == ("hub", _STRANGER)
        kept = await client.post("/mailboxes/messages", json=own, headers=node_caller)
        assert _by(kept) == ("node", _WS)
        # The node's own gate runs before anything is sent up.
        assert (await client.post("/mailboxes/messages", json=elsewhere)).status_code == 401
        assert (await client.get("/mailboxes/contacts")).status_code == 401


async def test_a_node_keeps_mail_for_its_own_people_and_sends_the_rest_up(wired) -> None:
    _, node_app, link, _, node_caller = wired
    await _one_beat(link)
    async with _client(node_app) as client:

        async def delivered_by(user_id: str) -> str:
            body = {"recipient": {"user_id": user_id}}
            sent = await client.post("/mailboxes/messages", json=body, headers=node_caller)
            return str(sent.json()["detail"])

        # A person the node's own provider signs in reads their mail on the node.
        assert await delivered_by(f"usr_{_NODE_REALM}" + "a" * 24) == "node"
        # Anybody else, the hub's host user included, reads on the hub.
        assert await delivered_by("usr_" + "0" * 8 + "b" * 24) == "hub"


async def test_a_watch_is_registered_listed_and_cancelled_on_whichever_host_holds_it(
    wired,
) -> None:
    hub_app, node_app, link, caller, node_caller = wired
    await _one_beat(link)
    both = [_HELD["hub"], _HELD["node"]]
    async with _client(hub_app) as hub, _client(node_app) as node:
        for client, who, own in ((hub, caller, "hub"), (node, node_caller, "node")):
            # The whole list is one host's: merged, a hub's retained rows bury a node's few.
            whole = (await client.get("/watches", headers=who)).json()
            assert [watch["id"] for watch in whole["watches"]] == [_HELD[own]]
            # One workspace's watches are read across hosts, once, newest registration first.
            scoped = (await client.get(f"/watches?workspace={_WS}", headers=who)).json()
            assert [watch["id"] for watch in scoped["watches"]] == both
            # The id names no host: the daemon that holds the watch cancels it.
            for holder, watch_id in _HELD.items():
                gone = await client.delete(f"/watches/{watch_id}", headers=who)
                assert gone.json() == {"cancelled_by": holder}
            assert (await client.delete(f"/watches/{_NO_WATCH}", headers=who)).status_code == 404
        # A caller the daemon refuses is refused there, and nothing is asked of another host.
        assert (await hub.delete(f"/watches/{_HELD['node']}")).status_code == 401
        assert (await node.delete(f"/watches/{_HELD['hub']}")).status_code == 401

        # A node's watch for a recipient on another host is registered where it calls back.
        up = await node.post("/watches", json=_to(_STRANGER), headers=node_caller)
        assert up.json() == {"registered_by": "hub"}
        kept = await node.post("/watches", json=_to(_WS), headers=node_caller)
        assert kept.json() == {"registered_by": "node"}
        # Not a command: a node's key never runs one on another host.
        command = _to(_STRANGER, predicate={"kind": "command"})
        refused = await node.post("/watches", json=command, headers=node_caller)
        assert refused.status_code == 422
        assert refused.json()["detail"]["error"] == "watch_unobservable"
        assert refused.json()["detail"]["message"].startswith("hub:")


async def test_a_send_outside_the_proxy_is_carried_to_the_host_that_holds_its_recipient(
    wired,
) -> None:
    hub_app, node_app, link, _, _ = wired
    hub_side: Federation = hub_app.state.federation
    node_side: Federation = node_app.state.federation
    # A node that has not joined knows no other host.
    assert await node_side.carry(_mail(_STRANGER)) is None

    await _one_beat(link)
    to_node = await hub_side.carry(_mail(_WS))
    assert to_node is not None and to_node.detail == "node"
    to_hub = await node_side.carry(_mail(_STRANGER))
    assert to_hub is not None and to_hub.detail == "hub"
    # A recipient no other host holds is the asked daemon's own to deliver to.
    assert await hub_side.carry(_mail(_STRANGER)) is None
    assert await node_side.carry(_mail(_WS)) is None


async def test_a_nodes_key_admits_the_mailbox_on_the_hub_and_nothing_else(wired) -> None:
    hub_app, _, link, caller, _ = wired
    await _one_beat(link)
    node_id, signing_key = link.key.load() or ("", "")
    signed = {"Authorization": f"Bearer {NodeBearer.sign(node_id, signing_key, audience='hub')}"}
    forged = {"Authorization": f"Bearer {NodeBearer.sign(node_id, 'not-the-key', audience='hub')}"}
    async with _client(hub_app) as client:
        admitted = await client.get("/federation/forward/mailboxes/contacts", headers=signed)
        assert admitted.json()["contacts"] == [{"who": "hub"}]
        # Every other route stays shut to a node's key: a create, and Grove's own triggers.
        for shut in ("/workspaces", "/watches/triggers/fire"):
            create = await client.post(f"/federation/forward{shut}", json={}, headers=signed)
            assert create.status_code == 403
            assert create.json()["detail"]["message"].startswith("hub:")
        # Nor the hub's whole watch list: a node reads one workspace's watches, never all.
        whole = await client.get("/federation/forward/watches", headers=signed)
        assert whole.status_code == 403
        for refused in (forged, caller, {}):
            response = await client.get("/federation/forward/mailboxes/contacts", headers=refused)
            assert response.status_code == 401
            assert response.json()["detail"]["message"].startswith("hub:")


async def test_a_node_whose_hub_is_out_of_sight_keeps_its_own_mail_and_names_the_hub(
    wired, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, node_app, link, _, node_caller = wired
    await _one_beat(link)

    async def out_of_sight(*_args: object, **_kwargs: object) -> httpx.Response:
        raise httpx.ConnectError("hub is down")

    monkeypatch.setattr(link.client, "ask", out_of_sight)
    async with _client(node_app) as client:
        contacts = (await client.get("/mailboxes/contacts", headers=node_caller)).json()
        assert contacts["contacts"] == [{"who": "node"}]
        kept = await client.post("/mailboxes/messages", json=_to(_WS), headers=node_caller)
        assert _by(kept) == ("node", _WS)
        # Its own watches are still listed and cancelled; another host's is simply not found.
        listed = (await client.get(f"/watches?workspace={_WS}", headers=node_caller)).json()
        assert [watch["id"] for watch in listed["watches"]] == [_HELD["node"]]
        mine = await client.delete(f"/watches/{_HELD['node']}", headers=node_caller)
        assert mine.json() == {"cancelled_by": "node"}
        theirs = await client.delete(f"/watches/{_HELD['hub']}", headers=node_caller)
        assert theirs.status_code == 404
        for path in ("/mailboxes/messages", "/watches"):
            lost = await client.post(path, json=_to(_STRANGER), headers=node_caller)
            assert lost.status_code == 503
            assert lost.json()["detail"]["error"] == "hub_unreachable"
            assert lost.json()["detail"]["message"].startswith("node:")
    # A send made outside the proxy fails loudly, so a batch records it as not delivered.
    with pytest.raises(httpx.HTTPError):
        await node_app.state.federation.carry(_mail(_STRANGER))


async def test_a_draining_node_refuses_new_workspaces_only(wired) -> None:
    _, node_app, link, _, node_caller = wired
    await _one_beat(link)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=node_app), base_url="http://node"
    ) as client:
        drained = await client.post("/nodes/self/drain", json={}, headers=node_caller)
        assert drained.json()["draining"] is True
        refused = await client.post("/workspaces", headers=node_caller)
        assert refused.status_code == 409
        assert refused.json()["detail"]["error"] == "node_draining"
        # Everything else still works: running workspaces finish.
        assert (
            await client.post(
                "/mailboxes/messages",
                json={"recipient": {"workspace_id": _WS}},
                headers=node_caller,
            )
        ).status_code == 200
        await client.post("/nodes/self/drain", json={"draining": False}, headers=node_caller)
        assert (await client.post("/workspaces", headers=node_caller)).status_code == 200


async def test_a_create_at_the_hub_is_placed_on_a_node_by_project_and_selector(
    pair,
) -> None:
    hub, hub_app, hub_sessions, node_key, _, _clock = pair
    await _one_beat(_link(hub_app, node_key, hub.mint_join_token(), [_WS]))
    caller = {"Authorization": f"Bearer {hub_sessions.mint_local('test-human')}"}
    create = {"agent_name": "claude", "title": "placed", "repo_root": "/hub/only/path"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=hub_app), base_url="http://hub"
    ) as client:
        placed = await client.post(
            "/workspaces", json={**create, "selector": {"residency": "eu"}}, headers=caller
        )
        assert placed.status_code == 200, placed.text
        received = placed.json()["received"]
        # The node is told the project by name; the hub's path means nothing there.
        assert "repo_root" not in received
        assert received["project"] == _PROJECT.model_dump()
        # The hub knows the new workspace's owner before the next heartbeat.
        assert hub.owner(_CREATED) is not None

        refused = await client.post(
            "/workspaces", json={**create, "selector": {"residency": "us"}}, headers=caller
        )
        assert refused.status_code == 409
        assert refused.json()["detail"]["error"] == "placement_refused"
        assert "labels" in refused.json()["detail"]["message"]
        assert (await client.post("/workspaces", json=create)).status_code == 401

        remote = {**create, "runtime": "remote", "node": "node-a"}
        onto = await client.post(
            "/workspaces", json={**remote, "remote_runtime": "sbx"}, headers=caller
        )
        assert onto.status_code == 200, onto.text
        assert onto.json()["received"]["remote_runtime"] == "sbx"
        lacking = await client.post(
            "/workspaces", json={**remote, "remote_runtime": "gcp"}, headers=caller
        )
        assert lacking.status_code == 409
        assert "configures runtime gcp" in lacking.json()["detail"]["message"]


async def test_a_verb_on_an_unreachable_owners_workspace_is_a_typed_503(
    pair,
) -> None:
    hub, hub_app, hub_sessions, node_key, _, clock = pair
    await _one_beat(_link(hub_app, node_key, hub.mint_join_token(), [_WS]))
    clock[0] += 61  # silent past `unreachable_after_seconds`: out of sight, not gone
    caller = {"Authorization": f"Bearer {hub_sessions.mint_local('test-human')}"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=hub_app), base_url="http://hub"
    ) as client:
        unreachable = await client.get(f"/workspaces/{_WS}/peek", headers=caller)
        assert unreachable.status_code == 503
        assert unreachable.json()["detail"]["error"] == "owner_unreachable"
        # Who owns a workspace is not an anonymous caller's to learn.
        assert (await client.get(f"/workspaces/{_WS}/peek")).status_code == 401


async def test_hub_forwards_signed_in_person_and_direct_header_is_ignored(tmp_path: Path) -> None:
    """Hub-forwarded creates carry the person's issuer/subject; a direct header is ignored."""
    hub_sessions = SessionStore(path=tmp_path / "hub-auth.json")
    node_sessions = SessionStore(path=tmp_path / "node-auth.json")
    hub = Hub(
        NodeCatalogFile(tmp_path / "nodes.json"),
        unreachable_after_seconds=60,
        max_clock_skew_seconds=60,
        join_token_ttl=timedelta(minutes=5),
    )
    node_key = NodeKey(tmp_path / "node-key")
    node_gate = make_require_principal(auth_store=node_sessions, enabled=True)
    node_app = FastAPI()

    @node_app.post("/workspaces", dependencies=[Depends(node_gate)])
    async def node_create(request: Request) -> dict[str, object]:
        who = principal_of(request)
        return {
            "id": _CREATED,
            "subject": who.subject,
            "issuer": who.issuer,
            "email": who.email,
            "kind": who.kind,
        }

    node_fed = Federation(_cfg("node"), hub=None, link=None, node_key=node_key, auth_dep=node_gate)
    Federation.mount(
        node_fed,
        node_app,
        session_store=node_sessions,
        authenticate_caller=node_gate,
        resolve_create=_resolve_create,
    )

    hub_gate = make_require_principal(auth_store=hub_sessions, enabled=True)
    hub_app = FastAPI()
    hub_fed = Federation(
        _cfg("hub"),
        hub=hub,
        link=None,
        node_key=None,
        auth_dep=hub_gate,
        transport=httpx.ASGITransport(app=node_app),
    )
    Federation.mount(
        hub_fed,
        hub_app,
        session_store=hub_sessions,
        authenticate_caller=hub_gate,
        resolve_create=_resolve_create,
    )
    await _one_beat(_link(hub_app, node_key, hub.mint_join_token(), [_WS]))

    alice_token = hub_sessions.mint_human(
        "alice-browser",
        subject="sub-alice",
        issuer="https://id.example.com",
        email="alice@example.com",
    )
    create_body = {"agent_name": "claude", "title": "remote-ws", "repo_root": "/hub/repo"}
    async with _client(hub_app) as hub_client:
        # Even if the client sends a forged person header, the hub strips it and
        # sends the authenticated caller instead.
        created = await hub_client.post(
            "/workspaces",
            json=create_body,
            headers={
                "Authorization": f"Bearer {alice_token}",
                PERSON_HEADER: '{"issuer":"https://evil","subject":"mallory","email":""}',
            },
        )
    assert created.status_code == 200, created.text
    assert created.json() == {
        "id": _CREATED,
        "subject": "sub-alice",
        "issuer": "https://id.example.com",
        "email": "alice@example.com",
        "kind": "human",
    }

    # Direct request to the node with a client-supplied x-grove-person header is ignored.
    node_local = node_sessions.mint_local("direct-local")
    async with _client(node_app) as node_client:
        direct = await node_client.post(
            "/workspaces",
            json=create_body,
            headers={
                "Authorization": f"Bearer {node_local}",
                PERSON_HEADER: '{"issuer":"https://evil","subject":"mallory","email":""}',
            },
        )
    assert direct.status_code == 200, direct.text
    assert direct.json()["subject"] == "local"
    assert direct.json()["issuer"] == ""
    assert direct.json()["kind"] == "local"


def test_recipient_reads_user_id_and_merge_contacts_dedupes_people() -> None:
    """Person recipients route via user_id, and duplicate person rows collapse on merge."""
    alice = HumanMailboxAddress.of("https://id.example.com", "alice")
    body = f'{{"recipient": {{"user_id": "{alice.user_id}"}}}}'.encode()
    assert _recipient(body) == alice.user_id

    person_row = {
        "address": {"user_id": alice.user_id},
        "display_name": "alice@example.com",
        "provider": "person",
        "runtime": "human",
        "live": True,
    }
    hub_ws = {
        "address": {"workspace_id": _WS, "agent": ""},
        "display_name": "hub-ws",
        "provider": "claude_code",
        "runtime": "host",
        "live": True,
    }
    node_ws = {
        "address": {"workspace_id": _STRANGER, "agent": ""},
        "display_name": "node-ws",
        "provider": "codex",
        "runtime": "host",
        "live": True,
    }
    merged = _merge_contacts(
        {"body_limit_bytes": 65536, "contacts": [hub_ws, person_row]},
        [{"body_limit_bytes": 65536, "contacts": [node_ws, dict(person_row)]}],
        "",
    )
    assert len(merged["contacts"]) == 3
    people = [c for c in merged["contacts"] if "user_id" in c["address"]]
    assert people == [person_row]


async def test_person_sender_to_node_workspace_is_refused_on_hub_not_forwarded(
    pair, tmp_path: Path
) -> None:
    """Hub refuses a person-sent POST /mailboxes/messages locally (403) without forwarding."""
    hub, hub_app, hub_sessions, node_key, _, _clock = pair
    ws_store = JsonWorkspaceStore(path=tmp_path / "state.json")
    lifecycle = _LifecycleRunner()
    hub_app.include_router(
        MailboxRouter(
            owners=NativeOwnerRegistry(),
            registry=RepoRegistry(cfg=GroveConfig(), store=ws_store),
            store=ws_store,
            auth_dep=make_require_session(auth_store=hub_sessions, enabled=True),
            lifecycle=lifecycle,
        ).router()
    )
    await _one_beat(_link(hub_app, node_key, hub.mint_join_token(), [_WS]))
    assert hub.owner(_WS) is not None

    alice = HumanMailboxAddress.of("https://id.example.com", "alice")
    caller = {"Authorization": f"Bearer {hub_sessions.mint_local('test-human')}"}
    payload = {
        "sender": {"user_id": alice.user_id},
        "recipient": {"workspace_id": _WS, "agent": ""},
        "subject": "Spoofed",
        "body": "Must not reach the node as a hub handoff.",
    }
    try:
        async with _client(hub_app) as client:
            for path in ("/mailboxes/messages", "/mailboxes/messages?node=node-a"):
                response = await client.post(path, json=payload, headers=caller)
                assert response.status_code == 403, response.text
                assert response.json()["detail"]["error"] == "sender_not_allowed"
    finally:
        lifecycle.shutdown()
