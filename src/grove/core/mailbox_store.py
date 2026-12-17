"""The mail Grove keeps: conversations between one person and one workspace agent.

Mail between two agents is delivered and forgotten. A letter with a person at
one end is kept here so that person can read it later, in one SQLite file in
the state directory. People read mail on the daemon they sign in to; a joined
node keeps mail for its own identity provider's users.

Core conversation metadata is kept on the conversation row and updated in the
same transaction as the letter that changed it, so a page of the inbox is one
indexed range scan plus one bounded indexed scan over ``messages`` for the
page's file previews and open-question status (without reading bodies), and the
unread figure is a count over a partial index.
"""

from __future__ import annotations

import base64
import json
import re
import sqlite3
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from itertools import groupby
from operator import itemgetter
from pathlib import Path
from typing import Any, Final

from pydantic import TypeAdapter

from grove.core import paths
from grove.core.contracts.inbox import (
    InboxConversationView,
    InboxDirection,
    InboxListView,
    InboxMessageView,
    InboxModifyRequest,
    InboxThreadView,
    InboxViewName,
)
from grove.core.contracts.mailboxes import (
    HumanMailboxAddress,
    InboxPayload,
    MailboxAddress,
    MailboxFile,
    MailboxSendRequest,
)
from grove.core.errors import GroveError

_FILES_ADAPTER: Final[TypeAdapter[list[MailboxFile]]] = TypeAdapter(list[MailboxFile])
_CURSOR_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9_-]+$")
_MAX_FILE_PREVIEWS: Final[int] = 2
_CONVERSATION_COLUMNS: Final[str] = (
    "thread_id, workspace_id, agent, workspace_title, subject, labels, "
    "pinned, archived_at, messages, incoming, outgoing, unread, files, "
    "last_direction, last_is_reply, preview, last_at"
)


class MailboxThreadInvalid(GroveError):
    """A letter named a parent that is not in this person's conversation with that agent."""


def _utc_now() -> datetime:
    """Return the current UTC timestamp."""
    return datetime.now(UTC)


def _format_ts(value: datetime) -> str:
    """Format a datetime as a fixed-width UTC ISO-8601 string for lexicographic sorting.

    Args:
        value: Timestamp to format. Naive values are treated as UTC.

    Returns:
        ISO-8601 UTC string with microsecond precision.
    """
    utc = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    return utc.isoformat(timespec="microseconds")


def _encode_labels(labels: Sequence[str]) -> str:
    """Encode labels as space-padded tokens for whole-word LIKE filtering.

    Args:
        labels: Label strings to encode. Duplicate values are collapsed in order.

    Returns:
        A single space when empty, or ``" a b "`` around the unique labels.
    """
    unique = list(dict.fromkeys(labels))
    return f" {' '.join(unique)} " if unique else " "


def _escape_like(text: str) -> str:
    """Escape SQLite LIKE wildcards so user text matches literally.

    Args:
        text: Raw user substring.

    Returns:
        String safe to place inside a ``LIKE ... ESCAPE '\\'`` pattern.
    """
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# A letter body is Markdown and a list row shows plain text. A fenced block
# (code, a mermaid diagram) is dropped whole. Underscores stay: they are far
# more often part of an identifier than emphasis.
_FENCED_BLOCK = re.compile(r"```.*?(?:```|\Z)", re.DOTALL)
_MARKDOWN_MARKS = re.compile(r"^\s{0,3}(?:#{1,6}|>|[-*+]|\d+[.)])\s+|[*`~]+", re.MULTILINE)


def _preview(body: str, limit: int) -> str:
    """Build a single-line plain text preview bounded to ``limit`` characters.

    Args:
        body: Raw letter body, written as Markdown.
        limit: Maximum character length.

    Returns:
        The start of ``body`` without fenced blocks or Markdown marks, with
        whitespace collapsed. Empty when the body is only a fenced block.
    """
    text = _MARKDOWN_MARKS.sub("", _FENCED_BLOCK.sub(" ", body))
    return " ".join(text.split())[:limit]


