"""Coverage for the OpenCode 2 adapter.

``opencode2_capture.db`` holds real OpenCode 2.4.3 rows (``session_v2`` /
``session_message`` / ``session_part``), copied from a live database with the
host's paths replaced. Every session in it was produced by the real binary:
a shell call, a failed read, an answered and an unanswered question form, a
manual compaction, a sub-agent launch with its child session, an interrupted
run, a fork of that run, a file write and edit, a ``todowrite`` list (with
``experimental.todo`` on), and a session with no messages.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from grove.core.agents import AgentActivityState, opencode
from grove.core.agents.model import SessionControls
from grove.core.agents.opencode import OpencodeAdapter
from grove.core.agents.opencode_wire import STORE_UPDATED_KEY
from grove.core.config import TelemetryConfig
from grove.core.contracts.mailboxes import MailboxAddress, MailboxReceipt, MailboxSendRequest
from grove.core.instructions import GroveInstruction
from grove.core.mailboxes import MailboxEnvelope
from grove.core.trace import TraceInstrumentor

CAPTURE = Path(__file__).parent / "fixtures" / "opencode2_capture.db"
CWD = Path("/home/dev/projects/opencode-probe")
TOOL = "ses_dce0926cdffeYfgOH113dWvzIf"
TOOL_ERROR = "ses_dce076445ffe0TD6NIBR05ds7D"
FORM = "ses_dce06db90ffe6QjLH30wQgrT1F"
ASKING = "ses_dcdf9d7ccffeHdKiS7w8FmFfip"
COMPACTION = "ses_dce069492ffeLzYUFa9BbmHm1D"
PARENT = "ses_dce05faceffek3Ra694eDGVHqa"
CHILD = "ses_dce05df5effeiWCC9DPR3LsRpK"
INTERRUPTED = "ses_dce065e9bffelbTyG9T7x2144U"
FORK = "ses_dce0640b9ffemoMpO5MuStkhMw"
EDIT = "ses_dce0353c0ffe0YY3mXC7LuzaVC"
EMPTY = "ses_dcdf9d7d2ffefj1cC6160jK9Uy"
TODO = "ses_dcddf2754ffeD3RLIcbDkP62El"


@pytest.fixture(autouse=True)
def _no_live_opencode_server(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep every read on the database unless a test names a server itself.

    With no address configured the adapter never constructs a client, so a
    developer box running OpenCode cannot change which source a test reads.
    """
    monkeypatch.delenv(opencode._OpenCodeClient.BASE_URL_ENV, raising=False)


