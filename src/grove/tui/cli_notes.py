"""``grove notes``: the operator's own notes on a workspace, in their editor.

Reads and writes this host's :class:`~grove.core.notes.NoteStore` in process, so
it works with the daemon down. On a federation hub that store also holds the
notes on workspaces its nodes own, because notes stay with their reader.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Final

import click
import typer

from grove.core.errors import GroveError
from grove.core.notes import Note, NoteStore
from grove.core.phase import PhaseFile
from grove.tui.cli_complete import Complete
from grove.tui.cli_hub import Workspace
from grove.tui.cli_workspace import _truncate, clean_exit, reach_workspace

notes_app = typer.Typer(
    name="notes",
    help=(
        "Manage your own notes on a workspace. Notes are kept on this host "
        "outside the workspace and are not available from inside a workspace session."
    ),
    no_args_is_help=True,
)

_WORKSPACE_OPTION = typer.Option(
    None,
    "--workspace",
    "-w",
    help="Workspace id or unique prefix. Default: infer from the current worktree.",
    autocompletion=Complete.workspaces,
)

_OPTIONAL_NOTE_ARGUMENT = typer.Argument(
    None,
    help="Note id or unique prefix to edit. Omit to create a new note.",
)

_REQUIRED_NOTE_ARGUMENT = typer.Argument(
    ...,
    help="Note id or unique prefix.",
)


class NotesCli:
    """Lists, edits and removes one host's notes, printing what it did."""

    SHORT_ID: Final = 8
    """How much of a note id a listing shows. Any unique prefix names a note."""

    def __init__(
        self,
        *,
        store: NoteStore | None = None,
        edit: Callable[[str], str | None] | None = None,
    ) -> None:
        """Bind the commands to a store and an editor.

        Args:
            store: The notes to work on. ``None`` for this host's own.
            edit: Shows text to the person and returns what they saved, or
                ``None`` when they closed without saving. ``None`` for their
                terminal editor.
        """
        self._store = store if store is not None else NoteStore()
        self._edit = edit if edit is not None else self._in_editor

    @staticmethod
    def _in_editor(text: str) -> str | None:
        """Open ``text`` as Markdown in the person's own editor.

        click reads ``$VISUAL``, then ``$EDITOR``, then tries
        ``sensible-editor``, ``vim`` and ``nano``, and ends on ``vi``.
        """
        return click.edit(text, extension=".md")

    def _pick(self, workspace_id: str, ref: str) -> Note:
        """The one note of a workspace that ``ref`` names.

        Args:
            workspace_id: The workspace the note is about.
            ref: A note id, or the start of one.

        Raises:
            GroveError: No note starts with ``ref``, or more than one does.
        """
        matches = [n for n in self._store.notes(workspace_id) if ref and n.id.startswith(ref)]
        if not matches:
            raise GroveError(f"no note matching {ref!r}")
        if len(matches) > 1:
            candidates = ", ".join(note.id[: self.SHORT_ID] for note in matches)
            raise GroveError(f"ambiguous note prefix {ref!r}: matches {candidates}")
        return matches[0]

    def listing(self, workspace_id: str) -> None:
        """Print a workspace's notes, one per line, newest created first.

        Args:
            workspace_id: The workspace the notes are about.
        """
        notes = self._store.notes(workspace_id)
        if not notes:
            typer.echo("  (no notes)")
        for note in notes:
            stamp = note.updated_at.astimezone().strftime("%Y-%m-%d %H:%M")
            first = next((line.strip() for line in note.body.splitlines() if line.strip()), "")
            count = len(note.files)
            files = f" · {count} file{'' if count == 1 else 's'}" if count else ""
            summary = _truncate(first) if first else "(empty)"
            typer.echo(f"  {note.id[: self.SHORT_ID]}  {stamp}  {summary}{files}")

    def edit(self, workspace_id: str, ref: str | None) -> None:
        """Open a note in the editor and save what comes back.

        Closing without saving changes nothing, and neither does saving an
        empty buffer: emptying a note is never how it gets deleted.

        Args:
            workspace_id: The workspace the note is about.
            ref: The note to edit, by id or id prefix. ``None`` for a new note.
        """
        note = self._pick(workspace_id, ref) if ref is not None else None
        edited = self._edit(note.body if note else "")
        if edited is None:
            typer.echo("unchanged")
        elif not edited.strip():
            hint = "; use `grove notes rm` to remove it" if note else ""
            typer.echo(f"empty note not saved{hint}")
        elif note is None:
            typer.echo(self._store.add(workspace_id, edited.rstrip()).id[: self.SHORT_ID])
        else:
            self._store.edit(workspace_id, note.id, edited.rstrip())
            typer.echo(note.id[: self.SHORT_ID])

    def remove(self, workspace_id: str, ref: str) -> None:
        """Delete one note and its files.

        Args:
            workspace_id: The workspace the note is about.
            ref: The note to delete, by id or id prefix.
        """
        note = self._pick(workspace_id, ref)
        self._store.remove(workspace_id, note.id)
        typer.echo(f"removed {note.id[: self.SHORT_ID]}")


def build_notes_cli() -> NotesCli:
    """The :class:`NotesCli` the commands run on. A test swaps in one with a fake editor."""
    return NotesCli()


@contextmanager
def _notes_on(workspace: str | None) -> Iterator[tuple[NotesCli, Workspace]]:
    """The notes of one workspace, for a caller outside every workspace session.

    Args:
        workspace: A workspace id or id prefix, or ``None`` to infer it from
            the current worktree.

    Yields:
        The commands and the workspace they apply to. Any ``GroveError`` raised
        while they are held exits 1 with its message.
    """
    with clean_exit():
        # A speed bump, not a security boundary: an agent's shell carries this
        # variable, so `grove notes` does not hand it the operator's scratchpad
        # by accident. The same user can still open the database.
        if PhaseFile.PATH_ENV in os.environ:
            raise GroveError(
                "notes are the operator's own and are not available from inside a workspace session"
            )
        _manager, state = reach_workspace(workspace)
        yield build_notes_cli(), state


@notes_app.command("ls")
def list_notes(
    workspace: str | None = _WORKSPACE_OPTION,
) -> None:
    """List your notes on a workspace, newest created first.

    \b
      grove notes ls
      grove notes ls -w a1b2
    """
    with _notes_on(workspace) as (notes, state):
        typer.secho(f"{state.id}  {state.title}", fg=typer.colors.GREEN, bold=True)
        notes.listing(state.id)


@notes_app.command("edit")
def edit_note(
    note: str | None = _OPTIONAL_NOTE_ARGUMENT,
    workspace: str | None = _WORKSPACE_OPTION,
) -> None:
    """Open a new or existing note in your editor and save the result.

    \b
      grove notes edit
      grove notes edit -w a1b2
      grove notes edit 3f9a1c0b -w a1b2
    """
    with _notes_on(workspace) as (notes, state):
        notes.edit(state.id, note)


@notes_app.command("rm")
def remove_note(
    note: str = _REQUIRED_NOTE_ARGUMENT,
    workspace: str | None = _WORKSPACE_OPTION,
) -> None:
    """Remove a note and its attached files from a workspace.

    \b
      grove notes rm 3f9a1c0b
      grove notes rm 3f9a1c0b -w a1b2
    """
    with _notes_on(workspace) as (notes, state):
        notes.remove(state.id, note)


def register(app: typer.Typer) -> None:
    """Graft the ``grove notes`` group onto the top-level app."""
    app.add_typer(notes_app, name="notes")


__all__ = ["NotesCli", "build_notes_cli", "notes_app", "register"]
