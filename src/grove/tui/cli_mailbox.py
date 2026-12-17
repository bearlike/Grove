"""`grove mailbox` commands for listing contacts and writing to agents or people.

Delivery is the daemon's job (the recipient's transport or inbox lives there and
nowhere else), so these commands go over the client SDK's URL transport with the
same same-host bearer every other local Grove process mints. There is no
separate mailbox credential: on a loopback daemon serving one user, an agent
writing to a peer or to the workspace owner uses the daemon's ordinary session.

``--from`` defaults to this workspace, read from ``GROVE_PHASE_FILE``, the one
variable Grove already gives every agent in its own namespace. It is a
convenience, never a proof: the value is a claim the envelope prints as one, so
an agent that knows an address may always name it explicitly.

Worked example: ask the workspace owner a question::

    grove mailbox send --to owner --subject "Choose rollout" \\
      --body "Canary stayed under 200 ms. Full traffic hit 310 ms." \\
      --inbox '{"questions":[{"id":"rollout","kind":"single_select",
        "prompt":"How should we roll out v2.8?",
        "options":[{"label":"Start at 10%"},{"label":"Roll out to everyone"}]}],
        "labels":["release"]}'

Worked example: register an output as an artifact, then mail its id::

    grove artifacts attach reports/latency.html --title "Latency report"
    # Output lists the workspace's artifacts with their 12-hex ids, e.g. a1b2c3d4e5f6.
    grove mailbox send --to owner --subject "Latency report ready" \\
      --body "The full breakdown is attached." \\
      --inbox '{"artifacts":["a1b2c3d4e5f6"]}'
"""

from __future__ import annotations

import asyncio
import os
import sys
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Final

import typer
from pydantic import BaseModel, ValidationError

from grove.client import BackendConfig, GroveClient, GroveClientError
from grove.core.contracts.fleet import MailboxBatchReceipt, MailboxBatchRequest
from grove.core.contracts.mailboxes import (
    HumanMailboxAddress,
    InboxPayload,
    MailboxAddress,
    MailboxParty,
    MailboxSendRequest,
)
from grove.core.phase import PhaseFile

DEFAULT_DAEMON_URL: Final = "http://127.0.0.1:7421"
OWNER_SHORTHAND: Final = "owner"
USER_ID_PREFIX: Final = "usr_"

_BODY_FILE_OPTION = typer.Option(None, "--body-file", help="Read the body from a file, or '-'.")
_INBOX_OPTION = typer.Option(
    None,
    "--inbox",
    help=(
        "JSON object for mail to a person (questions, artifacts by id, labels). "
        "Pass '@path' to read a file or '-' to read stdin when --body-file is not '-'."
    ),
)
# Module-level for ruff B008: a list-typed option is not an exempted primitive.
_BATCH_TO_OPTION = typer.Option(
    ..., "--to", help="Recipient workspace id. Repeat for each recipient."
)
mailbox_app = typer.Typer(
    name="mailbox",
    help=(
        "Write to another Grove agent or to a person's Inbox. `contacts` lists who "
        "is reachable; `send` delivers one message. Learn: grove skills show "
        "working-in-grove. Back: grove --help."
    ),
)


def mailbox_client() -> GroveClient:
    """Build the local daemon client. No mailbox-specific credential exists.

    Returns:
        A configured ``GroveClient`` targeting the local daemon or socket.
    """
    return GroveClient(
        BackendConfig(
            label="mailbox",
            # A container agent carries its workspace credential; a host one mints.
            daemon_token=os.environ.get("GROVE_API_TOKEN") or None,
            daemon_url=os.environ.get("GROVE_MAILBOX_URL", DEFAULT_DAEMON_URL),
            daemon_socket=(
                Path(socket_path)
                if (socket_path := os.environ.get("GROVE_MAILBOX_SOCKET"))
                else None
            ),
        )
    )


def _body(body: str | None, body_file: Path | None) -> str:
    """Resolve the message body from ``--body`` or ``--body-file``.

    Args:
        body: Inline body text, or ``None``.
        body_file: Path to read UTF-8 text from, ``-`` for stdin, or ``None``.

    Returns:
        The resolved body text.

    Raises:
        typer.BadParameter: If both or neither are given.
    """
    if (body is None) == (body_file is None):
        raise typer.BadParameter("provide exactly one of --body or --body-file")
    if body_file is None:
        assert body is not None
        return body
    if str(body_file) == "-":
        return sys.stdin.read()
    return body_file.read_text(encoding="utf-8")


