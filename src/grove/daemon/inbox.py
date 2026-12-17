"""HTTP over a signed-in person's inbox: read conversations, change state, reply, compose.

Under ``/mailboxes/inbox`` and never under ``/workspaces/{id}``: a federation hub
forwards that prefix to the node owning the workspace, and mail belongs to its
reader. These routes stay on the daemon the person signs in to. Every one reads
the person from the session, so a client cannot name another person's mailbox.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from loguru import logger
from pydantic import ValidationError

from grove.core.contracts.inbox import (
    InboxComposeRequest,
    InboxListView,
    InboxModifyRequest,
    InboxReplyRequest,
    InboxThreadView,
    InboxUnreadView,
    InboxViewName,
)
from grove.core.contracts.mailboxes import (
    HumanMailboxAddress,
    InboxPayload,
    MailboxAddress,
    MailboxReceipt,
    MailboxSendRequest,
)
from grove.core.mailbox_store import MailboxStore
from grove.core.mailboxes import (
    MailboxDelivery,
    MailboxHome,
    format_inbox_answers,
    validate_inbox_answers,
)
from grove.daemon._lifecycle import _LifecycleRunner
from grove.daemon.auth import principal_of

_ThreadId = Annotated[str, Path(pattern=r"^mbx_[a-f0-9]{32}$")]


class InboxRouter:
    """Builds the inbox router for this daemon instance."""

    def __init__(
        self,
        *,
        store: MailboxStore,
        delivery: MailboxDelivery,
        home: MailboxHome | None = None,
        lifecycle: _LifecycleRunner,
        auth_dep: Callable[..., object],
        carrier: Callable[[MailboxSendRequest], Awaitable[MailboxReceipt | None]] | None = None,
        publish: Callable[[str], object] | None = None,
    ) -> None:
        """Bind the routes to their collaborators.

        Args:
            store: Persists personal conversations.
            home: Whose mail this daemon keeps. ``None`` keeps everyone's.
            delivery: Local mail delivery shared with ``MailboxRouter``.
            lifecycle: Provides per-workspace and per-thread locks.
            auth_dep: The session gate.
            carrier: Optional federation carrier that routes mail to a
                node-owned workspace, returning ``None`` when local.
            publish: Called with a person's ``user_id`` after their mailbox
                changes.
        """
        self._store = store
        self._home = home or MailboxHome()
        self._delivery = delivery
        self._lifecycle = lifecycle
        self._auth_dep = auth_dep
        self._carrier = carrier
        self._publish = publish

    def router(self) -> APIRouter:
        """The five routes under ``/mailboxes/inbox``, every one behind the session gate."""
        router = APIRouter(prefix="/mailboxes/inbox", tags=["inbox"])
        auth = Depends(self._auth_dep)

        @router.get("")
        async def list_conversations(
            request: Request,
            view: InboxViewName = "inbox",
            label: Annotated[str | None, Query(max_length=32)] = None,
            workspace: Annotated[str | None, Query(pattern=r"^[a-f0-9]{32}$")] = None,
            q: Annotated[str | None, Query(max_length=200)] = None,
            unread: bool = False,
            files: bool = False,
            cursor: Annotated[str | None, Query(max_length=200)] = None,
            limit: Annotated[int, Query(ge=1, le=100)] = 50,
            _: object = auth,
        ) -> InboxListView:
            """One page of your conversations, pinned first and then newest first."""
            user_id = self._person(request).user_id
            try:
                return await asyncio.to_thread(
                    self._store.conversations,
                    user_id,
                    view=view,
                    label=label,
                    workspace_id=workspace,
                    q=q,
                    unread=unread,
                    files=files,
                    cursor=cursor,
                    limit=limit,
                )
            except ValueError as exc:
                raise HTTPException(
                    status_code=422,
                    detail={"error": "invalid_cursor", "message": str(exc)},
                ) from exc

        @router.patch("")
        async def modify_conversations(
            request: Request, body: InboxModifyRequest, _: object = auth
        ) -> InboxUnreadView:
            """Mark read or unread, pin, archive or label up to 100 conversations."""
            user_id = self._person(request).user_id
            unread = await asyncio.to_thread(self._store.modify, user_id, body)
            if self._publish is not None:
                self._publish(user_id)
            return InboxUnreadView(unread=unread)

        @router.post("/messages")
        async def compose(
            request: Request, body: InboxComposeRequest, _: object = auth
        ) -> MailboxReceipt:
            """Start one conversation with a workspace. The sender is you."""
            sender = self._person(request)
            inbox = self._inbox_payload(attachments=body.attachments)
            return await self._send(
                sender=sender,
                recipient=body.recipient,
                subject=body.subject,
                body=body.body,
                inbox=inbox,
            )

        @router.get("/{thread_id}")
        async def read_conversation(
            request: Request, thread_id: _ThreadId, _: object = auth
        ) -> InboxThreadView:
            """One conversation and its letters, oldest first. Marks nothing read."""
            user_id = self._person(request).user_id
            thread = await asyncio.to_thread(self._store.thread, user_id, thread_id)
            if thread is None:
                raise HTTPException(
                    status_code=404,
                    detail={"error": "conversation_not_found", "message": "conversation not found"},
                )
            return thread

        @router.post("/{thread_id}/reply")
        async def reply(
            request: Request, thread_id: _ThreadId, body: InboxReplyRequest, _: object = auth
        ) -> MailboxReceipt:
            """Reply in a conversation with text, or with answers to its open questions."""
            sender = self._person(request)
            if body.answers:
                # Serialize conflicting answer submissions per thread so two
                # tabs cannot both answer the same open question batch.
                async with self._lifecycle.hold(f"inbox:{thread_id}"):
                    return await self._reply_to_thread(sender, thread_id, body)
            return await self._reply_to_thread(sender, thread_id, body)

        return router

    def _person(self, request: Request) -> HumanMailboxAddress:
        """The caller's own mailbox, when this daemon is where they read it.

        Raises:
            HTTPException: 409 ``mail_read_elsewhere`` on a node that keeps no
                mail for this caller.
        """
        person = principal_of(request).mailbox
        if not self._home.keeps(person.user_id):
            raise HTTPException(
                status_code=409,
                detail={
                    "error": "mail_read_elsewhere",
                    "message": "this node keeps no mail for you; read it on the hub",
                },
            )
        return person

    @staticmethod
    def _inbox_payload(
        *,
        answers: list[object] | None = None,
        attachments: list[str] | None = None,
        error_code: str = "invalid_attachments",
    ) -> InboxPayload | None:
        """Build an ``InboxPayload`` when either field is non-empty, or raise 422."""
        if not answers and not attachments:
            return None
        try:
            return InboxPayload.model_validate(
                {"answers": answers or [], "attachments": attachments or []}
            )
        except ValidationError as exc:
            raise HTTPException(
                status_code=422,
                detail={"error": error_code, "message": str(exc)},
            ) from exc

    async def _reply_to_thread(
        self,
        sender: HumanMailboxAddress,
        thread_id: str,
        body: InboxReplyRequest,
    ) -> MailboxReceipt:
        """Validate a reply against its conversation and deliver it."""
        thread = await asyncio.to_thread(self._store.thread, sender.user_id, thread_id)
        if thread is None or not thread.messages:
            raise HTTPException(
                status_code=404,
                detail={"error": "conversation_not_found", "message": "conversation not found"},
            )
        if body.answers:
            newest_q = next(
                (
                    msg
                    for msg in reversed(thread.messages)
                    if msg.inbox is not None and msg.inbox.questions
                ),
                None,
            )
            if (
                newest_q is None
                or newest_q.id != body.question_id
                or newest_q.answered_by is not None
            ):
                raise HTTPException(
                    status_code=409,
                    detail={
                        "error": "question_stale",
                        "message": "these questions are no longer open for answers",
                    },
                )
            assert newest_q.inbox is not None
            problem = validate_inbox_answers(newest_q.inbox.questions, body.answers)
            if problem is not None:
                raise HTTPException(
                    status_code=422,
                    detail={"error": "answer_invalid", "message": problem},
                )
            in_reply_to: str = body.question_id
            text = format_inbox_answers(newest_q.inbox.questions, body.answers, note=body.body)
            inbox = self._inbox_payload(
                answers=list(body.answers),
                attachments=body.attachments,
                error_code="answer_invalid",
            )
        else:
            in_reply_to = thread.messages[-1].id
            text = body.body or ""
            inbox = self._inbox_payload(attachments=body.attachments)
        return await self._send(
            sender=sender,
            recipient=thread.conversation.workspace,
            subject=thread.conversation.subject,
            body=text,
            in_reply_to=in_reply_to,
            inbox=inbox,
            workspace_title=thread.conversation.workspace_title,
        )

    async def _send(
        self,
        *,
        sender: HumanMailboxAddress,
        recipient: MailboxAddress,
        subject: str,
        body: str,
        in_reply_to: str | None = None,
        inbox: InboxPayload | None = None,
        workspace_title: str = "",
    ) -> MailboxReceipt:
        """Deliver one outgoing person letter and record it once on delivery."""
        mail = MailboxSendRequest(
            sender=sender,
            recipient=recipient,
            subject=subject,
            body=body,
            in_reply_to=in_reply_to,
            inbox=inbox,
        )
        receipt: MailboxReceipt | None = None
        if self._carrier is not None:
            try:
                receipt = await self._carrier(mail)
            except Exception as exc:
                logger.warning(
                    "inbox send to {} via federation failed: {}", recipient.workspace_id, exc
                )
                return MailboxReceipt(
                    sender=sender,
                    recipient=recipient,
                    stage="unknown",
                    reason="transport_failed",
                    detail=f"{type(exc).__name__}: {exc}",
                    created_at=datetime.now(UTC),
                )
        if receipt is None:
            async with self._lifecycle.hold(recipient.workspace_id):
                receipt = await asyncio.to_thread(self._delivery.send, mail)
        if receipt.stage != "delivered" or receipt.message_id is None:
            return receipt
        try:
            title = workspace_title or await asyncio.to_thread(
                self._delivery.workspace_title, recipient.workspace_id
            )
            await asyncio.to_thread(
                self._store.add,
                receipt.message_id,
                mail,
                files=receipt.files,
                workspace_title=title,
                at=receipt.created_at,
            )
        except Exception as exc:
            # Never re-send: the workspace already accepted the letter.
            logger.error(
                "inbox send {} delivered to {} but could not be recorded: {}",
                receipt.message_id,
                recipient.workspace_id,
                exc,
            )
            return receipt.model_copy(
                update={
                    "stage": "unknown",
                    "reason": "transport_failed",
                    "detail": (
                        "letter was handed over to the workspace but could not be recorded "
                        f"in the inbox: {exc}"
                    ),
                    "files": [],
                }
            )
        if self._publish is not None:
            self._publish(sender.user_id)
        return receipt


__all__ = ["InboxRouter"]
