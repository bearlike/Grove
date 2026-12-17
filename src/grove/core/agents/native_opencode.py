"""One owned OpenCode 2 server, the session Grove runs on it, and its event stream."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import httpx

from grove.core.agents.model import NativeOperation
from grove.core.agents.native_owner import (
    AskRecorder,
    FrameTrace,
    NativeAnswer,
    NativeSubmission,
)
from grove.core.agents.opencode_wire import (
    AUTO_APPROVE_FLAG,
    FORK_FLAG,
    INLINE_CONFIG_ENV,
    LISTENING_URL,
    MODEL_FLAG,
    SERVER_PASSWORD_ENV,
    SERVER_USERNAME,
    SESSION_FLAG,
    TITLE_FLAG,
    Delivery,
    Event,
    FormFieldType,
    ModelRef,
    PermissionReply,
    Route,
    SessionVerb,
)

_SERVER_TIMEOUT_SECONDS: Final = 3
_MODEL_ENV: Final = "GROVE_OPENCODE_MODEL"
_AGENT_ENV: Final = "GROVE_OPENCODE_AGENT"
# The tool name a standing ask is published under: the shared question shape
# every Grove surface already renders.
_ASK_TOOL: Final = "request_user_input"
# Grove's own slash spellings for the two verbs OpenCode serves as routes.
_COMPACT_COMMAND: Final = "compact"
_MODEL_COMMAND: Final = "model"


@dataclass(frozen=True, slots=True)
class OpencodeLaunch:
    """What the launch command says about one owned session.

    ``opencode serve`` takes none of the flags a terminal launch carries, so
    they are read off the command here and applied over the API instead.

    Attributes:
        argv: The command ``serve`` is run under, with Grove's tokens removed.
        model: The model to create the session on; ``None`` leaves OpenCode's default.
        agent: The OpenCode agent to run; ``None`` leaves OpenCode's default.
        session_id: The session to create or continue; ``None`` lets OpenCode mint one.
        fork_from: A session to start from a copy of; ``None`` starts empty.
        auto_approve: Answer every permission request ``once`` without asking.
        title: What to name the session; ``None`` leaves the naming to OpenCode.
    """

    argv: tuple[str, ...]
    model: ModelRef | None = None
    agent: str | None = None
    session_id: str | None = None
    fork_from: str | None = None
    auto_approve: bool = False
    title: str | None = None

    @classmethod
    def from_command(cls, command: Sequence[str], env: Mapping[str, str]) -> OpencodeLaunch:
        """Split a configured command into the server argv and Grove's own choices.

        Args:
            command: The agent command plus the adapter's launch decoration.
            env: The launch environment; ``GROVE_OPENCODE_MODEL`` and
                ``GROVE_OPENCODE_AGENT`` name a per-agent model and agent.

        Returns:
            The launch. A model on the command wins over the environment's.
        """
        valued = {MODEL_FLAG: "", SESSION_FLAG: "", FORK_FLAG: "", TITLE_FLAG: ""}
        argv: list[str] = []
        auto = False
        tokens = iter(command)
        for token in tokens:
            if token in valued:
                valued[token] = next(tokens, "")
            elif token == AUTO_APPROVE_FLAG:
                auto = True
            else:
                argv.append(token)
        return cls(
            argv=tuple(argv),
            model=ModelRef.parse(valued[MODEL_FLAG] or env.get(_MODEL_ENV)),
            agent=env.get(_AGENT_ENV) or None,
            session_id=valued[SESSION_FLAG] or None,
            fork_from=valued[FORK_FLAG] or None,
            auto_approve=auto,
            title=valued[TITLE_FLAG] or None,
        )

    @staticmethod
    def inline_config(existing: str | None, mcp_servers: Mapping[str, Mapping[str, object]]) -> str:
        """The config document an owned server starts with, for that process only.

        Grove asks every workspace agent to keep a todo list, and OpenCode's
        todo tool is off until ``experimental.todo`` is set, so an owned launch
        sets it unless the caller's own document already decides it.

        Args:
            existing: The caller's own inline config, if the environment had one.
            mcp_servers: MCP servers to add by name, in OpenCode's config shape.
                One named like a server the user configured replaces it here.

        Returns:
            The merged document as JSON.
        """
        try:
            config = json.loads(existing) if existing else {}
        except json.JSONDecodeError:
            config = {}
        if not isinstance(config, dict):
            config = {}
        experimental = config.setdefault("experimental", {})
        if isinstance(experimental, dict):
            experimental.setdefault("todo", True)
        mcp = config.setdefault("mcp", {})
        servers = mcp.setdefault("servers", {}) if isinstance(mcp, dict) else None
        if isinstance(servers, dict):
            servers.update({name: dict(server) for name, server in mcp_servers.items()})
        return json.dumps(config)


@dataclass(frozen=True, slots=True)
class OpencodeForm:
    """One form OpenCode is waiting on, as Grove's question batch and back.

    OpenCode asks a person through a form: an ordered list of keyed fields.
    Grove shows a batch of questions and returns chosen option indexes plus
    typed text, so this holds the fields to translate in both directions.

    Attributes:
        id: The server's ``frm_…`` id, which the reply route is addressed by.
        session_id: The session that raised the form.
        ask_id: The id the ask is published under. It is the tool call that
            raised the form when there is one, so the standing ask and the
            ``question`` call in the transcript are one thing to a reader.
        fields: The form's fields in order, as the server sent them.
    """

    id: str
    session_id: str
    ask_id: str
    fields: tuple[dict[str, Any], ...]

    @classmethod
    def from_wire(cls, form: Mapping[str, Any]) -> OpencodeForm | None:
        """Read a form off a ``form.created`` event.

        Args:
            form: The event's ``form`` object.

        Returns:
            The form, or ``None`` when it names no id, no session, or no keyed
            field to answer.
        """
        raw = form.get("fields")
        fields = tuple(
            field
            for field in (raw if isinstance(raw, list) else ())
            if isinstance(field, dict) and isinstance(field.get("key"), str)
        )
        form_id, session_id = form.get("id"), form.get("sessionID")
        if not fields or not isinstance(form_id, str) or not isinstance(session_id, str):
            return None
        metadata = form.get("metadata")
        tool = metadata.get("tool") if isinstance(metadata, dict) else None
        call_id = tool.get("id") if isinstance(tool, dict) else None
        ask_id = call_id if isinstance(call_id, str) and call_id else form_id
        return cls(form_id, session_id, ask_id, fields)

    def questions(self) -> list[dict[str, Any]]:
        """The form as the question batch Grove's question card renders.

        Returns:
            One question per field: its prompt, a header, its options, and
            whether several may be chosen.
        """
        return [
            {
                "question": field.get("description") or field.get("title") or field["key"],
                "header": field.get("title") or field["key"],
                "options": self._options(field),
                "multiSelect": field.get("type") == FormFieldType.MULTISELECT,
            }
            for field in self.fields
        ]

    def answer(self, answers: Sequence[NativeAnswer]) -> dict[str, object] | None:
        """Encode a person's answers the way the form's reply route expects.

        Args:
            answers: One answer per field, in field order.

        Returns:
            ``{field key: value}``, or ``None`` when the answers do not cover
            every field or one of them picked nothing.
        """
        if len(answers) != len(self.fields):
            return None
        reply: dict[str, object] = {}
        for field, answer in zip(self.fields, answers, strict=True):
            options = self._options(field)
            chosen: list[object] = [
                options[index]["value"] for index in answer.indexes if 0 <= index < len(options)
            ]
            if answer.text:
                chosen.append(answer.text)
            if not chosen:
                return None
            reply[field["key"]] = (
                chosen if field.get("type") == FormFieldType.MULTISELECT else chosen[0]
            )
        return reply

    @staticmethod
    def _options(field: Mapping[str, Any]) -> list[dict[str, Any]]:
        """A field's choices as ``{label, description, value}``.

        Args:
            field: One form field.

        Returns:
            The field's own options. A boolean field has none on the wire, so
            it gets Yes/No carrying the two booleans. ``[]`` means free text.
        """
        if field.get("type") == FormFieldType.BOOLEAN:
            return [
                {"label": "Yes", "description": None, "value": True},
                {"label": "No", "description": None, "value": False},
            ]
        raw = field.get("options")
        return [
            {
                "label": option.get("label") or str(option["value"]),
                "description": option.get("description"),
                "value": option["value"],
            }
            for option in (raw if isinstance(raw, list) else ())
            if isinstance(option, dict) and "value" in option
        ]


class OpencodeNativeOwner:
    """Own one OpenCode server and the one session Grove runs on it.

    The server's event stream is shared by every session it hosts, so the owner
    acts only on its own session and that session's sub-agents.

    Args:
        command: The agent command plus the adapter's launch decoration.
        cwd: The worktree the server runs in and the session is located at.
        env: Extra environment for the server process.
        timeout_seconds: The longest one request, or the server's startup, may take.
        emit: Receives assistant prose for the pane; ``None`` prints nothing.
        asks: Publishes standing asks and stream facts; ``None`` publishes nothing.
        trace: Receives every request and every event of this session.
        mcp_servers: MCP servers the server starts with, by name, each in
            OpenCode's own config shape. They ride the launch's inline config,
            so nothing is written to disk.
    """

    def __init__(
        self,
        command: Sequence[str],
        cwd: Path,
        env: Mapping[str, str] | None = None,
        timeout_seconds: float = 15,
        emit: Callable[[str], None] | None = None,
        asks: AskRecorder | None = None,
        trace: FrameTrace | None = None,
        mcp_servers: Mapping[str, Mapping[str, object]] | None = None,
    ) -> None:
        self.cwd = cwd
        self.env = dict(env) if env is not None else None
        self.timeout_seconds = timeout_seconds
        self.emit = emit
        self._launch = OpencodeLaunch.from_command(command, self.env or {})
        self._asks = asks
        self._trace = trace
        self._mcp_servers = dict(mcp_servers or {})
        self._password = secrets.token_urlsafe(32)
        self._process: asyncio.subprocess.Process | None = None
        self._client: httpx.AsyncClient | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._session_id: str | None = None
        # The owned session plus every sub-agent session spawned under it.
        self._family: set[str] = set()
        self._model: ModelRef | None = self._launch.model
        # A standing ask's id mapped to the session that raised it.
        self._permissions: dict[str, str] = {}
        self._forms: dict[str, OpencodeForm] = {}
        self._operation: NativeOperation | None = None
        self._step_started: float | None = None
        self._run_started: float | None = None
        # The greeting's own run has not ended yet; see `send`.
        self._greeting_pending = False
        self._context_sizes: dict[str, int | None] = {}
        # Replies and lookups an event started; held so none is collected mid-flight.
        self._background: set[asyncio.Task[Any]] = set()
        self._handlers: dict[str, Callable[[dict[str, Any]], None]] = {
            Event.TEXT_ENDED: self._on_text,
            Event.STEP_STARTED: self._on_step_started,
            Event.STEP_FIRST_TOKEN: self._on_first_token,
            Event.STEP_ENDED: self._on_step_ended,
            Event.TOOL_SUCCESS: self._on_tool_success,
            Event.USAGE_UPDATED: self._on_usage,
            Event.EXECUTION_STARTED: self._on_run_started,
            Event.EXECUTION_SUCCEEDED: self._on_run_ended,
            Event.EXECUTION_FAILED: self._on_run_ended,
            Event.EXECUTION_INTERRUPTED: self._on_run_ended,
            Event.COMPACTION_STARTED: self._on_compaction_started,
            Event.COMPACTION_ENDED: self._on_compaction_ended,
            Event.COMPACTION_FAILED: self._on_compaction_failed,
            Event.RETRY_SCHEDULED: self._on_retry,
            Event.MODEL_SELECTED: self._on_model_selected,
            Event.SESSION_CREATED: self._on_session_created,
            Event.PERMISSION_ASKED: self._on_permission_asked,
            Event.PERMISSION_REPLIED: self._on_ask_settled,
            Event.FORM_CREATED: self._on_form_created,
            Event.FORM_REPLIED: self._on_ask_settled,
            Event.FORM_CANCELLED: self._on_ask_settled,
        }

    async def start(self, initial_prompt: str) -> str:
        """Launch the server, open the session, and send an optional first prompt.

        The session is the one the launch names, created here if it is new, or
        a copy of the one it names to fork.

        Args:
            initial_prompt: The first user turn; ``""`` sends none.

        Returns:
            The server-minted session id.

        Raises:
            RuntimeError: The server did not start, opened no session, or
                refused the first prompt.
        """
        if self._session_id is not None:
            return self._session_id
        url = await self._open()
        self._client = httpx.AsyncClient(
            base_url=url,
            auth=(SERVER_USERNAME, self._password),
            timeout=self.timeout_seconds,
        )
        try:
            session_id = await self._open_session()
        except (httpx.HTTPError, ValueError) as exc:
            await self.close()
            # OpenCode 1 serves none of these routes, so this is where it shows.
            raise RuntimeError(
                f"OpenCode server opened no session ({exc}); Grove needs OpenCode 2 or newer"
            ) from exc
        self._session_id = session_id
        self._family = {session_id}
        if self._asks is not None:
            self._asks.bind(session_id)
        self._reader_task = asyncio.create_task(self._read_events(), name="grove-opencode-events")
        if initial_prompt:
            submission = await self.send("initial", initial_prompt)
            if submission.stage == "rejected":
                await self.close()
                raise RuntimeError("OpenCode server rejected the initial prompt")
            self._greeting_pending = True
        return session_id

    async def send(self, message_id: str, text: str) -> NativeSubmission:
        """Queue one user message on the session.

        The prompt route answers once the message is in the session's inbox,
        not when the agent has read it, so an accepted message is ``queued``.

        Args:
            message_id: Grove's own id for the message. OpenCode accepts only
                ids it minted, so it is not forwarded.
            text: The message.

        Returns:
            ``queued`` with the inbox id as evidence, ``rejected`` when the
            server refused it, or ``unknown`` when no answer arrived.

        Raises:
            RuntimeError: The owner has not started.
        """
        del message_id
        if self._session_id is None:
            raise RuntimeError("OpenCode native owner has not started")
        payload: dict[str, object] = {"text": text}
        if self._greeting_pending:
            # OpenCode steers by default: a prompt that lands before the agent
            # has answered the greeting joins the SAME model call. Measured on
            # 2.4.3, the reply was the greeting's "READY" and the task was
            # never worked on. Queued, it waits for the greeting's reply.
            payload["delivery"] = Delivery.QUEUE
        try:
            response = await self._request(
                "POST", Route.verb(self._session_id, SessionVerb.PROMPT), payload
            )
            body = response.json()
        except httpx.HTTPStatusError as exc:
            conflict = exc.response.status_code == httpx.codes.CONFLICT
            return NativeSubmission(
                stage="rejected", reason="busy_conflict" if conflict else "recipient_blocked"
            )
        except (httpx.HTTPError, ValueError):
            # The server may have queued it despite no answer; never retry.
            return NativeSubmission(stage="unknown", reason="transport_unknown")
        data = body.get("data") if isinstance(body, dict) else None
        evidence = data.get("id") if isinstance(data, dict) else None
        return NativeSubmission(
            stage="queued", evidence=evidence if isinstance(evidence, str) and evidence else None
        )

    async def interrupt(self) -> bool:
        """Stop the session's running agent.

        Returns:
            ``True`` when something was running and stopped.
        """
        body = await self._call(SessionVerb.INTERRUPT)
        return isinstance(body, dict) and body.get("interrupted") is True

    async def set_model(self, model: str) -> bool:
        """Switch the session to another model from its next request on.

        OpenCode acknowledges any id without checking it, so ``True`` proves
        delivery only.

        Args:
            model: ``provider/model`` with an optional ``#variant``.

        Returns:
            ``True`` when the server accepted the switch.
        """
        ref = ModelRef.parse(model)
        if ref is None or await self._call(SessionVerb.MODEL, {"model": ref.to_wire()}) is None:
            return False
        self._model = ref
        return True

    async def set_effort(self, effort: str) -> bool:
        """Refuse: OpenCode's reasoning variants are named per model.

        The adapter offers no effort levels, so the engine never reaches this.

        Args:
            effort: The level that was asked for.

        Returns:
            ``False`` always; nothing is sent.
        """
        del effort
        return False

    async def compact(self) -> bool:
        """Queue a summary of the session's history.

        Returns:
            ``True`` when the server queued the compaction.
        """
        return await self._call(SessionVerb.COMPACT, {}) is not None

    async def invoke_control(self, name: str) -> bool:
        """Run one of OpenCode's named commands, or activate a skill of that name.

        Grove offers commands and skills as one list of controls, and OpenCode
        serves them on two routes, so a name the command route does not know is
        tried as a skill.

        Args:
            name: The control, with or without its leading slash, optionally
                followed by a command's arguments.

        Returns:
            ``True`` when the server accepted it as either; ``False`` otherwise.
        """
        command, _, arguments = name.strip().lstrip("/").partition(" ")
        if not command or self._session_id is None:
            return False
        if await self._call(SessionVerb.COMMAND, {"name": command, "text": arguments.strip()}):
            return True
        try:
            await self._request("POST", Route.skill(self._session_id), {"id": command})
        except httpx.HTTPError:
            return False
        return True

    async def run_command(self, command: str) -> bool:
        """Run one slash command and return once the agent has stopped.

        ``/model <id>`` and ``/compact`` are OpenCode routes rather than named
        commands, so they are sent as those; anything else is a named command.

        Args:
            command: The slash command, with its arguments.

        Returns:
            ``True`` when the command was accepted and the session went idle.
        """
        name, _, arguments = command.strip().lstrip("/").partition(" ")
        if name == _MODEL_COMMAND:
            return await self.set_model(arguments.strip())
        accepted = await (
            self.compact() if name == _COMPACT_COMMAND else self.invoke_control(command)
        )
        if not accepted or self._session_id is None:
            return False
        try:
            await self._request("POST", Route.wait(self._session_id), unbounded=True)
        except httpx.HTTPError:
            return False
        return True

    @property
    def current_model(self) -> str | None:
        """The model the session is on, as ``provider/model``; ``None`` if unstated."""
        return self._model.selector if self._model is not None else None

    async def answer(self, tool_use_id: str, answers: tuple[NativeAnswer, ...]) -> bool:
        """Answer a standing permission request or form.

        Args:
            tool_use_id: The ``per_…`` or ``frm_…`` id the ask was published under.
            answers: The person's choices. A permission takes the first
                answer's first index: once, always or reject.

        Returns:
            ``True`` when the server accepted the answer.
        """
        if tool_use_id in self._permissions:
            index = answers[0].indexes[0] if answers and answers[0].indexes else -1
            if not 0 <= index < len(PermissionReply.ORDER):
                return False
            session_id = self._permissions[tool_use_id]
            kind = SessionVerb.PERMISSION
            payload: dict[str, object] = {"decision": PermissionReply.ORDER[index]}
            request_id = tool_use_id
        elif tool_use_id in self._forms:
            form = self._forms[tool_use_id]
            reply = form.answer(answers)
            if reply is None:
                return False
            session_id, request_id = form.session_id, form.id
            kind, payload = SessionVerb.FORM, {"answer": reply}
        else:
            return False
        try:
            await self._request("POST", Route.reply(session_id, kind, request_id), payload)
        except httpx.HTTPError:
            return False
        self._settle(tool_use_id)
        return True

    async def wait_closed(self) -> None:
        """Return when the event reader ends, without cancelling it."""
        if self._reader_task is not None:
            await asyncio.shield(self._reader_task)

    async def close(self) -> None:
        """Stop the event reader, close HTTP, and reap the server process."""
        self._clear_asks()
        tasks = [task for task in (self._reader_task, *self._background) if task is not None]
        self._reader_task = None
        for task in tasks:
            task.cancel()
        for task in tasks:
            with suppress(asyncio.CancelledError):
                await task
        client, self._client = self._client, None
        if client is not None:
            await client.aclose()
        process, self._process = self._process, None
        if process is None:
            return
        if process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=_SERVER_TIMEOUT_SECONDS)
            except TimeoutError:
                process.kill()
                await process.wait()

    async def _open(self) -> str:
        """Start ``opencode serve`` on a free loopback port behind a fresh password.

        Returns:
            The address the server says it listens on.

        Raises:
            RuntimeError: The owner already started, or the server exited first.
            ValueError: The command is empty.
        """
        if self._process is not None:
            raise RuntimeError("OpenCode native owner has already started")
        if not self._launch.argv:
            raise ValueError("OpenCode command must not be empty")
        environment = os.environ.copy()
        if self.env is not None:
            environment.update(self.env)
        environment[SERVER_PASSWORD_ENV] = self._password
        environment[INLINE_CONFIG_ENV] = OpencodeLaunch.inline_config(
            environment.get(INLINE_CONFIG_ENV), self._mcp_servers
        )
        self._process = await asyncio.create_subprocess_exec(
            *self._launch.argv,
            "serve",
            "--port",
            "0",
            "--hostname",
            "127.0.0.1",
            cwd=self.cwd,
            env=environment,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        assert self._process.stdout is not None
        try:
            while True:
                line = await asyncio.wait_for(
                    self._process.stdout.readline(), timeout=self.timeout_seconds
                )
                match = LISTENING_URL.search(line.decode(errors="replace"))
                if match is not None:
                    return match["url"]
                if not line:
                    raise RuntimeError("OpenCode server exited before listening")
        except BaseException:
            await self.close()
            raise

    async def _open_session(self) -> str:
        """Fork the session this launch copies, else create or continue its own.

        Returns:
            The id of the session the owner now runs.

        Raises:
            httpx.HTTPError: The server refused the request.
            ValueError: The server answered without a session id.
        """
        launch = self._launch
        if launch.fork_from is not None:
            response = await self._request(
                "POST", Route.verb(launch.fork_from, SessionVerb.FORK), {}
            )
        else:
            payload: dict[str, object] = {"location": {"directory": str(self.cwd)}}
            # Creating a session under an id that exists returns it unchanged,
            # so one call both mints the launch's session and continues it.
            if launch.session_id is not None:
                payload["id"] = launch.session_id
            if launch.model is not None:
                payload["model"] = launch.model.to_wire()
            if launch.agent is not None:
                payload["agent"] = launch.agent
            # Ignored for a session that exists, which keeps the name it has.
            if launch.title is not None:
                payload["title"] = launch.title
            response = await self._request("POST", Route.SESSION, payload)
        body = response.json()
        session = body.get("data") if isinstance(body, dict) else None
        session_id = session.get("id") if isinstance(session, dict) else None
        if not isinstance(session_id, str) or not session_id:
            raise ValueError("no session id in the response")
        assert isinstance(session, dict)
        self._model = ModelRef.from_wire(session.get("model")) or self._model
        if launch.fork_from is not None:
            # A fork starts where its source lives; move it into this worktree.
            await self._request(
                "POST", Route.verb(session_id, SessionVerb.MOVE), {"directory": str(self.cwd)}
            )
            if launch.title is not None:
                # The copy carries its source's name, and it is a workspace of its own.
                await self._request("PATCH", Route.session(session_id), {"title": launch.title})
        return session_id

    async def _call(self, verb: str, payload: dict[str, object] | None = None) -> object | None:
        """POST one action on the owned session.

        Args:
            verb: The session action, one of :class:`SessionVerb`'s names.
            payload: The request body; ``None`` sends none.

        Returns:
            The decoded reply (``{}`` for an empty one), or ``None`` when the
            owner has no session or the server refused.
        """
        if self._session_id is None:
            return None
        try:
            response = await self._request("POST", Route.verb(self._session_id, verb), payload)
        except httpx.HTTPError:
            return None
        try:
            return response.json() if response.content else {}
        except ValueError:
            return {}

    async def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, object] | None = None,
        *,
        unbounded: bool = False,
    ) -> httpx.Response:
        """Send one request and trace both directions.

        Args:
            method: The HTTP method.
            path: The route.
            payload: The JSON body; ``None`` sends none.
            unbounded: Wait for the answer however long it takes, for a route
                that blocks until the agent stops.

        Returns:
            The successful response.

        Raises:
            httpx.HTTPError: The transport failed or the server answered an error.
            RuntimeError: The owner is closed.
        """
        client = self._client
        if client is None:
            raise RuntimeError("OpenCode HTTP client is unavailable")
        request = client.build_request(
            method, path, json=payload, timeout=None if unbounded else httpx.USE_CLIENT_DEFAULT
        )
        if self._trace is not None:
            frame: dict[str, Any] = {"method": method, "url": path}
            if payload is not None:
                frame["body"] = payload
            self._trace("send", frame)
        response = await client.send(request)
        if self._trace is not None:
            self._trace("recv", {"status": response.status_code, "url": path})
        response.raise_for_status()
        return response

    async def _read_events(self) -> None:
        """Follow the server's event stream until it ends."""
        client = self._client
        if client is None:
            return
        try:
            async with client.stream("GET", Route.EVENT, timeout=None) as response:
                response.raise_for_status()
                async for frame in self._sse_frames(response.aiter_lines()):
                    self._observe(frame)
        except (httpx.HTTPError, asyncio.CancelledError):
            return

    def _observe(self, frame: dict[str, Any]) -> None:
        """Act on one event of the owned session or one of its sub-agents.

        The stream carries every session on the server. A stranger's frame is
        dropped before it can reach this owner's pane or raise its permission.

        Args:
            frame: One decoded event.
        """
        kind = frame.get("type")
        data = frame.get("data")
        if not isinstance(kind, str) or not isinstance(data, dict):
            return
        session_id = Event.session_id(frame)
        if kind == Event.SESSION_CREATED:
            # A sub-agent announces itself by naming a parent this owner runs.
            if data.get("parentID") not in self._family:
                return
        elif session_id not in self._family:
            return
        # A delta repeats, token by token, what its `ended` frame states whole.
        if self._trace is not None and not kind.endswith(Event.DELTA_SUFFIX):
            self._trace("recv", frame)
        handler = self._handlers.get(kind)
        if handler is None:
            return
        # Prose, steps and facts describe the owned session alone; a sub-agent
        # contributes only its own birth and the asks that block the whole run.
        if session_id == self._session_id or kind in Event.FAMILY_WIDE:
            handler(data)

    def _on_text(self, data: dict[str, Any]) -> None:
        """Print one finished block of assistant prose."""
        text = data.get("text")
        if isinstance(text, str) and text and self.emit is not None:
            self.emit(text)

    def _on_session_created(self, data: dict[str, Any]) -> None:
        """Adopt a sub-agent session so its asks reach this owner."""
        session_id = data.get("sessionID")
        if isinstance(session_id, str) and session_id:
            self._family.add(session_id)

    def _on_run_started(self, data: dict[str, Any]) -> None:
        """A run of the agent began."""
        del data
        self._run_started = asyncio.get_running_loop().time()
        if self._asks is not None:
            self._asks.turn("UserPromptSubmit")

    def _on_run_ended(self, data: dict[str, Any]) -> None:
        """A run ended, however it ended; nothing can still be compacting or retrying."""
        del data
        # A greeting whose model call failed ends its run without ending a step.
        self._greeting_pending = False
        self._clear_asks()
        if self._operation is not None:
            self._publish_operation(None)
        if self._asks is None:
            return
        self._asks.turn("Stop")
        if self._run_started is not None:
            elapsed = asyncio.get_running_loop().time() - self._run_started
            self._asks.facts(turn_duration_ms=int(elapsed * 1000))
        self._run_started = None

    def _on_step_started(self, data: dict[str, Any]) -> None:
        """One model request began: note its start and the model it runs on."""
        started = data.get("started")
        self._step_started = float(started) if isinstance(started, (int, float)) else None
        self._model = ModelRef.from_wire(data.get("model")) or self._model
        # A request going out means the retry it may have waited on is over.
        if self._operation is not None and self._operation.kind == "retrying":
            self._publish_operation(None)

    def _on_first_token(self, data: dict[str, Any]) -> None:
        """The request's first token arrived: publish the time it took."""
        del data
        if self._step_started is None or self._asks is None:
            return
        now_ms = datetime.now(UTC).timestamp() * 1000
        self._asks.facts(ttft_ms=max(0, int(now_ms - self._step_started)))
        self._step_started = None

    def _on_step_ended(self, data: dict[str, Any]) -> None:
        """One model request finished: its prompt size is how full the context is."""
        # The greeting is one model call, so a prompt steered from here on
        # cannot join it. The run does NOT end here: OpenCode starts the task
        # queued behind the greeting inside the same execution. Waiting for the
        # run to end queued every message sent during the whole first task, and
        # a queued message is held until the agent stops, even past an interrupt.
        self._greeting_pending = False
        tokens = data.get("tokens")
        model = self._model
        if not isinstance(tokens, dict) or model is None or self._asks is None:
            return
        cache = tokens.get("cache")
        prompt = (tokens.get("input"), *(cache.values() if isinstance(cache, dict) else ()))
        used = sum(self._count(value) or 0 for value in prompt)
        task = asyncio.create_task(self._publish_context(model, used))
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _publish_context(self, model: ModelRef, used: int) -> None:
        """State the context window once the model's size is known.

        Args:
            model: The model the request ran on.
            used: The tokens its prompt occupied.
        """
        size = await self._context_size(model)
        if self._asks is None:
            return
        if size is None:
            self._asks.facts(context_state="clear")
        else:
            self._asks.facts(context_state="native_control", context_size=size, context_used=used)

    async def _context_size(self, model: ModelRef) -> int | None:
        """One model's context limit from the server's catalog, read once.

        Args:
            model: The model to look up.

        Returns:
            The limit in tokens, or ``None`` when the catalog does not state one.
        """
        if model.selector in self._context_sizes:
            return self._context_sizes[model.selector]
        size: int | None = None
        try:
            body = (await self._request("GET", Route.MODEL)).json()
        except (httpx.HTTPError, ValueError, RuntimeError):
            return None
        for entry in body.get("data", []) if isinstance(body, dict) else []:
            ref = ModelRef.from_wire(entry)
            limit = entry.get("limit") if isinstance(entry, dict) else None
            context = limit.get("context") if isinstance(limit, dict) else None
            if ref is not None and ref.selector == model.selector and isinstance(context, int):
                size = context if context > 0 else None
                break
        self._context_sizes[model.selector] = size
        return size

    def _on_tool_success(self, data: dict[str, Any]) -> None:
        """A tool returned: a shell call states its exit status."""
        metadata = data.get("metadata")
        code = metadata.get("exit") if isinstance(metadata, dict) else None
        if self._count(code) is not None and self._asks is not None:
            self._asks.facts(last_exit_code=code)

    def _on_usage(self, data: dict[str, Any]) -> None:
        """The session's running cost moved; OpenCode states it as a session total."""
        cost = data.get("cost")
        if isinstance(cost, (int, float)) and not isinstance(cost, bool) and self._asks is not None:
            self._asks.facts(cost_usd=float(cost))

    def _on_compaction_started(self, data: dict[str, Any]) -> None:
        """OpenCode began summarizing the session's history."""
        del data
        self._publish_operation(
            NativeOperation(kind="compacting", started_at=datetime.now(UTC)), compact_error=None
        )

    def _on_compaction_ended(self, data: dict[str, Any]) -> None:
        """The summary replaced the history."""
        del data
        self._publish_operation(None, compact_error=None)

    def _on_compaction_failed(self, data: dict[str, Any]) -> None:
        """The compaction failed; keep OpenCode's own reason."""
        error = data.get("error")
        message = error.get("message") if isinstance(error, dict) else None
        self._publish_operation(
            None, compact_error=message if isinstance(message, str) and message else "failed"
        )

    def _on_retry(self, data: dict[str, Any]) -> None:
        """A request failed and OpenCode scheduled another attempt."""
        attempt, at, error = data.get("attempt"), data.get("at"), data.get("error")
        message = error.get("message") if isinstance(error, dict) else None
        self._publish_operation(
            NativeOperation(
                kind="retrying",
                started_at=datetime.now(UTC),
                attempt=self._count(attempt),
                retry_at=datetime.fromtimestamp(at / 1000, tz=UTC)
                if isinstance(at, (int, float)) and not isinstance(at, bool) and at > 0
                else None,
                detail=message if isinstance(message, str) and message else None,
            )
        )

    def _on_model_selected(self, data: dict[str, Any]) -> None:
        """The session's model changed, here or from another client."""
        self._model = ModelRef.from_wire(data.get("model")) or self._model

    def _publish_operation(self, operation: NativeOperation | None, **also: object) -> None:
        """Set or clear the step in progress, with any facts stated beside it."""
        self._operation = operation
        if self._asks is not None:
            self._asks.facts(operation=operation, **also)

    def _on_permission_asked(self, data: dict[str, Any]) -> None:
        """A tool call is waiting on permission: approve it, or ask a person."""
        permission_id, session_id = data.get("id"), data.get("sessionID")
        if not isinstance(permission_id, str) or not isinstance(session_id, str):
            return
        self._permissions[permission_id] = session_id
        if self._launch.auto_approve:
            once = NativeAnswer(indexes=(PermissionReply.ORDER.index(PermissionReply.ONCE),))
            task = asyncio.create_task(self.answer(permission_id, (once,)))
            self._background.add(task)
            task.add_done_callback(self._background.discard)
            return
        if self._asks is None:
            return
        resources = data.get("resources")
        subject = ", ".join(r for r in (resources if isinstance(resources, list) else ()) if r)
        self._asks.asked(
            permission_id,
            _ASK_TOOL,
            {
                "questions": [
                    {
                        "question": f"Allow {data.get('action', 'this action')}: {subject}".rstrip(
                            ": "
                        ),
                        "header": "Permission",
                        "options": [
                            {"label": "Once", "description": "Approve this request."},
                            {"label": "Always", "description": "Approve it from now on."},
                            {"label": "Reject", "description": "Refuse this request."},
                        ],
                    }
                ]
            },
        )

    def _on_form_created(self, data: dict[str, Any]) -> None:
        """OpenCode is asking a person something: publish it as a question batch."""
        raw = data.get("form")
        form = OpencodeForm.from_wire(raw) if isinstance(raw, dict) else None
        if form is None:
            return
        self._forms[form.ask_id] = form
        if self._asks is not None:
            self._asks.asked(form.ask_id, _ASK_TOOL, {"questions": form.questions()})

    def _on_ask_settled(self, data: dict[str, Any]) -> None:
        """An ask was answered or cancelled, possibly by another client."""
        settled = data.get("requestID") or data.get("id")
        # A form's event names the form; the ask is keyed by its tool call.
        ask_id = next((key for key, form in self._forms.items() if form.id == settled), settled)
        if isinstance(ask_id, str):
            self._settle(ask_id)

    def _clear_asks(self) -> None:
        """Forget every standing ask when a run ends or the owner closes."""
        was_standing = bool(self._forms) or (
            bool(self._permissions) and not self._launch.auto_approve
        )
        self._permissions.clear()
        self._forms.clear()
        if was_standing and self._asks is not None:
            self._asks.resolved()

    def _settle(self, ask_id: str) -> None:
        """Forget one ask and clear it from every surface that showed it."""
        was_standing = ask_id in self._forms or (
            ask_id in self._permissions and not self._launch.auto_approve
        )
        self._permissions.pop(ask_id, None)
        self._forms.pop(ask_id, None)
        if was_standing and self._asks is not None:
            self._asks.resolved()

    @staticmethod
    def _count(value: object) -> int | None:
        """A real integer, else ``None``; a bool is never a count."""
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    @staticmethod
    async def _sse_frames(lines: AsyncIterator[str]) -> AsyncIterator[dict[str, Any]]:
        """Decode a server-sent event stream into JSON frames.

        Args:
            lines: The response body, line by line.

        Yields:
            Each event's ``data`` as an object; comments and malformed data are skipped.
        """
        data: list[str] = []
        async for line in lines:
            if line:
                if line.startswith("data:"):
                    data.append(line.removeprefix("data:").lstrip())
                continue
            if not data:
                continue
            raw, data = "\n".join(data), []
            try:
                frame = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if isinstance(frame, dict):
                yield frame
