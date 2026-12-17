"""OpenCode session introspection.

OpenCode 2 records every session as typed messages (``user``, ``assistant``,
``compaction``, ``idle`` and a few markers) in one shared database, and serves
the same shape over HTTP. This adapter normalizes that one shape into Grove's
provider-neutral spine; :mod:`opencode_store` and :mod:`opencode_http` are the
two places it can come from.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
import tempfile
import time
import uuid
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar

from loguru import logger

from grove.core.agents.base import AgentVersionProbe
from grove.core.agents.hook import DEFAULT_SIDECAR_MAX_AGE_SECONDS
from grove.core.agents.model import (
    AgentActivity,
    AgentActivityState,
    AgentMessage,
    AgentQuestion,
    AgentSession,
    CompactionBoundary,
    ContentBlock,
    DigestEntry,
    FinalResult,
    MailboxMessage,
    OrderedDigest,
    QueuedMessage,
    SessionControl,
    SessionControls,
    SessionRef,
    SessionSeed,
    SessionSummary,
    SessionTurn,
    TodoList,
    TokenUsage,
    final_result_from_messages,
    latest_todo_from_messages,
    tool_outcomes,
)
from grove.core.agents.opencode_http import OpenCodeClient as _OpenCodeClient
from grove.core.agents.opencode_import import OpenCodeImport
from grove.core.agents.opencode_store import OpenCodeHome, OpenCodeStore
from grove.core.agents.opencode_wire import (
    FORK_FLAG,
    MODEL_FLAG,
    PROMPT_FLAG,
    SESSION_FLAG,
    SESSION_ID_PREFIX,
    STORE_UPDATED_KEY,
    TITLE_FLAG,
    Catalog,
    CompactionStatus,
    Import,
    MessageType,
    ModelRef,
    Outcome,
    PartType,
    Route,
    ToolStatus,
)
from grove.core.agents.transcript_cache import ResultMemo
from grove.core.errors import SessionSeedError
from grove.core.instructions import GroveInstruction
from grove.core.mailboxes import MailboxEnvelope

_DIGEST_MAX_ENTRIES = 60
_DIGEST_TEXT_CAP = 200
_TASK_TEXT_CAP = 500
_MODEL_PROBE_TIMEOUT_SECONDS = 15.0
"""Seconds to wait on the model probe.

Sized for a WRAPPED command, not a bare binary. `opencode models` alone is
near-instant, but a gateway profile runs it through a credential injector that
fetches secrets over the network first — measured 5.03 s on a real host against
the former 2.0 s budget, so the probe timed out and the catalog came back empty
on exactly the profiles that need it. An empty catalog is indistinguishable
from a provider that enumerates nothing, so the picker rendered disabled with
no way to tell the difference.

