"""OpenCode 2's server vocabulary: routes, event names, message types and model refs.

Every string that crosses the OpenCode HTTP boundary is named here once, so the
owner, the read client and the transcript parser cannot spell it three ways.
Measured against OpenCode 2.4.3; ``GET /openapi.json`` on a running server is
the census to re-read on a major release.

OpenCode 2 serves its API under ``/api``. The un-prefixed OpenCode 1 routes
(``/session``, ``/event``, ``/config``) now answer ``200 text/html`` with the web
app, so a client that still calls them parses HTML rather than failing loudly.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

LISTENING_URL: Final = re.compile(r"server listening on (?P<url>https?://\S+)")
"""The line ``opencode serve`` prints once it accepts connections.

Unanchored on purpose: OpenCode 1 prefixed it with ``opencode``, and matching
the common tail reads both.
"""

SERVER_USERNAME: Final = "opencode"
"""HTTP Basic user name, unless ``OPENCODE_SERVER_USERNAME`` overrides it."""

SERVER_PASSWORD_ENV: Final = "OPENCODE_SERVER_PASSWORD"
"""Names the HTTP Basic password ``opencode serve`` requires when it is set."""

INLINE_CONFIG_ENV: Final = "OPENCODE_CONFIG_CONTENT"
"""Names a JSON config document OpenCode merges over the user's files for one
process. It is how an owned launch adds to the configuration without writing
to it."""

AUTO_APPROVE_FLAG: Final = "--auto"
"""OpenCode's own flag for approving every permission that is not denied.

A terminal ``opencode --auto`` applies it in the TUI. ``opencode serve`` rejects
the flag, so an owned session reads it off the configured command and answers
each permission request ``once`` itself.
"""

SESSION_FLAG: Final = "--session"
"""The terminal flag naming a session to continue (or create under that id)."""

SESSION_ID_PREFIX: Final = "ses_"
"""Starts every session id. The server accepts a caller's id of this shape on
create, and creating one that exists returns it unchanged."""

PROMPT_FLAG: Final = "--prompt"
"""The terminal flag carrying a first prompt for the TUI to start on."""

MODEL_FLAG: Final = "--model"
"""Grove's own launch token for a model; no OpenCode 2 TUI flag exists for it."""

FORK_FLAG: Final = "--fork"
"""Grove's own launch token naming the session an owned launch starts from."""

TITLE_FLAG: Final = "--title"
"""Grove's own launch token naming the session. OpenCode keeps a title it is
given at creation. Left to name the session itself, its title agent reads the
first prompt, which for an owned launch is Grove's greeting, so every session
came out as "Grove session initialization"."""


STORE_UPDATED_KEY: Final = "groveUpdated"
"""Grove's own key on a message rebuilt from the database: the epoch
milliseconds of the newest write to the message row or any of its parts. The
API states no such time, so a message read from a server carries none."""


class Route:
    """Paths of the ``/api`` surface Grove calls."""

    EVENT: Final = "/api/event"
    SESSION: Final = "/api/session"
    MODEL: Final = "/api/model"

    @staticmethod
    def session(session_id: str) -> str:
        """One session's own resource.

        Args:
            session_id: The server-minted ``ses_…`` id.

        Returns:
            The path that reads, updates or removes that session.
        """
        return f"/api/session/{session_id}"

    @classmethod
    def verb(cls, session_id: str, verb: str) -> str:
        """A session-scoped action or sub-resource.

        Args:
            session_id: The server-minted ``ses_…`` id.
            verb: The trailing segment, one of the ``SessionVerb`` names.

        Returns:
            The path of that action under the session.
        """
        return f"{cls.session(session_id)}/{verb}"

    @classmethod
    def reply(cls, session_id: str, kind: str, request_id: str) -> str:
        """Where a standing permission or form is answered.

        Args:
            session_id: The session that owns the request.
            kind: ``SessionVerb.PERMISSION`` or ``SessionVerb.FORM``.
            request_id: The ``per_…`` or ``frm_…`` id the server minted.

        Returns:
            The reply path for that one request.
        """
        return f"{cls.verb(session_id, kind)}/{request_id}/reply"

    @staticmethod
    def wait(session_id: str) -> str:
        """Blocks until the session's agent stops running.

        Args:
            session_id: The session to wait on.

        Returns:
            The experimental wait path; it answers ``204`` once idle.
        """
        return f"/api/experimental/session/{session_id}/wait"

    @staticmethod
    def skill(session_id: str) -> str:
        """Activates a skill in a session.

        Args:
            session_id: The session to load the skill into.

        Returns:
            The experimental path; its body names the skill by ``id``.
        """
        return f"/api/experimental/session/{session_id}/skill"