@pytest.fixture
def adapter(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> OpencodeAdapter:
    # The capture's sessions finished long ago; keep them inside the live window.
    monkeypatch.setattr(OpencodeAdapter, "SUBAGENT_SETTLED_AFTER_SECONDS", 10**12)
    data_home = tmp_path / "data"
    db = data_home / "opencode" / "opencode.db"
    db.parent.mkdir(parents=True)
    shutil.copyfile(CAPTURE, db)
    monkeypatch.setenv("XDG_DATA_HOME", str(data_home))
    return OpencodeAdapter()


def _entries(adapter: OpencodeAdapter, session_id: str) -> list[Any]:
    return [entry for turn in adapter.read_turns(CWD, session_id) for entry in turn.entries]


def test_a_read_never_dials_a_server_nobody_configured(
    adapter: OpencodeAdapter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No address means no HTTP at all, not a hopeful connection to a default.

    ``opencode serve`` picks its own port behind a per-launch password, so a
    guessed address can neither find nor authenticate against a server, and
    the attempt would cost every activity tick a bounded timeout.
    """

    def _refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("an unconfigured read must never construct an HTTP client")

    monkeypatch.setattr(opencode._OpenCodeClient, "__init__", _refuse)

    assert adapter.parse_activity(CWD, TOOL).state is AgentActivityState.WAITING
    assert adapter.read_turns(CWD, TOOL)
    assert adapter.fleet_activity(CWD, TOOL) == []
    assert adapter.available_models("opencode-missing-binary") == ()


def test_discovers_top_level_sessions_of_the_requested_directory(adapter: OpencodeAdapter) -> None:
    """A sub-agent's session is fleet, never a session a workspace could adopt."""
    sessions = adapter.discover_sessions(CWD)

    assert {TOOL, FORM, PARENT, EMPTY, FORK} <= set(sessions)
    assert CHILD not in sessions
    # The interrupted session was moved to another directory after its run.
    assert INTERRUPTED not in sessions
    assert INTERRUPTED in adapter.discover_sessions(Path("/home/dev/projects/opencode-other"))
    assert all(summary.cwd == str(CWD) for summary in adapter.list_sessions(CWD))
    assert CHILD not in {ref.session_id for ref in adapter.discover_all()}
    assert adapter.locate_transcripts(CWD, CHILD) != []


def test_maps_a_real_shell_call_with_its_own_duration_and_exit_code(
    adapter: OpencodeAdapter,
) -> None:
    activity = adapter.parse_activity(CWD, TOOL)
    tool, reply = _entries(adapter, TOOL)

    assert activity.state is AgentActivityState.WAITING
    assert (activity.human_turns, activity.assistant_replies, activity.tool_calls) == (1, 2, 1)
    assert activity.model == "haiku"
    # OpenCode names every session itself, so the activity carries a title.
    assert activity.title == "Run echo grove-probe"
    assert (activity.tokens_in, activity.tokens_out) == (53_356, 70)
    assert activity.started_at is not None and activity.last_event_at is not None
    assert tool.role == "tool" and tool.tool.name == "shell"
    assert tool.tool.status == "ok"
    assert tool.tool.result == "grove-probe\n"
    # OpenCode times the call (`ran` to `completed`) and states the exit status.
    assert tool.tool.duration_ms == 226
    assert tool.tool.exit_code == 0
    assert (reply.role, reply.text) == ("assistant", "DONE")
    assert all(entry.at is not None for entry in (tool, reply))


def test_a_failed_tool_is_a_structural_error_carrying_its_message(
    adapter: OpencodeAdapter,
) -> None:
    """OpenCode 2 settles a failed call as ``status: error``; 1.x left it running."""
    call = next(entry.tool for entry in _entries(adapter, TOOL_ERROR) if entry.tool is not None)

    assert call.name == "read"
    assert call.status == "error"
    assert call.result is not None and call.result.startswith("File not found")


def test_an_answered_question_form_renders_as_resolved_question_cards(
    adapter: OpencodeAdapter,
) -> None:
    questions = [entry.question for entry in _entries(adapter, FORM) if entry.role == "question"]

    assert [q.kind for q in questions] == ["single_select", "multi_select"]
    assert [option.label for option in questions[0].options] == ["Red", "Blue"]
    assert all(q.answered and q.source_tool == "question" for q in questions)
    assert adapter.parse_activity(CWD, FORM).state is AgentActivityState.WAITING


def test_an_unanswered_question_is_blocked_and_published_on_the_activity(
    adapter: OpencodeAdapter,
) -> None:
    """The run is open and its question call has no result: a person is being waited on."""
    activity = adapter.parse_activity(CWD, ASKING)

    assert activity.state is AgentActivityState.BLOCKED
    assert [q.kind for q in activity.questions] == ["single_select"]
    assert not activity.questions[0].answered


def test_a_finished_compaction_is_a_contentless_boundary_inside_its_turn(
    adapter: OpencodeAdapter,
) -> None:
    messages = adapter.read_messages(CWD, COMPACTION)
    (boundary,) = [message for message in messages if message.role == "compaction"]
    reply, marker = _entries(adapter, COMPACTION)

    assert boundary.content == ()
    assert boundary.compaction is not None
    assert boundary.compaction.trigger == "manual"
    assert boundary.compaction.model == "haiku"
    assert boundary.compaction.summary.startswith("## Objective")
    assert boundary.compaction.duration_ms is None
    assert (reply.role, marker.role) == ("assistant", "compaction")
    assert marker.compaction == boundary.compaction
    assert adapter.parse_activity(CWD, COMPACTION).human_turns == 1


def test_an_interrupted_run_waits_and_its_shell_call_reads_as_an_error(
    adapter: OpencodeAdapter,
) -> None:
    """An ``idle`` marked ``interrupted`` ends the run; a later model switch is only a marker."""
    activity = adapter.parse_activity(CWD, INTERRUPTED)
    (call,) = [entry.tool for entry in _entries(adapter, INTERRUPTED) if entry.tool is not None]

    assert activity.state is AgentActivityState.WAITING
    assert call.status == "error"
    # The session's model is the one it was switched to after the run.
    assert activity.model == "sonnet"


def test_file_tools_render_as_file_edit_cards(adapter: OpencodeAdapter) -> None:
    edits = [entry.file_edit for entry in _entries(adapter, EDIT) if entry.role == "file_edit"]

    assert [(edit.old_text, edit.new_text) for edit in edits] == [("", "one"), ("one", "two")]
    assert all(edit.path.endswith("/probe.txt") for edit in edits)


def test_a_todowrite_list_is_the_session_s_todo_and_renders_as_a_checklist(
    adapter: OpencodeAdapter,
) -> None:
    """OpenCode 2.4.3 leaves its ``todo`` table empty, so the tool call is the record."""
    todo = adapter.latest_todo(CWD, TODO)
    cards = [entry.todo for entry in _entries(adapter, TODO) if entry.role == "todo"]

    assert todo is not None
    assert [(item.content, item.status) for item in todo.items] == [
        ("alpha", "completed"),
        ("beta", "in_progress"),
        ("gamma", "pending"),
    ]
    assert cards == [todo]
    assert adapter.latest_todo(CWD, TOOL) is None


def test_a_sub_agent_result_is_a_notification_and_its_session_is_fleet(
    adapter: OpencodeAdapter,
) -> None:
    activity = adapter.parse_activity(CWD, PARENT)
    notices = [entry for entry in _entries(adapter, PARENT) if entry.role == "notification"]
    fleet = adapter.fleet_activity(CWD, PARENT)

    # The synthetic result is input nobody typed, so it is not a human turn.
    assert activity.human_turns == 1
    assert len(notices) == 1 and "background-result" in notices[0].text
    assert [(session.session_id, session.parent_session_id) for session, _ in fleet] == [
        (CHILD, PARENT)
    ]
    # The `subagent` call records the session it started, so the child nests
    # under that call and its result names the same call.
    spawning = next(
        entry.tool.tool_use_id
        for entry in _entries(adapter, PARENT)
        if entry.tool is not None and entry.tool.name == "subagent"
    )
    assert fleet[0][0].spawn_tool_use_id == spawning
    (notice,) = [m for m in adapter.read_messages(CWD, PARENT) if m.role == "notification"]
    assert notice.tool_use_id == spawning
    assert fleet[0][1].state is AgentActivityState.WAITING
    assert adapter.subagent_turns(CWD, PARENT, CHILD)
    assert adapter.subagent_turns(CWD, PARENT, TOOL) == ()
    # The child reported back, so nothing is still running under the parent.
    assert activity.active_subagents == 0


class _Spans:
    """Collects the span records a replay emits instead of exporting them."""

    def __init__(self) -> None:
        self.records: list[Any] = []

    def __call__(self, record: Any) -> None:
        self.records.append(record)

    def flush(self) -> bool:
        return True


def test_a_replayed_generation_has_the_width_opencode_measured(adapter: OpencodeAdapter) -> None:
    """OpenCode stamps each model call's start, first token and end; a trace keeps them.

    The end is when the model stopped streaming, never when the reply's tools
    finished. Read from real 2.4.3 rows.
    """
    replies = [m for m in adapter.read_messages(CWD, TOOL) if m.role == "assistant"]
    assert replies
    for reply in replies:
        assert reply.timestamp is not None and reply.first_token_at is not None
        assert reply.completed_at is not None
        assert reply.timestamp <= reply.first_token_at <= reply.completed_at

    spans = _Spans()
    TraceInstrumentor(TelemetryConfig(enabled=True), sink=spans).replay(CWD, TOOL, adapter)

    generations = [r for r in spans.records if r.kind == "generation"]
    assert len(generations) == len(replies)
    for span, reply in zip(generations, replies, strict=True):
        assert (span.start_time, span.end_time) == (reply.timestamp, reply.completed_at)
        assert span.end_time > span.start_time
        first_token = span.attributes["langfuse.observation.completion_start_time"]
        assert first_token == reply.first_token_at.isoformat()
    # The tool the first reply called ran after its model call ended.
    tool = next(r for r in spans.records if r.kind == "tool")
    assert tool.start_time >= generations[0].start_time


def test_a_session_is_named_at_an_owned_launch_and_renamed_through_the_api(
    adapter: OpencodeAdapter, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert adapter.title_decoration("parser validation", native=True) == [
        "--title",
        "parser validation",
    ]
    # The TUI has no flag that names the session it opens.
    assert adapter.title_decoration("parser validation") == []
    ran: list[tuple[str, ...]] = []
    monkeypatch.setattr(opencode, "_probe_opencode", lambda argv: ran.append(argv) or "")

    assert adapter.rename_session(TOOL, 'say "hi"', command="vault run -- opencode --auto")
    assert ran == [
        (
            "vault",
            "run",
            "--",
            "opencode",
            "api",
            "PATCH",
            f"/api/session/{TOOL}",
            "--data",
            '{"title": "say \\"hi\\""}',
        )
    ]
    # A call that fails is a missing label, reported as such.
    monkeypatch.setattr(opencode, "_probe_opencode", lambda argv: None)
    assert adapter.rename_session(TOOL, "x", command="opencode") is False
    assert adapter.rename_session(TOOL, "x", command="") is False


def test_a_session_is_located_in_the_database_and_its_write_ahead_log(
    adapter: OpencodeAdapter, tmp_path: Path
) -> None:
    """A live server writes to the log, and the database file moves only at a checkpoint.

    Whatever watches or fingerprints a session reads these paths. With the
    database alone a working session looked idle between checkpoints.
    """
    database = tmp_path / "data" / "opencode" / "opencode.db"
    assert adapter.locate_transcripts(CWD, TOOL) == [database]
    log = database.with_name("opencode.db-wal")
    log.write_bytes(b"")
    assert adapter.locate_transcripts(CWD, TOOL) == [database, log]
    assert adapter.locate_transcripts(CWD, "ses_unknown") == []


def test_a_session_is_read_whole_only_when_its_own_rows_change(
    adapter: OpencodeAdapter, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One database holds every session, so any session's write wakes every reader.

    Measured on a 12,000 message session: each wake-up cost 115 ms of parsing
    for a session that had not changed, several times a second.
    """
    reads: list[str] = []
    real = opencode.OpenCodeStore.messages
    monkeypatch.setattr(
        opencode.OpenCodeStore,
        "messages",
        classmethod(lambda cls, session_id: reads.append(session_id) or real(session_id)),
    )
    before = adapter.read_messages(CWD, TOOL)
    adapter.parse_activity(CWD, TOOL)
    adapter.latest_todo(CWD, TOOL)
    assert reads == [TOOL]

    # Another session's write leaves this one's rows, and its cached read, alone.
    with sqlite3.connect(tmp_path / "data" / "opencode" / "opencode.db") as conn:
        conn.execute(
            "UPDATE session_message SET time_updated = time_updated + 1 WHERE session_id = ?",
            (TOOL_ERROR,),
        )
    adapter.read_messages(CWD, TOOL)
    assert reads == [TOOL]

    # Its own write is read at once.
    with sqlite3.connect(tmp_path / "data" / "opencode" / "opencode.db") as conn:
        conn.execute(
            "UPDATE session_part SET time_updated = time_updated + 1 WHERE session_id = ?", (TOOL,)
        )
    assert adapter.read_messages(CWD, TOOL) == before
    assert reads == [TOOL, TOOL]


def test_the_queue_is_what_opencode_s_inbox_still_holds(
    adapter: OpencodeAdapter, tmp_path: Path
) -> None:
    """OpenCode keeps an undelivered prompt in its inbox and removes it on delivery.

    The rows are shaped as 2.4.3 writes them: one steered message, one queued
    piece of Grove mail, and one of OpenCode's own synthetic notices.
    """
    assert adapter.reports_queue is True
    # The capture predates the table; an unreadable inbox is an empty queue.
    assert adapter.pending_queue(CWD, TOOL) == ()
    request = MailboxSendRequest(
        sender=MailboxAddress(workspace_id="a" * 32),
        recipient=MailboxAddress(workspace_id="b" * 32),
        subject="Pull request #7 changed",
        body="New comment from a reviewer.",
    )
    receipt = MailboxReceipt(
        message_id="mbx_" + "e" * 32,
        sender=request.sender,
        recipient=request.recipient,
        stage="delivered",
        created_at=datetime.now(UTC),
    )
    rows = [
        ("msg_a", "synthetic", {"text": "<fork-notice>copied</fork-notice>"}, "steer", 1, 900),
        ("msg_b", "user", {"text": "also add a test"}, "steer", 2, 1000),
        ("msg_c", "user", {"text": MailboxEnvelope.render(receipt, request)}, "queue", 3, 2000),
        ("msg_d", "user", {"text": "for another session"}, "steer", 4, 3000),
    ]
    with sqlite3.connect(tmp_path / "data" / "opencode" / "opencode.db") as conn:
        conn.execute(
            "CREATE TABLE session_inbox (id text PRIMARY KEY, session_id text NOT NULL, "
            "type text NOT NULL, payload text NOT NULL, delivery text NOT NULL, "
            "enqueued_seq integer NOT NULL, time_created integer NOT NULL)"
        )
        conn.executemany(
            "INSERT INTO session_inbox VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (i, TOOL_ERROR if i == "msg_d" else TOOL, kind, json.dumps(payload), how, seq, at)
                for i, kind, payload, how, seq, at in rows
            ],
        )

    queue = adapter.pending_queue(CWD, TOOL)

    assert [(item.position, item.text) for item in queue] == [
        (0, "also add a test"),
        (1, "Mail: Pull request #7 changed"),
    ]
    assert queue[0].sent_at == datetime.fromtimestamp(1, UTC)


def test_grove_s_own_reminders_and_mail_are_notices_not_human_turns() -> None:
    """Grove delivers both as user input, and nobody typed either.

    A reminder is fenced as a Grove instruction and mail as a mailbox
    envelope. Counted as human turns they inflate the turn count and render as
    raw markup; mail also has a sender and a subject a reader wants kept.
    """
    request = MailboxSendRequest(
        sender=MailboxAddress(workspace_id="a" * 32),
        recipient=MailboxAddress(workspace_id="b" * 32),
        subject="Ready for review",
        body="PR 42 is open.",
    )
    receipt = MailboxReceipt(
        message_id="mbx_" + "e" * 32,
        sender=request.sender,
        recipient=request.recipient,
        stage="delivered",
        created_at=datetime.now(UTC),
    )
    records: list[dict[str, Any]] = [
        {"id": "msg_1", "type": "user", "time": {"created": 1}, "text": "fix the build"},
        {
            "id": "msg_2",
            "type": "user",
            "time": {"created": 2},
            "text": GroveInstruction.reminder("report your phase"),
        },
        {
            "id": "msg_3",
            "type": "user",
            "time": {"created": 3},
            "text": MailboxEnvelope.render(receipt, request),
        },
    ]
    parser = opencode._OpenCodeParser(records)
    typed, reminder, mail = parser.messages()

    assert [m.role for m in (typed, reminder, mail)] == ["user", "notification", "notification"]
    assert parser.activity().human_turns == 1
    assert reminder.mailbox is None
    assert mail.mailbox is not None
    assert (mail.mailbox.kind, mail.mailbox.subject, mail.mailbox.body) == (
        "peer",
        "Ready for review",
        "PR 42 is open.",
    )
    (turn,) = parser.turns()
    assert [entry.text for entry in turn.entries if entry.mailbox] == ["PR 42 is open."]


def test_the_task_is_the_newest_thing_a_person_asked_never_grove_s_greeting() -> None:
    """Every owned session opens with Grove's greeting as a user message.

    Read as the first prompt, it was the task on every OpenCode fleet card and
    public ticket comment on 2026-12-01, where a Claude Code session showed the
    person's latest request.
    """
    records: list[dict[str, Any]] = [
        {"id": "msg_1", "type": "user", "time": {"created": 1}, "text": GroveInstruction.BOOT},
        {"id": "msg_2", "type": "user", "time": {"created": 2}, "text": "fix the build"},
        {"id": "msg_3", "type": "user", "time": {"created": 3}, "text": "now run the tests"},
        {
            "id": "msg_4",
            "type": "user",
            "time": {"created": 4},
            "text": GroveInstruction.reminder("report your phase"),
        },
    ]
    parser = opencode._OpenCodeParser(records)

    assert parser.activity().current_task == "now run the tests"
    assert parser.first_prompt() == "fix the build"
    assert opencode._OpenCodeParser(records[:1]).activity().current_task is None


def test_reasoning_is_its_own_kind_of_entry_never_a_reply() -> None:
    """What a model worked out on the way is not what it said to the person.

    Printed as replies on 2026-12-01, one session's 98 thoughts filled its
    transcript and cut 135 tool calls into 73 single-step groups.
    """
    records: list[dict[str, Any]] = [
        {"id": "msg_1", "type": "user", "time": {"created": 1}, "text": "fix it"},
        {
            "id": "msg_2",
            "type": "assistant",
            "time": {"created": 2},
            "content": [
                {"type": "reasoning", "text": "The gutter rule is stale."},
                {"type": "text", "text": "Fixed."},
            ],
        },
    ]
    (turn,) = opencode._OpenCodeParser(records).turns()

    assert [(entry.role, entry.text) for entry in turn.entries] == [
        ("reasoning", "The gutter rule is stale."),
        ("assistant", "Fixed."),
    ]


def test_a_tool_call_that_starts_running_moves_the_session_s_last_event() -> None:
    """A page re-reads a transcript when the session's last event moves.

    A call that goes from streaming to running rewrites its part and creates no
    message, so on 2026-12-01 a long shell command showed with no command until
    it finished. The store states the newest write, and that is the last event.
    """
    step: dict[str, Any] = {
        "id": "msg_2",
        "type": "assistant",
        "time": {"created": 2_000},
        "content": [
            {"type": "tool", "id": "call_1", "name": "shell", "state": {"status": "running"}}
        ],
    }
    records: list[dict[str, Any]] = [
        {"id": "msg_1", "type": "user", "time": {"created": 1_000}, "text": "run it"},
        step,
    ]
    before = opencode._OpenCodeParser(records).activity().last_event_at
    after = (
        opencode._OpenCodeParser([records[0], {**step, STORE_UPDATED_KEY: 9_000}])
        .activity()
        .last_event_at
    )

    assert before == datetime.fromtimestamp(2, tz=UTC)
    assert after == datetime.fromtimestamp(9, tz=UTC)


def test_a_parent_waiting_on_a_background_sub_agent_is_still_working() -> None:
    """OpenCode closes the parent's run with ``idle`` while its sub-agent works.

    Measured 2.4.3 with a child that ran for 25 seconds: the parent's tail was
    ``idle: succeeded`` the whole time, and a ``synthetic`` result opened a new
    run when the child finished. Reading that tail alone says the agent is
    waiting on a person, which is wrong for as long as a child has not reported.
    """
    spawned = {
        "id": "msg_2",
        "type": "assistant",
        "time": {"created": 2},
        "content": [
            {
                "type": "tool",
                "id": "call_1",
                "name": "subagent",
                "state": {
                    "status": "completed",
                    "input": {"prompt": "sleep"},
                    "content": [{"type": "text", "text": "working in the background"}],
                    "metadata": {"sessionID": "ses_child"},
                },
            }
        ],
    }
    records: list[dict[str, Any]] = [
        {"id": "msg_1", "type": "user", "time": {"created": 1}, "text": "delegate"},
        spawned,
        {"id": "msg_3", "type": "idle", "time": {"created": 3}, "outcome": "succeeded"},
    ]
    running = opencode._OpenCodeParser(records).activity()
    assert (running.state, running.active_subagents) == (AgentActivityState.WORKING, 1)

    reported = {
        "id": "msg_4",
        "type": "synthetic",
        "time": {"created": 4},
        "text": "result",
        "metadata": {"source": "subagent", "childID": "ses_child"},
    }
    closed = {"id": "msg_5", "type": "idle", "time": {"created": 5}, "outcome": "succeeded"}
    done = opencode._OpenCodeParser([*records, reported, closed]).activity()
    assert (done.state, done.active_subagents) == (AgentActivityState.WAITING, 0)


def test_a_settled_sub_agent_leaves_the_live_fleet_and_stays_readable(
    adapter: OpencodeAdapter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fleet is read on every activity tick, so it lists only children still changing."""
    monkeypatch.setattr(OpencodeAdapter, "SUBAGENT_SETTLED_AFTER_SECONDS", 300)

    assert adapter.fleet_activity(CWD, PARENT) == []
    assert adapter.subagent_turns(CWD, PARENT, CHILD)


def test_a_fork_is_not_a_sub_agent_of_its_source(adapter: OpencodeAdapter) -> None:
    """A fork records ``fork_session_id`` and no parent, so it stays a session of its own."""
    assert adapter.fleet_activity(CWD, INTERRUPTED) == []
    assert FORK in adapter.discover_sessions(CWD)


def test_session_controls_are_opencodes_own_catalog_for_the_directory(
    adapter: OpencodeAdapter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Commands, skills and MCP servers come from ``opencode api``, never a file scan.

    Plugins and MCP servers add commands no config file names, and project
    config changes all three lists, so the directory rides every read.
    """
    answers = {
        "command.list": {"data": [{"name": "review", "description": "review changes"}, {}]},
        "skill.list": {"data": [{"id": "gh-cli", "description": "GitHub CLI\n\n  patterns"}]},
        "mcp.list": {"data": [{"name": "grove", "status": {"status": "connected"}}]},
    }
    observed: list[tuple[str, ...]] = []

    def probe(argv: tuple[str, ...]) -> str | None:
        observed.append(argv)
        return json.dumps(answers[argv[2]])

    monkeypatch.setattr(opencode, "_probe_opencode", probe)
    controls = adapter.session_controls(CWD, TOOL)

    assert [(c.name, c.detail, c.scope) for c in controls.commands] == [
        ("review", "review changes", "dynamic")
    ]
    assert [(c.name, c.detail) for c in controls.skills] == [("gh-cli", "GitHub CLI patterns")]
    assert [c.name for c in controls.mcp_servers] == ["grove"]
    assert observed[0] == (
        "opencode",
        "api",
        "command.list",
        "--param",
        f"location[directory]={CWD}",
    )

    # No server, or an answer that is not a catalog, is an empty surface.
    monkeypatch.setattr(opencode, "_probe_opencode", lambda argv: None)
    assert adapter.session_controls(CWD, TOOL) == SessionControls.empty()


def test_empty_session_has_unknown_activity_and_no_messages(adapter: OpencodeAdapter) -> None:
    assert adapter.read_messages(CWD, EMPTY) == ()
    assert adapter.read_turns(CWD, EMPTY) == ()
    assert adapter.parse_activity(CWD, EMPTY).state is AgentActivityState.UNKNOWN
    assert adapter.latest_todo(CWD, EMPTY) is None
    # Metadata resolves without a parse; the parse products are `None` at this
    # scope, which is "not parsed here" and NOT "no activity".
    metadata = adapter.session_summary(CWD, EMPTY)
    assert metadata is not None and metadata.activity is None
    summary = adapter.session_summary(CWD, EMPTY, full=True)
    assert summary is not None and summary.activity is not None
    assert summary.activity.state is AgentActivityState.UNKNOWN


def test_grove_mints_the_session_id_and_one_flag_creates_or_continues_it(
    adapter: OpencodeAdapter,
) -> None:
    """``--session`` continues a session or creates it under that id, so both launches match."""
    minted = adapter.mint_session_id()

    assert minted is not None and minted.startswith("ses_") and minted != adapter.mint_session_id()
    assert adapter.launch_decoration(minted) == ["--session", minted]
    assert adapter.launch_decoration(minted, resume=True) == ["--session", minted]
    # OpenCode's fork route mints the copy's id itself, so a fork pins nothing.
    assert adapter.mint_session_id(fork=True) is None


def test_model_and_fork_ride_only_an_owned_launch(adapter: OpencodeAdapter) -> None:
    """OpenCode 2's TUI prints its help and exits on ``--model``, and has no fork flag.

    So a terminal launch carries neither, and an empty fork answer is what
    makes the engine refuse a terminal fork instead of launching a broken one.
    """
    assert adapter.model_decoration("litellm/haiku") == []
    assert adapter.fork_decoration(TOOL) == []
    assert adapter.model_decoration("litellm/haiku", native=True) == ["--model", "litellm/haiku"]
    assert adapter.fork_decoration(TOOL, native=True) == ["--fork", TOOL]
    assert adapter.prompt_decoration("fix the build") == ["--prompt", "fix the build"]


def test_available_models_reads_the_configured_binary_and_keeps_provider_ids(
    adapter: OpencodeAdapter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OpenCode prints its launch vocabulary, one exact provider/model id per line."""

    observed: list[tuple[str, ...]] = []

    def probe(argv: tuple[str, ...]) -> str | None:
        observed.append(argv)
        return "anthropic/claude-sonnet-5\ncustom/my-private-id[1m]\n"

    monkeypatch.setattr(opencode, "_probe_opencode", probe)

    assert adapter.available_models("/opt/custom-opencode --pure") == (
        "anthropic/claude-sonnet-5",
        "custom/my-private-id[1m]",
    )
    # The tool's LAUNCH flags are dropped: they configure an interactive
    # session and a subcommand is not one. `opencode --auto models` reads
    # `models` as the positional directory and fails outright.
    assert observed == [("/opt/custom-opencode", "models")]


def test_a_terminal_profiles_launch_flag_never_reaches_the_subcommand(
    adapter: OpencodeAdapter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`opencode --auto` is a terminal profile; `--auto models` is a broken probe.

    `--auto` is boolean, so it does not consume the word — but `opencode`
    takes a positional DIRECTORY, so `models` lands there instead. Measured:
    "Failed to change directory to /tmp/models", exit 0, no output, and an
    empty catalog that renders as a disabled picker. Reordering does not help
    either; the flag is not valid on the subcommand at all.
    """
    observed: list[tuple[str, ...]] = []

    def probe(argv: tuple[str, ...]) -> str | None:
        observed.append(argv)
        # A faithful double: the real CLI treats a trailing word as a path,
        # so anything after `models` means this is not a catalog read.
        return "litellm/gpt-6-astra\n" if argv[-1] == "models" else None

    monkeypatch.setattr(opencode, "_probe_opencode", probe)
    monkeypatch.setattr(opencode._OpenCodeClient, "for_reads", staticmethod(lambda: None))

    terminal = "ssm-cli run --project opencode --config default -- opencode --auto"
    assert adapter.available_models(terminal) == ("litellm/gpt-6-astra",)
    # The wrapper's own arguments survive; the tool's launch flag does not.
    assert observed == [
        (
            "ssm-cli",
            "run",
            "--project",
            "opencode",
            "--config",
            "default",
            "--",
            "opencode",
            "models",
        )
    ]


def test_the_model_probe_budget_allows_for_a_credential_fetch() -> None:
    """The probe timeout is sized for a WRAPPED command, not a bare binary.

    `opencode models` alone is near-instant, so 2.0s looked generous — and a
    gateway profile runs it through a credential injector that fetches secrets
    over the network first. Measured 5.03s on a real host, so the probe timed
    out and the catalog came back empty on exactly the profiles that need it.
    Nothing surfaced the timeout: an empty catalog renders as a disabled
    picker, which is what a provider with no models renders as too.

    Pinned as a floor rather than an exact value so the bound can be retuned,
    but not silently dropped back under a real credential fetch.
    """
    assert opencode._MODEL_PROBE_TIMEOUT_SECONDS >= 10.0


def test_available_models_probes_through_a_credential_wrapper(
    adapter: OpencodeAdapter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A wrapped command probes the WRAPPER, not its first token.

    A gateway profile execs the real binary after ``--``
    (``ssm-cli run … -- opencode``). Probing only the first shell token runs
    ``ssm-cli models`` — not a command — so discovery returned ``()`` and the
    model picker rendered DISABLED with nothing to choose, which is
    indistinguishable from a provider that enumerates nothing. Probing the
    whole command also inherits the very credentials the wrapper exists to
    supply, which a bare-binary probe could never have.
    """
    observed: list[tuple[str, ...]] = []

    def probe(argv: tuple[str, ...]) -> str | None:
        observed.append(argv)
        # Only the real binary answers; the wrapper's own name does not.
        return "litellm/gpt-6-astra\n" if argv[-2:] == ("opencode", "models") else None

    monkeypatch.setattr(opencode, "_probe_opencode", probe)
    monkeypatch.setattr(opencode._OpenCodeClient, "for_reads", staticmethod(lambda: None))

    wrapped = "ssm-cli run --project opencode --config default -- opencode"
    assert adapter.available_models(wrapped) == ("litellm/gpt-6-astra",)
    assert observed == [
        (
            "ssm-cli",
            "run",
            "--project",
            "opencode",
            "--config",
            "default",
            "--",
            "opencode",
            "models",
        )
    ]


def test_available_models_uses_the_named_server_only_when_the_cli_is_unavailable(
    adapter: OpencodeAdapter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The running server is a fallback, never a replacement for CLI discovery."""
    monkeypatch.setenv(opencode._OpenCodeClient.BASE_URL_ENV, "http://127.0.0.1:4100")
    monkeypatch.setattr(opencode, "_probe_opencode", lambda argv: None)
    monkeypatch.setattr(
        opencode._OpenCodeClient, "models", lambda self: ("edge/custom-id", "edge/extra[1m]")
    )

    assert adapter.available_models("opencode") == ("edge/custom-id", "edge/extra[1m]")


def test_a_named_server_is_read_first_and_the_database_answers_when_it_is_down(
    adapter: OpencodeAdapter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both sources return the API's message shape, so one parser serves either."""
    monkeypatch.setenv(opencode._OpenCodeClient.BASE_URL_ENV, "http://127.0.0.1:4100")
    live: list[dict[str, Any]] = [
        {"id": "msg_1", "type": "user", "time": {"created": 1}, "text": "from the server"},
        {"id": "msg_2", "type": "idle", "time": {"created": 2}, "outcome": "succeeded"},
    ]
    monkeypatch.setattr(opencode._OpenCodeClient, "messages", lambda self, session_id: live)
    assert adapter.read_turns(CWD, TOOL)[0].user_text == "from the server"

    monkeypatch.setattr(opencode._OpenCodeClient, "messages", lambda self, session_id: None)
    assert adapter.read_turns(CWD, TOOL)[0].user_text.startswith("Run the shell command")


def test_derived_projections_share_one_memo_hit_including_summary(
    adapter: OpencodeAdapter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Activity, todo, summary, task, final result and digest read SQLite once per signature."""
    opencode._MEMO.clear()
    calls: list[str] = []
    real_messages = opencode.OpenCodeStore.messages

    def counted(session_id: str) -> list[dict[str, Any]]:
        calls.append(session_id)
        return real_messages(session_id)

    monkeypatch.setattr(
        opencode.OpenCodeStore, "messages", classmethod(lambda cls, sid: counted(sid))
    )

    assert adapter.parse_activity(CWD, TODO).state is AgentActivityState.WAITING
    assert adapter.latest_todo(CWD, TODO) is not None
    assert adapter.latest_task(CWD, TODO) is not None
    assert adapter.final_result(CWD, TODO) is not None
    assert adapter.transcript_digest(CWD, TODO).entries
    summary = adapter.session_summary(CWD, TODO, full=True)
    assert summary is not None and summary.activity is not None
    assert calls == [TODO]
    assert adapter.session_signature(TODO) is not None


def test_read_turns_skips_full_memo_above_threshold_but_caches_tail(
    adapter: OpencodeAdapter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Large sessions skip uncacheable full-turn memos while still memoizing bounded tails."""
    opencode._MEMO.clear()
    monkeypatch.setattr(opencode, "_FULL_TRANSCRIPT_MEMO_MAX_MESSAGES", 0)
    calls: list[str] = []
    real_messages = opencode.OpenCodeStore.messages

    def counted(session_id: str) -> list[dict[str, Any]]:
        calls.append(session_id)
        return real_messages(session_id)

    monkeypatch.setattr(
        opencode.OpenCodeStore, "messages", classmethod(lambda cls, sid: counted(sid))
    )

    assert adapter.read_turns(CWD, TOOL)
    assert adapter.read_turns(CWD, TOOL)
    assert calls == [TOOL, TOOL]

    calls.clear()
    assert adapter.read_turns(CWD, TOOL, last=1)
    assert adapter.read_turns(CWD, TOOL, last=1)
    assert calls == [TOOL]
