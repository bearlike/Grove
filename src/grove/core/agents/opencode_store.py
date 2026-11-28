"""Read-only access to OpenCode 2's shared SQLite database.

OpenCode keeps every session on the host in one ``opencode.db``. This module
answers "what does that database hold" in the shape the server's own API
returns, so the transcript parser reads one message shape whichever source
answered. Grove never writes to it.

OpenCode 2 writes ``session_v2`` / ``session_message`` / ``session_part``. The
OpenCode 1 tables (``session`` / ``message`` / ``part``) stay behind as stale
copies: sessions created before the upgrade are migrated into the new tables,
so nothing here reads the old ones.
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from loguru import logger

from grove.core.agents.opencode_wire import STORE_UPDATED_KEY
from grove.core.agents.transcript_scope import config_dir_override


class OpenCodeHome:
    """Where OpenCode keeps its one database and its user configuration."""

    @staticmethod
    def config_dir() -> Path:
        """The user configuration directory: ``opencode.json``, skills, commands.

        Returns:
            ``OPENCODE_CONFIG_DIR`` when set, else ``opencode`` under
            ``XDG_CONFIG_HOME`` or ``~/.config``, whether or not it exists yet.
        """
        explicit = os.environ.get("OPENCODE_CONFIG_DIR", "").strip()
        if explicit:
            return Path(explicit).expanduser()
        base = os.environ.get("XDG_CONFIG_HOME", "").strip()
        return (Path(base).expanduser() if base else Path.home() / ".config") / "opencode"

    @staticmethod
    def database_path() -> Path:
        """The database under ``XDG_DATA_HOME`` or OpenCode's default data home.

        ``OPENCODE_CONFIG_DIR`` controls configuration discovery, not this
        store; the database follows ``XDG_DATA_HOME``.

        Returns:
            The path OpenCode writes, whether or not it exists yet.
        """
        override = config_dir_override("XDG_DATA_HOME")
        base = (override if override is not None else os.environ.get("XDG_DATA_HOME", "")).strip()
        data_home = Path(base).expanduser() if base else Path.home() / ".local" / "share"
        return data_home / "opencode" / "opencode.db"


class OpenCodeStore:
    """Bounded read-only queries, each returning plain rows or API-shaped messages."""

    _SESSION_COLUMNS = (
        "id, parent_id, directory, title, model, cost, tokens_input, tokens_output, "
        "tokens_cache_read, tokens_cache_write, time_created, time_updated"
    )

    @classmethod
    @contextlib.contextmanager
    def _connect(cls) -> Iterator[sqlite3.Connection]:
        """Open the database read-only.

        Yields:
            A connection whose rows are addressable by column name.

        Raises:
            sqlite3.OperationalError: The database file does not exist.
        """
        path = OpenCodeHome.database_path()
        if not path.is_file():
            raise sqlite3.OperationalError("OpenCode database does not exist")
        # `immutable=1` would skip the live server's WAL and hide fresh messages.
        # `mode=ro` prevents Grove writes while keeping SQLite's WAL view.
        with contextlib.closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            yield conn

    @classmethod
    def sessions(cls, *, directory: Path | None = None) -> list[sqlite3.Row]:
        """Top-level sessions, newest first.

        A sub-agent is a session of its own with a ``parent_id``. It belongs to
        its parent's fleet, so it is never listed as a session a workspace
        could adopt.

        Args:
            directory: Only sessions located in this directory; ``None`` lists
                every top-level session on the host.

        Returns:
            The matching rows, or ``[]`` when the database is missing or unreadable.
        """
        sql = f"SELECT {cls._SESSION_COLUMNS} FROM session_v2 WHERE parent_id IS NULL"
        args: tuple[str, ...] = ()
        if directory is not None:
            # OpenCode records the canonical path, and a worktree is often
            # reached through a symlink (`/tmp` on macOS), so match either.
            sql += " AND directory IN (?, ?)"
            args = (str(directory), str(directory.resolve()))
        sql += " ORDER BY time_updated DESC, id"
        try:
            with cls._connect() as conn:
                return list(conn.execute(sql, args).fetchall())
        except sqlite3.Error as exc:
            logger.debug("OpenCode session query failed: {}", exc)
            return []

    @classmethod
    def session(cls, session_id: str) -> sqlite3.Row | None:
        """One session by id, child sessions included.

        Args:
            session_id: The ``ses_…`` id to look up.

        Returns:
            The row, or ``None`` when no such session is recorded.
        """
        try:
            with cls._connect() as conn:
                row = conn.execute(
                    f"SELECT {cls._SESSION_COLUMNS} FROM session_v2 WHERE id = ?", (session_id,)
                ).fetchone()
        except sqlite3.Error as exc:
            logger.debug("OpenCode session query for {} failed: {}", session_id, exc)
            return None
        return row if isinstance(row, sqlite3.Row) else None

    @classmethod
    def messages(cls, session_id: str) -> list[dict[str, Any]]:
        """One session's messages, oldest first, in the API's own shape.

        The database splits what the API returns whole: a message row holds
        everything but its content, and each content entry is a part row. They
        are joined back here. A message that arrived through an import is the
        exception, and keeps its content in the message row.

        Args:
            session_id: The session whose messages to read.

        Returns:
            ``{id, type, …, content: [...]}`` per message, or ``[]`` when the
            session has none or the database is unreadable.
        """
        try:
            with cls._connect() as conn:
                rows = conn.execute(
                    "SELECT id, type, data, time_updated FROM session_message "
                    "WHERE session_id = ? ORDER BY seq, time_created, id",
                    (session_id,),
                ).fetchall()
                parts = conn.execute(
                    "SELECT message_id, data, time_updated FROM session_part "
                    "WHERE session_id = ? ORDER BY message_id, ordinal",
                    (session_id,),
                ).fetchall()
        except sqlite3.Error as exc:
            logger.debug("OpenCode message query for {} failed: {}", session_id, exc)
            return []
        content: dict[str, list[dict[str, Any]]] = {}
        # A part is written after its message row: a tool call that starts, or
        # comes back, moves only the part.
        updated: dict[str, int] = {row["id"]: row["time_updated"] or 0 for row in rows}
        for part in parts:
            content.setdefault(part["message_id"], []).append(cls._json(part["data"]))
            updated[part["message_id"]] = max(
                updated.get(part["message_id"], 0), part["time_updated"] or 0
            )
        messages: list[dict[str, Any]] = []
        for row in rows:
            data = cls._json(row["data"])
            # An imported message has no part rows: the server stores its
            # content inside the message row, exactly as the import carried it.
            inline = data.get("content")
            messages.append(
                {
                    **data,
                    "id": row["id"],
                    "type": row["type"],
                    "content": content.get(row["id"])
                    or (inline if isinstance(inline, list) else []),
                    STORE_UPDATED_KEY: updated[row["id"]],
                }
            )
        return messages

    @classmethod
    def signature(cls, session_id: str) -> tuple[int, ...] | None:
        """A cheap value that changes whenever one session's transcript does.

        The database is shared, so its files move on every session's writes and
        say nothing about this one. Row counts and the newest update time of
        the session's messages and parts do: measured at 4 ms against 115 ms
        for reading a 12,000 message session whole.

        Args:
            session_id: The session to fingerprint.

        Returns:
            Counts and newest update times, or ``None`` when the database is
            unreadable and nothing may be assumed unchanged.
        """
        try:
            with cls._connect() as conn:
                row = conn.execute(
                    "SELECT "
                    "(SELECT count(*) FROM session_message WHERE session_id = ?1), "
                    "(SELECT max(time_updated) FROM session_message WHERE session_id = ?1), "
                    "(SELECT count(*) FROM session_part WHERE session_id = ?1), "
                    "(SELECT max(time_updated) FROM session_part WHERE session_id = ?1)",
                    (session_id,),
                ).fetchone()
        except sqlite3.Error as exc:
            logger.debug("OpenCode signature query for {} failed: {}", session_id, exc)
            return None
        return tuple(value or 0 for value in row)

    @classmethod
    def inbox(cls, session_id: str) -> list[sqlite3.Row]:
        """What OpenCode holds for one session and has not delivered yet.

        A prompt sits in ``session_inbox`` from the moment the server accepts
        it until the agent takes it, and the row is removed on delivery.
        Measured on 2.4.3 behind an 18 second tool call: a ``steer`` item left
        when the call returned, a ``queue`` item when the whole run ended.

        Args:
            session_id: The session whose inbox to read.

        Returns:
            ``type``, ``payload``, ``delivery`` and ``time_created`` per item,
            in the order OpenCode will deliver them. ``[]`` when nothing waits
            or the database is unreadable.
        """
        try:
            with cls._connect() as conn:
                return list(
                    conn.execute(
                        "SELECT type, payload, delivery, time_created FROM session_inbox "
                        "WHERE session_id = ? ORDER BY enqueued_seq, time_created, id",
                        (session_id,),
                    ).fetchall()
                )
        except sqlite3.Error as exc:
            logger.debug("OpenCode inbox query for {} failed: {}", session_id, exc)
            return []

    @classmethod
    def json(cls, raw: object) -> dict[str, Any]:
        """Decode one JSON column for a caller outside this class.

        Args:
            raw: The column's text.

        Returns:
            The decoded object, or ``{}`` for anything that is not one.
        """
        return cls._json(raw)

    @classmethod
    def descendants(cls, session_id: str) -> dict[str, str]:
        """Every sub-agent session under one session, by its recorded parent edge.

        A fork carries ``fork_session_id`` and no ``parent_id``, so a forked
        session is never counted as a sub-agent of its source.

        Args:
            session_id: The root session.

        Returns:
            ``child_id → parent_id`` for the whole subtree; ``{}`` when it has
            no children or the database is unreadable.
        """
        try:
            with cls._connect() as conn:
                rows = conn.execute(
                    "SELECT id, parent_id FROM session_v2 WHERE parent_id IS NOT NULL"
                ).fetchall()
        except sqlite3.Error as exc:
            logger.debug("OpenCode child-session query for {} failed: {}", session_id, exc)
            return {}
        children: dict[str, list[str]] = {}
        for row in rows:
            children.setdefault(row["parent_id"], []).append(row["id"])
        pending = [session_id]
        seen = {session_id}
        out: dict[str, str] = {}
        while pending:
            parent = pending.pop()
            for child in children.get(parent, []):
                if child in seen:
                    continue
                seen.add(child)
                out[child] = parent
                pending.append(child)
        return out

    @staticmethod
    def _json(raw: object) -> dict[str, Any]:
        """Decode one JSON column.

        Args:
            raw: The column's text.

        Returns:
            The decoded object, or ``{}`` for anything that is not one.
        """
        if not isinstance(raw, str):
            return {}
        try:
            value = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        return value if isinstance(value, dict) else {}
