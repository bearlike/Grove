"""The HTTP calls a hub makes to one of its nodes, each under a hub-signed bearer.

The mirror of :class:`grove.core.federation.link.HubClient`. Every call lands on
the node's ``/federation/forward/…`` prefix, the only way in from a hub, so one
place builds the address and signs it for a forwarded verb, a read and a stream.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from loguru import logger

from grove.core.federation.keys import NodeBearer, NodeRecord

FORWARD_PREFIX = "/federation/forward"
"""Where a node admits a hub-signed request, ahead of the path it stands for."""


class NodeClient:
    """Reach a node's ordinary routes from its hub.

    Args:
        timeout_seconds: Bound on connecting and on each read. A forwarded
            stream's reads are unbounded, because a quiet stream is not a dead
            one; the node's own event stream keeps the bound, because its
            heartbeat means a silent read is a dead connection.
        transport: Replaces the network in tests; ``None`` uses the real one.
    """

    def __init__(
        self, *, timeout_seconds: float, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._timeout = timeout_seconds
        self._transport = transport

    def url(self, node: NodeRecord, path: str, query: str = "") -> str:
        """Where ``path`` lives on ``node``, query string included."""
        base = f"{node.advertise_url.rstrip('/')}{FORWARD_PREFIX}{path}"
        return f"{base}?{query}" if query else base

    def headers(self, node: NodeRecord) -> dict[str, str]:
        """A fresh hub-signed bearer for ``node``; a signature ages, so never reuse one."""
        bearer = NodeBearer.sign(node.node_id, node.signing_key, audience="node")
        return {"authorization": f"Bearer {bearer}"}

    def session(self, *, streaming: bool = False) -> httpx.AsyncClient:
        """An HTTP client bound to this hub's transport; the caller closes it.

        Args:
            streaming: Lift the read timeout, for a body that never ends.
        """
        timeout = httpx.Timeout(self._timeout, read=None) if streaming else self._timeout
        return httpx.AsyncClient(timeout=timeout, transport=self._transport)

    async def read(self, node: NodeRecord, path: str, query: str = "") -> Any:
        """One node's JSON answer to a GET.

        Returns:
            The parsed body, or ``None`` when the node could not give one. A
            node that fails is skipped and logged, never an error for a read
            that spans nodes.
        """
        try:
            async with self.session() as client:
                response = await client.get(self.url(node, path, query), headers=self.headers(node))
        except httpx.HTTPError as exc:
            logger.info("federation: {} from node {} failed: {}", path, node.name, exc)
            return None
        if response.status_code != 200:
            logger.info(
                "federation: {} from node {} answered {}", path, node.name, response.status_code
            )
            return None
        return response.json()

    @asynccontextmanager
    async def events(self, node: NodeRecord, path: str) -> AsyncIterator[AsyncIterator[str]]:
        """Open ``path`` on ``node`` as a server-sent event stream.

        Yields:
            The ``data:`` payload of each frame, in order. Comment frames and
            frames with no data are dropped, as a browser drops them.

        Raises:
            httpx.HTTPError: The node refused the stream, the transport failed,
                or no byte arrived within the timeout (``httpx.ReadTimeout``).
        """
        # The node sends a heartbeat every 15 s, so a silent read means the
        # connection is dead. After a network change it can stay half-open with
        # no reset, and without a read bound the hub would wait on it forever.
        async with (
            self.session() as client,
            client.stream(
                "GET",
                self.url(node, path),
                headers={**self.headers(node), "accept": "text/event-stream"},
            ) as response,
        ):
            response.raise_for_status()
            yield _frames(response)


async def _frames(response: httpx.Response) -> AsyncIterator[str]:
    """Each frame's joined ``data:`` lines; a blank line ends a frame."""
    data: list[str] = []
    async for line in response.aiter_lines():
        if line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
        elif not line and data:
            yield "\n".join(data)
            data = []
        elif not line:
            data = []


__all__ = ["FORWARD_PREFIX", "NodeClient"]
