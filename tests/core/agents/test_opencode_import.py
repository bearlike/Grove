"""Moving a conversation into OpenCode 2: the import document and the import itself.

The projection is pure, so most of this file builds a message spine by hand and
reads the document it becomes. Every shape pinned here was first refused, or
silently dropped, by a real OpenCode 2.4.3 server: an assistant message with no
completion time, a completed tool call with no content entry, a message id it
already stored.

``opencode2_capture.db`` supplies a real schema for the tests that go through
the adapter. A fake import writes rows the way the server does, with each
message's content inside its own row.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from grove.core.agents.model import (
    AgentMessage,
    CompactionBoundary,
    ContentBlock,
    SessionSeed,
)
from grove.core.agents.opencode import OpencodeAdapter
from grove.core.agents.opencode_import import UNRETURNED, OpenCodeImport
from grove.core.agents.opencode_store import OpenCodeHome
from grove.core.errors import SessionSeedError

CAPTURE = Path(__file__).parent / "fixtures" / "opencode2_capture.db"
CWD = Path("/home/dev/projects/moved")
SESSION = "ses_0123456789abcdef0123456789abcdef"
T0 = datetime(2026, 11, 3, 9, 0, tzinfo=UTC)
NOW = datetime(2026, 11, 4, tzinfo=UTC)


def _at(seconds: int) -> datetime:
    return T0 + timedelta(seconds=seconds)


def _call(call_id: str, name: str, **tool_input: Any) -> ContentBlock:
    return ContentBlock("tool_use", tool_name=name, tool_use_id=call_id, tool_input=tool_input)


def _result(call_id: str, text: str | None, *, is_error: bool = False) -> ContentBlock:
    return ContentBlock("tool_result", tool_use_id=call_id, text=text, is_error=is_error)


def _text(text: str) -> ContentBlock:
    return ContentBlock("text", text=text)


CONVERSATION = (
    AgentMessage("user", (_text("Run the tests."),), timestamp=_at(0)),
    AgentMessage(
        "assistant",
        (
            ContentBlock("thinking", text=""),
            _text("Running them now."),
            _call("call_1", "Bash", command="pytest", run_in_background=False),
        ),
        model="claude-sonnet",
        timestamp=_at(1),
    ),
    AgentMessage("tool", (_result("call_1", "3 passed"),), timestamp=_at(4)),
    AgentMessage("assistant", (_text("All three pass."),), model="claude-sonnet", timestamp=_at(5)),
)


def _seed(messages: tuple[AgentMessage, ...] = CONVERSATION, **changes: Any) -> SessionSeed:
    fields: dict[str, Any] = {
        "session_id": SESSION,
        "cwd": CWD,
        "messages": messages,
        "source_kind": "claude_code",
    }
    return SessionSeed(**{**fields, **changes})


def _document(messages: tuple[AgentMessage, ...] = CONVERSATION, **changes: Any) -> dict[str, Any]:
    return OpenCodeImport(_seed(messages, **changes), imported_at=NOW).document()


def _tool_states(document: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        part["state"]
        for message in document["messages"]
        for part in message.get("content", [])
        if part["type"] == "tool"
    ]


def test_a_conversation_becomes_the_messages_opencode_stores() -> None:
    document = _document(title="Test run", model="litellm/opus#high")

    assert [message["type"] for message in document["messages"]] == [
        "user",
        "assistant",
        "assistant",
        "idle",
    ]
    user, called, answered, idle = document["messages"]
    assert user["text"] == "Run the tests."
    # The result rides the call it answers; the reasoning block is left behind.
    assert called["content"] == [
        {"type": "text", "text": "Running them now."},
        {
            "type": "tool",
            "id": "call_1",
            "name": "shell",
            "state": {
                "status": "completed",
                "input": {"command": "pytest", "background": False},
                "content": [{"type": "text", "text": "3 passed"}],
            },
            "time": {
                "created": user["time"]["created"] + 1000,
                "completed": called["time"]["completed"],
            },
        },
    ]
    assert called["finish"] == "tool-calls"
    assert answered["finish"] == "stop"
    assert called["model"] == {"providerID": "claude_code", "id": "claude-sonnet"}
    assert idle["outcome"] == "succeeded"
    assert document["info"] == {
        "id": SESSION,
        "projectID": "global",
        "cost": 0,
        "tokens": {"input": 0, "output": 0, "reasoning": 0, "cache": {"read": 0, "write": 0}},
        "time": {"created": user["time"]["created"], "updated": answered["time"]["created"]},
        "location": {"directory": str(CWD)},
        "title": "Test run",
        "model": {"providerID": "litellm", "id": "opus", "variant": "high"},
    }


def test_every_assistant_message_is_marked_complete() -> None:
    """OpenCode drops an assistant message with no completion time, with no error."""
    assistants = [m for m in _document()["messages"] if m["type"] == "assistant"]
    assert assistants
    for message in assistants:
        assert message["time"]["completed"] >= message["time"]["created"]
    # The reply that called a tool completes when the tool returned, 3 s later.
    assert assistants[0]["time"]["completed"] - assistants[0]["time"]["created"] == 3000


def test_a_failed_call_and_one_that_never_returned_both_end_as_errors() -> None:
    document = _document(
        (
            AgentMessage(
                "assistant",
                (
                    _call("failed", "Read", file_path="/x"),
                    _call("pending", "Bash", command="sleep 9"),
                ),
                timestamp=_at(0),
            ),
            AgentMessage(
                "tool", (_result("failed", "No such file", is_error=True),), timestamp=_at(1)
            ),
        )
    )
    failed, pending = _tool_states(document)
    assert failed == {
        "status": "error",
        "input": {"path": "/x"},
        "error": {"type": "tool.execution", "message": "No such file"},
    }
    assert pending["status"] == "error"
    assert pending["error"]["message"] == UNRETURNED


def test_a_call_that_printed_nothing_still_carries_one_content_entry() -> None:
    """OpenCode answers 400 for a completed call whose content is empty."""
    document = _document(
        (
            AgentMessage("assistant", (_call("quiet", "Bash", command="true"),), timestamp=_at(0)),
            AgentMessage("tool", (_result("quiet", None),), timestamp=_at(1)),
        )
    )
    assert _tool_states(document)[0]["content"] == [{"type": "text", "text": ""}]


def test_what_opencode_cannot_hold_is_left_out() -> None:
    document = _document(
        (
            AgentMessage("user", (_text("Start."),), timestamp=_at(0)),
            AgentMessage("assistant", (ContentBlock("thinking", text="hmm"),), timestamp=_at(1)),
            AgentMessage(
                "assistant", (_text("From a sub-agent."),), timestamp=_at(2), is_sidechain=True
            ),
            AgentMessage("user", (), timestamp=_at(3)),
            AgentMessage("tool", (_result("orphan", "late"),), timestamp=_at(4)),
        )
    )
    assert [(m["type"], m.get("text")) for m in document["messages"]] == [
        ("user", "Start."),
        ("idle", None),
    ]


def test_a_notice_is_synthetic_and_a_compaction_keeps_its_summary() -> None:
    def boundary(trigger: Any) -> AgentMessage:
        return AgentMessage(
            "compaction",
            compaction=CompactionBoundary(
                trigger=trigger, at=_at(2), dropped_tokens=None, summary="We fixed the parser."
            ),
            timestamp=_at(2),
        )

    document = _document(
        (
            AgentMessage("notification", (_text("A sub-agent finished."),), timestamp=_at(1)),
            boundary("manual"),
            boundary(None),
        )
    )
    notice, manual, unrecorded, _idle = document["messages"]
    assert (notice["type"], notice["text"]) == ("synthetic", "A sub-agent finished.")
    assert manual == {
        "id": manual["id"],
        "time": manual["time"],
        "type": "compaction",
        "status": "completed",
        "reason": "manual",
        "summary": "We fixed the parser.",
    }
    # The server requires a reason even where the source harness recorded none.
    assert unrecorded["reason"] == "auto"


def test_only_tools_opencode_has_under_another_name_are_renamed() -> None:
    calls = AgentMessage(
        "assistant",
        (
            _call("a", "Edit", file_path="/f", old_string="x", new_string="y", replace_all=True),
            _call("b", "mcp__docs__search", query="q"),
        ),
        timestamp=_at(0),
    )
    renamed = _document((calls,))["messages"][0]["content"]
    assert (renamed[0]["name"], renamed[0]["state"]["input"]) == (
        "edit",
        {"path": "/f", "oldString": "x", "newString": "y", "replaceAll": True},
    )
    assert (renamed[1]["name"], renamed[1]["state"]["input"]) == (
        "mcp__docs__search",
        {"query": "q"},
    )
    # Another agent's tools are not Claude Code's, whatever they are called.
    untouched = _document((calls,), source_kind="codex")["messages"][0]["content"]
    assert untouched[0]["name"] == "Edit"
    assert untouched[0]["state"]["input"]["file_path"] == "/f"


def test_message_ids_are_stable_ordered_and_never_shared_between_sessions() -> None:
    """OpenCode refuses a message id it already stores, in any session."""
    ids = [message["id"] for message in _document()["messages"]]
    assert ids == [message["id"] for message in _document()["messages"]]
    assert ids == sorted(ids)
    assert len(set(ids)) == len(ids)
    assert all(len(i) == 30 and i.startswith("msg_") for i in ids)
    other = _document(session_id="ses_ffffffffffffffffffffffffffffffff")
    assert not set(ids) & {message["id"] for message in other["messages"]}


def test_a_message_without_a_time_never_sorts_ahead_of_the_one_before_it() -> None:
    document = _document(
        (
            AgentMessage("user", (_text("first"),)),
            AgentMessage("user", (_text("second"),), timestamp=_at(10)),
            AgentMessage("user", (_text("third"),), timestamp=_at(3)),
            AgentMessage("user", (_text("fourth"),)),
        )
    )
    created = [message["time"]["created"] for message in document["messages"]]
    assert created == sorted(created)
    # The first known time stamps what came before it; the clock is not consulted.
    assert created[0] == created[1] == int(_at(10).timestamp() * 1000)


def test_a_conversation_with_no_times_at_all_is_stamped_with_the_move() -> None:
    document = _document((AgentMessage("user", (_text("hello"),)),))
    moved = int(NOW.timestamp() * 1000)
    assert document["info"]["time"] == {"created": moved, "updated": moved}


# ── the import itself ────────────────────────────────────────────────────────


def _store(document: dict[str, Any], *, skip: str | None = None) -> None:
    """Write a document the way an OpenCode 2 import does.

    Args:
        document: The import document.
        skip: A message type the fake server drops, as the real one drops a
            message it cannot decode.
    """
    info = document["info"]
    with sqlite3.connect(OpenCodeHome.database_path()) as conn:
        conn.execute(
            "INSERT INTO session_v2 (id, project_id, slug, directory, version, time_created, "
            "time_updated) VALUES (?, 'global', '', ?, 'test', ?, ?)",
            (info["id"], info["location"]["directory"], *info["time"].values()),
        )
        for seq, message in enumerate(m for m in document["messages"] if m["type"] != skip):
            data = {k: v for k, v in message.items() if k not in {"id", "type"}}
            conn.execute(
                "INSERT INTO session_message (id, session_id, type, seq, time_created, "
                "time_updated, data) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    message["id"],
                    info["id"],
                    message["type"],
                    seq,
                    message["time"]["created"],
                    message["time"]["created"],
                    json.dumps(data),
                ),
            )


@pytest.fixture
def adapter(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> OpencodeAdapter:
    data_home = tmp_path / "data"
    db = data_home / "opencode" / "opencode.db"
    db.parent.mkdir(parents=True)
    shutil.copyfile(CAPTURE, db)
    monkeypatch.setenv("XDG_DATA_HOME", str(data_home))
    return OpencodeAdapter()


class _Import:
    """Stands in for ``opencode session import``: records the call, stores the file."""

    def __init__(self, *, refusal: str | None = None, skip: str | None = None) -> None:
        self.refusal = refusal
        self.skip = skip
        self.argv: tuple[str, ...] = ()
        self.document: dict[str, Any] = {}

    def __call__(self, argv: tuple[str, ...]) -> str | None:
        self.argv = argv
        self.document = json.loads(Path(argv[-1]).read_text(encoding="utf-8"))
        if self.refusal is None:
            _store(self.document, skip=self.skip)
        return self.refusal


def test_seeding_imports_the_document_and_grove_reads_the_same_conversation_back(
    adapter: OpencodeAdapter, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _Import()
    monkeypatch.setattr("grove.core.agents.opencode._import_opencode", fake)

    adapter.seed_session(_seed(), command="vault run -- opencode --auto")

    # The import rides the wrapper that supplies credentials, without the TUI's flags.
    assert fake.argv[:-1] == (
        "vault",
        "run",
        "--",
        "opencode",
        "session",
        "import",
        "--directory",
        str(CWD),
    )
    assert not Path(fake.argv[-1]).exists()
    assert fake.document["info"]["id"] == SESSION
    back = adapter.read_messages(CWD, SESSION)
    assert [message.role for message in back] == ["user", "assistant", "tool", "assistant"]
    call = next(b for m in back for b in m.content if b.type == "tool_use")
    result = next(b for m in back for b in m.content if b.type == "tool_result")
    assert (call.tool_name, call.tool_input) == (
        "shell",
        {"command": "pytest", "background": False},
    )
    assert (result.tool_use_id, result.text) == ("call_1", "3 passed")
    assert [m.text() for m in back if m.role == "assistant"] == [
        "Running them now.",
        "All three pass.",
    ]


def test_a_refused_import_fails_the_seed(
    adapter: OpencodeAdapter, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "grove.core.agents.opencode._import_opencode", _Import(refusal="Bad Request")
    )
    with pytest.raises(SessionSeedError, match="did not import the conversation: Bad Request"):
        adapter.seed_session(_seed(), command="opencode")


def test_an_import_that_kept_less_than_it_was_given_fails_the_seed(
    adapter: OpencodeAdapter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real server reports success after dropping what it could not decode."""
    monkeypatch.setattr("grove.core.agents.opencode._import_opencode", _Import(skip="assistant"))
    with pytest.raises(SessionSeedError, match="kept 2 of the 4 messages"):
        adapter.seed_session(_seed(), command="opencode")


def test_a_command_with_no_binary_cannot_seed(adapter: OpencodeAdapter) -> None:
    with pytest.raises(SessionSeedError, match="names no OpenCode binary"):
        adapter.seed_session(_seed(), command="")
