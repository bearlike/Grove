"""`grove mailbox` — addressing, the sender default, and honest refusals."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from grove.core.contracts.fleet import MailboxBatchReceipt, MailboxBatchRequest
from grove.core.contracts.mailboxes import (
    HumanMailboxAddress,
    MailboxAddress,
    MailboxContact,
    MailboxDirectory,
    MailboxReceipt,
    MailboxSendRequest,
)
from grove.core.phase import PhaseFile
from grove.tui import cli_mailbox

WORKSPACE = "a" * 32
OTHER = "b" * 32
OWNER = "usr_" + "0" * 8 + "1" * 24
runner = CliRunner()


class _FakeClient:
    """Stands in at the HTTP boundary; records exactly what the CLI composed."""

    def __init__(self) -> None:
        self.sent: list[MailboxSendRequest] = []
        self.fetched_workspaces: list[str] = []
        self.owner_id: str | None = OWNER

    async def connect(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def get_workspace(self, ws_id: str) -> object:
        self.fetched_workspaces.append(ws_id)
        return SimpleNamespace(id=ws_id, owner_id=self.owner_id)

    async def list_mailbox_contacts(self) -> MailboxDirectory:
        return MailboxDirectory(
            body_limit_bytes=65536,
            contacts=[
                MailboxContact(
                    address=MailboxAddress(workspace_id=OTHER),
                    display_name="review the parser",
                    provider="codex",
                    runtime="host",
                    live=True,
                ),
                MailboxContact(
                    address=HumanMailboxAddress(user_id=OWNER),
                    display_name="Alex",
                    provider="human",
                    runtime="human",
                    live=True,
                ),
            ],
        )

    async def send_mailbox_message(self, request: MailboxSendRequest) -> MailboxReceipt:
        self.sent.append(request)
        return MailboxReceipt(
            message_id="mbx_" + "c" * 32,
            sender=request.sender,
            recipient=request.recipient,
            stage="delivered",
            created_at=datetime.now(UTC),
        )


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> _FakeClient:
    fake = _FakeClient()
    monkeypatch.setattr(cli_mailbox, "mailbox_client", lambda: fake)
    return fake


def test_contacts_needs_no_credential_and_prints_the_directory(client: _FakeClient) -> None:
    result = runner.invoke(cli_mailbox.mailbox_app, ["contacts"])

    assert result.exit_code == 0, result.output
    assert OTHER in result.output
    assert OWNER in result.output
    assert '"runtime": "human"' in result.output
    assert '"live": true' in result.output


def test_send_to_owner_resolves_owner_id_without_sending_shorthand(
    client: _FakeClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`--to owner` reads the sending workspace's `owner_id`; `owner` never goes on the wire."""
    monkeypatch.setenv(PhaseFile.PATH_ENV, str(tmp_path / PhaseFile.RELDIR / f"{WORKSPACE}.json"))

    inbox_json = (
        '{"questions":[{"id":"rollout","kind":"single_select","prompt":"Roll out?",'
        '"options":[{"label":"10%"},{"label":"100%"}]}],'
        '"artifacts":["a1b2c3d4e5f6"],"labels":["release"]}'
    )
    result = runner.invoke(
        cli_mailbox.mailbox_app,
        [
            "send",
            "--to",
            "owner",
            "--subject",
            "Rollout choice",
            "--body",
            "Canary stayed under 200 ms.",
            "--inbox",
            inbox_json,
        ],
    )

    assert result.exit_code == 0, result.output
    assert client.fetched_workspaces == [WORKSPACE]
    sent = client.sent[0]
    assert sent.recipient == HumanMailboxAddress(user_id=OWNER)
    assert sent.inbox is not None
    assert sent.inbox.artifacts == ["a1b2c3d4e5f6"]
    assert sent.inbox.labels == ["release"]
    assert sent.inbox.questions[0].id == "rollout"


