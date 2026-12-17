"""HTTP/SSE contract tests for one owned OpenCode 2 server.

The double is a real HTTP server speaking the ``/api`` routes and event shapes
captured from OpenCode 2.4.3, so the owner's own httpx client and SSE decoder
run for real; only the provider is scripted.
"""

from __future__ import annotations

import asyncio
import base64
import json
import sys
import threading
import time
from collections.abc import AsyncIterator, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from grove.core.agents.native_opencode import OpencodeForm, OpencodeLaunch, OpencodeNativeOwner
from grove.core.agents.native_owner import AskRecorder, NativeAnswer
from grove.core.agents.opencode_wire import ModelRef

SESSION = "ses_owned"
CHILD = "ses_child"
STRANGER = "ses_stranger"
_MODEL = {"providerID": "litellm", "id": "qwen/qwen3-max", "variant": "default"}


class _Server(ThreadingHTTPServer):
    """A tiny real HTTP server that records the OpenCode 2 requests it receives."""

    def __init__(self, address: tuple[str, int]) -> None:
        super().__init__(address, _Handler)
        self.requests: list[tuple[str, str, dict[str, object] | None]] = []
        self.events: list[dict[str, object]] = []
        self.password: str | None = None
        self.refused: set[str] = set()


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def do_GET(self) -> None:
        if not self._authorized():
            self.send_error(401)
            return
        if self.path == "/api/event":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b": heartbeat\n\n")
            sent = 0
            # An event a test appends after the owner connected is streamed too.
            while True:
                for event in self.server.events[sent:]:
                    self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
                    self.wfile.flush()
                    sent += 1
                time.sleep(0.01)
        self.server.requests.append(("GET", self.path, None))
        if self.path == "/api/model":
            self._json({"data": [{**_MODEL, "limit": {"context": 200_000, "output": 8_000}}]})
        else:
            # OpenCode 2 answers an OpenCode 1 route with its web app.
            self._html()

    def do_POST(self) -> None:
        self._write("POST")

    def do_PUT(self) -> None:
        self._write("PUT")

    def _write(self, method: str) -> None:
        body = self._body()
        self.server.requests.append((method, self.path, body))
        if not self._authorized():
            self.send_error(401)
            return
        verb = self.path.rsplit("/", 1)[1]
        if verb in self.server.refused:
            self.send_error(404)
        elif self.path == "/api/session":
            created = body or {}
            self._json({"data": {"id": created.get("id", SESSION), "model": created.get("model")}})
        elif verb == "fork":
            self._json({"data": {"id": "ses_forked", "model": _MODEL}})
        elif verb == "prompt":
            self._json({"data": {"id": "msg_inbox", "type": "user", "delivery": "steer"}})
        elif verb == "interrupt":
            self._json({"interrupted": True})
        elif verb == "compact":
            self._json({"data": {"id": "msg_compact", "type": "compaction"}})
        elif verb == "command":
            self._json({"data": {"id": "msg_command"}})
        else:
            self.send_response(204)
            self.end_headers()

    def _authorized(self) -> bool:
        password = self.server.password
        if password is None:
            return True
        expected = base64.b64encode(f"opencode:{password}".encode()).decode()
        return self.headers.get("Authorization") == f"Basic {expected}"

    def _body(self) -> dict[str, object] | None:
        length = int(self.headers.get("Content-Length", "0"))
        return json.loads(self.rfile.read(length)) if length else None

    def _json(self, body: object) -> None:
        encoded = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _html(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", "15")
        self.end_headers()
        self.wfile.write(b"<!doctype html>")

    def log_message(self, format: str, *args: object) -> None:
        return


@pytest.fixture
def server() -> Iterator[_Server]:
    instance = _Server(("127.0.0.1", 0))
    thread = threading.Thread(target=instance.serve_forever, daemon=True)
    thread.start()
    try:
        yield instance
    finally:
        instance.shutdown()
        thread.join()
        instance.server_close()


def _command(server: _Server, *launch: str) -> tuple[str, ...]:
    host, port = server.server_address[:2]
    return (
        sys.executable,
        "-u",
        "-c",
        f"print('server listening on http://{host!s}:{port}', flush=True);"
        "import time; time.sleep(60)",
        *launch,
    )


class _Harness:
    """One started owner plus what it emitted, traced and published."""

    def __init__(self, server: _Server, tmp_path: Path) -> None:
        self.server = server
        self.spool = tmp_path / "spool"
        self.emitted: list[str] = []
        self.traced: list[tuple[str, dict[str, Any]]] = []
        self.owner: OpencodeNativeOwner | None = None

    async def start(
        self, *launch: str, env: dict[str, str] | None = None, greeting: str = ""
    ) -> OpencodeNativeOwner:
        self.owner = OpencodeNativeOwner(
            _command(self.server, *launch),
            self.spool.parent,
            env or {},
            timeout_seconds=2,
            emit=self.emitted.append,
            asks=AskRecorder(self.spool),
            trace=lambda direction, frame: self.traced.append((direction, dict(frame))),
            mcp_servers={"grove": {"type": "local", "command": ["grove-mcp"]}},
        )
        await self.owner.start(greeting)
        return self.owner

    def drops(self, key: str) -> list[Any]:
        """Every spool drop's ``question`` or ``facts`` body, in write order."""
        files = sorted(self.spool.glob("*.json")) if self.spool.is_dir() else []
        bodies = [json.loads(path.read_text()) for path in files]
        return [body[key] for body in bodies if key in body]

    async def settle(self, seconds: float = 0.3) -> None:
        await asyncio.sleep(seconds)


@pytest_asyncio.fixture
async def harness(server: _Server, tmp_path: Path) -> AsyncIterator[_Harness]:
    instance = _Harness(server, tmp_path)
    try:
        yield instance
    finally:
        if instance.owner is not None:
            await instance.owner.close()


def _event(kind: str, session_id: str = SESSION, **data: object) -> dict[str, object]:
    return {"id": f"evt_{kind}", "type": kind, "data": {"sessionID": session_id, **data}}


def test_launch_reads_grove_tokens_off_the_command_and_keeps_the_rest() -> None:
    """``opencode serve`` takes none of these flags, so they never reach its argv."""
    launch = OpencodeLaunch.from_command(
        ["wrap", "--", "opencode", "--auto", "--model", "a/b/c#high", "--session", "ses_1"],
        {"GROVE_OPENCODE_MODEL": "env/model", "GROVE_OPENCODE_AGENT": "plan"},
    )

    assert launch.argv == ("wrap", "--", "opencode")
    # Only the FIRST slash separates the provider; the command's model wins.
    assert launch.model == ModelRef("a", "b/c", "high")
    assert (launch.agent, launch.session_id, launch.auto_approve) == ("plan", "ses_1", True)
    assert OpencodeLaunch.from_command(["opencode"], {"GROVE_OPENCODE_MODEL": "e/m"}).model == (
        ModelRef("e", "m")
    )
    assert OpencodeLaunch.from_command(["opencode", "--model", "no-provider"], {}).model is None


def test_inline_config_adds_grove_s_server_and_turns_todos_on_unless_decided() -> None:
    """An owned launch adds to the user's configuration for one process, never on disk.

    OpenCode's todo tool is off by default and Grove asks every agent for a
    todo list, so the launch switches it on. A caller who set the flag keeps it.
    """
    grove = {"grove": {"type": "local", "command": ["grove-mcp"]}}

    fresh = json.loads(OpencodeLaunch.inline_config(None, grove))
    assert fresh == {"experimental": {"todo": True}, "mcp": {"servers": grove}}

    theirs = json.dumps(
        {
            "model": "a/b",
            "experimental": {"todo": False},
            "mcp": {"servers": {"own": {"type": "remote", "url": "http://x"}, "grove": {}}},
        }
    )
    merged = json.loads(OpencodeLaunch.inline_config(theirs, grove))
    assert merged["model"] == "a/b"
    assert merged["experimental"] == {"todo": False}
    assert merged["mcp"]["servers"] == {"own": {"type": "remote", "url": "http://x"}, **grove}
    # A value that is not a JSON object cannot be merged into, so it is replaced.
    assert json.loads(OpencodeLaunch.inline_config("not json", {})) == {
        "experimental": {"todo": True},
        "mcp": {"servers": {}},
    }


@pytest.mark.asyncio
async def test_the_server_child_starts_with_the_launch_s_inline_config(
    server: _Server, tmp_path: Path
) -> None:
    """The config reaches ``opencode serve`` through its environment and nowhere else."""
    seen = tmp_path / "seen.json"
    host, port = server.server_address[:2]
    child = (
        "import os, time, pathlib;"
        f"pathlib.Path({str(seen)!r}).write_text(os.environ['OPENCODE_CONFIG_CONTENT']);"
        f"print('server listening on http://{host!s}:{port}', flush=True); time.sleep(60)"
    )
    owner = OpencodeNativeOwner(
        (sys.executable, "-u", "-c", child),
        tmp_path,
        {},
        timeout_seconds=2,
        mcp_servers={"grove": {"type": "local", "command": ["grove-mcp"]}},
    )
    try:
        await owner.start("")
        assert json.loads(seen.read_text())["mcp"]["servers"]["grove"]["command"] == ["grove-mcp"]
    finally:
        await owner.close()


@pytest.mark.asyncio
async def test_start_creates_a_session_here_on_the_launch_s_model(harness: _Harness) -> None:
    owner = await harness.start("--model", "litellm/qwen/qwen3-max")
    submission = await owner.send("mbx_1", "GROVE_PROMPT")

    assert owner.current_model == "litellm/qwen/qwen3-max"
    assert (submission.stage, submission.evidence) == ("queued", "msg_inbox")
    assert harness.server.requests == [
        (
            "POST",
            "/api/session",
            {
                "location": {"directory": str(harness.spool.parent)},
                "model": {"providerID": "litellm", "id": "qwen/qwen3-max"},
            },
        ),
        ("POST", f"/api/session/{SESSION}/prompt", {"text": "GROVE_PROMPT"}),
    ]


@pytest.mark.asyncio
async def test_a_session_is_created_under_the_workspace_s_title(harness: _Harness) -> None:
    """Left unnamed, OpenCode titles a session from Grove's greeting."""
    await harness.start("--session", "ses_minted", "--title", "parser validation")

    [(method, path, body)] = harness.server.requests
    assert (method, path) == ("POST", "/api/session")
    assert body is not None and body["title"] == "parser validation"


@pytest.mark.asyncio
async def test_a_prompt_waits_behind_the_greeting_until_its_reply_ends(harness: _Harness) -> None:
    """OpenCode steers by default, which would hand the task to the greeting's model call.

    Measured on 2.4.3: the first task arrived beside "Reply READY only", the
    agent replied READY, and the task was never worked on.

    The greeting's run does not end before the task starts. OpenCode takes the
    queued task inside the same execution, so the only event between the two is
    the greeting's step ending. Waiting for the run to end instead left every
    message of the first task queued: on 2026-12-01 three messages sent during a
    six-minute first run were never delivered, an interrupt included.
    """
    owner = await harness.start(greeting="Reply READY only.")
    await owner.send("mbx_1", "the task")
    harness.server.events.append(_event("session.step.ended"))
    await harness.settle()
    await owner.send("mbx_2", "a later message")

    prompts = [body for _method, path, body in harness.server.requests if path.endswith("/prompt")]
    assert prompts == [
        {"text": "Reply READY only."},
        {"text": "the task", "delivery": "queue"},
        {"text": "a later message"},
    ]


@pytest.mark.asyncio
async def test_a_named_session_is_created_or_continued_by_one_idempotent_call(
    harness: _Harness,
) -> None:
    """OpenCode returns an existing session unchanged when its id is created again.

    So the id Grove minted for a fresh launch and the id a respawn continues
    take the same request, and the owner never has to ask which case it is in.
    """
    owner = await harness.start("--session", "ses_minted")

    assert await owner.start("") == "ses_minted"
    assert harness.server.requests[0] == (
        "POST",
        "/api/session",
        {"location": {"directory": str(harness.spool.parent)}, "id": "ses_minted"},
    )


@pytest.mark.asyncio
async def test_a_fork_copies_the_source_then_moves_the_copy_into_this_worktree(
    harness: _Harness,
) -> None:
    """A fork starts where its source lives, so it is moved before any prompt."""
    owner = await harness.start("--fork", "ses_source")

    assert await owner.start("") == "ses_forked"
    assert harness.server.requests[:2] == [
        ("POST", "/api/session/ses_source/fork", {}),
        ("POST", "/api/session/ses_forked/move", {"directory": str(harness.spool.parent)}),
    ]


@pytest.mark.asyncio
async def test_the_shared_event_stream_is_filtered_to_the_owned_session(
    harness: _Harness,
) -> None:
    """One server hosts many sessions; a stranger's prose and asks must not arrive."""
    harness.server.events = [
        _event("session.text.ended", STRANGER, text="NOT OURS"),
        _event("permission.asked", STRANGER, id="per_stranger", action="read", resources=["x"]),
        _event("session.text.delta", delta="OU"),
        _event("session.text.ended", text="OURS"),
    ]
    await harness.start()
    await harness.settle()

    assert harness.emitted == ["OURS"]
    assert harness.drops("question") == []
    received = [frame["type"] for direction, frame in harness.traced if "type" in frame]
    # A delta repeats what its `ended` frame states whole, so it is not logged.
    assert received == ["session.text.ended"]


@pytest.mark.asyncio
async def test_controls_use_the_session_routes_and_report_refusals(harness: _Harness) -> None:
    owner = await harness.start()
    harness.server.requests.clear()
    harness.server.refused.add("command")

    assert await owner.interrupt() is True
    assert await owner.compact() is True
    assert await owner.set_model("litellm/other#high") is True
    assert owner.current_model == "litellm/other"
    assert await owner.set_model("no-provider") is False
    assert await owner.set_effort("high") is False
    # A name the command route refuses is tried as a skill, and that is accepted.
    assert await owner.invoke_control("/review  the diff") is True
    harness.server.refused.add("skill")
    assert await owner.invoke_control("nothing-by-this-name") is False
    assert harness.server.requests[:5] == [
        ("POST", f"/api/session/{SESSION}/interrupt", None),
        ("POST", f"/api/session/{SESSION}/compact", {}),
        (
            "POST",
            f"/api/session/{SESSION}/model",
            {"model": {"providerID": "litellm", "id": "other", "variant": "high"}},
        ),
        ("POST", f"/api/session/{SESSION}/command", {"name": "review", "text": "the diff"}),
        ("POST", f"/api/experimental/session/{SESSION}/skill", {"id": "review"}),
    ]


@pytest.mark.asyncio
async def test_a_grove_command_step_waits_for_the_agent_to_stop(harness: _Harness) -> None:
    owner = await harness.start()
    harness.server.requests.clear()

    assert await owner.run_command("/model litellm/other") is True
    assert await owner.run_command("/compact") is True
    assert await owner.run_command("/review") is True
    assert [path.rsplit("/", 1)[1] for _, path, _ in harness.server.requests] == [
        "model",
        "compact",
        "wait",
        "command",
        "wait",
    ]


@pytest.mark.asyncio
async def test_a_permission_is_asked_once_answered_on_its_own_session_and_cleared(
    harness: _Harness,
) -> None:
    """A sub-agent's permission holds up the whole run, so it is raised too."""
    harness.server.events = [
        {"type": "session.created", "data": {"sessionID": CHILD, "parentID": SESSION}},
        _event("permission.asked", CHILD, id="per_1", action="read", resources=[".env"]),
    ]
    owner = await harness.start()
    await harness.settle()

    (ask,) = harness.drops("question")
    assert ask["tool_use_id"] == "per_1"
    assert ask["tool_input"]["questions"][0]["question"] == "Allow read: .env"
    assert await owner.answer("per_1", (NativeAnswer(indexes=(5,)),)) is False
    assert await owner.answer("per_1", (NativeAnswer(indexes=(1,)),)) is True
    assert harness.server.requests[-1] == (
        "POST",
        f"/api/session/{CHILD}/permission/per_1/reply",
        {"decision": "always"},
    )
    assert harness.drops("question")[-1] is None
    assert await owner.answer("per_1", (NativeAnswer(indexes=(0,)),)) is False


@pytest.mark.asyncio
async def test_auto_approve_answers_once_without_asking_anybody(harness: _Harness) -> None:
    harness.server.events = [
        _event("permission.asked", id="per_1", action="shell", resources=["rm -rf build"])
    ]
    await harness.start("--auto")
    await harness.settle()

    assert harness.drops("question") == []
    assert harness.server.requests[-1] == (
        "POST",
        f"/api/session/{SESSION}/permission/per_1/reply",
        {"decision": "once"},
    )


@pytest.mark.asyncio
async def test_an_ask_answered_by_another_client_is_cleared_here(harness: _Harness) -> None:
    harness.server.events = [
        _event("permission.asked", id="per_1", action="read", resources=[".env"]),
        _event("permission.replied", requestID="per_1", reply="once"),
    ]
    owner = await harness.start()
    await harness.settle()

    assert harness.drops("question")[-1] is None
    assert await owner.answer("per_1", (NativeAnswer(indexes=(0,)),)) is False


_FORM = {
    "id": "frm_1",
    "sessionID": SESSION,
    "title": "Questions",
    "metadata": {"kind": "question", "tool": {"messageID": "msg_1", "id": "call_question"}},
    "fields": [
        {
            "key": "q0",
            "title": "Color",
            "description": "Which color?",
            "type": "string",
            "options": [{"value": "red", "label": "Red"}, {"value": "blue", "label": "Blue"}],
            "custom": True,
        },
        {
            "key": "q1",
            "title": "Fruits",
            "type": "multiselect",
            "options": [{"value": "apple", "label": "Apple"}, {"value": "pear", "label": "Pear"}],
        },
        {"key": "q2", "title": "Proceed?", "type": "boolean"},
    ],
}


@pytest.mark.asyncio
async def test_a_form_is_published_as_a_question_batch_and_answered_by_field_key(
    harness: _Harness,
) -> None:
    # `form.created` nests its session inside the form, unlike every other event.
    harness.server.events = [{"type": "form.created", "data": {"form": _FORM}}]
    owner = await harness.start()
    await harness.settle()

    (ask,) = harness.drops("question")
    # Published under the tool call that raised it, the id the transcript shows.
    assert ask["tool_use_id"] == "call_question"
    questions = ask["tool_input"]["questions"]
    assert [(q["question"], q["multiSelect"]) for q in questions] == [
        ("Which color?", False),
        ("Fruits", True),
        ("Proceed?", False),
    ]
    assert [option["label"] for option in questions[2]["options"]] == ["Yes", "No"]
    # One answer short of the form's fields is refused before anything is sent.
    assert await owner.answer("call_question", (NativeAnswer(indexes=(0,)),)) is False
    answers = (
        NativeAnswer(text="teal"),
        NativeAnswer(indexes=(0, 1)),
        NativeAnswer(indexes=(1,)),
    )
    assert await owner.answer("call_question", answers) is True
    assert harness.server.requests[-1] == (
        "POST",
        f"/api/session/{SESSION}/form/frm_1/reply",
        {"answer": {"q0": "teal", "q1": ["apple", "pear"], "q2": False}},
    )


def test_a_form_answer_that_picks_nothing_is_refused() -> None:
    form = OpencodeForm.from_wire(_FORM)

    assert form is not None
    assert (
        form.answer((NativeAnswer(indexes=(1,)), NativeAnswer(), NativeAnswer(indexes=(0,))))
        is None
    )
    assert OpencodeForm.from_wire({"fields": [{"title": "no key"}]}) is None


@pytest.mark.asyncio
async def test_stream_facts_are_published_as_the_events_state_them(harness: _Harness) -> None:
    tokens = {"input": 10, "output": 5, "reasoning": 0, "cache": {"read": 900, "write": 90}}
    harness.server.events = [
        _event("session.execution.started"),
        _event("session.step.started", model=_MODEL, started=time.time() * 1000),
        _event("session.step.first-token"),
        _event("session.tool.success", id="call_1", metadata={"exit": 3}),
        _event("session.usage.updated", cost=0.25, tokens=tokens),
        _event("session.step.ended", tokens=tokens, cost=0.2),
        _event("session.execution.succeeded"),
    ]
    await harness.start()
    await harness.settle(0.5)

    facts: dict[str, object] = {}
    for drop in harness.drops("facts"):
        facts.update(drop)
    assert facts["last_exit_code"] == 3
    assert facts["cost_usd"] == 0.25
    assert isinstance(facts["ttft_ms"], int)
    assert isinstance(facts["turn_duration_ms"], int)
    # The prompt's size against the model's own limit from the server's catalog.
    assert (facts["context_state"], facts["context_size"], facts["context_used"]) == (
        "native_control",
        200_000,
        1_000,
    )


@pytest.mark.asyncio
async def test_compaction_and_retry_steps_open_and_close_on_their_own_events(
    harness: _Harness,
) -> None:
    harness.server.events = [
        _event("session.compaction.started", reason="manual"),
        _event("session.compaction.failed", error={"type": "x", "message": "empty summary"}),
        _event(
            "session.retry.scheduled", attempt=2, at=4_102_444_800_000, error={"message": "429"}
        ),
        _event("session.step.started", model=_MODEL, started=1),
        _event("session.compaction.started", reason="auto"),
        _event("session.execution.interrupted", reason="user"),
    ]
    await harness.start()
    await harness.settle()

    steps = [drop for drop in harness.drops("facts") if "operation" in drop]
    kinds = [step["operation"] and step["operation"]["kind"] for step in steps]
    assert kinds == ["compacting", None, "retrying", None, "compacting", None]
    assert steps[1]["compact_error"] == "empty summary"
    assert steps[2]["operation"]["attempt"] == 2
    assert steps[2]["operation"]["detail"] == "429"
    assert steps[2]["operation"]["retry_at"].startswith("2100-01-01")


@pytest.mark.asyncio
async def test_close_reaps_the_server_child(harness: _Harness) -> None:
    owner = await harness.start()
    process = owner._process
    assert process is not None and process.returncode is None

    await owner.close()

    assert process.returncode is not None


@pytest.mark.asyncio
async def test_standing_form_is_cleared_when_run_ends_or_owner_closes(harness: _Harness) -> None:
    harness.server.events = [
        {"type": "form.created", "data": {"form": _FORM}},
        _event("session.execution.interrupted", reason="user"),
    ]
    owner = await harness.start()
    await harness.settle()

    assert harness.drops("question")[-1] is None
    assert owner._forms == {}

    owner._on_form_created({"form": _FORM})
    assert "call_question" in owner._forms
    await owner.close()
    assert owner._forms == {}
    assert harness.drops("question")[-1] is None
