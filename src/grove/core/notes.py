"""The operator's own notes on a workspace: Markdown text and attached files.

A scratchpad for the person, not for the workspace's agent. Text and files
both live in one SQLite file in Grove's state directory, outside every worktree
and every container mount, so nothing an agent is handed leads to them. A
workspace id is only a key: the store never asks whether the workspace exists,
which is what lets a hub keep notes on workspaces its nodes own.
"""

from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from grove.core import paths
from grove.core.attachments import AttachmentStore
from grove.core.errors import NoteNotFound


@dataclass(slots=True, frozen=True)
class NoteFile:
    """One file attached to a note, without its bytes."""

    id: str
    name: str
    size: int


@dataclass(slots=True, frozen=True)
class Note:
    """One note: its Markdown text, when it was written and last changed, and its files."""

    id: str
    body: str
    created_at: datetime
    updated_at: datetime
    files: tuple[NoteFile, ...]


@dataclass(slots=True, frozen=True)
class NoteFileContent:
    """One attached file's name and bytes."""

    name: str
    data: bytes


class NoteStore:
    """Notes per workspace, with their files as BLOBs in the same database.

    Each call opens its own short-lived connection, so the store holds no
    state beyond its path and is safe from any thread and any process: the
    daemon and a ``grove notes`` run share the file through SQLite's own lock.
    Every statement is scoped by workspace id, so an id from another workspace
    reads as not found.
    """

    _SCHEMA: Final[str] = """
    CREATE TABLE IF NOT EXISTS notes (
        id TEXT PRIMARY KEY,
        workspace_id TEXT NOT NULL,
        body TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS note_files (
        id TEXT PRIMARY KEY,
        note_id TEXT NOT NULL,
        name TEXT NOT NULL,
        data BLOB NOT NULL
    );
    """

    def __init__(self, path: Path | None = None) -> None:
        """Bind the store to its database file.

        Args:
            path: Where the database lives. ``None`` for this host's own.
        """
        self._path = path if path is not None else paths.notes_path()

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

    def notes(self, workspace_id: str) -> list[Note]:
        """Every note on a workspace.

        Args:
            workspace_id: The workspace the notes are about.

        Returns:
            Notes, newest created first; an edit does not move one. Empty when
            the workspace has none.
        """
        with self._connect() as conn:
            note_rows = conn.execute(
                "SELECT id, body, created_at, updated_at FROM notes"
                " WHERE workspace_id = ? ORDER BY rowid DESC",
                (workspace_id,),
            ).fetchall()
            if not note_rows:
                return []
            # `length(data)` reads a size from the row header, so a listing
            # never loads a file's bytes.
            file_rows = conn.execute(
                """
                SELECT f.note_id, f.id, f.name, length(f.data)
                FROM note_files AS f
                JOIN notes AS n ON n.id = f.note_id
                WHERE n.workspace_id = ?
                ORDER BY f.rowid ASC
                """,
                (workspace_id,),
            ).fetchall()
        files_by_note: dict[str, list[NoteFile]] = {}
        for note_id, file_id, name, size in file_rows:
            files_by_note.setdefault(str(note_id), []).append(
                NoteFile(id=str(file_id), name=str(name), size=int(size))
            )
        return [
            Note(
                id=str(note_id),
                body=str(body),
                created_at=datetime.fromisoformat(str(created_at)),
                updated_at=datetime.fromisoformat(str(updated_at)),
                files=tuple(files_by_note.get(str(note_id), ())),
            )
            for note_id, body, created_at, updated_at in note_rows
        ]

    def add(self, workspace_id: str, body: str) -> Note:
        """Add a note to a workspace.

        Args:
            workspace_id: The workspace the note is about.
            body: The note's Markdown text. May be empty.

        Returns:
            The new note, with no files.
        """
        note_id = uuid.uuid4().hex
        now = datetime.now(UTC)
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO notes (id, workspace_id, body, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (note_id, workspace_id, body, now.isoformat(), now.isoformat()),
            )
        return Note(id=note_id, body=body, created_at=now, updated_at=now, files=())

    def edit(self, workspace_id: str, note_id: str, body: str) -> None:
        """Replace a note's text.

        Args:
            workspace_id: The workspace the note is about.
            note_id: The note to change.
            body: Its new Markdown text.

        Raises:
            NoteNotFound: The workspace has no such note.
        """
        with self._connect() as conn:
            changed = conn.execute(
                "UPDATE notes SET body = ?, updated_at = ? WHERE id = ? AND workspace_id = ?",
                (body, datetime.now(UTC).isoformat(), note_id, workspace_id),
            )
            self._require(changed, workspace_id, note_id)

    def remove(self, workspace_id: str, note_id: str) -> None:
        """Delete a note and its files. A note the workspace lacks is a no-op.

        Args:
            workspace_id: The workspace the note is about.
            note_id: The note to delete.
        """
        with self._connect() as conn:
            deleted = conn.execute(
                "DELETE FROM notes WHERE id = ? AND workspace_id = ?",
                (note_id, workspace_id),
            )
            # Only after the note itself matched, or a note id sent under the
            # wrong workspace would strip another workspace's files.
            if deleted.rowcount:
                conn.execute("DELETE FROM note_files WHERE note_id = ?", (note_id,))

    def attach(self, workspace_id: str, note_id: str, name: str, data: bytes) -> None:
        """Attach one file to a note.

        Args:
            workspace_id: The workspace the note is about.
            note_id: The note to attach to.
            name: The file's own name. Shown and offered on download, never
                used as a path.
            data: The file's bytes.

        Raises:
            ValueError: The file is over a message attachment's size limit,
                which bounds this for the same reason: it crosses one JSON body.
            NoteNotFound: The workspace has no such note.
        """
        if len(data) > AttachmentStore.MAX_BYTES:
            raise ValueError(
                f"note file is {len(data)} bytes, over the {AttachmentStore.MAX_BYTES}-byte limit"
            )
        with self._connect() as conn:
            attached = conn.execute(
                "INSERT INTO note_files (id, note_id, name, data) "
                "SELECT ?, id, ?, ? FROM notes WHERE id = ? AND workspace_id = ?",
                (uuid.uuid4().hex, name, data, note_id, workspace_id),
            )
            self._require(attached, workspace_id, note_id)

    def read_file(self, workspace_id: str, note_id: str, file_id: str) -> NoteFileContent:
        """One attached file's name and bytes.

        Args:
            workspace_id: The workspace the note is about.
            note_id: The note the file is attached to.
            file_id: The file to read.

        Raises:
            NoteNotFound: That note of that workspace has no such file.
        """
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT f.name, f.data
                FROM note_files AS f
                JOIN notes AS n ON n.id = f.note_id
                WHERE f.id = ? AND f.note_id = ? AND n.workspace_id = ?
                """,
                (file_id, note_id, workspace_id),
            ).fetchone()
        if row is None:
            raise NoteNotFound(
                f"no file {file_id!r} on note {note_id!r} in workspace {workspace_id!r}"
            )
        return NoteFileContent(name=str(row[0]), data=bytes(row[1]))

    def detach(self, workspace_id: str, note_id: str, file_id: str) -> None:
        """Remove one file from a note. A file the note lacks is a no-op.

        Args:
            workspace_id: The workspace the note is about.
            note_id: The note the file is attached to.
            file_id: The file to remove.
        """
        with self._connect() as conn:
            conn.execute(
                """
                DELETE FROM note_files
                WHERE id = ? AND note_id IN (
                    SELECT id FROM notes WHERE id = ? AND workspace_id = ?
                )
                """,
                (file_id, note_id, workspace_id),
            )

    @staticmethod
    def _require(written: sqlite3.Cursor, workspace_id: str, note_id: str) -> None:
        """Refuse a write that matched no note.

        Args:
            written: The statement that was meant to touch the note.
            workspace_id: The workspace it was scoped to.
            note_id: The note it named.

        Raises:
            NoteNotFound: The statement changed nothing.
        """
        if not written.rowcount:
            raise NoteNotFound(f"no note {note_id!r} in workspace {workspace_id!r}")


__all__ = ["Note", "NoteFile", "NoteFileContent", "NoteStore"]
