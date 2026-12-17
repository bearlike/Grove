"""The mail wire shapes: addressed, bounded, and honest about what it observed."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from grove.core.contracts.mailboxes import (
    HOST_REALM,
    HumanMailboxAddress,
    InboxPayload,
    MailboxAddress,
    MailboxContact,
    MailboxDirectory,
    MailboxReceipt,
    MailboxSendRequest,
)

WORKSPACE = "a" * 32
OTHER = "b" * 32


def _request(**overrides: object) -> MailboxSendRequest:
    payload: dict[str, object] = {
        "sender": MailboxAddress(workspace_id=WORKSPACE),
        "recipient": MailboxAddress(workspace_id=OTHER),
        "subject": "Ready for review",
        "body": "The PR is open.",
    }
    payload.update(overrides)
    return MailboxSendRequest.model_validate(payload)


def test_a_send_names_both_ends_and_needs_no_generation() -> None:
    """Knowing an address is enough — there is no token or fence to quote."""
    request = _request()

    assert request.sender.workspace_id == WORKSPACE
    assert request.recipient.workspace_id == OTHER
    assert request.in_reply_to is None
    assert "generation" not in MailboxSendRequest.model_fields


@pytest.mark.parametrize("field", ["subject", "body"])
def test_whitespace_only_text_is_refused(field: str) -> None:
    """An empty message wearing a costume is still an empty message."""
    with pytest.raises(ValidationError):
        _request(**{field: "   \n\t "})


def test_a_reply_correlates_but_does_not_route() -> None:
    """`in_reply_to` is for the reader; the addresses alone decide delivery."""
    original = _request()
    reply = _request(
        sender=original.recipient,
        recipient=original.sender,
        subject="Re: Ready for review",
        in_reply_to="mbx_" + "c" * 32,
    )

    assert reply.recipient == original.sender
    assert reply.in_reply_to is not None


def test_an_agent_slot_is_part_of_the_address() -> None:
    """A second agent in a container is addressable, not a special case."""
    address = MailboxAddress(workspace_id=WORKSPACE, agent="reviewer")

    assert address.agent == "reviewer"
    assert MailboxAddress(workspace_id=WORKSPACE).agent == ""


def test_a_contact_states_whether_it_can_be_written_to() -> None:
    directory = MailboxDirectory(
        body_limit_bytes=1024,
        contacts=[
            MailboxContact(
                address=MailboxAddress(workspace_id=WORKSPACE),
                display_name="review the parser",
                provider="codex",
                runtime="host",
                live=False,
            )
        ],
    )

    assert directory.contacts[0].live is False
    assert directory.protocol_version == 2


def test_a_receipt_cannot_claim_more_than_submission() -> None:
    """The vocabulary has no member meaning "the agent read it"."""
    receipt = MailboxReceipt(
        message_id="mbx_" + "d" * 32,
        sender=MailboxAddress(workspace_id=WORKSPACE),
        recipient=MailboxAddress(workspace_id=OTHER),
        stage="delivered",
        created_at=datetime.now(UTC),
    )

    assert receipt.stage == "delivered"
    # `model_copy` skips validation, so the refusal has to be asserted where
    # one actually runs — otherwise this guard passes with the literal absent.
    with pytest.raises(ValidationError):
        MailboxReceipt.model_validate({**receipt.model_dump(mode="json"), "stage": "read"})


def test_human_mailbox_address_is_stable_per_issuer_and_uses_host_realm_when_local() -> None:
    """Same (issuer, subject) gives the same id; different issuers stay apart."""
    first = HumanMailboxAddress.of("https://id.example.com", "alice")
    again = HumanMailboxAddress.of("https://id.example.com", "alice")
    other_issuer = HumanMailboxAddress.of("https://other.example.com", "alice")
    host_user = HumanMailboxAddress.of("", "local")

    assert first == again
    assert first != other_issuer
    assert first.realm != other_issuer.realm
    assert host_user.realm == HOST_REALM


def test_legacy_workspace_payload_still_parses() -> None:
    """A pre-inbox agent-to-agent payload needs no new fields."""
    parsed = MailboxSendRequest.model_validate(
        {
            "sender": {"workspace_id": WORKSPACE, "agent": ""},
            "recipient": {"workspace_id": OTHER, "agent": ""},
            "subject": "Status",
            "body": "Done.",
        }
    )

    assert isinstance(parsed.sender, MailboxAddress)
    assert isinstance(parsed.recipient, MailboxAddress)
    assert parsed.person is None
    assert parsed.inbox is None


def test_mail_between_two_people_and_inbox_on_agent_mail_are_refused() -> None:
    """Mail always has one agent end, and ``inbox`` is only for a person's mail."""
    alice = HumanMailboxAddress.of("https://id.example.com", "alice")
    bob = HumanMailboxAddress.of("https://id.example.com", "bob")

    with pytest.raises(ValidationError):
        _request(sender=alice, recipient=bob)

    with pytest.raises(ValidationError):
        _request(inbox=InboxPayload(labels=["release"]))


def test_artifacts_and_attachments_together_are_refused() -> None:
    """A letter carries agent artifacts or human attachments, never both."""
    with pytest.raises(ValidationError):
        InboxPayload(artifacts=["a1b2c3d4e5f6"], attachments=["0123456789ab"])