The bound still only guards a wedged binary: this is a create-form/controls
read, never the ~1 Hz activity tick, and the result is memoized upstream by
`registry.ModelProbeMemo` for `models.catalog_ttl_seconds`.
"""


def _probe_opencode(argv: tuple[str, ...]) -> str | None:
    """Run one short OpenCode CLI command within the probe budget.

    Args:
        argv: The full command, such as ``("opencode", "models")``.

    Returns:
        What it printed, or ``None`` when it could not run, failed or timed out.
    """
    try:
        proc = subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            timeout=_MODEL_PROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("OpenCode probe {} failed: {}", argv, exc)
        return None
    if proc.returncode != 0:
        logger.debug("OpenCode probe {} exited {}", argv, proc.returncode)
        return None
    return proc.stdout


_IMPORT_TIMEOUT_SECONDS = 120.0
"""Seconds to wait on ``opencode session import``. It runs once per migration,
before the launch, and writes one row per message of a long conversation."""


_MEMO = ResultMemo()
"""Compact per-session projections, each valid while its own rows are unchanged."""

# Full raw messages/turns of a very large session (e.g. 15,000 messages = 90-185 MB)
# exceed ResultMemo's 64 MB cap; skipping full-list memoization above this row count
# avoids paying ~0.4-0.8 s in `_retained_size` only to discard the entry immediately.
_FULL_TRANSCRIPT_MEMO_MAX_MESSAGES = 2_000


@dataclass(frozen=True, slots=True)
class _OpenCodeDerived:
    """Small derived projections of one session (~30 KB even for 15,000-message sessions)."""

    activity: AgentActivity
    first_prompt: str | None
    last_prompt: str | None
    latest_todo: TodoList | None
    final_result: FinalResult | None
    digest: OrderedDigest
    spawns: tuple[tuple[str, str], ...]

    @classmethod
    def from_parser(cls, parser: _OpenCodeParser) -> _OpenCodeDerived:
        messages = parser.messages()
        return cls(
            activity=parser.activity(),
            first_prompt=parser.first_prompt(),
            last_prompt=parser.last_prompt(),
            latest_todo=latest_todo_from_messages(messages),
            final_result=final_result_from_messages(messages),
            digest=parser.digest(),
            spawns=tuple(parser.spawns().items()),
        )


def _import_opencode(argv: tuple[str, ...]) -> str | None:
    """Run ``opencode session import`` on one document file.

    Args:
        argv: The full command, ending with the document's path.

    Returns:
        ``None`` when OpenCode accepted the document, else why it did not.
    """
    try:
        proc = subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            timeout=_IMPORT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return str(exc)
    if proc.returncode != 0:
        lines = (proc.stderr or proc.stdout).strip().splitlines()
        return lines[0] if lines else f"exit code {proc.returncode}"
    return None


def _parse_opencode_models(raw: str) -> tuple[str, ...]:
    """Exact ``provider/model`` lines emitted by ``opencode models``."""
    return tuple(line.strip() for line in raw.splitlines() if "/" in line.strip())


class _OpenCodeCatalog:
    """What OpenCode itself lists for one directory: commands, skills, MCP servers.

    Read through OpenCode's own ``opencode api`` command, which asks the
    server the user already runs. Grove never re-derives the lists from
    config files: plugins and MCP servers add commands no file scan would find.

    Args:
        cwd: The directory the catalog is resolved for.
    """

    _BINARY = "opencode"

    def __init__(self, cwd: Path) -> None:
        self._location = f"location[directory]={cwd}"

    def controls(self, operation: str, key: str) -> tuple[SessionControl, ...]:
        """One catalog as session controls.

        Args:
            operation: The OpenAPI operation id, one of :class:`Catalog`'s names.
            key: The entry field that names the control.

        Returns:
            One control per entry, described by the entry's own ``description``.
            Empty when OpenCode is not installed or its server did not answer.
        """
        raw = _probe_opencode((self._BINARY, "api", operation, "--param", self._location))
        try:
            body = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            return ()
        entries = body.get("data") if isinstance(body, dict) else None
        out: list[SessionControl] = []
        for entry in entries if isinstance(entries, list) else ():
            name = entry.get(key) if isinstance(entry, dict) else None
            if not isinstance(name, str) or not name:
                continue
            description = entry.get("description")
            out.append(
                SessionControl(
                    name=name,
                    scope="dynamic",
                    # A skill's description runs to several lines; a control shows one.
                    detail=" ".join(description.split()) or None
                    if isinstance(description, str)
                    else None,
                )
            )
        return tuple(out)


class _Record:
    """One OpenCode message in the API's shape, read through typed accessors.

    Args:
        data: ``{id, type, time, …}`` as the server returns it, or as
            :meth:`OpenCodeStore.messages` rebuilds it from the database.
    """

    __slots__ = ("_data",)

    def __init__(self, data: Mapping[str, Any]) -> None:
        self._data = data

    @property
    def kind(self) -> str | None:
        """The message ``type``, one of :class:`MessageType`'s names."""
        return self._string(self._data.get("type"))

    @property
    def id(self) -> str | None:
        """The server's ``msg_…`` id."""
        return self._string(self._data.get("id"))

    @property
    def at(self) -> datetime | None:
        """When the message was created."""
        return self._instant(self._object(self._data.get("time")).get("created"))

    @property
    def updated_at(self) -> datetime | None:
        """When the message or one of its parts was last written, if the store said."""
        return self._instant(self._data.get(STORE_UPDATED_KEY))

    @property
    def first_token_at(self) -> datetime | None:
        """When an assistant reply's first token arrived, or ``None`` if unrecorded."""
        return self._instant(self._object(self._data.get("time")).get("firstToken"))

    @property
    def streamed_at(self) -> datetime | None:
        """When the model finished streaming an assistant reply.

        ``time.completed`` is later: it also covers the tools the reply asked
        for. Measured on 2.4.3, ``streamed`` and the first tool's start agree
        to the millisecond.

        Returns:
            The end of the model call, or ``None`` when the reply never finished.
        """
        return self._instant(self._object(self._data.get("time")).get("streamed"))

    @property
    def text(self) -> str:
        """A ``user`` or ``synthetic`` message's text; ``""`` on every other type."""
        return self._string(self._data.get("text")) or ""

    @property
    def model(self) -> ModelRef | None:
        """The model an ``assistant`` or ``compaction`` message ran on."""
        return ModelRef.from_wire(self._data.get("model"))

    @property
    def switched_model(self) -> ModelRef | None:
        """The model a ``model-switched`` marker selected; ``None`` on other types."""
        return self.model if self.kind == MessageType.MODEL_SWITCHED else None

    @property
    def outcome(self) -> str | None:
        """How the run an ``idle`` message closes ended."""
        return self._string(self._data.get("outcome"))

    @property
    def error(self) -> str | None:
        """The failure an ``idle`` or ``assistant`` message carries, verbatim."""
        return self._string(self._object(self._data.get("error")).get("message"))

    @property
    def usage(self) -> TokenUsage | None:
        """The tokens one assistant request reported; ``None`` when it reported none."""
        tokens = self._data.get("tokens")
        if not isinstance(tokens, dict):
            return None
        cache = self._object(tokens.get("cache"))
        return TokenUsage(
            input=self._count(tokens.get("input")),
            output=self._count(tokens.get("output")),
            reasoning=self._count(tokens.get("reasoning")),
            cache_creation=self._count(cache.get("write")),
            cache_read=self._count(cache.get("read")),
        )

    def blocks(self) -> tuple[tuple[ContentBlock, ...], tuple[AgentMessage, ...]]:
        """An assistant message's content, split the way the spine carries it.

        Returns:
            The message's own blocks (text, thinking, tool calls), and one
            ``tool`` message per call that has come back.
        """
        content: list[ContentBlock] = []
        results: list[AgentMessage] = []
        parts = self._data.get("content")
        for part in parts if isinstance(parts, list) else ():
            if not isinstance(part, dict):
                continue
            kind = part.get("type")
            if kind == PartType.TEXT:
                content.append(ContentBlock(type="text", text=self._string(part.get("text"))))
            elif kind == PartType.REASONING:
                content.append(ContentBlock(type="thinking", text=self._string(part.get("text"))))
            elif kind == PartType.TOOL:
                call, result = self._tool(part)
                if call is not None:
                    content.append(call)
                if result is not None:
                    results.append(result)
        return tuple(content), tuple(results)

    @property
    def child_session(self) -> str | None:
        """The sub-agent session a ``synthetic`` result message reports on, if any."""
        return self._string(self._object(self._data.get("metadata")).get("childID"))

    def spawns(self) -> dict[str, str]:
        """The sub-agent sessions this assistant message started.

        OpenCode records the child's session id on the tool call that spawned
        it, which is the edge a transcript nests a sub-agent under.

        Returns:
            ``child session id → spawning tool call id``; empty for a message
            that started none.
        """
        out: dict[str, str] = {}
        parts = self._data.get("content")
        for part in parts if isinstance(parts, list) else ():
            if not isinstance(part, dict):
                continue
            metadata = self._object(self._object(part.get("state")).get("metadata"))
            child, call_id = self._string(metadata.get("sessionID")), self._string(part.get("id"))
            if child and call_id:
                out[child] = call_id
        return out

    def _tool(self, part: dict[str, Any]) -> tuple[ContentBlock | None, AgentMessage | None]:
        """One tool part as its call block and, once settled, its result message.

        Args:
            part: A ``tool`` entry of an assistant message's content.

        Returns:
            ``(call, result)``. ``result`` is ``None`` while the call is still
            streaming or running; both are ``None`` for a part with no id or name.
        """
        name, call_id = self._string(part.get("name")), self._string(part.get("id"))
        state = self._object(part.get("state"))
        if not name or not call_id:
            return None, None
        # A streaming call's input is the partial JSON text, not yet an object.
        tool_input = state.get("input") if isinstance(state.get("input"), dict) else None
        call = ContentBlock(
            type="tool_use", tool_name=name, tool_use_id=call_id, tool_input=tool_input
        )
        status = state.get("status")
        if status not in ToolStatus.SETTLED:
            return call, None
        time = self._object(part.get("time"))
        ran, completed = self._instant(time.get("ran")), self._instant(time.get("completed"))
        outputs = state.get("content")
        text = "\n".join(
            entry["text"]
            for entry in (outputs if isinstance(outputs, list) else ())
            if isinstance(entry, dict) and isinstance(entry.get("text"), str)
        )
        failed = status == ToolStatus.ERROR
        if failed and not text:
            text = self._string(self._object(state.get("error")).get("message")) or ""
        exit_code = self._object(state.get("metadata")).get("exit")
        return call, AgentMessage(
            role="tool",
            content=(
                ContentBlock(
                    type="tool_result",
                    tool_use_id=call_id,
                    text=text or None,
                    is_error=failed,
                    # OpenCode times the call itself: `ran` to `completed`.
                    duration_ms=max(0, int((completed - ran).total_seconds() * 1000))
                    if ran is not None and completed is not None
                    else None,
                    exit_code=self._count(exit_code),
                ),
            ),
            timestamp=completed,
        )

    def compaction(self) -> CompactionBoundary | None:
        """The boundary a finished ``compaction`` message records.

        OpenCode states the trigger, the summary and the model on the record
        itself. It records no duration and no dropped-token count.

        Returns:
            The boundary, or ``None`` while the compaction is running or after
            it failed, since neither replaced any context.
        """
        if self._data.get("status") != CompactionStatus.COMPLETED:
            return None
        reason = self._data.get("reason")
        model = self.model
        return CompactionBoundary(
            trigger=reason if reason in ("auto", "manual") else None,
            at=self.at,
            dropped_tokens=None,
            summary=self._string(self._data.get("summary")) or "",
            model=model.model if model is not None else None,
        )

    @staticmethod
    def _string(value: object) -> str | None:
        """A non-empty string, else ``None``."""
        return value if isinstance(value, str) and value else None

    @staticmethod
    def _object(value: object) -> dict[str, Any]:
        """A JSON object, else ``{}``."""
        return value if isinstance(value, dict) else {}

    @staticmethod
    def _count(value: object) -> int | None:
        """A real integer, else ``None``; a bool is never a count."""
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    @staticmethod
    def _instant(value: object) -> datetime | None:
        """An epoch-millisecond number as an aware instant, else ``None``."""
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        try:
            return datetime.fromtimestamp(value / 1000, tz=UTC)
        except (OSError, OverflowError, ValueError):
            return None