class Catalog:
    """OpenAPI operation ids ``opencode api`` runs to list what a directory offers."""

    COMMANDS: Final = "command.list"
    SKILLS: Final = "skill.list"
    MCP_SERVERS: Final = "mcp.list"


class SessionVerb:
    """Trailing path segments under ``/api/session/{id}``."""

    PROMPT: Final = "prompt"
    INTERRUPT: Final = "interrupt"
    COMPACT: Final = "compact"
    COMMAND: Final = "command"
    MODEL: Final = "model"
    FORK: Final = "fork"
    MOVE: Final = "move"
    MESSAGE: Final = "message"
    PERMISSION: Final = "permission"
    FORM: Final = "form"


class Event:
    """``type`` values on the server-wide ``GET /api/event`` stream."""

    SESSION_CREATED: Final = "session.created"
    TEXT_STARTED: Final = "session.text.started"
    TEXT_ENDED: Final = "session.text.ended"
    REASONING_STARTED: Final = "session.reasoning.started"
    TOOL_INPUT_STARTED: Final = "session.tool.input.started"
    TOOL_CALLED: Final = "session.tool.called"
    TOOL_FAILED: Final = "session.tool.failed"
    STEP_STARTED: Final = "session.step.started"
    STEP_FIRST_TOKEN: Final = "session.step.first-token"
    STEP_ENDED: Final = "session.step.ended"
    TOOL_SUCCESS: Final = "session.tool.success"
    USAGE_UPDATED: Final = "session.usage.updated"
    EXECUTION_STARTED: Final = "session.execution.started"
    EXECUTION_SUCCEEDED: Final = "session.execution.succeeded"
    EXECUTION_FAILED: Final = "session.execution.failed"
    EXECUTION_INTERRUPTED: Final = "session.execution.interrupted"
    COMPACTION_STARTED: Final = "session.compaction.started"
    COMPACTION_ENDED: Final = "session.compaction.ended"
    COMPACTION_FAILED: Final = "session.compaction.failed"
    RETRY_SCHEDULED: Final = "session.retry.scheduled"
    MODEL_SELECTED: Final = "session.model.selected"
    PERMISSION_ASKED: Final = "permission.asked"
    PERMISSION_REPLIED: Final = "permission.replied"
    FORM_CREATED: Final = "form.created"
    FORM_REPLIED: Final = "form.replied"
    FORM_CANCELLED: Final = "form.cancelled"

    PREFIX: Final = "session."
    """Starts the name of every event about one session's run."""

    RUN_ENDED: Final = frozenset({EXECUTION_SUCCEEDED, EXECUTION_FAILED, EXECUTION_INTERRUPTED})
    """The three ways a run closes; nothing is generating after any of them."""

    TOOL_SETTLED: Final = frozenset({TOOL_SUCCESS, TOOL_FAILED})
    """A tool call came back, with a result or an error."""

    DELTA_SUFFIX: Final = ".delta"
    """Ends the name of every token-by-token event (text, reasoning, tool input)."""

    FAMILY_WIDE: Final = frozenset(
        {
            SESSION_CREATED,
            PERMISSION_ASKED,
            PERMISSION_REPLIED,
            FORM_CREATED,
            FORM_REPLIED,
            FORM_CANCELLED,
        }
    )
    """Events an owner acts on for a sub-agent session too: its birth, and the
    asks that hold up the whole run until somebody answers them."""

    @staticmethod
    def session_id(frame: Mapping[str, Any]) -> str | None:
        """The session one event belongs to, wherever the server put it.

        Most events carry ``data.sessionID``. ``form.created`` nests the whole
        form, so its session sits one level down.

        Args:
            frame: One decoded event from the stream.

        Returns:
            The session id, or ``None`` for a server-wide event.
        """
        data = frame.get("data")
        if not isinstance(data, dict):
            return None
        session_id = data.get("sessionID")
        if not isinstance(session_id, str):
            form = data.get("form")
            session_id = form.get("sessionID") if isinstance(form, dict) else None
        return session_id if isinstance(session_id, str) and session_id else None


class MessageType:
    """``type`` values of a session message."""

    USER: Final = "user"
    SYNTHETIC: Final = "synthetic"
    ASSISTANT: Final = "assistant"
    COMPACTION: Final = "compaction"
    IDLE: Final = "idle"
    MODEL_SWITCHED: Final = "model-switched"


class PartType:
    """``type`` values of one entry in an assistant message's ``content``."""

    TEXT: Final = "text"
    REASONING: Final = "reasoning"
    TOOL: Final = "tool"