def test_send_to_user_id_accepts_inbox_file_and_skips_workspace_lookup(
    client: _FakeClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(PhaseFile.PATH_ENV, str(tmp_path / PhaseFile.RELDIR / f"{WORKSPACE}.json"))
    inbox_file = tmp_path / "inbox.json"
    inbox_file.write_text('{"artifacts":["a1b2c3d4e5f6"],"labels":["report"]}', encoding="utf-8")

    result = runner.invoke(
        cli_mailbox.mailbox_app,
        [
            "send",
            "--to",
            OWNER,
            "--subject",
            "Report",
            "--body",
            "Attached.",
            "--inbox",
            f"@{inbox_file}",
        ],
    )

    assert result.exit_code == 0, result.output
    assert client.fetched_workspaces == []
    assert client.sent[0].recipient == HumanMailboxAddress(user_id=OWNER)
    assert client.sent[0].inbox is not None
    assert client.sent[0].inbox.artifacts == ["a1b2c3d4e5f6"]


def test_send_reads_inbox_from_stdin_when_body_is_inline(
    client: _FakeClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(PhaseFile.PATH_ENV, str(tmp_path / PhaseFile.RELDIR / f"{WORKSPACE}.json"))

    result = runner.invoke(
        cli_mailbox.mailbox_app,
        ["send", "--to", OWNER, "--subject", "Hi", "--body", "See note.", "--inbox", "-"],
        input='{"labels":["note"]}',
    )

    assert result.exit_code == 0, result.output
    assert client.sent[0].inbox is not None
    assert client.sent[0].inbox.labels == ["note"]


def test_send_rejects_invalid_inbox_payload_with_bad_parameter(
    client: _FakeClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(PhaseFile.PATH_ENV, str(tmp_path / PhaseFile.RELDIR / f"{WORKSPACE}.json"))

    bad_inbox = (
        '{"questions":[{"id":"q1","kind":"free_text","prompt":"Why?","options":[{"label":"A"}]}]}'
    )
    result = runner.invoke(
        cli_mailbox.mailbox_app,
        [
            "send",
            "--to",
            OWNER,
            "--subject",
            "Bad",
            "--body",
            "Text.",
            "--inbox",
            bad_inbox,
        ],
    )

    assert result.exit_code == 2
    assert "free_text" in result.output
    assert client.sent == []


def test_send_rejects_body_file_and_inbox_both_on_stdin(
    client: _FakeClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(PhaseFile.PATH_ENV, str(tmp_path / PhaseFile.RELDIR / f"{WORKSPACE}.json"))

    result = runner.invoke(
        cli_mailbox.mailbox_app,
        ["send", "--to", OWNER, "--subject", "Hi", "--body-file", "-", "--inbox", "-"],
        input="{}",
    )

    assert result.exit_code == 2
    assert "stdin" in result.output
    assert client.sent == []


@pytest.mark.parametrize("target", ["owner", OWNER])
def test_send_refuses_to_agent_when_addressing_a_person(
    client: _FakeClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, target: str
) -> None:
    monkeypatch.setenv(PhaseFile.PATH_ENV, str(tmp_path / PhaseFile.RELDIR / f"{WORKSPACE}.json"))

    result = runner.invoke(
        cli_mailbox.mailbox_app,
        [
            "send",
            "--to",
            target,
            "--to-agent",
            "reviewer",
            "--subject",
            "Hi",
            "--body",
            "Body.",
        ],
    )

    assert result.exit_code == 2
    assert "--to-agent" in result.output
    assert client.sent == []


def test_send_defaults_the_sender_to_this_workspace(
    client: _FakeClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The one variable Grove already gives every agent, in its own namespace."""
    monkeypatch.setenv(PhaseFile.PATH_ENV, str(tmp_path / PhaseFile.RELDIR / f"{WORKSPACE}.json"))

    result = runner.invoke(
        cli_mailbox.mailbox_app,
        ["send", "--to", OTHER, "--subject", "Ready", "--body", "PR is open."],
    )

    assert result.exit_code == 0, result.output
    assert client.sent[0].sender.workspace_id == WORKSPACE
    assert client.sent[0].recipient.workspace_id == OTHER


def test_an_explicit_sender_always_wins(
    client: _FakeClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The default is a convenience; the address is never proven, so it is free."""
    monkeypatch.setenv(PhaseFile.PATH_ENV, str(tmp_path / PhaseFile.RELDIR / f"{WORKSPACE}.json"))

    result = runner.invoke(
        cli_mailbox.mailbox_app,
        ["send", "--from", OTHER, "--to", WORKSPACE, "--subject", "Re", "--body", "ack"],
    )

    assert result.exit_code == 0, result.output
    assert client.sent[0].sender.workspace_id == OTHER


def test_send_without_a_resolvable_sender_refuses_and_names_the_flag(
    client: _FakeClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Refusing beats guessing: a cwd cannot say which agent is asking."""
    monkeypatch.delenv(PhaseFile.PATH_ENV, raising=False)

    result = runner.invoke(
        cli_mailbox.mailbox_app,
        ["send", "--to", OTHER, "--subject", "Ready", "--body", "PR is open."],
    )

    assert result.exit_code != 0
    assert "--from" in result.output
    assert client.sent == []


def test_agent_slots_reach_the_request(
    client: _FakeClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(PhaseFile.PATH_ENV, str(tmp_path / PhaseFile.RELDIR / f"{WORKSPACE}.json"))

    result = runner.invoke(
        cli_mailbox.mailbox_app,
        [
            "send",
            "--to",
            OTHER,
            "--to-agent",
            "reviewer",
            "--subject",
            "Ready",
            "--body",
            "PR is open.",
        ],
    )

    assert result.exit_code == 0, result.output
    assert client.sent[0].recipient.agent == "reviewer"


def test_body_and_body_file_are_mutually_exclusive(
    client: _FakeClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(PhaseFile.PATH_ENV, str(tmp_path / PhaseFile.RELDIR / f"{WORKSPACE}.json"))

    result = runner.invoke(
        cli_mailbox.mailbox_app,
        ["send", "--to", OTHER, "--subject", "Ready", "--body", "a", "--body-file", "-"],
    )

    assert result.exit_code != 0
    assert client.sent == []


def _batch_client(monkeypatch: pytest.MonkeyPatch) -> list[MailboxBatchRequest]:
    sent: list[MailboxBatchRequest] = []

    class _BatchClient(_FakeClient):
        async def send_mailbox_batch(self, request: MailboxBatchRequest) -> MailboxBatchReceipt:
            sent.append(request)
            return MailboxBatchReceipt(
                request_id=request.request_id,
                receipts=[
                    MailboxReceipt(
                        message_id="mbx_" + "c" * 32,
                        sender=request.sender,
                        recipient=to,
                        stage="rejected" if to.workspace_id == THIRD else "delivered",
                        reason="not_live" if to.workspace_id == THIRD else None,
                        created_at=datetime.now(UTC),
                    )
                    for to in request.recipients
                ],
            )

    monkeypatch.setattr(cli_mailbox, "mailbox_client", _BatchClient)
    return sent


THIRD = "c" * 32


def test_batch_sends_one_frozen_request_and_prints_a_line_per_recipient(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent = _batch_client(monkeypatch)

    result = runner.invoke(
        cli_mailbox.mailbox_app,
        [
            *["batch", "--from", WORKSPACE, "--to", OTHER, "--to", THIRD, "--to", OTHER],
            *["--subject", "Sync", "--body", "Rebase on main.", "--request-id", "retry-key-1"],
        ],
    )

    assert result.exit_code == 0, result.output
    assert len(sent) == 1
    assert sent[0].request_id == "retry-key-1"
    assert [r.workspace_id for r in sent[0].recipients] == [OTHER, THIRD]  # duplicate collapsed
    assert result.output.splitlines() == [f"{OTHER}\tdelivered", f"{THIRD}\trejected (not_live)"]


def test_batch_mints_a_request_id_and_defaults_the_sender(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sent = _batch_client(monkeypatch)
    monkeypatch.setenv(PhaseFile.PATH_ENV, str(tmp_path / PhaseFile.RELDIR / f"{WORKSPACE}.json"))

    result = runner.invoke(
        cli_mailbox.mailbox_app,
        ["batch", "--to", OTHER, "--subject", "Sync", "--body", "Go."],
    )

    assert result.exit_code == 0, result.output
    assert sent[0].sender.workspace_id == WORKSPACE
    assert len(sent[0].request_id) >= 8


def test_batch_without_a_sender_refuses_before_calling_the_daemon(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent = _batch_client(monkeypatch)
    monkeypatch.delenv(PhaseFile.PATH_ENV, raising=False)

    result = runner.invoke(
        cli_mailbox.mailbox_app,
        ["batch", "--to", OTHER, "--subject", "Sync", "--body", "Go."],
    )

    assert result.exit_code != 0
    assert "--from" in result.output
    assert sent == []
