"""HTTP over the operator's own notes on a workspace. No logic beyond the store's.

Deliberately not under ``/workspaces/{id}``: a federation hub forwards that
prefix to the node that owns the workspace, and a note belongs to its reader.
It stays on the daemon the reader talks to, where a session on a node cannot
reach it. A workspace id is only a key here, so a note outlives a kill and
stays readable while its node is out of sight.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Path, Response

from grove.core.contracts.attachments import AttachmentUploadRequest
from grove.core.contracts.notes import NoteRequest, NoteView
from grove.core.errors import NoteNotFound
from grove.core.notes import NoteStore

# Workspace, note and file ids are all 32 hex characters.
_Id = Annotated[str, Path(pattern=r"^[a-f0-9]{32}$")]


class NoteRouter:
    """Builds the notes router for this daemon instance."""

    def __init__(self, *, notes: NoteStore, auth_dep: Callable[..., object]) -> None:
        """Bind the routes to the store they serve.

        Args:
            notes: This host's notes.
            auth_dep: The session gate.
        """
        self._notes = notes
        self._auth_dep = auth_dep

    async def _off_loop[T](self, work: Callable[[], T]) -> T:
        """Run one store call off the event loop.

        Args:
            work: The blocking call.

        Returns:
            Whatever ``work`` returned.

        Raises:
            HTTPException: 404 ``note_not_found`` for a note or file the
                workspace does not hold.
        """
        try:
            return await asyncio.to_thread(work)
        except NoteNotFound as exc:
            raise self._refusal(404, "note_not_found", exc) from exc

    async def _answer(
        self, workspace_id: str, change: Callable[[], object] | None = None
    ) -> list[NoteView]:
        """Apply one change, if any, and answer with every note of the workspace.

        Every mutation answers the whole list, so a client replaces its copy
        instead of patching it.

        Args:
            workspace_id: The workspace whose notes to return.
            change: The store call to make first. ``None`` for a plain read.

        Returns:
            The workspace's notes, newest created first. Empty when it has none.
        """

        def work() -> list[NoteView]:
            if change is not None:
                change()
            return [NoteView.from_note(note) for note in self._notes.notes(workspace_id)]

        return await self._off_loop(work)

    @staticmethod
    def _refusal(status: int, code: str, exc: Exception) -> HTTPException:
        """The house error envelope for one refused request."""
        return HTTPException(status_code=status, detail={"error": code, "message": str(exc)})

    def router(self) -> APIRouter:
        """The seven routes under ``/notes``, every one behind the session gate."""
        router = APIRouter(prefix="/notes", tags=["notes"])
        auth = Depends(self._auth_dep)
        notes = self._notes

        @router.get("/{workspace_id}")
        async def list_notes(workspace_id: _Id, _: object = auth) -> list[NoteView]:
            """The workspace's notes, newest created first."""
            return await self._answer(workspace_id)

        @router.post("/{workspace_id}")
        async def create_note(
            workspace_id: _Id, body: NoteRequest, _: object = auth
        ) -> list[NoteView]:
            """Add a note. Answers the workspace's notes."""
            return await self._answer(workspace_id, lambda: notes.add(workspace_id, body.body))

        @router.put("/{workspace_id}/{note_id}")
        async def update_note(
            workspace_id: _Id, note_id: _Id, body: NoteRequest, _: object = auth
        ) -> list[NoteView]:
            """Replace a note's text. Answers the workspace's notes."""
            return await self._answer(
                workspace_id, lambda: notes.edit(workspace_id, note_id, body.body)
            )

        @router.delete("/{workspace_id}/{note_id}")
        async def delete_note(workspace_id: _Id, note_id: _Id, _: object = auth) -> list[NoteView]:
            """Delete a note and its files. Answers the workspace's notes."""
            return await self._answer(workspace_id, lambda: notes.remove(workspace_id, note_id))

        @router.post("/{workspace_id}/{note_id}/files")
        async def attach_note_file(
            workspace_id: _Id, note_id: _Id, body: AttachmentUploadRequest, _: object = auth
        ) -> list[NoteView]:
            """Attach one file to a note, base64 in JSON. Answers the workspace's notes."""

            def attach() -> None:
                data = base64.b64decode(body.content_base64, validate=True)
                notes.attach(workspace_id, note_id, body.name, data)

            try:
                return await self._answer(workspace_id, attach)
            except ValueError as exc:
                # Content that is not base64 (`binascii.Error` is a `ValueError`)
                # and a file over the store's size limit are the caller's to fix.
                raise self._refusal(422, "invalid_note_file", exc) from exc

        @router.get(
            "/{workspace_id}/{note_id}/files/{file_id}",
            response_class=Response,
            responses={200: {"content": {"application/octet-stream": {}}}},
        )
        async def read_note_file(
            workspace_id: _Id, note_id: _Id, file_id: _Id, _: object = auth
        ) -> Response:
            """The bytes of one attached file.

            Octet-stream with ``nosniff`` whatever the file is, so an uploaded
            HTML or SVG file downloads and never renders on the dashboard's origin.
            """
            content = await self._off_loop(lambda: notes.read_file(workspace_id, note_id, file_id))
            return Response(
                content=content.data,
                media_type="application/octet-stream",
                headers={
                    "X-Content-Type-Options": "nosniff",
                    "Content-Disposition": f"attachment; filename*=UTF-8''{quote(content.name)}",
                    "Cache-Control": "no-store",
                },
            )

        @router.delete("/{workspace_id}/{note_id}/files/{file_id}")
        async def detach_note_file(
            workspace_id: _Id, note_id: _Id, file_id: _Id, _: object = auth
        ) -> list[NoteView]:
            """Remove one file from a note. Answers the workspace's notes."""
            return await self._answer(
                workspace_id, lambda: notes.detach(workspace_id, note_id, file_id)
            )

        return router


__all__ = ["NoteRouter"]
