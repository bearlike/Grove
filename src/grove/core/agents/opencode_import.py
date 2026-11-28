"""The session document OpenCode 2 imports, built from Grove's message spine.

Moving a conversation into OpenCode is a projection, not a file conversion.
Every adapter already reads its own transcript into :class:`AgentMessage`, so
this module never learns another tool's format. It turns that spine into the
``{info, messages}`` document ``opencode session import`` accepts.

Nothing here touches a file, a clock or a process. The adapter runs the import.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator, Mapping
from datetime import datetime
from types import MappingProxyType
from typing import Any, Final, NamedTuple

from grove.core.agents.model import (
    AgentMessage,
    ContentBlock,
    SessionSeed,
    ToolOutcome,
    tool_outcomes,
)
from grove.core.agents.opencode_wire import (
    CompactionReason,
    CompactionStatus,
    Finish,
    Import,
    MessageType,
    ModelRef,
    Outcome,
    PartType,
    ToolStatus,
)

UNRETURNED: Final = "This tool call had not returned when the session was moved here."
"""What a call still in flight at the moment of the move reads as. OpenCode
would wait on a call left ``running``, and nothing will ever answer this one."""


class ToolTranslation(NamedTuple):
    """One tool of another agent under the name and argument keys OpenCode uses.

    Attributes:
        name: OpenCode's name for the tool.
        keys: Argument keys OpenCode spells differently, source to OpenCode.
            A key that is not listed is carried as it is.
    """

    name: str
    keys: Mapping[str, str] = MappingProxyType({})

    def arguments(self, tool_input: Mapping[str, Any]) -> dict[str, Any]:
        """Rename one call's arguments.

        Args:
            tool_input: The arguments as the source agent recorded them.

        Returns:
            The same values under OpenCode's keys.
        """
        return {self.keys.get(key, key): value for key, value in tool_input.items()}


FOREIGN_TOOLS: Final[Mapping[str, Mapping[str, ToolTranslation]]] = {
    "claude_code": {
        "Bash": ToolTranslation("shell", {"run_in_background": "background"}),
        "Read": ToolTranslation("read", {"file_path": "path"}),
        "Write": ToolTranslation("write", {"file_path": "path"}),
        "Edit": ToolTranslation(
            "edit",
            {
                "file_path": "path",
                "old_string": "oldString",
                "new_string": "newString",
                "replace_all": "replaceAll",
            },
        ),
        "Glob": ToolTranslation("glob"),
        "Grep": ToolTranslation("grep", {"glob": "include"}),
        "WebFetch": ToolTranslation("webfetch"),
        "WebSearch": ToolTranslation("websearch"),
        "Skill": ToolTranslation("skill", {"skill": "id"}),
        "Agent": ToolTranslation("subagent", {"subagent_type": "agent"}),
        "Task": ToolTranslation("subagent", {"subagent_type": "agent"}),
        "AskUserQuestion": ToolTranslation("question"),
        "TodoWrite": ToolTranslation("todowrite"),
    },
}
"""Tools OpenCode has under another name, by the adapter kind that recorded them.