def _parse_inbox(raw: str | None, *, body_uses_stdin: bool) -> InboxPayload | None:
    """Parse ``--inbox`` from inline JSON, ``@path``, or ``-`` (stdin).

    Args:
        raw: The raw option value, or ``None`` when omitted.
        body_uses_stdin: True when ``--body-file -`` already consumes stdin.

    Returns:
        The validated ``InboxPayload``, or ``None`` when ``raw`` is ``None``.

    Raises:
        typer.BadParameter: If stdin is shared with ``--body-file``, the file
            cannot be read, or the payload fails validation.
    """
    if raw is None:
        return None
    if raw == "-":
        if body_uses_stdin:
            raise typer.BadParameter("--inbox - and --body-file - cannot both read from stdin")
        text = sys.stdin.read()
    elif raw.startswith("@"):
        path = Path(raw[1:])
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise typer.BadParameter(f"could not read --inbox file {path}: {exc}") from exc
    else:
        text = raw
    try:
        return InboxPayload.model_validate_json(text)
    except ValidationError as exc:
        raise typer.BadParameter(str(exc)) from exc


def _is_person_target(target: str) -> bool:
    """Return True when ``--to`` names the workspace owner or a ``usr_`` id.

    Args:
        target: Raw ``--to`` value.

    Returns:
        True for ``owner`` or a ``usr_`` prefix, False for a workspace id.
    """
    return target == OWNER_SHORTHAND or target.startswith(USER_ID_PREFIX)


def _party_label(party: MailboxParty | None) -> str:
    """Format a receipt party as its workspace id or user id.

    Args:
        party: The address from a receipt, or ``None`` when absent.

    Returns:
        The identifier string, or ``"?"`` when ``party`` is ``None``.
    """
    if isinstance(party, MailboxAddress):
        return party.workspace_id
    if isinstance(party, HumanMailboxAddress):
        return party.user_id
    return "?"


def _own_workspace_id() -> str:
    """Resolve this agent's own workspace id from ``GROVE_PHASE_FILE``.

    `PhaseFile.workspace_id_in` reads the filename and the one directory above
    it, which is what makes this correct for a containerized agent: the variable
    carries a path in the agent's namespace, so every leading component may be
    meaningless on this host while that tail is the part Grove composed. Never
    inferred from the cwd because several workspaces can share one worktree.

    Returns:
        The 32-hex workspace id.

    Raises:
        typer.BadParameter: If ``GROVE_PHASE_FILE`` is unset or unusable.
    """
    raw = os.environ.get(PhaseFile.PATH_ENV, "")
    own = PhaseFile.workspace_id_in(raw) if raw else None
    if own is None:
        raise typer.BadParameter(
            "could not tell which workspace is sending: pass --from <workspace-id> "
            f"(no usable {PhaseFile.PATH_ENV} in this environment)"
        )
    return own


def _call(operation: Callable[[GroveClient], Awaitable[BaseModel]]) -> BaseModel:
    """Run one SDK call against the local daemon.

    Args:
        operation: Async callable receiving a connected ``GroveClient``.

    Returns:
        The Pydantic model returned by ``operation``.
    """
    client = mailbox_client()

    async def execute() -> BaseModel:
        await client.connect()
        try:
            return await operation(client)
        finally:
            await client.close()

    return asyncio.run(execute())


@mailbox_app.command("contacts")
def contacts() -> None:
    """List every live agent and person that can be written to right now.

    People appear with ``runtime: "human"`` and an address of
    ``{"user_id": "usr_..."}``.
    """
    try:
        directory = _call(lambda client: client.list_mailbox_contacts())
    except GroveClientError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(directory.model_dump_json(indent=2))


