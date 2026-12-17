"""Request shaping for the workspace verbs the CLI sends to a hub daemon."""

from __future__ import annotations

import json

import httpx

from grove.client import BackendConfig, GroveClient


async def test_fork_and_the_control_verbs_use_the_daemons_routes() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(204)

    client = GroveClient(BackendConfig(label="verbs"))
    client._http = httpx.AsyncClient(
        base_url="http://daemon.test", transport=httpx.MockTransport(handler)
    )
    try:
        await client.invoke_control("ws-1", "compact")
        await client.switch_model("ws-1", "opus")
    finally:
        await client.close()

    assert [(r.method, r.url.path, json.loads(r.content)) for r in requests] == [
        ("POST", "/workspaces/ws-1/controls/invoke", {"name": "compact"}),
        ("POST", "/workspaces/ws-1/controls/model", {"model": "opus"}),
    ]
