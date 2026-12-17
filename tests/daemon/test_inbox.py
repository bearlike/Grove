"""Daemon inbox routes: agent mail, read/unread state, compose, answers, isolation, SSE."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from grove.core.auth import SessionStore
from grove.core.config import GroveConfig
from grove.core.contracts.activity import DashboardEvent
from grove.core.contracts.mailboxes import HumanMailboxAddress
from grove.core.mailbox_store import MailboxStore
from grove.core.store import JsonWorkspaceStore
from grove.core.workspace import WorkspaceState, WorkspaceStatus
from grove.daemon import build_app

_WS = "a" * 32
_ISSUER = "https://id.example.com"
_ALICE = HumanMailboxAddress.of(_ISSUER, "alice")
_BOB = HumanMailboxAddress.of(_ISSUER, "bob")


@dataclass
class _Harness:
    app: FastAPI
    client: TestClient
    alice_headers: dict[str, str]
    bob_headers: dict[str, str]
    local_headers: dict[str, str]
    sent: list[tuple[str, str, str, tuple[str, ...]]] = field(default_factory=list)
    events: list[DashboardEvent] = field(default_factory=list)


def _state(repo_root: Path) -> WorkspaceState:
    now = datetime.now(tz=UTC)
    return WorkspaceState(
        id=_WS,
        title="release-worker",
        repo_root=str(repo_root),
        branch="main",
        base_branch="main",
        worktree_path=str(repo_root / ".grove" / "worktrees" / _WS),
        tmux_session=f"grove-{_WS}",
        agent_name="ordinary",
        status=WorkspaceStatus.RUNNING,
        created_at=now,
        updated_at=now,
        agent_kind="claude_code",
        native=False,
    )


@pytest.fixture
def inbox_harness(tmp_path: Path, tmp_state_dir: Path, monkeypatch: pytest.MonkeyPatch) -> _Harness:
    del tmp_state_dir
    repo = tmp_path / "repo"
    cfg_file = repo / ".grove" / "config.json"
    cfg_file.parent.mkdir(parents=True)
    cfg_file.write_text(
        json.dumps({"agents": [{"name": "ordinary", "command": "claude", "kind": "claude_code"}]})
    )
    ws_store = JsonWorkspaceStore(path=tmp_path / "state.json")
    ws_store.save(_state(repo))
    auth_store = SessionStore(path=tmp_path / "auth.json")
    alice_token = auth_store.mint_human(
        "alice-web", subject="alice", issuer=_ISSUER, email="alice@example.com"
    )
    bob_token = auth_store.mint_human(
        "bob-web", subject="bob", issuer=_ISSUER, email="bob@example.com"
    )
    local_token = auth_store.mint_local("agent-cli")
    cfg = GroveConfig.model_validate(
        {
            "auth": {"enabled": True},
            "reaper": {"enabled": False},
            "container": {"enabled": False},
            "agents": [{"name": "ordinary", "command": "claude", "kind": "claude_code"}],
        }
    )
    app = build_app(
        cfg=cfg,
        store=ws_store,
        auth_store=auth_store,
        mailbox_store=MailboxStore(path=tmp_path / "mailbox.sqlite3"),
    )
    sent: list[tuple[str, str, str, tuple[str, ...]]] = []
    events: list[DashboardEvent] = []
    with TestClient(app) as client:
        manager = app.state.registry.get(repo)
        monkeypatch.setattr(manager, "can_receive", lambda _state: True)

        def _fake_send(
            workspace_id: str,
            text: str,
            *,
            agent: str = "",
            attachments: tuple[str, ...] = (),
            revive: bool = True,
        ) -> None:
            del revive
            sent.append((workspace_id, text, agent, tuple(attachments)))

        monkeypatch.setattr(manager, "send_message", _fake_send)
        monkeypatch.setattr(app.state.sse_hub, "publish", events.append)
        yield _Harness(
            app=app,
            client=client,
            alice_headers={"authorization": f"Bearer {alice_token}"},
            bob_headers={"authorization": f"Bearer {bob_token}"},
            local_headers={"authorization": f"Bearer {local_token}"},
            sent=sent,
            events=events,
        )


def _agent_letter(
    recipient: HumanMailboxAddress = _ALICE,
    *,
    subject: str = "Choose rollout",
    body: str = "Canary stayed below 200 ms.",
    inbox: dict[str, object] | None = None,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "sender": {"workspace_id": _WS, "agent": ""},
        "recipient": {"user_id": recipient.user_id},
        "subject": subject,
        "body": body,
    }
    if inbox is not None:
        payload["inbox"] = inbox
    return payload


def test_agent_mail_lists_in_inbox_marks_read_and_publishes_mailbox_changed(
    inbox_harness: _Harness,
) -> None:
    """Incoming mail shows unread in inbox, PATCH read clears it, and SSE fires with user_id."""
    h = inbox_harness
    sent = h.client.post("/mailboxes/messages", json=_agent_letter(), headers=h.local_headers)
    assert sent.status_code == 200, sent.text
    receipt = sent.json()
    assert receipt["stage"] == "delivered"
    thread_id = receipt["message_id"]

    assert any(
        e.kind == "mailbox_changed" and e.detail == {"user_id": _ALICE.user_id} for e in h.events
    )

    listed = h.client.get("/mailboxes/inbox", headers=h.alice_headers).json()
    assert listed["unread"] == 1
    assert [c["thread_id"] for c in listed["conversations"]] == [thread_id]

    # Opening the thread does not mark it read.
    opened = h.client.get(f"/mailboxes/inbox/{thread_id}", headers=h.alice_headers)
    assert opened.status_code == 200
    assert opened.json()["conversation"]["unread"] == 1

    # Another signed-in person cannot see Alice's thread.
    foreign = h.client.get(f"/mailboxes/inbox/{thread_id}", headers=h.bob_headers)
    assert foreign.status_code == 404
    assert foreign.json()["detail"]["error"] == "conversation_not_found"

    # PATCH read clears unread and emits mailbox_changed.
    h.events.clear()
    patched = h.client.patch(
        "/mailboxes/inbox",
        json={"thread_ids": [thread_id], "read": True, "read_through": thread_id},
        headers=h.alice_headers,
    )
    assert patched.status_code == 200
    assert patched.json() == {"unread": 0}
    assert any(
        e.kind == "mailbox_changed" and e.detail == {"user_id": _ALICE.user_id} for e in h.events
    )


def test_compose_delivers_to_workspace_and_lists_under_sent(inbox_harness: _Harness) -> None:
    """Composing sends through the workspace manager and records the thread under sent."""
    h = inbox_harness
    composed = h.client.post(
        "/mailboxes/inbox/messages",
        json={
            "recipient": {"workspace_id": _WS, "agent": ""},
            "subject": "Check retry budget",
            "body": "Please inspect the 5xx window.",
        },
        headers=h.alice_headers,
    )
    assert composed.status_code == 200, composed.text
    receipt = composed.json()
    assert receipt["stage"] == "delivered"
    assert len(h.sent) == 1
    assert h.sent[0][0] == _WS
    assert "Please inspect the 5xx window." in h.sent[0][1]

    sent_list = h.client.get("/mailboxes/inbox", params={"view": "sent"}, headers=h.alice_headers)
    assert sent_list.status_code == 200
    assert [c["thread_id"] for c in sent_list.json()["conversations"]] == [receipt["message_id"]]
    assert any(
        e.kind == "mailbox_changed" and e.detail == {"user_id": _ALICE.user_id} for e in h.events
    )


def test_question_answers_validate_accept_once_and_reject_stale_second_submission(
    inbox_harness: _Harness,
) -> None:
    """Invalid answers are 422; a valid answer delivers once and a second attempt is 409."""
    h = inbox_harness
    question_inbox = {
        "questions": [
            {
                "id": "rollout",
                "kind": "single_select",
                "prompt": "How should we roll out v2.8?",
                "options": [{"label": "10% canary"}, {"label": "Full traffic"}],
            }
        ]
    }
    delivered = h.client.post(
        "/mailboxes/messages",
        json=_agent_letter(inbox=question_inbox),
        headers=h.local_headers,
    ).json()
    thread_id = delivered["message_id"]

    # List summary surfaces needs_answer without leaking raw question payloads,
    # and keeps needs_answer=True after a plain text follow-up.
    before = h.client.get("/mailboxes/inbox", headers=h.alice_headers).json()["conversations"][0]
    assert before["needs_answer"] is True
    assert before["file_previews"] == []
    assert "questions" not in before
    assert "inbox" not in before

    plain_reply = h.client.post(
        f"/mailboxes/inbox/{thread_id}/reply",
        json={"body": "Checking metrics first."},
        headers=h.alice_headers,
    )
    assert plain_reply.status_code == 200
    after_plain = h.client.get("/mailboxes/inbox", headers=h.alice_headers).json()["conversations"][
        0
    ]
    assert after_plain["needs_answer"] is True
    h.sent.clear()

    # Out-of-range option index -> 422 answer_invalid naming the question.
    bad = h.client.post(
        f"/mailboxes/inbox/{thread_id}/reply",
        json={"question_id": thread_id, "answers": [{"selected_indexes": [5]}]},
        headers=h.alice_headers,
    )
    assert bad.status_code == 422
    assert bad.json()["detail"]["error"] == "answer_invalid"
    assert "rollout" in bad.json()["detail"]["message"]
    assert h.sent == []

    # Multiple indexes on single_select -> 422 answer_invalid.
    too_many = h.client.post(
        f"/mailboxes/inbox/{thread_id}/reply",
        json={"question_id": thread_id, "answers": [{"selected_indexes": [0, 1]}]},
        headers=h.alice_headers,
    )
    assert too_many.status_code == 422
    assert too_many.json()["detail"]["error"] == "answer_invalid"

    # First valid answer delivers readable text + structured answers.
    answered = h.client.post(
        f"/mailboxes/inbox/{thread_id}/reply",
        json={
            "question_id": thread_id,
            "answers": [{"selected_indexes": [0], "text": "Watch p99."}],
        },
        headers=h.alice_headers,
    )
    assert answered.status_code == 200, answered.text
    assert answered.json()["stage"] == "delivered"
    assert len(h.sent) == 1
    envelope = json.loads(h.sent[0][1].splitlines()[1])
    assert "10% canary" in envelope["body"]
    assert "Watch p99." in envelope["body"]
    assert envelope["inbox"]["answers"] == [{"selected_indexes": [0], "text": "Watch p99."}]

    after_answer = h.client.get("/mailboxes/inbox", headers=h.alice_headers).json()[
        "conversations"
    ][0]
    assert after_answer["needs_answer"] is False

    # Second submission to the already-answered question -> 409 question_stale.
    second = h.client.post(
        f"/mailboxes/inbox/{thread_id}/reply",
        json={"question_id": thread_id, "answers": [{"selected_indexes": [1]}]},
        headers=h.alice_headers,
    )
    assert second.status_code == 409
    assert second.json()["detail"]["error"] == "question_stale"
    assert len(h.sent) == 1


def test_direct_human_sender_is_403_and_unregistered_artifact_is_rejected(
    inbox_harness: _Harness,
) -> None:
    """POST /mailboxes/messages refuses a direct human sender and unknown artifacts."""
    h = inbox_harness
    forged = h.client.post(
        "/mailboxes/messages",
        json={
            "sender": {"user_id": _ALICE.user_id},
            "recipient": {"workspace_id": _WS, "agent": ""},
            "subject": "Spoofed",
            "body": "Not from inbox route.",
        },
        headers=h.alice_headers,
    )
    assert forged.status_code == 403
    assert forged.json()["detail"]["error"] == "sender_not_allowed"

    bad_artifact = h.client.post(
        "/mailboxes/messages",
        json=_agent_letter(inbox={"artifacts": ["deadbeef1234"]}),
        headers=h.local_headers,
    )
    assert bad_artifact.status_code == 200
    receipt = bad_artifact.json()
    assert receipt["stage"] == "rejected"
    assert receipt["reason"] == "invalid_reference"
    assert "deadbeef1234" in (receipt["detail"] or "")
    # Nothing stored in Alice's inbox.
    listed = h.client.get("/mailboxes/inbox", headers=h.alice_headers).json()
    assert listed["conversations"] == []