class ToolStatus:
    """``state.status`` values of a tool part."""

    STREAMING: Final = "streaming"
    RUNNING: Final = "running"
    COMPLETED: Final = "completed"
    ERROR: Final = "error"

    SETTLED: Final = frozenset({COMPLETED, ERROR})
    """The statuses that carry a result; the other two are still in flight."""


class Delivery:
    """``delivery`` values of a prompt: when OpenCode hands it to the agent."""

    STEER: Final = "steer"
    """Before the agent's next model call, even mid-work. The server's default."""

    QUEUE: Final = "queue"
    """After the agent finishes its current work, one queued item at a time."""


class Outcome:
    """How a run ended: an ``idle`` message's ``outcome``."""

    SUCCEEDED: Final = "succeeded"
    FAILED: Final = "failed"
    INTERRUPTED: Final = "interrupted"


class CompactionStatus:
    """``status`` values of a ``compaction`` message."""

    COMPLETED: Final = "completed"


class CompactionReason:
    """``reason`` values of a ``compaction`` message. The server requires one."""

    AUTO: Final = "auto"
    MANUAL: Final = "manual"


class Finish:
    """``finish`` values of an assistant message: why its model stopped."""

    STOP: Final = "stop"
    TOOL_CALLS: Final = "tool-calls"


class Import:
    """What ``opencode session import`` reads and what Grove writes into it."""

    ARGV: Final = ("session", "import")
    """The CLI subcommand. It takes ``--directory <dir>`` and one JSON file."""

    DIRECTORY_FLAG: Final = "--directory"
    """Names the directory the imported session is located in."""

    MESSAGE_ID_PREFIX: Final = "msg_"
    """Starts every message id. The server rejects an id it already stores, in
    any session, so each import needs ids of its own."""

    GLOBAL_PROJECT: Final = "global"
    """The project every OpenCode database has. ``info.projectID`` is required
    and must name a stored project; the server then files the session under the
    project its directory belongs to."""

    DEFAULT_AGENT: Final = "build"
    """OpenCode's primary agent. An assistant message must name one."""

    TOOL_ERROR: Final = "tool.execution"
    """The ``error.type`` OpenCode itself records for a tool call that failed."""


class PermissionReply:
    """``decision`` values a permission request accepts, in Grove's option order."""

    ONCE: Final = "once"
    ALWAYS: Final = "always"
    REJECT: Final = "reject"

    ORDER: Final = (ONCE, ALWAYS, REJECT)
    """Index-aligned with the three options Grove shows for a permission."""


class FormFieldType:
    """``type`` values of a form field that change how its answer is encoded."""

    MULTISELECT: Final = "multiselect"
    BOOLEAN: Final = "boolean"


@dataclass(frozen=True, slots=True)
class ModelRef:
    """One model as OpenCode addresses it: provider, model id, optional variant.

    Grove carries a model as the single string OpenCode's own CLI prints,
    ``provider/model`` with an optional ``#variant``. The API wants the three
    parts split.

    Attributes:
        provider: The provider id, the text before the first ``/``.
        model: The model id, which may itself contain ``/``.
        variant: The reasoning variant after ``#``, or ``None`` for the default.
    """

    provider: str
    model: str
    variant: str | None = None

    @classmethod
    def parse(cls, value: object) -> ModelRef | None:
        """Read ``provider/model[#variant]``.

        Args:
            value: The string a person or a config named.

        Returns:
            The reference, or ``None`` when either half is missing.
        """
        if not isinstance(value, str):
            return None
        selector, _, variant = value.strip().partition("#")
        # A model id may contain a slash (`qwen/qwen3-max`), so only the FIRST
        # one separates the provider.
        provider, separator, model = selector.partition("/")
        if not provider or not separator or not model:
            return None
        return cls(provider, model, variant or None)

    @classmethod
    def from_wire(cls, value: object) -> ModelRef | None:
        """Read the API's ``{providerID, id, variant}`` object.

        Args:
            value: A ``model`` object from a session, message or event.

        Returns:
            The reference, or ``None`` when the object names no model.
        """
        if not isinstance(value, dict):
            return None
        provider, model, variant = value.get("providerID"), value.get("id"), value.get("variant")
        if not isinstance(provider, str) or not isinstance(model, str) or not provider or not model:
            return None
        return cls(provider, model, variant if isinstance(variant, str) and variant else None)

    def to_wire(self) -> dict[str, str]:
        """The API's request shape for this model.

        Returns:
            ``{providerID, id}`` plus ``variant`` when one is set.
        """
        wire = {"providerID": self.provider, "id": self.model}
        if self.variant is not None:
            wire["variant"] = self.variant
        return wire

    @property
    def selector(self) -> str:
        """``provider/model``, the id ``opencode models`` lists and Grove offers."""
        return f"{self.provider}/{self.model}"