A model continues in the vocabulary its history uses. Measured on 2.4.3: with
Claude Code's names left in place, the next call asked for ``Bash``, a tool
OpenCode does not offer. A tool with no counterpart here keeps its own name.
"""


class OpenCodeImport:
    """One conversation as the document OpenCode 2 imports.

    Args:
        seed: The conversation, with the id and directory of the new session.
        imported_at: When the move happens. It stamps a conversation whose
            source recorded no time at all.
    """

    _NO_TOKENS: Final[Mapping[str, Any]] = {
        "input": 0,
        "output": 0,
        "reasoning": 0,
        "cache": {"read": 0, "write": 0},
    }
    """OpenCode spent nothing on a conversation another agent held."""

    def __init__(self, seed: SessionSeed, *, imported_at: datetime) -> None:
        self._seed = seed
        self._imported_at = self._ms(imported_at)

    def document(self) -> dict[str, Any]:
        """Build the whole import document.

        Returns:
            ``{info, messages}``. ``messages`` always ends with an ``idle``
            marker, so OpenCode reads the session as waiting for its next prompt.
        """
        stamps = self._stamps()
        messages = list(self._messages(stamps))
        opened = stamps[0] if stamps else self._imported_at
        closed = stamps[-1] if stamps else self._imported_at
        messages.append(
            {
                "id": self._message_id(len(stamps), closed),
                "type": MessageType.IDLE,
                "time": {"created": closed},
                "outcome": Outcome.SUCCEEDED,
            }
        )
        return {"info": self._info(opened, closed), "messages": messages}

    def _info(self, opened: int, closed: int) -> dict[str, Any]:
        """The session record.

        Args:
            opened: When the conversation started, in epoch milliseconds.
            closed: When its last message was written.

        Returns:
            Every field the server requires, plus the title and model when the
            seed names them.
        """
        info: dict[str, Any] = {
            "id": self._seed.session_id,
            "projectID": Import.GLOBAL_PROJECT,
            "cost": 0,
            "tokens": dict(self._NO_TOKENS),
            "time": {"created": opened, "updated": closed},
            "location": {"directory": str(self._seed.cwd)},
        }
        if self._seed.title:
            info["title"] = self._seed.title
        model = ModelRef.parse(self._seed.model)
        if model is not None:
            info["model"] = model.to_wire()
        return info

    def _stamps(self) -> list[int]:
        """A creation time for every message, never running backwards.

        A message without a timestamp takes the last one seen. OpenCode orders
        by time as well as position, so a gap must not sort a message early.

        Returns:
            Epoch milliseconds, index-aligned with the seed's messages.
        """
        known = (self._ms(m.timestamp) for m in self._seed.messages if m.timestamp is not None)
        running = next(known, self._imported_at)
        stamps: list[int] = []
        for message in self._seed.messages:
            if message.timestamp is not None:
                running = max(running, self._ms(message.timestamp))
            stamps.append(running)
        return stamps

    def _messages(self, stamps: list[int]) -> Iterator[dict[str, Any]]:
        """Project each spine message OpenCode has a message type for.

        A ``tool`` message carries only results, and each result is folded into
        the call it answers. A sub-agent's messages belong to a session of its
        own, which a move does not carry.

        Args:
            stamps: The creation time of each message, from :meth:`_stamps`.

        Yields:
            One OpenCode message per user, notification, assistant and
            compaction message that has something to show.
        """
        outcomes = tool_outcomes(self._seed.messages)
        for index, (message, at) in enumerate(zip(self._seed.messages, stamps, strict=True)):
            if message.is_sidechain:
                continue
            body = self._body(message, at, outcomes)
            if body is not None:
                # A body that sets its own ``time`` (an assistant reply) wins.
                yield {"id": self._message_id(index, at), "time": {"created": at}, **body}

    def _body(
        self, message: AgentMessage, at: int, outcomes: Mapping[str, ToolOutcome]
    ) -> dict[str, Any] | None:
        """The fields of one message beyond its id and creation time.

        Args:
            message: The spine message.
            at: Its creation time in epoch milliseconds.
            outcomes: Every tool result in the conversation, by call id.

        Returns:
            The message's own fields, or ``None`` when it has nothing OpenCode
            can hold (a result-only message, an empty prompt, a reply that was
            reasoning alone).
        """
        text = message.text()
        match message.role:
            case "user" if text:
                return {"type": MessageType.USER, "text": text}
            case "notification" if text:
                return {"type": MessageType.SYNTHETIC, "text": text}
            case "assistant":
                return self._assistant(message, at, outcomes)
            case "compaction" if message.compaction is not None:
                manual = message.compaction.trigger == CompactionReason.MANUAL
                return {
                    "type": MessageType.COMPACTION,
                    "status": CompactionStatus.COMPLETED,
                    # The server requires a reason. A harness that records none
                    # compacted on its own far more often than it was asked to.
                    "reason": CompactionReason.MANUAL if manual else CompactionReason.AUTO,
                    "summary": message.compaction.summary,
                }
            case _:
                return None

    def _assistant(
        self, message: AgentMessage, at: int, outcomes: Mapping[str, ToolOutcome]
    ) -> dict[str, Any] | None:
        """One assistant reply: its prose and its tool calls, in order.

        Reasoning is left behind. Claude Code records a signature and no text,
        and a provider may refuse a history holding reasoning it did not sign.

        Args:
            message: The assistant message.
            at: Its creation time in epoch milliseconds.
            outcomes: Every tool result in the conversation, by call id.

        Returns:
            The assistant fields, or ``None`` for a reply with no prose and no call.
        """
        content = [
            part
            for block in message.content
            if (part := self._part(block, at, outcomes)) is not None
        ]
        if not content:
            return None
        returned = [part["time"]["completed"] for part in content if part["type"] == PartType.TOOL]
        return {
            "type": MessageType.ASSISTANT,
            # The server drops an assistant message with no completion time,
            # without an error: it reads as a reply that is still streaming.
            "time": {"created": at, "completed": max([at, *returned])},
            "agent": Import.DEFAULT_AGENT,
            # The model that wrote the reply, filed under the agent it ran in.
            # No OpenCode provider has that name, which is the point: the
            # session's own model is the one in ``info``.
            "model": {
                "providerID": self._seed.source_kind,
                "id": message.model or self._seed.source_kind,
            },
            "content": content,
            "finish": Finish.TOOL_CALLS if returned else Finish.STOP,
        }

    def _part(
        self, block: ContentBlock, at: int, outcomes: Mapping[str, ToolOutcome]
    ) -> dict[str, Any] | None:
        """One entry of an assistant message's content.

        Args:
            block: A block of the assistant message.
            at: The message's creation time in epoch milliseconds.
            outcomes: Every tool result in the conversation, by call id.

        Returns:
            A text or tool part, or ``None`` for reasoning and empty text.
        """
        if block.type == "text" and block.text:
            return {"type": PartType.TEXT, "text": block.text}
        if block.type != "tool_use":
            return None
        outcome = outcomes.get(block.tool_use_id or "")
        returned = self._ms(outcome.at) if outcome is not None and outcome.at is not None else at
        name, tool_input = block.tool_name or "", block.tool_input or {}
        translation = FOREIGN_TOOLS.get(self._seed.source_kind, {}).get(name)
        if translation is not None:
            name, tool_input = translation.name, translation.arguments(tool_input)
        return {
            "type": PartType.TOOL,
            "id": block.tool_use_id or "",
            "name": name,
            "state": self._tool_state(tool_input, outcome),
            "time": {"created": at, "completed": max(at, returned)},
        }

    @staticmethod
    def _tool_state(tool_input: dict[str, Any], outcome: ToolOutcome | None) -> dict[str, Any]:
        """How one tool call ended.

        Args:
            tool_input: The arguments the call was made with.
            outcome: The result that answered it, or ``None`` when none had
                arrived by the time the conversation was read.

        Returns:
            A ``completed`` state holding the output, or an ``error`` state
            holding the failure text.
        """
        if outcome is None or outcome.is_error:
            message = UNRETURNED if outcome is None else outcome.text or ""
            return {
                "status": ToolStatus.ERROR,
                "input": tool_input,
                "error": {"type": Import.TOOL_ERROR, "message": message},
            }
        # The server rejects a completed call with no content entry, so a call
        # that printed nothing carries one empty text.
        content = [{"type": PartType.TEXT, "text": outcome.text or ""}]
        return {"status": ToolStatus.COMPLETED, "input": tool_input, "content": content}

    def _message_id(self, index: int, at: int) -> str:
        """A message id in OpenCode's own shape that no other import can produce.

        OpenCode ids are twelve hex digits of time and counter, then fourteen
        characters of entropy. The entropy here is a hash of the new session's
        id and the message's position, so the same seed always yields the same
        document and two sessions never share an id.

        Args:
            index: The message's position in the seed.
            at: Its creation time in epoch milliseconds.

        Returns:
            ``msg_`` followed by twenty-six characters.
        """
        ordered = (at * 0x1000 + index) & 0xFFFFFFFFFFFF
        entropy = hashlib.sha256(f"{self._seed.session_id}:{index}".encode()).hexdigest()[:14]
        return f"{Import.MESSAGE_ID_PREFIX}{ordered:012x}{entropy}"

    @staticmethod
    def _ms(moment: datetime) -> int:
        """A timestamp as OpenCode stores one.

        Args:
            moment: Any aware or naive datetime.

        Returns:
            Whole milliseconds since the epoch.
        """
        return int(moment.timestamp() * 1000)
