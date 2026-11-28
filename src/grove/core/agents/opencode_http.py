"""Read-only client for one OpenCode 2 server somebody named.

The adapter reads OpenCode's SQLite database by default. This client is the
alternative for a host whose database is somewhere Grove cannot open: it reads
the same messages over the server's ``/api`` routes. Only transport failures
become ``None``; payloads stay raw dictionaries for the adapter to normalize.

**A server address is supplied, never guessed.** ``opencode serve`` runs on a
port it picks and behind a per-launch password, so no fixed address identifies
a server, and an unreachable bounded GET measured 45 ms, which the ~1 Hz
activity tick would pay per session per read. So :meth:`for_reads` returns
``None`` unless an address is configured, and every caller then reads the
database.
"""

from __future__ import annotations

import os
from typing import Any

import httpx
from loguru import logger

from grove.core.agents.opencode_wire import ModelRef, Route, SessionVerb


class OpenCodeClient:
    """Bounded read-only access to one OpenCode server's ``/api`` surface.

    Args:
        base_url: The server's address. Credentials ride in its userinfo
            (``http://opencode:secret@127.0.0.1:4096``).
        timeout_seconds: The longest one read may take.
        client: An existing HTTP client to reuse; ``None`` opens one per read.
    """

    BASE_URL_ENV = "GROVE_OPENCODE_SERVER_URL"
    """Names a reachable OpenCode server. Absent means "read the database"."""

    DEFAULT_TIMEOUT_SECONDS = 0.5
    PAGE_SIZE = 200
    """Messages asked for per page; a shorter page is the last one."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        client: httpx.Client | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout_seconds = timeout_seconds
        self._client = client

    @classmethod
    def for_reads(cls) -> OpenCodeClient | None:
        """The configured client.

        Returns:
            A client for the named server, or ``None`` when none is configured.
        """
        base_url = os.environ.get(cls.BASE_URL_ENV, "").strip()
        return cls(base_url) if base_url else None

    def messages(self, session_id: str) -> list[dict[str, Any]] | None:
        """One session's messages, oldest first, following the server's pages.

        Args:
            session_id: The session to read.

        Returns:
            The messages in the API's shape, or ``None`` when the server is
            unreachable or answered something that is not a message list.
        """
        out: list[dict[str, Any]] = []
        params: dict[str, str] = {"order": "asc", "limit": str(self.PAGE_SIZE)}
        while True:
            body = self._get(Route.verb(session_id, SessionVerb.MESSAGE), params)
            page = body.get("data") if isinstance(body, dict) else None
            if not isinstance(page, list):
                return None
            out.extend(item for item in page if isinstance(item, dict))
            cursor = body.get("cursor") if isinstance(body, dict) else None
            following = cursor.get("next") if isinstance(cursor, dict) else None
            # The server hands back a cursor even on the last page, so a short
            # page is what ends the walk.
            if len(page) < self.PAGE_SIZE or not isinstance(following, str) or not following:
                return out
            params = {**params, "cursor": following}

    def descendants(self, session_id: str) -> dict[str, str] | None:
        """Every sub-agent session under one session, by the server's parent edge.

        Args:
            session_id: The root session.

        Returns:
            ``child_id → parent_id`` for the whole subtree, or ``None`` when the
            server is unreachable.
        """
        pending = [session_id]
        seen = {session_id}
        descendants: dict[str, str] = {}
        while pending:
            parent = pending.pop()
            body = self._get(Route.SESSION, {"parentID": parent})
            children = body.get("data") if isinstance(body, dict) else None
            if not isinstance(children, list):
                return None
            for child in children:
                child_id = child.get("id") if isinstance(child, dict) else None
                if not isinstance(child_id, str) or not child_id or child_id in seen:
                    continue
                seen.add(child_id)
                descendants[child_id] = parent
                pending.append(child_id)
        return descendants

    def models(self) -> tuple[str, ...] | None:
        """The ``provider/model`` ids the server can run.

        Returns:
            The ids in the server's order, or ``None`` when it is unreachable.
        """
        body = self._get(Route.MODEL, {})
        catalog = body.get("data") if isinstance(body, dict) else None
        if not isinstance(catalog, list):
            return None
        refs = (ModelRef.from_wire(entry) for entry in catalog)
        return tuple(ref.selector for ref in refs if ref is not None)

    def _get(self, path: str, params: dict[str, str]) -> object | None:
        """One bounded GET.

        Args:
            path: The route to read.
            params: Its query parameters.

        Returns:
            The decoded JSON body, or ``None`` on any transport or decode failure.
        """
        try:
            if self._client is not None:
                response = self._client.get(path, params=params)
            else:
                with httpx.Client(base_url=self._base_url, timeout=self._timeout_seconds) as client:
                    response = client.get(path, params=params)
            response.raise_for_status()
            body: object = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.debug("OpenCode HTTP read {} failed: {}", path, exc)
            return None
        return body