@mailbox_app.command("send")
def send(
    *,
    to: str = typer.Option(
        ...,
        "--to",
        help="Recipient: 'owner', a 'usr_...' person id, or a workspace id.",
    ),
    subject: str = typer.Option(..., "--subject", help="What the message is about."),
    to_agent: str = typer.Option(
        "",
        "--to-agent",
        help="Recipient agent slot. Valid for workspace agents only, not people.",
    ),
    sender: str | None = typer.Option(
        None, "--from", help="Sender workspace id. Defaults to this workspace."
    ),
    from_agent: str = typer.Option("", "--from-agent", help="Sender agent slot."),
    body: str | None = typer.Option(
        None,
        "--body",
        help="Message body text. Renders as Markdown (including mermaid blocks) in the web Inbox.",
    ),
    body_file: Path | None = _BODY_FILE_OPTION,
    in_reply_to: str | None = typer.Option(
        None, "--in-reply-to", help="Message id this answers, to stay in the same conversation."
    ),
    inbox: str | None = _INBOX_OPTION,
) -> None:
    """Send one message to a Grove agent or to a person's Inbox.

    A reply is this same command with the ends swapped and ``--in-reply-to``.
    When mailing a person, ``--to owner`` resolves the sending workspace's
    ``owner_id`` before sending. To include a file or link, register it first
    with ``grove artifacts attach`` and pass its 12-hex id in
    ``--inbox '{"artifacts":["<id>"]}'``.

    Examples:
        grove mailbox send --to owner --subject "Choose rollout" \\
          --body "Canary stayed under 200 ms." \\
          --inbox '{"questions":[{"id":"rollout","kind":"single_select",
            "prompt":"How should we roll out?",
            "options":[{"label":"10% first"},{"label":"Everyone"}]}]}'

        grove artifacts attach reports/latency.html --title "Latency report"
        grove mailbox send --to owner --subject "Latency report" \\
          --body "See attached report." --inbox '{"artifacts":["a1b2c3d4e5f6"]}'
    """
    if to_agent and _is_person_target(to):
        raise typer.BadParameter("--to-agent cannot be used when addressing a person")
    body_uses_stdin = body_file is not None and str(body_file) == "-"
    inbox_payload = _parse_inbox(inbox, body_uses_stdin=body_uses_stdin)
    sender_id = sender or _own_workspace_id()

    try:
        body_text = _body(body, body_file)
        sender_address = MailboxAddress(workspace_id=sender_id, agent=from_agent)
        if to == OWNER_SHORTHAND:
            # Resolve owner_id on the same client session; 'owner' never crosses the wire.
            async def _resolve_and_send(client: GroveClient) -> BaseModel:
                workspace = await client.get_workspace(sender_address.workspace_id)
                if not workspace.owner_id:
                    raise ValueError(
                        f"workspace {sender_address.workspace_id} has no recorded owner_id"
                    )
                request = MailboxSendRequest(
                    sender=sender_address,
                    recipient=HumanMailboxAddress(user_id=workspace.owner_id),
                    subject=subject,
                    body=body_text,
                    in_reply_to=in_reply_to,
                    inbox=inbox_payload,
                )
                return await client.send_mailbox_message(request)

            receipt = _call(_resolve_and_send)
        else:
            recipient: MailboxParty = (
                HumanMailboxAddress(user_id=to)
                if to.startswith(USER_ID_PREFIX)
                else MailboxAddress(workspace_id=to, agent=to_agent)
            )
            request = MailboxSendRequest(
                sender=sender_address,
                recipient=recipient,
                subject=subject,
                body=body_text,
                in_reply_to=in_reply_to,
                inbox=inbox_payload,
            )
            receipt = _call(lambda client: client.send_mailbox_message(request))
    except (GroveClientError, OSError, ValidationError, ValueError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(receipt.model_dump_json(indent=2))


@mailbox_app.command("batch")
def batch(
    *,
    to: list[str] = _BATCH_TO_OPTION,
    subject: str = typer.Option(..., "--subject", help="What the message is about."),
    sender: str | None = typer.Option(
        None, "--from", help="Sender workspace id. Defaults to this workspace."
    ),
    body: str | None = typer.Option(None, "--body"),
    body_file: Path | None = _BODY_FILE_OPTION,
    request_id: str | None = typer.Option(
        None,
        "--request-id",
        help="Idempotency key. Reuse it with the same payload to retry safely; "
        "default is a fresh one per call.",
    ),
) -> None:
    """Send one message to several agents; prints one receipt line per recipient."""
    try:
        request = MailboxBatchRequest(
            request_id=request_id or uuid.uuid4().hex,
            sender=MailboxAddress(workspace_id=sender or _own_workspace_id()),
            recipients=[MailboxAddress(workspace_id=item) for item in to],
            subject=subject,
            body=_body(body, body_file),
        )
        result = _call(lambda client: client.send_mailbox_batch(request))
    except (GroveClientError, OSError, ValidationError, ValueError) as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    assert isinstance(result, MailboxBatchReceipt)
    if result.replayed:
        typer.echo(f"request {result.request_id} replayed (recorded receipts)")
    for receipt in result.receipts:
        reason = f" ({receipt.reason})" if receipt.reason else ""
        typer.echo(f"{_party_label(receipt.recipient)}\t{receipt.stage}{reason}")


__all__ = ["mailbox_app"]
