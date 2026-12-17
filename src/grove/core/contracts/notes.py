"""Wire shapes for the operator's own notes on a workspace."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from grove.core.notes import Note


class NoteRequest(BaseModel):
    """A note's Markdown text, for a create or an edit. Empty is allowed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    body: str = Field(max_length=100_000)


class NoteFileView(BaseModel):
    """One file attached to a note. ``size`` is its byte count."""

    model_config = ConfigDict(frozen=True)

    id: str
    name: str
    size: int


class NoteView(BaseModel):
    """One note: its Markdown text, when it was written and last changed (UTC), and its files."""

    model_config = ConfigDict(frozen=True)

    id: str
    body: str
    created_at: datetime
    updated_at: datetime
    files: list[NoteFileView]

    @classmethod
    def from_note(cls, note: Note) -> NoteView:
        """The wire form of a stored note.

        Args:
            note: The note as the store holds it.
        """
        return cls(
            id=note.id,
            body=note.body,
            created_at=note.created_at,
            updated_at=note.updated_at,
            files=[NoteFileView(id=f.id, name=f.name, size=f.size) for f in note.files],
        )


__all__ = ["NoteFileView", "NoteRequest", "NoteView"]