class _OpenCodeParser:
    """Normalize one OpenCode session's ordered messages into Grove's projections.

    Args:
        records: The session's messages, oldest first, in the API's shape.
    """

    def __init__(self, records: Sequence[Mapping[str, Any]]) -> None:
        self._records = [_Record(record) for record in records if isinstance(record, Mapping)]
        self._spine: tuple[AgentMessage, ...] | None = None

    def messages(self) -> tuple[AgentMessage, ...]:
        """The session as Grove's spine.

        A ``synthetic`` message is input the user did not type (a sub-agent's
        result, a notice), so it rides as a ``notification`` and never counts
        as a human turn. So does a ``user`` message Grove wrote itself: one of
        its fenced reminders, or mail from another agent, which keeps its
        sender, recipient and subject.

        Returns:
            User, assistant, tool-result, notification and compaction messages
            in order. Markers such as ``idle`` and ``model-switched`` carry no
            conversation and are left out.
        """
        if self._spine is not None:
            return self._spine
        spawns = self.spawns()
        out: list[AgentMessage] = []
        for record in self._records:
            kind = record.kind
            if kind in (MessageType.USER, MessageType.SYNTHETIC):
                mail = MailboxEnvelope.parse(record.text) if kind == MessageType.USER else None
                # Grove's own reminders and the mail it carries arrive as user
                # input, and nobody typed them.
                typed = (
                    kind == MessageType.USER
                    and mail is None
                    and not GroveInstruction.is_authored(record.text)
                )
                out.append(
                    AgentMessage(
                        role="user" if typed else "notification",
                        content=(ContentBlock(type="text", text=record.text),),
                        message_id=record.id,
                        # A sub-agent's result names the call that started it.
                        tool_use_id=spawns.get(record.child_session or ""),
                        timestamp=record.at,
                        mailbox=MailboxMessage(
                            kind="peer",
                            sender=mail.sender,
                            recipient=mail.recipient,
                            subject=mail.subject,
                            body=mail.body,
                        )
                        if mail is not None
                        else None,
                    )
                )
            elif kind == MessageType.ASSISTANT:
                content, results = record.blocks()
                model = record.model
                out.append(
                    AgentMessage(
                        role="assistant",
                        content=content,
                        message_id=record.id,
                        model=model.model if model is not None else None,
                        usage=record.usage,
                        timestamp=record.at,
                        first_token_at=record.first_token_at,
                        completed_at=record.streamed_at,
                    )
                )
                out.extend(results)
            elif kind == MessageType.COMPACTION and (boundary := record.compaction()) is not None:
                out.append(
                    AgentMessage(
                        role="compaction",
                        message_id=record.id,
                        timestamp=record.at,
                        compaction=boundary,
                    )
                )
        self._spine = tuple(out)
        return self._spine

    def spawns(self) -> dict[str, str]:
        """Every sub-agent session this session started, by its spawning tool call.

        Returns:
            ``child session id → tool call id`` across the whole session.
        """
        out: dict[str, str] = {}
        for record in self._records:
            if record.kind == MessageType.ASSISTANT:
                out.update(record.spawns())
        return out

    def activity(self) -> AgentActivity:
        """What the session is doing, read off its own turn markers.

        OpenCode closes every run with an ``idle`` message naming its outcome,
        so a session whose last message is anything else is mid-run. An open
        ``question`` call outranks that: the run is waiting on a person.

        Returns:
            The activity; ``UNKNOWN`` for a session with no messages yet.
        """
        messages = self.messages()
        human_turns = 0
        replies: list[int] = []
        tool_calls = 0
        tokens_in = 0
        tokens_out = 0
        # A tool call that starts running, and a block of prose that lands,
        # rewrite a part and create no message. Read off message times alone,
        # the session looked unchanged and an open page kept the older view.
        last_event_at = max(
            (record.updated_at for record in self._records if record.updated_at is not None),
            default=None,
        )
        for message in messages:
            if message.timestamp is not None and (
                last_event_at is None or message.timestamp > last_event_at
            ):
                last_event_at = message.timestamp
            if message.role == "user":
                human_turns += 1
                replies.append(0)
            elif message.role == "assistant":
                if replies:
                    replies[-1] += 1
                tool_calls += len(message.tool_names())
                if message.usage is not None:
                    tokens_in += sum(
                        value or 0
                        for value in (
                            message.usage.input,
                            message.usage.cache_creation,
                            message.usage.cache_read,
                        )
                    )
                    tokens_out += message.usage.output or 0
        state, error, questions = self._state(messages)
        # The newest prompt, as Claude Code's reader selects it.
        task = self.last_prompt()
        # A sub-agent reports back with a synthetic message naming its session,
        # so one that was started and has not reported yet is still running.
        reported = {record.child_session for record in self._records}
        active_subagents = len(self.spawns().keys() - reported)
        # OpenCode ends the parent's run while a background sub-agent works and
        # starts a new one when the result arrives. The work is not over.
        if state is AgentActivityState.WAITING and active_subagents:
            state = AgentActivityState.WORKING
        return AgentActivity(
            state=state,
            active_subagents=active_subagents,
            current_task=self._truncate(task, _TASK_TEXT_CAP) if task else None,
            human_turns=human_turns,
            assistant_replies=sum(replies),
            replies_per_turn=tuple(replies),
            tool_calls=tool_calls,
            model=self._model(),
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            last_event_at=last_event_at,
            started_at=self._records[0].at if self._records else None,
            error_detail=error,
            questions=questions,
        )

    def _state(
        self, messages: tuple[AgentMessage, ...]
    ) -> tuple[AgentActivityState, str | None, tuple[AgentQuestion, ...]]:
        """The activity state, its failure text, and any question standing open.

        Args:
            messages: The session's spine.

        Returns:
            ``(state, error, questions)``. ``error`` is set only for a failed
            run and ``questions`` only while one waits for an answer.
        """
        turn_markers = (
            MessageType.USER,
            MessageType.SYNTHETIC,
            MessageType.ASSISTANT,
            MessageType.COMPACTION,
            MessageType.IDLE,
        )
        tail = next((r for r in reversed(self._records) if r.kind in turn_markers), None)
        if tail is None:
            return AgentActivityState.UNKNOWN, None, ()
        if tail.kind == MessageType.IDLE:
            if tail.outcome == Outcome.FAILED:
                return AgentActivityState.ERROR, tail.error, ()
            return AgentActivityState.WAITING, None, ()
        outcomes = tool_outcomes(messages)
        last_reply = next((m for m in reversed(messages) if m.role == "assistant"), None)
        questions = tuple(
            question
            for block in (last_reply.content if last_reply is not None else ())
            if block.type == "tool_use" and (block.tool_use_id or "") not in outcomes
            for question in AgentQuestion.from_tool_call(
                block.tool_name or "", block.tool_input, block.tool_use_id or ""
            )
        )
        if questions:
            return AgentActivityState.BLOCKED, None, questions
        return AgentActivityState.WORKING, None, ()

    def _model(self) -> str | None:
        """The model the session is on now: its newest reply or model switch."""
        for record in reversed(self._records):
            ref = record.model if record.kind == MessageType.ASSISTANT else record.switched_model
            if ref is not None:
                return ref.model
        return None

    def turns(self, *, last: int | None = None) -> tuple[SessionTurn, ...]:
        """The session grouped into human turns for a transcript view.

        Args:
            last: Keep only this many newest turns; ``None`` keeps them all.

        Returns:
            One turn per human prompt, each holding the replies, tool cards,
            notices and compaction markers that followed it.
        """
        messages = self.messages()
        outcomes = tool_outcomes(messages)
        turns: list[SessionTurn] = []
        entries: list[DigestEntry] = []
        current: AgentMessage | None = None

        def flush() -> None:
            turns.append(
                SessionTurn(
                    user_text=current.text() if current else "",
                    started_at=current.timestamp if current else None,
                    entries=tuple(entries),
                )
            )
            entries.clear()

        for message in messages:
            if message.role == "user":
                if current is not None or entries:
                    flush()
                current = message
            elif message.role == "assistant":
                entries.extend(
                    replace(entry, at=message.timestamp)
                    for entry in DigestEntry.from_assistant(message, outcomes)
                )
            elif message.role == "notification":
                entries.append(
                    DigestEntry(
                        "notification",
                        message.mailbox.body if message.mailbox else message.text(),
                        mailbox=message.mailbox,
                        at=message.timestamp,
                    )
                )
            elif message.role == "compaction" and message.compaction is not None:
                entries.append(
                    DigestEntry(
                        "compaction",
                        message.compaction.headline(),
                        compaction=message.compaction,
                        at=message.timestamp,
                    )
                )
        if current is not None or entries:
            flush()
        if last is not None:
            return tuple(turns[-last:]) if last > 0 else ()
        return tuple(turns)

    def digest(self) -> OrderedDigest:
        """A short, payload-free outline of the session's newest entries."""
        entries: list[DigestEntry] = []
        for message in self.messages():
            if message.role in ("user", "notification"):
                entries.append(
                    DigestEntry(message.role, self._truncate(message.text(), _DIGEST_TEXT_CAP))
                )
            elif message.role == "assistant":
                for block in message.content:
                    if block.type in ("text", "thinking") and block.text:
                        entries.append(
                            DigestEntry("assistant", self._truncate(block.text, _DIGEST_TEXT_CAP))
                        )
                    elif block.type == "tool_use":
                        entries.append(DigestEntry("tool", block.tool_name or "tool"))
            elif message.role == "compaction" and message.compaction is not None:
                entries.append(DigestEntry("compaction", message.compaction.headline()))
        return OrderedDigest(tuple(entries[-_DIGEST_MAX_ENTRIES:]))

    def first_prompt(self) -> str | None:
        """The first thing a person asked; ``None`` before any human turn."""
        return next(self._asked(self.messages()), None)

    def last_prompt(self) -> str | None:
        """The newest thing a person asked; ``None`` before any human turn."""
        return next(self._asked(reversed(self.messages())), None)

    @staticmethod
    def _asked(messages: Iterable[AgentMessage]) -> Iterator[str]:
        """The prompts a person wrote, in the order given.

        Grove's greeting opens every owned session as a user message. Counted
        as a prompt, it became the task and the first prompt of every OpenCode
        session: the fleet card, the session list and the public ticket comment
        all read "Initialize this Grove-owned native session".

        Args:
            messages: The session's spine, oldest or newest first.

        Returns:
            Each human prompt's text, the greeting left out.
        """
        return (
            text
            for message in messages
            if message.role == "user" and (text := message.text()).strip() != GroveInstruction.BOOT
        )

    @staticmethod
    def _truncate(text: str | None, cap: int) -> str:
        """Collapse whitespace and cut to ``cap`` characters with an ellipsis."""
        compact = " ".join((text or "").split())
        return compact if len(compact) <= cap else compact[: cap - 1].rstrip() + "…"