def _encode_cursor(pinned: int, last_at: str, thread_id: str) -> str:
    """Encode the keyset position of the last row on a page.

    Args:
        pinned: Pinned integer flag (0 or 1).
        last_at: Stored ISO-8601 timestamp string.
        thread_id: Conversation id.

    Returns:
        Opaque URL-safe base64 token.
    """
    raw = json.dumps([pinned, last_at, thread_id], separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(token: str) -> tuple[int, str, str]:
    """Decode a cursor issued by :func:`_encode_cursor`.

    Args:
        token: Opaque cursor token from a previous page.

    Returns:
        ``(pinned, last_at, thread_id)`` keyset tuple.

    Raises:
        ValueError: ``token`` is malformed or carries invalid field types.
    """
    if not _CURSOR_TOKEN_RE.fullmatch(token):
        raise ValueError("invalid cursor")
    try:
        padded = token + "=" * (-len(token) % 4)
        raw = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
    except (ValueError, json.JSONDecodeError) as exc:
        raise ValueError("invalid cursor") from exc
    if (
        isinstance(raw, list)
        and len(raw) == 3
        and isinstance(raw[0], int)
        and not isinstance(raw[0], bool)
        and raw[0] in (0, 1)
        and isinstance(raw[1], str)
        and raw[1]
        and isinstance(raw[2], str)
        and raw[2]
    ):
        return raw[0], raw[1], raw[2]
    raise ValueError("invalid cursor")


def _direction(value: str) -> InboxDirection:
    """Narrow a stored direction column value to :data:`InboxDirection`.

    Args:
        value: Stored direction text.

    Returns:
        ``"in"`` or ``"out"``.

    Raises:
        ValueError: Stored value is neither ``"in"`` nor ``"out"``.
    """
    if value == "in":
        return "in"
    if value == "out":
        return "out"
    raise ValueError(f"unexpected direction {value!r}")


def _append_unique_files(
    dest: list[MailboxFile],
    seen: set[tuple[str, str]],
    files: Sequence[MailboxFile],
) -> None:
    """Append up to ``_MAX_FILE_PREVIEWS`` distinct files into ``dest``."""
    for item in files:
        key = (item.source, item.id)
        if key in seen:
            continue
        seen.add(key)
        dest.append(item)
        if len(dest) >= _MAX_FILE_PREVIEWS:
            return


def _conversation_view(
    row: tuple[Any, ...],
    *,
    file_previews: Sequence[MailboxFile] = (),
    needs_answer: bool = False,
) -> InboxConversationView:
    """Build an :class:`InboxConversationView` from a row matching ``_CONVERSATION_COLUMNS``.

    Args:
        row: SQLite row tuple.
        file_previews: Up to two distinct resolved files from the thread.
        needs_answer: Whether the newest question letter in the thread is unanswered.

    Returns:
        Populated conversation view.
    """
    (
        thread_id,
        workspace_id,
        agent,
        workspace_title,
        subject,
        labels,
        pinned,
        archived_at,
        messages,
        incoming,
        _outgoing,
        unread,
        files,
        last_direction,
        last_is_reply,
        preview,
        last_at,
    ) = row
    return InboxConversationView(
        thread_id=str(thread_id),
        workspace=MailboxAddress(workspace_id=str(workspace_id), agent=str(agent)),
        workspace_title=str(workspace_title),
        subject=str(subject),
        labels=str(labels).split(),
        pinned=bool(pinned),
        archived=archived_at is not None,
        messages=int(messages),
        incoming=int(incoming),
        unread=int(unread),
        files=int(files),
        file_previews=list(file_previews),
        needs_answer=needs_answer,
        last_direction=_direction(str(last_direction)),
        last_is_reply=bool(last_is_reply),
        preview=str(preview),
        last_at=datetime.fromisoformat(str(last_at)),
    )


class MailboxStore:
    """One person's conversations per ``user_id``, in one SQLite file.

    Follows ``NoteStore``: a short-lived connection per call, the schema created
    on first use, the file mode ``0600``. Every method blocks, so a route calls
    it through ``asyncio.to_thread``.
    """

    #: The longest preview a conversation row keeps of its newest letter.
    PREVIEW_CHARS = 200
    #: The most conversations one page returns.
    PAGE_MAX = 100

    _SCHEMA: Final[str] = """
    CREATE TABLE IF NOT EXISTS conversations (
        thread_id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        workspace_id TEXT NOT NULL,
        agent TEXT NOT NULL DEFAULT '',
        workspace_title TEXT NOT NULL,
        subject TEXT NOT NULL,
        labels TEXT NOT NULL DEFAULT ' ',
        pinned INTEGER NOT NULL DEFAULT 0,
        archived_at TEXT,
        last_at TEXT NOT NULL,
        messages INTEGER NOT NULL,
        incoming INTEGER NOT NULL,
        outgoing INTEGER NOT NULL,
        unread INTEGER NOT NULL,
        files INTEGER NOT NULL,
        last_direction TEXT NOT NULL,
        last_is_reply INTEGER NOT NULL,
        preview TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS messages (
        id TEXT PRIMARY KEY,
        thread_id TEXT NOT NULL,
        in_reply_to TEXT,
        direction TEXT NOT NULL,
        body TEXT NOT NULL,
        inbox TEXT,
        files TEXT,
        created_at TEXT NOT NULL,
        read_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_conversations_list
        ON conversations (user_id, pinned DESC, last_at DESC, thread_id DESC);
    CREATE INDEX IF NOT EXISTS idx_conversations_unread
        ON conversations (user_id)
        WHERE unread > 0 AND archived_at IS NULL AND incoming > 0;
    -- SQLite appends rowid to every index entry, so (thread_id, created_at)
    -- serves ORDER BY created_at, rowid without a temp B-tree sort.
    CREATE INDEX IF NOT EXISTS idx_messages_thread
        ON messages (thread_id, created_at);
    """

    def __init__(
        self,
        path: Path | None = None,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        """Bind the store to its file.

        Args:
            path: The SQLite file. ``None`` uses ``paths.mailbox_path()``.
            clock: Callable returning the current time for ``modify``.
                ``None`` uses UTC now.
        """
        self._path = path if path is not None else paths.mailbox_path()
        self._clock = clock if clock is not None else _utc_now

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """One connection for one store call, as one transaction.

        Yields:
            A connection whose work commits on a clean exit and rolls back on a raise.
        """
        paths.ensure_dir(self._path.parent)
        # Created 0600 before SQLite opens it: SQLite would create it under the
        # umask, and the state directory is world-traversable.
        self._path.touch(mode=0o600, exist_ok=True)
        with closing(sqlite3.connect(self._path)) as conn, conn:
            conn.executescript(self._SCHEMA)
            yield conn

    def add(
        self,
        message_id: str,
        request: MailboxSendRequest,
        *,
        files: Sequence[MailboxFile] = (),
        workspace_title: str = "",
        at: datetime,
    ) -> str:
        """Keep one delivered letter and update its conversation.

        The person is ``request.person`` and the direction follows from which end
        they are. A letter without ``in_reply_to`` starts a conversation whose id
        is ``message_id``. An incoming letter clears the archive flag. Labels are
        taken from the first letter only.

        Args:
            message_id: The delivered letter's id.
            request: The letter. One end must be a person.
            files: The files it carried, as resolved at delivery.
            workspace_title: The workspace's title now, kept for the list row.
                Empty keeps the title already stored.
            at: When it was delivered.

        Returns:
            The conversation's ``thread_id``.

        Raises:
            ValueError: Neither end of ``request`` is a person.
            MailboxThreadInvalid: ``in_reply_to`` is not a letter in a conversation
                between this person and this agent slot.
        """
        person = request.person
        if person is None:
            raise ValueError("mail must have a person at one end")
        user_id = person.user_id
        direction: InboxDirection = (
            "in" if isinstance(request.recipient, HumanMailboxAddress) else "out"
        )
        workspace = request.workspace
        at_iso = _format_ts(at)
        read_at_iso = None if direction == "in" else at_iso
        inbox_json = request.inbox.model_dump_json() if request.inbox is not None else None
        files_json = _FILES_ADAPTER.dump_json(list(files)).decode("utf-8") if files else None
        file_count = len(files)
        preview = _preview(request.body, self.PREVIEW_CHARS)
        is_in = 1 if direction == "in" else 0
        is_out = 1 - is_in

        with self._connect() as conn:
            existing = conn.execute(
                "SELECT thread_id FROM messages WHERE id = ?",
                (message_id,),
            ).fetchone()
            if existing is not None:
                return str(existing[0])

            if request.in_reply_to is None:
                thread_id = message_id
                labels = _encode_labels(request.inbox.labels if request.inbox is not None else ())
                conn.execute(
                    """
                    INSERT INTO conversations (
                        thread_id, user_id, workspace_id, agent, workspace_title,
                        subject, labels, pinned, archived_at, last_at,
                        messages, incoming, outgoing, unread, files,
                        last_direction, last_is_reply, preview
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, 0, NULL, ?, 1, ?, ?, ?, ?, ?, 0, ?)
                    """,
                    (
                        thread_id,
                        user_id,
                        workspace.workspace_id,
                        workspace.agent,
                        workspace_title,
                        request.subject,
                        labels,
                        at_iso,
                        is_in,
                        is_out,
                        is_in,
                        file_count,
                        direction,
                        preview,
                    ),
                )
            else:
                parent = conn.execute(
                    """
                    SELECT c.thread_id, c.user_id, c.workspace_id, c.agent
                    FROM messages AS m
                    JOIN conversations AS c ON c.thread_id = m.thread_id
                    WHERE m.id = ?
                    """,
                    (request.in_reply_to,),
                ).fetchone()
                if (
                    parent is None
                    or str(parent[1]) != user_id
                    or str(parent[2]) != workspace.workspace_id
                    or str(parent[3]) != workspace.agent
                ):
                    raise MailboxThreadInvalid(
                        f"parent {request.in_reply_to!r} is not in this conversation"
                    )
                thread_id = str(parent[0])
                last_is_reply = 1 if direction == "out" else 0
                conn.execute(
                    """
                    UPDATE conversations
                    SET messages = messages + 1,
                        incoming = incoming + ?,
                        outgoing = outgoing + ?,
                        unread = unread + ?,
                        files = files + ?,
                        last_at = ?,
                        last_direction = ?,
                        last_is_reply = ?,
                        preview = ?,
                        workspace_title = CASE
                            WHEN ? != '' THEN ? ELSE workspace_title
                        END,
                        archived_at = CASE
                            WHEN ? = 1 THEN NULL ELSE archived_at
                        END
                    WHERE thread_id = ?
                    """,
                    (
                        is_in,
                        is_out,
                        is_in,
                        file_count,
                        at_iso,
                        direction,
                        last_is_reply,
                        preview,
                        workspace_title,
                        workspace_title,
                        is_in,
                        thread_id,
                    ),
                )

            conn.execute(
                """
                INSERT INTO messages (
                    id, thread_id, in_reply_to, direction, body,
                    inbox, files, created_at, read_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    message_id,
                    thread_id,
                    request.in_reply_to,
                    direction,
                    request.body,
                    inbox_json,
                    files_json,
                    at_iso,
                    read_at_iso,
                ),
            )
        return thread_id

    def conversations(
        self,
        user_id: str,
        *,
        view: InboxViewName = "inbox",
        label: str | None = None,
        workspace_id: str | None = None,
        q: str | None = None,
        unread: bool = False,
        files: bool = False,
        cursor: str | None = None,
        limit: int = 50,
    ) -> InboxListView:
        """One page of a person's conversations, pinned first and then newest first.

        Args:
            user_id: Whose mail.
            view: ``inbox`` holds unarchived conversations with incoming mail,
                ``sent`` unarchived ones with outgoing mail, ``all`` everything.
            label: Keep conversations carrying this label.
            workspace_id: Keep conversations with this workspace.
            q: Keep conversations whose subject, workspace title or workspace id
                contains this text, ignoring case.
            unread: Keep conversations with unread mail.
            files: Keep conversations with at least one file.
            cursor: ``next_cursor`` of the previous page. ``None`` for the first.
            limit: Page size, clamped to ``1..PAGE_MAX``.

        Returns:
            The page, the Inbox unread figure, and the next cursor or ``None``.

        Raises:
            ValueError: ``cursor`` is not one this store issued.
        """
        page_size = max(1, min(limit, self.PAGE_MAX))
        clauses = ["user_id = ?"]
        params: list[object] = [user_id]

        if view == "inbox":
            clauses.append("archived_at IS NULL AND incoming > 0")
        elif view == "sent":
            clauses.append("archived_at IS NULL AND outgoing > 0")
        elif view != "all":
            raise ValueError(f"unknown view {view!r}")

        if label is not None:
            clauses.append("labels LIKE ? ESCAPE '\\'")
            params.append(f"% {_escape_like(label)} %")
        if workspace_id is not None:
            clauses.append("workspace_id = ?")
            params.append(workspace_id)
        if unread:
            clauses.append("unread > 0")
        if files:
            clauses.append("files > 0")
        if q:
            pattern = f"%{_escape_like(q)}%"
            clauses.append(
                "(subject LIKE ? ESCAPE '\\'"
                " OR workspace_title LIKE ? ESCAPE '\\'"
                " OR workspace_id LIKE ? ESCAPE '\\')"
            )
            params.extend((pattern, pattern, pattern))
        if cursor is not None:
            c_pinned, c_last_at, c_thread_id = _decode_cursor(cursor)
            clauses.append("(pinned, last_at, thread_id) < (?, ?, ?)")
            params.extend((c_pinned, c_last_at, c_thread_id))

        where_sql = " AND ".join(clauses)
        params.append(page_size + 1)

        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT {_CONVERSATION_COLUMNS} FROM conversations"
                f" WHERE {where_sql}"
                " ORDER BY pinned DESC, last_at DESC, thread_id DESC"
                " LIMIT ?",
                tuple(params),
            ).fetchall()
            has_more = len(rows) > page_size
            page_rows = rows[:page_size]
            summaries = self._page_summaries(conn, page_rows)
            unread_count = self._unread_in(conn, user_id)

        next_cursor = (
            _encode_cursor(int(page_rows[-1][6]), str(page_rows[-1][16]), str(page_rows[-1][0]))
            if has_more
            else None
        )
        conversations = []
        for row in page_rows:
            previews, needs_answer = summaries.get(row[0], ([], False))
            conversations.append(
                _conversation_view(row, file_previews=previews, needs_answer=needs_answer)
            )
        return InboxListView(
            unread=unread_count,
            conversations=conversations,
            next_cursor=next_cursor,
        )

    def thread(self, user_id: str, thread_id: str) -> InboxThreadView | None:
        """One conversation and its letters, oldest first. Marks nothing read.

        Args:
            user_id: Whose mail.
            thread_id: The conversation.

        Returns:
            The conversation, or ``None`` when this person holds no such one.
        """
        with self._connect() as conn:
            conv_row = conn.execute(
                f"SELECT {_CONVERSATION_COLUMNS} FROM conversations"
                " WHERE thread_id = ? AND user_id = ?",
                (thread_id, user_id),
            ).fetchone()
            if conv_row is None:
                return None
            msg_rows = conn.execute(
                """
                SELECT id, in_reply_to, direction, body, inbox, files, created_at, read_at
                FROM messages
                WHERE thread_id = ?
                ORDER BY created_at, rowid
                """,
                (thread_id,),
            ).fetchall()

        parsed: list[
            tuple[
                str,
                str | None,
                InboxDirection,
                str,
                InboxPayload | None,
                list[MailboxFile],
                datetime,
                datetime | None,
            ]
        ] = []
        seen_ids: set[str] = set()
        answered_by: dict[str, str] = {}

        for row in msg_rows:
            msg_id = str(row[0])
            in_reply_to = str(row[1]) if row[1] is not None else None
            direction = _direction(str(row[2]))
            body = str(row[3])
            inbox = InboxPayload.model_validate_json(str(row[4])) if row[4] is not None else None
            msg_files = _FILES_ADAPTER.validate_json(str(row[5])) if row[5] is not None else []
            created_at = datetime.fromisoformat(str(row[6]))
            read_at = datetime.fromisoformat(str(row[7])) if row[7] is not None else None
            if (
                direction == "out"
                and in_reply_to is not None
                and in_reply_to in seen_ids
                and inbox is not None
                and inbox.answers
            ):
                answered_by.setdefault(in_reply_to, msg_id)
            seen_ids.add(msg_id)
            parsed.append(
                (msg_id, in_reply_to, direction, body, inbox, msg_files, created_at, read_at)
            )

        messages = [
            InboxMessageView(
                id=msg_id,
                in_reply_to=in_reply_to,
                direction=direction,
                body=body,
                inbox=inbox,
                files=msg_files,
                answered_by=answered_by.get(msg_id),
                created_at=created_at,
                read_at=read_at,
            )
            for msg_id, in_reply_to, direction, body, inbox, msg_files, created_at, read_at in (
                parsed
            )
        ]
        file_previews: list[MailboxFile] = []
        seen_files: set[tuple[str, str]] = set()
        needs_answer: bool | None = None
        for msg in reversed(messages):
            if len(file_previews) < _MAX_FILE_PREVIEWS and msg.files:
                _append_unique_files(file_previews, seen_files, msg.files)
            if needs_answer is None and msg.inbox is not None and msg.inbox.questions:
                needs_answer = msg.answered_by is None
            if len(file_previews) >= _MAX_FILE_PREVIEWS and needs_answer is not None:
                break

        return InboxThreadView(
            conversation=_conversation_view(
                conv_row,
                file_previews=file_previews,
                needs_answer=bool(needs_answer),
            ),
            messages=messages,
        )

    def modify(self, user_id: str, change: InboxModifyRequest) -> int:
        """Apply one state change to the conversations it names, in one transaction.

        A thread id this person does not hold is skipped, so the answer never
        says whose it is.

        Args:
            user_id: Whose mail.
            change: The conversations and the fields to set.

        Returns:
            The Inbox unread figure after the change.
        """
        thread_ids = list(dict.fromkeys(change.thread_ids))
        placeholders = ", ".join("?" for _ in thread_ids)
        now_iso = _format_ts(self._clock())

        with self._connect() as conn:
            owned_rows = conn.execute(
                f"SELECT thread_id FROM conversations"
                f" WHERE user_id = ? AND thread_id IN ({placeholders})",
                (user_id, *thread_ids),
            ).fetchall()
            owned = [str(row[0]) for row in owned_rows]
            if owned:
                if change.read is not None:
                    self._apply_read(
                        conn,
                        owned,
                        read=change.read,
                        read_through=change.read_through,
                        now_iso=now_iso,
                    )
                self._apply_conversation_fields(conn, owned, change, now_iso)
            return self._unread_in(conn, user_id)

    def unread(self, user_id: str) -> int:
        """How many unarchived conversations hold unread incoming mail.

        Args:
            user_id: Whose mail.

        Returns:
            Count of unarchived Inbox conversations with at least one unread letter.
        """
        with self._connect() as conn:
            return self._unread_in(conn, user_id)

    @staticmethod
    def _page_summaries(
        conn: sqlite3.Connection,
        page_rows: Sequence[tuple[Any, ...]],
    ) -> dict[str, tuple[list[MailboxFile], bool]]:
        """Hydrate ``(file_previews, needs_answer)`` for one page in one indexed query.

        Scans ``idx_messages_thread`` in reverse so newest letters arrive first
        without a temp B-tree sort, skips plain letters (``inbox IS NULL AND
        files IS NULL``), and never selects ``body``.

        Args:
            conn: Open SQLite connection.
            page_rows: Conversation rows on the current page.

        Returns:
            Mapping from ``thread_id`` to ``(file_previews, needs_answer)`` for
            threads with at least one non-plain message.
        """
        if not page_rows:
            return {}
        thread_ids = [row[0] for row in page_rows]
        placeholders = ", ".join("?" for _ in thread_ids)
        msg_rows = conn.execute(
            f"""
            SELECT thread_id, id, in_reply_to, direction, inbox, files
            FROM messages
            WHERE thread_id IN ({placeholders})
              AND (inbox IS NOT NULL OR files IS NOT NULL)
            ORDER BY thread_id DESC, created_at DESC, rowid DESC
            """,
            thread_ids,
        )
        summaries = {}
        for tid, letters in groupby(msg_rows, key=itemgetter(0)):
            previews: list[MailboxFile] = []
            seen_files: set[tuple[str, str]] = set()
            answered: set[str] = set()
            needs_answer = None
            for _, msg_id, parent, direction, inbox, files in letters:
                if files and len(previews) < _MAX_FILE_PREVIEWS:
                    _append_unique_files(previews, seen_files, _FILES_ADAPTER.validate_json(files))
                if inbox and needs_answer is None:
                    payload = json.loads(inbox)
                    if payload.get("questions"):
                        needs_answer = msg_id not in answered
                    elif direction == "out" and parent and payload.get("answers"):
                        answered.add(parent)
                if len(previews) == _MAX_FILE_PREVIEWS and needs_answer is not None:
                    break
            summaries[tid] = (previews, bool(needs_answer))
        return summaries

    @staticmethod
    def _unread_in(conn: sqlite3.Connection, user_id: str) -> int:
        """Count unread Inbox conversations using an open connection.

        Args:
            conn: Open SQLite connection.
            user_id: Whose mail.

        Returns:
            Count matching the partial unread index predicate.
        """
        row = conn.execute(
            "SELECT COUNT(*) FROM conversations"
            " WHERE user_id = ? AND unread > 0 AND archived_at IS NULL AND incoming > 0",
            (user_id,),
        ).fetchone()
        return int(row[0]) if row is not None else 0

    @staticmethod
    def _recompute_unread(conn: sqlite3.Connection, thread_ids: Sequence[str]) -> None:
        """Refresh denormalised unread counts from the messages table.

        Args:
            conn: Open SQLite connection.
            thread_ids: Conversations whose counters need recomputing.
        """
        placeholders = ", ".join("?" for _ in thread_ids)
        conn.execute(
            f"""
            UPDATE conversations
            SET unread = (
                SELECT COUNT(*) FROM messages
                WHERE messages.thread_id = conversations.thread_id
                  AND direction = 'in'
                  AND read_at IS NULL
            )
            WHERE thread_id IN ({placeholders})
            """,
            tuple(thread_ids),
        )

    @classmethod
    def _apply_read(
        cls,
        conn: sqlite3.Connection,
        owned: Sequence[str],
        *,
        read: bool,
        read_through: str | None,
        now_iso: str,
    ) -> None:
        """Mark incoming letters read or unread and recompute conversation counts.

        Args:
            conn: Open SQLite connection.
            owned: Thread ids verified to belong to the caller.
            read: ``True`` to mark read, ``False`` to clear the newest incoming letter.
            read_through: Optional cutoff message id when ``read`` is ``True``.
            now_iso: Formatted timestamp for ``read_at``.
        """
        if read:
            if read_through is None:
                placeholders = ", ".join("?" for _ in owned)
                conn.execute(
                    f"UPDATE messages SET read_at = ?"
                    f" WHERE thread_id IN ({placeholders})"
                    " AND direction = 'in' AND read_at IS NULL",
                    (now_iso, *owned),
                )
                cls._recompute_unread(conn, owned)
                return
            cutoff = conn.execute(
                "SELECT thread_id, created_at, rowid FROM messages WHERE id = ?",
                (read_through,),
            ).fetchone()
            if cutoff is None or str(cutoff[0]) not in owned:
                return
            target_thread = str(cutoff[0])
            cutoff_at = str(cutoff[1])
            cutoff_rowid = int(cutoff[2])
            conn.execute(
                """
                UPDATE messages
                SET read_at = ?
                WHERE thread_id = ?
                  AND direction = 'in'
                  AND read_at IS NULL
                  AND (created_at < ? OR (created_at = ? AND rowid <= ?))
                """,
                (now_iso, target_thread, cutoff_at, cutoff_at, cutoff_rowid),
            )
            cls._recompute_unread(conn, (target_thread,))
            return

        placeholders = ", ".join("?" for _ in owned)
        conn.execute(
            f"""
            UPDATE messages
            SET read_at = NULL
            WHERE id IN (
                SELECT (
                    SELECT m.id FROM messages AS m
                    WHERE m.thread_id = c.thread_id AND m.direction = 'in'
                    ORDER BY m.created_at DESC, m.rowid DESC
                    LIMIT 1
                )
                FROM conversations AS c
                WHERE c.thread_id IN ({placeholders})
            )
            """,
            tuple(owned),
        )
        cls._recompute_unread(conn, owned)

    @staticmethod
    def _apply_conversation_fields(
        conn: sqlite3.Connection,
        owned: Sequence[str],
        change: InboxModifyRequest,
        now_iso: str,
    ) -> None:
        """Update pinned, archived and labels columns when specified.

        Args:
            conn: Open SQLite connection.
            owned: Thread ids verified to belong to the caller.
            change: Modify request carrying optional fields.
            now_iso: Formatted timestamp for ``archived_at``.
        """
        assignments: list[str] = []
        params: list[object] = []
        if change.pinned is not None:
            assignments.append("pinned = ?")
            params.append(1 if change.pinned else 0)
        if change.archived is not None:
            assignments.append("archived_at = ?")
            params.append(now_iso if change.archived else None)
        if change.labels is not None:
            assignments.append("labels = ?")
            params.append(_encode_labels(change.labels))
        if not assignments:
            return
        placeholders = ", ".join("?" for _ in owned)
        conn.execute(
            f"UPDATE conversations SET {', '.join(assignments)}"
            f" WHERE thread_id IN ({placeholders})",
            (*params, *owned),
        )


__all__ = ["MailboxStore", "MailboxThreadInvalid"]
