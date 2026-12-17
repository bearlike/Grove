"""Tests for ``grove.core.mailbox_store.MailboxStore``."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from grove.core.contracts.inbox import InboxConversationView, InboxModifyRequest
from grove.core.contracts.mailboxes import (
    HumanMailboxAddress,
    InboxPayload,
    InboxQuestion,
    MailboxAddress,
    MailboxFile,
    MailboxSendRequest,
)
from grove.core.contracts.questions import AgentQuestionOptionView, QuestionAnswerItem
from grove.core.mailbox_store import MailboxStore, MailboxThreadInvalid

_T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
_ALICE = HumanMailboxAddress.of("", "local")
_BOB = HumanMailboxAddress.of("https://idp.example", "bob")
_WS1 = MailboxAddress(workspace_id="a" * 32)
_WS2 = MailboxAddress(workspace_id="b" * 32)
_WS1_SUB = MailboxAddress(workspace_id="a" * 32, agent="reviewer")


def _mid(n: int) -> str:
    """Return a valid deterministic ``mbx_`` message id."""
    return f"mbx_{n:032x}"


def _store(tmp_path: Path, now: datetime = _T0) -> MailboxStore:
    """Create a store backed by ``tmp_path`` with a fixed clock."""
    return MailboxStore(tmp_path / "mailbox.sqlite3", clock=lambda: now)


def _in_req(
    *,
    person: HumanMailboxAddress = _ALICE,
    workspace: MailboxAddress = _WS1,
    subject: str = "Build report",
    body: str = "All checks passed.",
    in_reply_to: str | None = None,
    inbox: InboxPayload | None = None,
) -> MailboxSendRequest:
    """Build an agent-to-person send request."""
    return MailboxSendRequest(
        sender=workspace,
        recipient=person,
        subject=subject,
        body=body,
        in_reply_to=in_reply_to,
        inbox=inbox,
    )


def _out_req(
    *,
    person: HumanMailboxAddress = _ALICE,
    workspace: MailboxAddress = _WS1,
    subject: str = "Build report",
    body: str = "Thanks, please ship it.",
    in_reply_to: str | None = None,
    inbox: InboxPayload | None = None,
) -> MailboxSendRequest:
    """Build a person-to-agent send request."""
    return MailboxSendRequest(
        sender=person,
        recipient=workspace,
        subject=subject,
        body=body,
        in_reply_to=in_reply_to,
        inbox=inbox,
    )


def test_incoming_root_creates_inbox_row_with_unread_one(tmp_path: Path) -> None:
    db_path = tmp_path / "mailbox.sqlite3"
    store = MailboxStore(db_path, clock=lambda: _T0)
    tid = store.add(_mid(1), _in_req(body="  Hello\n\tworld  "), workspace_title="Alpha", at=_T0)

    assert tid == _mid(1)
    assert store.unread(_ALICE.user_id) == 1
    assert (db_path.stat().st_mode & 0o777) == 0o600

    page = store.conversations(_ALICE.user_id, view="inbox")
    assert page.unread == 1
    assert page.next_cursor is None
    assert len(page.conversations) == 1
    conv = page.conversations[0]
    assert conv.thread_id == tid
    assert conv.workspace == _WS1
    assert conv.workspace_title == "Alpha"
    assert conv.unread == 1
    assert conv.incoming == 1
    assert conv.messages == 1
    assert conv.last_direction == "in"
    assert conv.last_is_reply is False
    assert conv.preview == "Hello world"

    # Empty inbox payload and empty files are stored as SQL NULL, not empty JSON.
    with sqlite3.connect(db_path) as conn:
        row = conn.execute("SELECT inbox, files FROM messages WHERE id = ?", (tid,)).fetchone()
    assert row == (None, None)


def test_outgoing_root_appears_in_sent_and_all_not_inbox(tmp_path: Path) -> None:
    store = _store(tmp_path)
    tid = store.add(_mid(1), _out_req(), workspace_title="Alpha", at=_T0)

    assert store.unread(_ALICE.user_id) == 0
    assert store.conversations(_ALICE.user_id, view="inbox").conversations == []

    sent = store.conversations(_ALICE.user_id, view="sent")
    all_page = store.conversations(_ALICE.user_id, view="all")
    assert [c.thread_id for c in sent.conversations] == [tid]
    assert [c.thread_id for c in all_page.conversations] == [tid]
    assert sent.conversations[0].unread == 0
    assert sent.conversations[0].last_direction == "out"
    assert sent.conversations[0].last_is_reply is False

    thread = store.thread(_ALICE.user_id, tid)
    assert thread is not None
    assert thread.messages[0].read_at == _T0


def test_reply_updates_preview_counters_last_is_reply_and_title(tmp_path: Path) -> None:
    store = _store(tmp_path)
    f1 = MailboxFile(id="111111111111", name="plan.md", source="artifact")
    f2 = MailboxFile(id="222222222222", name="shot.png", source="upload")

    tid = store.add(
        _mid(1),
        _in_req(inbox=InboxPayload(labels=["release"])),
        files=[f1],
        workspace_title="Alpha",
        at=_T0,
    )
    reply_body = "x" * 250
    t1 = _T0 + timedelta(minutes=1)
    reply_tid = store.add(
        _mid(2),
        _out_req(
            body=reply_body,
            in_reply_to=_mid(1),
            inbox=InboxPayload(labels=["ignored"]),
        ),
        files=[f2],
        workspace_title="Alpha Renamed",
        at=t1,
    )
    assert reply_tid == tid

    # Empty workspace_title on a subsequent reply preserves the stored title.
    t2 = _T0 + timedelta(minutes=2)
    store.add(
        _mid(3),
        _in_req(body="Line one\n\nLine   two", in_reply_to=_mid(2)),
        workspace_title="",
        at=t2,
    )

    conv = store.conversations(_ALICE.user_id, view="inbox").conversations[0]
    assert conv.messages == 3
    assert conv.incoming == 2
    assert conv.unread == 2
    assert conv.files == 2
    assert conv.labels == ["release"]
    assert conv.workspace_title == "Alpha Renamed"
    assert conv.last_direction == "in"
    assert conv.last_is_reply is False
    assert conv.preview == "Line one Line two"

    # Outgoing reply flips last_is_reply back to True and bounds preview to PREVIEW_CHARS.
    t3 = _T0 + timedelta(minutes=3)
    store.add(_mid(4), _out_req(body=reply_body, in_reply_to=_mid(3)), at=t3)
    conv2 = store.conversations(_ALICE.user_id, view="inbox").conversations[0]
    assert conv2.last_direction == "out"
    assert conv2.last_is_reply is True
    assert len(conv2.preview) == MailboxStore.PREVIEW_CHARS


def test_reply_rejects_missing_or_foreign_parent(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.add(_mid(1), _in_req(person=_ALICE, workspace=_WS1), at=_T0)

    with pytest.raises(MailboxThreadInvalid):
        store.add(_mid(2), _out_req(in_reply_to=_mid(99)), at=_T0)
    with pytest.raises(MailboxThreadInvalid):
        store.add(_mid(3), _out_req(person=_BOB, workspace=_WS1, in_reply_to=_mid(1)), at=_T0)
    with pytest.raises(MailboxThreadInvalid):
        store.add(_mid(4), _out_req(person=_ALICE, workspace=_WS2, in_reply_to=_mid(1)), at=_T0)
    with pytest.raises(MailboxThreadInvalid):
        store.add(_mid(5), _out_req(person=_ALICE, workspace=_WS1_SUB, in_reply_to=_mid(1)), at=_T0)

    thread = store.thread(_ALICE.user_id, _mid(1))
    assert thread is not None
    assert len(thread.messages) == 1


def test_duplicate_message_id_is_idempotent(tmp_path: Path) -> None:
    store = _store(tmp_path)
    file_item = MailboxFile(id="aaaaaaaaaaaa", name="diff.patch", source="artifact")
    req = _in_req()
    tid1 = store.add(_mid(1), req, files=[file_item], at=_T0)
    tid2 = store.add(_mid(1), req, files=[file_item], at=_T0 + timedelta(seconds=5))

    assert tid2 == tid1
    thread = store.thread(_ALICE.user_id, tid1)
    assert thread is not None
    assert thread.conversation.messages == 1
    assert thread.conversation.incoming == 1
    assert thread.conversation.unread == 1
    assert thread.conversation.files == 1
    assert len(thread.messages) == 1


def test_archive_hides_from_inbox_and_sent_and_incoming_unarchives(tmp_path: Path) -> None:
    store = _store(tmp_path)
    tid = store.add(_mid(1), _in_req(), at=_T0)
    store.add(_mid(2), _out_req(in_reply_to=_mid(1)), at=_T0 + timedelta(minutes=1))

    assert store.modify(_ALICE.user_id, InboxModifyRequest(thread_ids=[tid], archived=True)) == 0
    assert store.conversations(_ALICE.user_id, view="inbox").conversations == []
    assert store.conversations(_ALICE.user_id, view="sent").conversations == []
    all_rows = store.conversations(_ALICE.user_id, view="all").conversations
    assert len(all_rows) == 1
    assert all_rows[0].archived is True

    # Outgoing mail never unarchives.
    store.add(_mid(3), _out_req(in_reply_to=_mid(2)), at=_T0 + timedelta(minutes=2))
    assert store.conversations(_ALICE.user_id, view="inbox").conversations == []
    assert store.conversations(_ALICE.user_id, view="sent").conversations == []

    # Incoming mail clears archive and restores unread count.
    store.add(_mid(4), _in_req(in_reply_to=_mid(3)), at=_T0 + timedelta(minutes=3))
    inbox = store.conversations(_ALICE.user_id, view="inbox")
    assert inbox.unread == 1
    assert len(inbox.conversations) == 1
    assert inbox.conversations[0].archived is False


def test_read_through_leaves_later_arrival_unread(tmp_path: Path) -> None:
    t1 = _T0 + timedelta(minutes=1)
    t2 = _T0 + timedelta(minutes=2)
    store = _store(tmp_path, now=t2)
    tid = store.add(_mid(1), _in_req(body="First"), at=_T0)
    store.add(_mid(2), _in_req(body="Second", in_reply_to=_mid(1)), at=t1)
    other = store.add(_mid(3), _in_req(body="Other thread"), at=t1)

    # read_through from another thread marks nothing on tid.
    unread = store.modify(
        _ALICE.user_id,
        InboxModifyRequest(thread_ids=[tid], read=True, read_through=other),
    )
    assert unread == 2

    # read_through=_mid(1) marks only the first letter in tid.
    unread = store.modify(
        _ALICE.user_id,
        InboxModifyRequest(thread_ids=[tid], read=True, read_through=_mid(1)),
    )
    assert unread == 2
    thread = store.thread(_ALICE.user_id, tid)
    assert thread is not None
    assert thread.conversation.unread == 1
    assert thread.messages[0].read_at == t2
    assert thread.messages[1].read_at is None


def test_mark_unread_clears_only_newest_incoming_letter(tmp_path: Path) -> None:
    store = _store(tmp_path)
    t1 = _T0 + timedelta(minutes=1)
    t2 = _T0 + timedelta(minutes=2)
    tid = store.add(_mid(1), _in_req(body="First"), at=_T0)
    store.add(_mid(2), _in_req(body="Second", in_reply_to=_mid(1)), at=t1)
    store.add(_mid(3), _out_req(body="Reply", in_reply_to=_mid(2)), at=t2)
    sent_only = store.add(_mid(4), _out_req(body="Sent only"), at=_T0)

    assert store.modify(_ALICE.user_id, InboxModifyRequest(thread_ids=[tid], read=True)) == 0
    unread = store.modify(
        _ALICE.user_id,
        InboxModifyRequest(thread_ids=[tid, sent_only], read=False),
    )
    assert unread == 1

    thread = store.thread(_ALICE.user_id, tid)
    assert thread is not None
    assert thread.conversation.unread == 1
    assert thread.messages[0].read_at is not None
    assert thread.messages[1].read_at is None
    assert thread.messages[2].read_at == t2

    sent_thread = store.thread(_ALICE.user_id, sent_only)
    assert sent_thread is not None
    assert sent_thread.conversation.unread == 0
    assert sent_thread.messages[0].read_at == _T0


def test_pinned_sorts_first(tmp_path: Path) -> None:
    store = _store(tmp_path)
    older = store.add(_mid(1), _in_req(subject="Older"), at=_T0)
    newer = store.add(_mid(2), _in_req(subject="Newer"), at=_T0 + timedelta(hours=1))

    store.modify(_ALICE.user_id, InboxModifyRequest(thread_ids=[older], pinned=True))
    ids = [c.thread_id for c in store.conversations(_ALICE.user_id).conversations]
    assert ids == [older, newer]


def test_cursor_paging_and_invalid_cursor(tmp_path: Path) -> None:
    store = _store(tmp_path)
    # Mix pinned, unpinned and tied timestamps to exercise every keyset column.
    store.add(_mid(1), _in_req(subject="One"), at=_T0)
    store.add(_mid(2), _in_req(subject="Two"), at=_T0)
    store.add(_mid(3), _in_req(subject="Three"), at=_T0 + timedelta(minutes=1))
    store.add(_mid(4), _in_req(subject="Four"), at=_T0 + timedelta(minutes=2))
    store.add(_mid(5), _in_req(subject="Five"), at=_T0 + timedelta(minutes=3))
    store.modify(_ALICE.user_id, InboxModifyRequest(thread_ids=[_mid(1)], pinned=True))

    seen: list[str] = []
    cursor: str | None = None
    pages = 0
    while True:
        page = store.conversations(_ALICE.user_id, limit=2, cursor=cursor)
        assert page.unread == 5
        seen.extend(c.thread_id for c in page.conversations)
        pages += 1
        cursor = page.next_cursor
        if cursor is None:
            break

    assert pages == 3
    assert seen == [_mid(1), _mid(5), _mid(4), _mid(3), _mid(2)]

    for bad in ("", "not-base64!!!", "e30", "WzIsImEiLCJiIl0"):
        with pytest.raises(ValueError, match="cursor"):
            store.conversations(_ALICE.user_id, cursor=bad)


def test_filters_q_label_unread_files_and_workspace(tmp_path: Path) -> None:
    store = _store(tmp_path)
    f1 = MailboxFile(id="1234567890ab", name="report.md", source="artifact")
    t1 = store.add(
        _mid(1),
        _in_req(
            workspace=_WS1,
            subject="100% done_now",
            inbox=InboxPayload(labels=["needs_review", "ci"]),
        ),
        files=[f1],
        workspace_title="Payments API",
        at=_T0,
    )
    t2 = store.add(
        _mid(2),
        _in_req(
            workspace=_WS2,
            subject="100X done-now",
            inbox=InboxPayload(labels=["needs-review"]),
        ),
        workspace_title="Search UI",
        at=_T0 + timedelta(minutes=1),
    )
    store.modify(_ALICE.user_id, InboxModifyRequest(thread_ids=[t2], read=True))

    def ids(
        *,
        label: str | None = None,
        workspace_id: str | None = None,
        q: str | None = None,
        unread: bool = False,
        files: bool = False,
    ) -> list[str]:
        page = store.conversations(
            _ALICE.user_id,
            label=label,
            workspace_id=workspace_id,
            q=q,
            unread=unread,
            files=files,
        )
        return [c.thread_id for c in page.conversations]

    # LIKE wildcards in q and label are escaped literally.
    assert ids(q="100%") == [t1]
    assert ids(q="done_now") == [t1]
    assert ids(q="payments") == [t1]
    assert ids(q="b" * 8) == [t2]
    assert ids(label="needs_review") == [t1]
    assert ids(label="need") == []
    assert ids(unread=True) == [t1]
    assert ids(files=True) == [t1]
    assert ids(workspace_id=_WS2.workspace_id) == [t2]
    # Unread badge figure stays the Inbox total regardless of active filters.
    filtered = store.conversations(_ALICE.user_id, workspace_id=_WS2.workspace_id)
    assert filtered.unread == 1


def test_answered_by_set_only_by_earliest_outgoing_reply_with_answers(tmp_path: Path) -> None:
    store = _store(tmp_path)
    question = InboxQuestion(
        id="q1",
        kind="single_select",
        prompt="Deploy now?",
        options=[AgentQuestionOptionView(label="Yes"), AgentQuestionOptionView(label="No")],
    )
    answer = QuestionAnswerItem(selected_indexes=[0])

    tid = store.add(_mid(1), _in_req(inbox=InboxPayload(questions=[question])), at=_T0)
    # Outgoing text-only reply does not answer.
    store.add(_mid(2), _out_req(in_reply_to=_mid(1)), at=_T0 + timedelta(minutes=1))
    # Incoming reply carrying answers does not count as the person's answer.
    store.add(
        _mid(3),
        _in_req(in_reply_to=_mid(1), inbox=InboxPayload(answers=[answer])),
        at=_T0 + timedelta(minutes=2),
    )
    # First outgoing reply with answers wins.
    store.add(
        _mid(4),
        _out_req(in_reply_to=_mid(1), inbox=InboxPayload(answers=[answer])),
        at=_T0 + timedelta(minutes=3),
    )
    store.add(
        _mid(5),
        _out_req(in_reply_to=_mid(1), inbox=InboxPayload(answers=[answer])),
        at=_T0 + timedelta(minutes=4),
    )

    thread = store.thread(_ALICE.user_id, tid)
    assert thread is not None
    assert thread.messages[0].answered_by == _mid(4)
    assert all(msg.answered_by is None for msg in thread.messages[1:])


def test_other_person_cannot_read_or_modify_thread(tmp_path: Path) -> None:
    store = _store(tmp_path)
    tid = store.add(_mid(1), _in_req(person=_ALICE), at=_T0)

    assert store.thread(_BOB.user_id, tid) is None
    assert store.unread(_BOB.user_id) == 0

    bob_unread = store.modify(
        _BOB.user_id,
        InboxModifyRequest(
            thread_ids=[tid],
            read=True,
            pinned=True,
            archived=True,
            labels=["stolen"],
        ),
    )
    assert bob_unread == 0

    alice_thread = store.thread(_ALICE.user_id, tid)
    assert alice_thread is not None
    assert alice_thread.conversation.unread == 1
    assert alice_thread.conversation.pinned is False
    assert alice_thread.conversation.archived is False
    assert alice_thread.conversation.labels == []


def test_preview_is_plain_text_without_markdown_marks_or_fenced_blocks(tmp_path: Path) -> None:
    store = _store(tmp_path)
    body = "## Build is green\n\n- **Read** `main` and usr_ab12\n\n```mermaid\nflow\n```\nDone."
    store.add(_mid(1), _in_req(body=body), at=_T0)

    [row] = store.conversations(_ALICE.user_id).conversations
    assert row.preview == "Build is green Read main and usr_ab12 Done."
    assert row.file_previews == []
    assert row.needs_answer is False


def test_conversation_view_presentation_fields_stay_optional_in_json_schema() -> None:
    """Neither field emits JSON Schema ``default`` or ``required`` so TS keeps them optional."""
    schema = InboxConversationView.model_json_schema()
    required = set(schema.get("required", ()))
    props = schema["properties"]
    for name in ("file_previews", "needs_answer"):
        assert name not in required
        assert "default" not in props[name]


def test_file_previews_spans_thread_caps_at_two_and_deduplicates(tmp_path: Path) -> None:
    store = _store(tmp_path)
    f1 = MailboxFile(id="111111111111", name="plan.md", source="artifact")
    f2 = MailboxFile(id="222222222222", name="shot.png", source="upload")
    f3 = MailboxFile(id="333333333333", name="diff.patch", source="artifact")
    f4 = MailboxFile(
        id="444444444444",
        name="Dashboard",
        source="artifact",
        url="https://example.test/dash",
    )

    # Single letter with 3 files keeps first 2 in message order.
    t_single = store.add(_mid(1), _in_req(subject="Single"), files=[f1, f2, f3], at=_T0)

    # Multi-letter thread: files on older and newer letters, plain follow-up at tail,
    # and a duplicate file id re-attached on a newer letter.
    t_multi = store.add(
        _mid(2),
        _in_req(subject="Multi"),
        files=[f1, f2],
        at=_T0 + timedelta(minutes=1),
    )
    store.add(
        _mid(3),
        _out_req(in_reply_to=_mid(2)),
        files=[f4, f1],
        at=_T0 + timedelta(minutes=2),
    )
    store.add(_mid(4), _in_req(in_reply_to=_mid(3)), at=_T0 + timedelta(minutes=3))

    # Thread where latest letter repeats an earlier file: deduplication still pulls
    # the distinct file from the earlier letter.
    t_dedup = store.add(
        _mid(5),
        _in_req(subject="Dedup"),
        files=[f2, f3],
        at=_T0 + timedelta(minutes=4),
    )
    store.add(
        _mid(6),
        _in_req(in_reply_to=_mid(5)),
        files=[f2],
        at=_T0 + timedelta(minutes=5),
    )

    by_id = {c.thread_id: c for c in store.conversations(_ALICE.user_id).conversations}
    assert by_id[t_single].files == 3
    assert by_id[t_single].file_previews == [f1, f2]

    assert by_id[t_multi].files == 4
    assert by_id[t_multi].file_previews == [f4, f1]

    assert by_id[t_dedup].files == 3
    assert by_id[t_dedup].file_previews == [f2, f3]

    for tid in (t_single, t_multi, t_dedup):
        thread = store.thread(_ALICE.user_id, tid)
        assert thread is not None
        assert thread.conversation.file_previews == by_id[tid].file_previews


def test_needs_answer_matches_open_question_semantics_across_followups(tmp_path: Path) -> None:
    store = _store(tmp_path)
    question = InboxQuestion(
        id="q1",
        kind="single_select",
        prompt="Ship v2.8?",
        options=[AgentQuestionOptionView(label="Yes"), AgentQuestionOptionView(label="No")],
    )
    answer = QuestionAnswerItem(selected_indexes=[0])

    # Open question stays open after plain outgoing + incoming follow-ups and incoming answers.
    t_open = store.add(_mid(1), _in_req(inbox=InboxPayload(questions=[question])), at=_T0)
    store.add(_mid(2), _out_req(in_reply_to=_mid(1)), at=_T0 + timedelta(minutes=1))
    store.add(
        _mid(3),
        _in_req(in_reply_to=_mid(1), inbox=InboxPayload(answers=[answer])),
        at=_T0 + timedelta(minutes=2),
    )
    store.add(_mid(4), _in_req(in_reply_to=_mid(3)), at=_T0 + timedelta(minutes=3))

    # Answered question clears needs_answer even after later plain follow-ups.
    t_answered = store.add(
        _mid(10),
        _in_req(inbox=InboxPayload(questions=[question])),
        at=_T0 + timedelta(minutes=4),
    )
    store.add(
        _mid(11),
        _out_req(in_reply_to=_mid(10), inbox=InboxPayload(answers=[answer])),
        at=_T0 + timedelta(minutes=5),
    )
    store.add(_mid(12), _in_req(in_reply_to=_mid(11)), at=_T0 + timedelta(minutes=6))

    # Unanswered older question superseded by an answered newer question -> False.
    t_superseded = store.add(
        _mid(20),
        _in_req(inbox=InboxPayload(questions=[question])),
        at=_T0 + timedelta(minutes=7),
    )
    store.add(
        _mid(21),
        _in_req(in_reply_to=_mid(20), inbox=InboxPayload(questions=[question])),
        at=_T0 + timedelta(minutes=8),
    )
    store.add(
        _mid(22),
        _out_req(in_reply_to=_mid(21), inbox=InboxPayload(answers=[answer])),
        at=_T0 + timedelta(minutes=9),
    )

    # Answered first question followed by a new unanswered question + plain follow-up -> True.
    t_reopened = store.add(
        _mid(30),
        _in_req(inbox=InboxPayload(questions=[question])),
        at=_T0 + timedelta(minutes=10),
    )
    store.add(
        _mid(31),
        _out_req(in_reply_to=_mid(30), inbox=InboxPayload(answers=[answer])),
        at=_T0 + timedelta(minutes=11),
    )
    store.add(
        _mid(32),
        _in_req(in_reply_to=_mid(31), inbox=InboxPayload(questions=[question])),
        at=_T0 + timedelta(minutes=12),
    )
    store.add(_mid(33), _out_req(in_reply_to=_mid(32)), at=_T0 + timedelta(minutes=13))

    by_id = {c.thread_id: c for c in store.conversations(_ALICE.user_id).conversations}
    assert by_id[t_open].needs_answer is True
    assert by_id[t_answered].needs_answer is False
    assert by_id[t_superseded].needs_answer is False
    assert by_id[t_reopened].needs_answer is True

    for tid in (t_open, t_answered, t_superseded, t_reopened):
        thread = store.thread(_ALICE.user_id, tid)
        assert thread is not None
        assert thread.conversation.needs_answer is by_id[tid].needs_answer


def test_conversations_hydrates_page_in_one_indexed_message_query(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path)
    f1 = MailboxFile(id="111111111111", name="report.md", source="artifact")
    for idx in range(5):
        store.add(
            _mid(idx + 1),
            _in_req(subject=f"Thread {idx}"),
            files=[f1] if idx % 2 == 0 else (),
            at=_T0 + timedelta(minutes=idx),
        )

    traced_sql: list[str] = []
    real_connect = sqlite3.connect

    def _traced_connect(*args: object, **kwargs: object) -> sqlite3.Connection:
        conn = real_connect(*args, **kwargs)  # type: ignore[arg-type]
        conn.set_trace_callback(traced_sql.append)
        return conn

    monkeypatch.setattr(sqlite3, "connect", _traced_connect)
    page = store.conversations(_ALICE.user_id, limit=5)
    assert len(page.conversations) == 5

    msg_queries = [q for q in traced_sql if "FROM messages" in q]
    assert len(msg_queries) == 1
    assert "body" not in msg_queries[0]

    # Empty page runs zero message queries.
    traced_sql.clear()
    empty = store.conversations(_BOB.user_id)
    assert empty.conversations == []
    assert [q for q in traced_sql if "FROM messages" in q] == []

    # Verify SQLite serves the batched lookup from idx_messages_thread with no temp sort.
    with real_connect(tmp_path / "mailbox.sqlite3") as conn:
        plan = conn.execute(
            "EXPLAIN QUERY PLAN "
            "SELECT thread_id, id, in_reply_to, direction, inbox, files "
            "FROM messages "
            "WHERE thread_id IN (?, ?) AND (inbox IS NOT NULL OR files IS NOT NULL) "
            "ORDER BY thread_id DESC, created_at DESC, rowid DESC",
            (_mid(1), _mid(2)),
        ).fetchall()
    details = " ".join(str(row[-1]) for row in plan)
    assert "idx_messages_thread" in details
    assert "TEMP B-TREE" not in details