class OpencodeAdapter:
    """Introspect OpenCode 2's shared session history as an :class:`AgentAdapter`."""

    kind = "opencode"
    remote = False
    resumable = True
    # OpenCode keeps undelivered prompts in its own inbox table, so an empty
    # queue is a real answer.
    reports_queue = True
    reports_tool_errors = True
    # OpenCode names its reasoning variants per model (`GET /api/model` lists
    # `none/thinking` for one and `low…max` for another), so there is no single
    # ladder to offer or validate against.
    efforts: tuple[str, ...] = ()
    native_controls: frozenset[str] = frozenset({"compact", "command"})
    SUBAGENT_SETTLED_AFTER_SECONDS: ClassVar[int] = DEFAULT_SIDECAR_MAX_AGE_SECONDS
    """How long after its last change a sub-agent session stays in the live
    fleet. The same window Claude Code's sub-agent files settle after."""

    def mint_session_id(self, *, fork: bool = False) -> str | None:
        """A ``ses_``-prefixed id, which OpenCode accepts for a new session.

        Args:
            fork: The launch copies another session. OpenCode's fork route
                mints the copy's id itself, so nothing is pinned.

        Returns:
            The id, or ``None`` for a fork, which is then discovered by its directory.
        """
        return None if fork else f"{SESSION_ID_PREFIX}{uuid.uuid4().hex}"

    def launch_decoration(self, session_id: str, *, resume: bool = False) -> list[str]:
        """``--session <id>``, which continues that session or creates it under that id.

        One flag serves both, so the same tokens mint a fresh session and
        resume an existing one. An owned launch reads them off the command and
        makes the same create-or-continue call over the API.

        Args:
            session_id: The session to continue or create.
            resume: Unused; OpenCode does not distinguish the two.

        Returns:
            The flag and the id.
        """
        del resume
        return [SESSION_FLAG, session_id]

    def fork_decoration(self, source_session_id: str, *, native: bool = False) -> list[str]:
        """Grove's own fork token for an owned launch; nothing for a terminal one.

        OpenCode forks over its API, and the copy starts in the SOURCE session's
        directory, so the owner forks and then moves it into the new worktree.
        The interactive TUI has no flag that does both.

        Args:
            source_session_id: The session whose conversation is copied.
            native: Whether the launch is a Grove-owned native session.

        Returns:
            ``--fork <id>`` for the owner to act on, or ``[]`` for a terminal launch.
        """
        return [FORK_FLAG, source_session_id] if native else []

    def model_decoration(self, model: str, *, native: bool = False) -> list[str]:
        """Grove's own model token for an owned launch; nothing for a terminal one.

        OpenCode 2's TUI takes no model flag (``opencode --model x`` prints the
        help and exits), so a terminal session starts on OpenCode's configured
        model. The owner creates its session on the model named here.

        Args:
            model: ``provider/model``, forwarded verbatim.
            native: Whether the launch is a Grove-owned native session.

        Returns:
            ``--model <id>`` for the owner to act on, or ``[]`` for a terminal launch.
        """
        return [MODEL_FLAG, model] if native else []

    def prompt_decoration(self, prompt: str) -> list[str]:
        """``--prompt <text>``, so the TUI boots already working on the task."""
        return [PROMPT_FLAG, prompt]

    def title_decoration(self, title: str, *, native: bool = False) -> list[str]:
        """Grove's own title token for an owned launch; nothing for a terminal one.

        The owner creates its session under this name. OpenCode's TUI has no
        flag that names the session it opens.

        Args:
            title: The workspace's title.
            native: Whether the launch is a Grove-owned native session.

        Returns:
            ``--title <text>`` for the owner to act on, or ``[]`` for a terminal launch.
        """
        return [TITLE_FLAG, title] if native and title else []

    def rename_session(self, session_id: str, title: str, *, command: str) -> bool:
        """Rename a session through OpenCode's own API, whoever is running it.

        Sent through the background service OpenCode's CLI talks to. Measured
        on 2.4.3: a name set that way survives later runs on the server that
        owns the session, so one call serves native and terminal sessions.

        Args:
            session_id: The session to rename.
            title: Its new name.
            command: The agent's configured launch command.

        Returns:
            ``True`` when OpenCode accepted the name, ``False`` when the
            command names no binary or the call failed.
        """
        argv = AgentVersionProbe.probe_argv(
            command,
            "api",
            "PATCH",
            Route.session(session_id),
            "--data",
            json.dumps({"title": title}),
        )
        return bool(argv) and _probe_opencode(argv) is not None

    def seed_session(self, seed: SessionSeed, *, command: str) -> None:
        """Create the seed's session in OpenCode through its own import.

        The launch that follows names the same id, and OpenCode continues a
        session that exists, so the agent starts inside the moved conversation.

        Args:
            seed: The conversation, with the id and directory of the new session.
            command: The agent's configured launch command.

        Raises:
            SessionSeedError: The command names no binary, OpenCode refused the
                document, or it stored fewer messages than the document held.
        """
        document = OpenCodeImport(seed, imported_at=datetime.now(UTC)).document()
        argv = AgentVersionProbe.probe_argv(
            command, *Import.ARGV, Import.DIRECTORY_FLAG, str(seed.cwd)
        )
        if not argv:
            raise SessionSeedError(f"agent command {command!r} names no OpenCode binary")
        # The document is the whole conversation, so it stays private to this
        # user and is gone as soon as OpenCode has read it.
        with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8") as handle:
            json.dump(document, handle)
            handle.flush()
            refusal = _import_opencode((*argv, handle.name))
        if refusal is not None:
            raise SessionSeedError(f"OpenCode did not import the conversation: {refusal}")
        # OpenCode drops a message it cannot decode and still reports success,
        # so the only proof of a whole move is counting what it kept.
        sent, kept = len(document["messages"]), len(OpenCodeStore.messages(seed.session_id))
        if kept != sent:
            raise SessionSeedError(f"OpenCode kept {kept} of the {sent} messages it was given")

    def effort_decoration(self, effort: str) -> list[str]:
        del effort
        return []

    def offline_decoration(self) -> list[str]:
        return []

    def telemetry_env(self) -> dict[str, str]:
        return {}

    def available_models(self, command: str) -> tuple[str, ...]:
        """Discover exact ``provider/model`` ids from the configured CLI first.

        ``opencode models`` is OpenCode's native catalog and preserves custom
        provider ids verbatim. A local server's provider map is an availability
        fallback only when the CLI cannot be executed, never a competing policy.

        The probe rides the WHOLE configured command (see
        ``AgentVersionProbe.probe_argv``), not just its first token: a gateway
        profile wraps the binary in a credential injector
        (``ssm-cli run … -- opencode``), so probing the bare first token runs
        the wrapper with a subcommand it does not have and yields nothing —
        and even if it resolved, it would enumerate without the credentials
        the gateway needs.
        """
        argv = AgentVersionProbe.probe_argv(command, "models")
        raw = _probe_opencode(argv) if argv else None
        if raw is not None:
            return _parse_opencode_models(raw)
        client = _OpenCodeClient.for_reads()
        return (client.models() if client is not None else None) or ()

    def tool_version(self, command: str) -> str | None:
        return AgentVersionProbe.version(command, "--version")

    def transcript_root(self, path: Path) -> Path | None:
        """``None``: the one SQLite database is written in place, never appended."""
        del path
        return None

    def transcript_home(self) -> Path | None:
        return None

    def locate_transcripts(self, cwd: Path, session_id: str) -> list[Path]:
        """The files that hold this session: OpenCode's shared database and its write-ahead log.

        OpenCode has no per-session file. Its database runs in WAL mode, so a
        write lands in ``opencode.db-wal`` and the database file itself moves
        only at a checkpoint. Everything that asks "did this session change"
        asks it of these paths (the file watcher, the stat-keyed caches, the
        usage fingerprint). Measured with the database alone: a running
        session's tool calls reached Grove up to a minute late, in bursts, and
        the workspace read as stuck in between.

        Args:
            cwd: Unused; the store is shared by every directory.
            session_id: The session to locate.

        Returns:
            The database first, then the log when it exists. ``[]`` when the
            session is not recorded.
        """
        del cwd
        if not OpenCodeStore.session(session_id):
            return []
        database = OpenCodeHome.database_path()
        log = database.with_name(database.name + "-wal")
        return [database, log] if log.is_file() else [database]

    def discover_sessions(self, cwd: Path, *, exclude_id: str | None = None) -> list[str]:
        return [
            row["id"] for row in OpenCodeStore.sessions(directory=cwd) if row["id"] != exclude_id
        ]

    def discover_births(
        self, cwd: Path, *, exclude_id: str | None = None
    ) -> list[tuple[str, datetime | None, float]]:
        return [
            (row["id"], _Record._instant(row["time_created"]), row["time_updated"] / 1000)
            for row in OpenCodeStore.sessions(directory=cwd)
            if row["id"] != exclude_id
        ]

    def discover_all(self) -> tuple[SessionRef, ...]:
        path = OpenCodeHome.database_path()
        try:
            size = path.stat().st_size
        except OSError:
            size = None
        return tuple(
            SessionRef(
                session_id=row["id"],
                adapter_kind=self.kind,
                cwd=row["directory"],
                transcript_path=path,
                birth=_Record._instant(row["time_created"]),
                mtime=row["time_updated"] / 1000,
                size_bytes=size,
            )
            for row in OpenCodeStore.sessions()
        )

    def list_sessions(self, cwd: Path) -> list[SessionSummary]:
        return [self._summary(row) for row in OpenCodeStore.sessions(directory=cwd)]

    def session_summary(
        self, cwd: Path, session_id: str, *, full: bool = False
    ) -> SessionSummary | None:
        del cwd
        row = OpenCodeStore.session(session_id)
        return self._summary(row, full=full) if row is not None else None

    def read_messages(self, cwd: Path, session_id: str) -> tuple[AgentMessage, ...]:
        del cwd
        return self._messages(session_id)

    def read_turns(
        self, cwd: Path, session_id: str, *, last: int | None = None
    ) -> tuple[SessionTurn, ...]:
        del cwd
        client = _OpenCodeClient.for_reads()
        live = client.messages(session_id) if client is not None else None
        if live is not None:
            return _OpenCodeParser(live).turns(last=last)
        signature = OpenCodeStore.signature(session_id)
        if signature is None:
            return _OpenCodeParser(OpenCodeStore.messages(session_id)).turns(last=last)
        if signature[0] <= _FULL_TRANSCRIPT_MEMO_MAX_MESSAGES:
            return self._parser(session_id).turns(last=last)
        if last is None:
            return _OpenCodeParser(OpenCodeStore.messages(session_id)).turns()
        return _MEMO.get_or_compute(
            ("opencode-turns", str(OpenCodeHome.database_path()), session_id, last),
            (),
            lambda: _OpenCodeParser(OpenCodeStore.messages(session_id)).turns(last=last),
            signature=signature,
        )

    def parse_activity(self, cwd: Path, session_id: str) -> AgentActivity:
        """The session's activity, titled with the name OpenCode gave the session."""
        del cwd
        row = OpenCodeStore.session(session_id)
        activity = self._derived(session_id).activity
        return replace(activity, title=row["title"] or None) if row is not None else activity

    def transcript_digest(self, cwd: Path, session_id: str) -> OrderedDigest:
        del cwd
        return self._derived(session_id).digest

    def session_controls(self, cwd: Path, session_id: str) -> SessionControls:
        """OpenCode's own commands, skills and MCP servers for this directory.

        Args:
            cwd: The session's directory; project config changes all three lists.
            session_id: Unused; the catalog belongs to the directory.

        Returns:
            The three lists, each empty when OpenCode's server did not answer.
        """
        del session_id
        catalog = _OpenCodeCatalog(cwd)
        return SessionControls(
            commands=catalog.controls(Catalog.COMMANDS, "name"),
            skills=catalog.controls(Catalog.SKILLS, "id"),
            mcp_servers=catalog.controls(Catalog.MCP_SERVERS, "name"),
        )

    def final_result(self, cwd: Path, session_id: str) -> FinalResult | None:
        del cwd
        return self._derived(session_id).final_result

    def latest_todo(self, cwd: Path, session_id: str) -> TodoList | None:
        """The session's newest ``todowrite`` list, read off the transcript.

        OpenCode keeps a ``todo`` table and, on 2.4.3, writes nothing to it, so
        the tool call is the only record of the list.

        Args:
            cwd: The session's directory.
            session_id: The session whose list to read.

        Returns:
            The list, or ``None`` when the session never wrote one. OpenCode's
            todo tool is off until ``experimental.todo`` is set.
        """
        del cwd
        return self._derived(session_id).latest_todo

    def pending_queue(self, cwd: Path, session_id: str) -> tuple[QueuedMessage, ...]:
        """What OpenCode is still holding for this session, in its own delivery order.

        Read from OpenCode's inbox, never from the transcript: a message is
        there precisely because nothing has been written for it yet. Only
        ``user`` items are listed. OpenCode's own ``synthetic`` items (a
        sub-agent's result, a fork notice) are its bookkeeping, not something
        anybody sent.

        Mail Grove carries reads as its subject. The envelope is JSON for the
        agent, and the queue is read by a person.

        Args:
            cwd: Unused; the inbox is keyed by session id.
            session_id: The session whose queue to read.

        Returns:
            One entry per waiting message, first to be delivered first.
        """
        del cwd
        queued: list[QueuedMessage] = []
        for row in OpenCodeStore.inbox(session_id):
            if row["type"] != MessageType.USER:
                continue
            text = OpenCodeStore.json(row["payload"]).get("text")
            if not isinstance(text, str) or not text.strip():
                continue
            mail = MailboxEnvelope.parse(text)
            queued.append(
                QueuedMessage(
                    text=f"Mail: {mail.subject}" if mail is not None and mail.subject else text,
                    sent_at=_Record._instant(row["time_created"]),
                    position=len(queued),
                )
            )
        return tuple(queued)

    def latest_task(self, cwd: Path, session_id: str) -> str | None:
        del cwd
        return self._derived(session_id).last_prompt

    def fleet_activity(
        self, cwd: Path, session_id: str
    ) -> list[tuple[AgentSession, AgentActivity]]:
        """Every descendant published by OpenCode's explicit parent edge.

        The walk follows recorded parent edges and never scans a cwd, so a
        contemporaneous top-level session cannot be adopted as a child merely
        because it shares the project directory. Only children that changed
        within ``SUBAGENT_SETTLED_AFTER_SECONDS`` are listed; a settled one is
        still readable through :meth:`subagent_turns`.
        """
        del cwd
        # The activity poll calls this every tick, so a child that stopped
        # changing leaves the list: a session with fifty finished sub-agents
        # must not cost fifty transcript reads a second.
        settled_before = (time.time() - self.SUBAGENT_SETTLED_AFTER_SECONDS) * 1000
        live = {
            child_id: (parent_id, row)
            for child_id, parent_id in self._descendants(session_id).items()
            if (row := OpenCodeStore.session(child_id)) is not None
            and row["time_updated"] >= settled_before
        }
        # Each parent's transcript names the tool call that started each child.
        spawns: dict[str, str] = {}
        for parent in {parent_id for parent_id, _ in live.values()}:
            spawns.update(self._derived(parent).spawns)
        out: list[tuple[AgentSession, AgentActivity]] = []
        for child_id, (parent_id, row) in live.items():
            # `full` because this method PUBLISHES each child's activity; the
            # metadata-only default would make every child unusable here.
            summary = self._summary(row, full=True)
            # `SessionSummary.activity` is nullable — a summary can resolve while
            # its parse products do not — and this method's contract is a
            # non-null activity per child. Skip rather than publish a `None`
            # the caller would have to re-check: a child Grove cannot describe
            # is honestly absent from the fleet, not a row with no state.
            if summary.activity is None:
                continue
            out.append(
                (
                    AgentSession(
                        session_id=child_id,
                        transcript_path=summary.transcript_path,
                        adapter_kind=self.kind,
                        provenance="fs_discovered",
                        parent_session_id=parent_id,
                        spawn_tool_use_id=spawns.get(child_id),
                    ),
                    summary.activity,
                )
            )
        return out

    def subagent_turns(
        self, cwd: Path, session_id: str, thread_id: str, *, last: int | None = None
    ) -> tuple[SessionTurn, ...]:
        """One real descendant session projected through this adapter's turn builder."""
        if thread_id not in self._descendants(session_id):
            return ()
        return self.read_turns(cwd, thread_id, last=last)

    @staticmethod
    def _descendants(session_id: str) -> dict[str, str]:
        """The parent edge, from a configured server when one is named."""
        client = _OpenCodeClient.for_reads()
        live = client.descendants(session_id) if client is not None else None
        return live if live is not None else OpenCodeStore.descendants(session_id)

    def session_signature(self, session_id: str) -> tuple[object, ...] | None:
        """Cheap version token for ``session_id`` when backed by the local SQLite store.

        Returns ``None`` when a live HTTP server is configured or the DB cannot
        be fingerprinted, so callers fall back to a fresh read.
        """
        if _OpenCodeClient.for_reads() is not None:
            return None
        signature = OpenCodeStore.signature(session_id)
        if signature is None:
            return None
        return (str(OpenCodeHome.database_path()), signature)

    def _messages(self, session_id: str) -> tuple[AgentMessage, ...]:
        return self._parser(session_id).messages()

    def _derived(self, session_id: str) -> _OpenCodeDerived:
        """Compact per-session projections, memoized by row signature."""
        client = _OpenCodeClient.for_reads()
        live = client.messages(session_id) if client is not None else None
        if live is not None:
            return _OpenCodeDerived.from_parser(_OpenCodeParser(live))
        signature = OpenCodeStore.signature(session_id)
        if signature is None:
            return _OpenCodeDerived.from_parser(_OpenCodeParser(OpenCodeStore.messages(session_id)))
        # Every OpenCode session shares one database, so any session's write
        # wakes every OpenCode workspace. Small sessions share one cached parser
        # across messages/turns/derived; large sessions (>2k messages) skip the
        # 64 MB-busting raw parser and cache only the ~30 KB derived bundle.
        return _MEMO.get_or_compute(
            ("opencode-derived", str(OpenCodeHome.database_path()), session_id),
            (),
            lambda: _OpenCodeDerived.from_parser(self._parser(session_id)),
            signature=signature,
        )

    def _parser(self, session_id: str) -> _OpenCodeParser:
        """One read of a session's messages, live-first only when a server is named."""
        client = _OpenCodeClient.for_reads()
        live = client.messages(session_id) if client is not None else None
        if live is not None:
            return _OpenCodeParser(live)
        signature = OpenCodeStore.signature(session_id)
        if signature is None or signature[0] > _FULL_TRANSCRIPT_MEMO_MAX_MESSAGES:
            return _OpenCodeParser(OpenCodeStore.messages(session_id))
        return _MEMO.get_or_compute(
            ("opencode-session", str(OpenCodeHome.database_path()), session_id),
            (),
            lambda: _OpenCodeParser(OpenCodeStore.messages(session_id)),
            signature=signature,
        )

    def _summary(self, row: sqlite3.Row, *, full: bool = True) -> SessionSummary:
        """One session row, with its parse products only when ``full``.

        The row itself is metadata the session table already holds; the three
        parse products below each need every message of the session read and
        normalized. Honouring ``full`` is what keeps the identity-keyed resolve
        inside the protocol's metadata-only cost guarantee — a listing that
        resolves a minted id on every scan must not pay a whole-session parse
        per row to do it. ``None`` here means NOT PARSED AT THIS SCOPE, which
        the wire already contracts, never "this session has no activity".
        """
        derived = self._derived(row["id"]) if full else None
        path = OpenCodeHome.database_path()
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        return SessionSummary(
            session_id=row["id"],
            adapter_kind=self.kind,
            transcript_path=path,
            cwd=row["directory"],
            created_at=_Record._instant(row["time_created"]),
            modified_at=_Record._instant(row["time_updated"]),
            size_bytes=size,
            title=row["title"] or None,
            first_prompt=derived.first_prompt if derived else None,
            last_prompt=derived.last_prompt if derived else None,
            activity=replace(derived.activity, title=row["title"] or None) if derived else None,
        )
