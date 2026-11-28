"""Claude Code transcript introspection — the first :class:`AgentAdapter`.

One concern: turn Claude Code's session JSONL into the normalized
:class:`AgentActivity`. Decomposed into three atomic, private classes so each is
nameable in a sentence and testable on its own:

- :class:`_ClaudeHome` — *where* the transcripts live (config-dir resolution +
  the lossy cwd encoding + globbing). The only filesystem side effect.
- :class:`_Record` — *what one line is* (identity, classification, metrics for a
  single JSONL entry). All the "is this a real human turn?" subtlety lives here.
- :class:`_TranscriptParser` — *the aggregate* (one pass over de-duplicated,
  time-sorted records → activity + digest).

``ClaudeCodeAdapter`` is the thin public seam that wires filesystem → parser.

Grounding (verified against real on-host transcripts, Claude Code 2.1.x):
- Transcript path is ``<config>/projects/<encoded-cwd>/<session-uuid>.jsonl``;
  the encoding (every non-alphanumeric char → ``-``, per the Agent SDK sessions
  guide) is **lossy and non-reversible**, so we glob by the known UUID and
  never decode the folder name back to a cwd.
- A ``type:"user"`` line is usually **not** a human turn: ``tool_result`` blocks
  carry ``role:"user"`` too (one real session: 4683 user lines, 80 real turns).
  The real-turn filter is the whole game — see :meth:`_Record.is_human_turn`.
- Assistant ``stop_reason`` is ``"tool_use"`` while working, ``"end_turn"`` when
  the turn completes — a status signal with no LLM required.
- Booleans like ``isSidechain`` arrive as JSON ``true``/``false`` but defensive
  coercion also tolerates the string forms; never trust the wire type.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from bisect import bisect_right
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, cast

if TYPE_CHECKING:
    from grove.core.config import TranscriptCacheConfig

from loguru import logger

from grove.core.agents.base import AgentVersionProbe, containing_root
from grove.core.agents.hook import DEFAULT_SIDECAR_MAX_AGE_SECONDS
from grove.core.agents.model import (
    TASK_TOOL_NAMES,
    AgentActivity,
    AgentActivityState,
    AgentMessage,
    AgentQuestion,
    AgentSession,
    CompactionBoundary,
    ContentBlock,
    ControlScope,
    DigestEntry,
    FileEdit,
    FinalResult,
    MailboxMessage,
    MessageRole,
    OrderedDigest,
    QueuedMessage,
    SessionControl,
    SessionControls,
    SessionRef,
    SessionSummary,
    SessionTurn,
    TaskBoard,
    TodoList,
    TokenUsage,
    ToolCall,
    ToolOutcome,
    final_result_from_messages,
    latest_todo_from_messages,
    tool_outcomes,
)
from grove.core.agents.transcript_cache import ResultMemo, TranscriptCache
from grove.core.agents.transcript_scope import config_dir_override
from grove.core.agents.turn_projection import TurnProjection, window_turns
from grove.core.instructions import GroveInstruction
from grove.core.mailboxes import MailboxEnvelope

# Markers that flag a ``type:"user"`` line as machinery, not a human turn:
# slash-command echoes, bash tool I/O, the post-compaction caveat banner, and
# the compaction summary prefix. Matching any one excludes the line.
# Background-task completion notices (sub-agents, background shells) are
# delivered into the conversation as plain ``type:"user"`` lines wrapping this
# XML envelope (verified on-host, Claude Code 2.1.x). They are notifications
# the agent received, never human turns — without the marker they rendered as
# raw ``<task-notification>…`` "user prompts" in every client.
_NOTIFICATION_MARKER = "<task-notification>"

# A relayed message from a peer teammate session (verified CC 2.1.209
# in_process_teammate flavor) — the completion signal for an Agent-
# tool spawn with a ``name`` (a "teammate"), which returns nothing shaped
# like ``_NOTIFICATION_MARKER`` at all. Landed as a plain ``type:"user"``
# STRING-content line wrapping ``<teammate-message teammate_id="...">``
# around an embedded JSON payload (e.g. ``{"type":"idle_notification",...}``).
_TEAMMATE_MESSAGE_MARKER = "<teammate-message"

# A peer relay that arrived through the QUEUE wears a second envelope —
# ``<agent-message from="...">`` rather than ``<teammate-message teammate_id=…>``
# (139 of 140 queued peer records on-host; the odd one is bare prose). One
# concept, two spellings from one provider, so the envelope readers below match
# either and the CLASSIFICATION never keys on the marker: a queued peer message
# is identified by ``origin.kind == "peer"``, which the bare-prose one has too.
_PEER_MESSAGE_MARKER = "<agent-message"

# Both spellings, one reader each. The backreference keeps the closing tag
# honest, so a body quoting the other tag name cannot split one relay in two.
_PEER_ENVELOPE_RE = re.compile(
    r"<(teammate-message|agent-message|cross-session-message)\b[^>]*>(.*?)</\1>",
    re.DOTALL,
)
_PEER_SENDER_RE = re.compile(r'(?:teammate_id|from)="([^"]*)"')

# Grove's own mailbox fence. The grammar lives on ``MailboxEnvelope`` beside the
# renderer; only the opening marker is needed here, for the cheap substring
# classification every ``_Record`` predicate does before any parse.
_MAILBOX_MARKER = f"<{MailboxEnvelope.TAG} "

# The pre-fence banner. Both markers are classified, because 71 transcripts on
# the reference host carry the old shape and a reader that only knew the fence
# would leave every one of them rendering as a raw human turn.
_MAILBOX_MARKERS: tuple[str, ...] = (_MAILBOX_MARKER, MailboxEnvelope.LEGACY_BANNER)

_NON_HUMAN_MARKERS: tuple[str, ...] = (
    "<command-name>",
    "<command-message>",
    "<command-args>",
    "<local-command-stdout>",
    "<bash-input>",
    "<bash-stdout>",
    "<bash-stderr>",
    "Caveat:",
    "This session is being continued from a previous",
    _NOTIFICATION_MARKER,
    _TEAMMATE_MESSAGE_MARKER,
    "<cross-session-message",
    # Grove's OWN peer mail, both the fence and the banner it replaced.
    # Measured absent here until 2026-09-15, which made every delivered mailbox
    # message count as a human turn — the exact inflation the two markers above
    # exist to prevent, arriving through the one envelope Grove writes itself
    # rather than merely reads.
    *_MAILBOX_MARKERS,
)

# The harness tools that spawn a sub-agent. ``Task`` is the pre-2.1 name of the
# ``Agent`` tool; both appear in transcripts depending on the Claude Code
# version. ``Workflow`` ("ultracode") is a third, distinct spawn shape —
# its launch ack is ``async_launched``-flavored (see ``_ASYNC_ACK_STATUSES``)
# and its workers persist recursively under ``subagents/workflows/wf_<id>/``.
_SUBAGENT_TOOLS = frozenset({"Agent", "Task", "Workflow"})

# toolUseResult.status values marking a tool_result as a LAUNCH ACK, not a
# real return (verified CC 2.1.209): "teammate_spawned" (in-process
# Agent-tool teammate, mailbox-delivered — no run_in_background flag exists
# for this flavor, backgrounding is implicit) and "async_launched" (a
# Workflow ("ultracode") run, whose own async job id rides `toolUseResult
# .taskId` — a DIFFERENT id space than the Task-board taskId TaskCreate/
# TaskUpdate use, but the one `TaskOutput` polls with).
_ASYNC_ACK_STATUSES = frozenset({"teammate_spawned", "async_launched"})

# Sentinel model id Claude Code writes for interrupts / synthetic lines; never a
# real model and never counted toward token usage or the displayed model.
_SYNTHETIC_MODEL = "<synthetic>"

# The attachment a delivered queued message rides in on, and the ``type`` of the
# records that mutate the queue itself. Claude Code 2.1.x does NOT write a queued
# user message as ``type:"user"``: it writes an ``attachment`` whose payload is
# ``{type:"queued_command", prompt, commandMode, origin:{kind}, timestamp}``,
# plus ``queue-operation`` records for each enqueue/remove/dequeue/popAll.
# Measured over the 25 busiest sessions on the reference host: 729 human queued
# messages, 15 of which ALSO appear as a plain user line — so before this was
# classified, 97.9 % of everything typed at a busy agent was invisible to every
# Grove surface.
_QUEUED_ATTACHMENT = "queued_command"
_QUEUE_OPERATION_TYPE = "queue-operation"

# ``commandMode`` partitions the queue totally and cleanly (2,526 real records):
# ``prompt`` + ``origin.kind == "human"`` (1330) is a real user steer;
# ``task-notification`` (999, and ``origin`` is ABSENT on every one) is a
# background notice; ``prompt`` + ``origin.kind == "peer"`` (197) is a teammate
# relay. The last two are the QUEUED forms of records Grove already routes away
# from the human path, and letting them fall into it inflates ``human_turns``
# exactly as ``_NON_HUMAN_MARKERS`` exists to prevent.
_QUEUED_MODE_PROMPT = "prompt"
_QUEUED_MODE_TASK_NOTIFICATION = "task-notification"
_QUEUED_ORIGIN_HUMAN = "human"
_QUEUED_ORIGIN_PEER = "peer"

# Where the fold stamps a queued message's DELIVERY instant. It lives in the raw
# dict (the one mutable surface a frozen ``_Record`` has — the same place
# ``absorb_continuation`` writes, and safe for the same reason: every raw dict is
# private to one fold state) rather than on a field, because the value is not a
# property of the record. It is a property of the record's POSITION among its
# neighbours, which only a pass over the whole fold can see.
_DELIVERED_AT_KEY = "_groveDeliveredAt"

# These stay on the raw dict because that dict is private to one RecordFolder
# state. The folder is the only writer: it invalidates them before every raw
# mutation, then retains the frozen wire product beside the source record.
_NORMALIZED_MESSAGE_KEY = "_groveNormalizedMessage"
_NORMALIZED_READY_KEY = "_groveNormalizedReady"
_COMPACTION_BOUNDARY_KEY = "_groveCompactionBoundary"

# Keys of a line's ``toolUseResult`` object any parser code actually reads —
# see ``_Record.tool_use_result`` and its one consumer,
# ``_SubagentFleet.on_tool_result``. The rest of that object is the tool's own
# RAW return (file contents, command stdout/stderr, patch bodies) and can
# dwarf everything else on the line; a full consumer census (grep for every
# `.raw.get("toolUseResult")` / `.tool_use_result` site) found nothing else
# reads it. Pruning to this subset AT INGESTION — before the dict ever enters
# the retained fold state — is a genuine reduction, not a relocation: no
# public projection (`messages()`, `turns()`, `digest()`, `activity()`) reads
# any other key, so the prune is lossless to every consumer that exists today.
_TOOL_USE_RESULT_KEPT_KEYS = ("status", "name", "taskId")


def _prune_tool_use_result(raw: dict[str, Any]) -> None:
    """Collapse ``raw["toolUseResult"]`` to its consumed fields, in place."""
    # Provider UI rendering duplicates attachment content; Grove consumes the
    # structured attachment instead. Keeping both pinned tens of MB of unused
    # rendered strings in a real multi-worker session.
    raw.pop("rendered", None)
    attachment = raw.get("attachment")
    if isinstance(attachment, dict):
        # Only queued commands contribute to any Grove projection. Other
        # attachment payloads are provider UI context, not conversation records.
        keys = ("type", "prompt", "commandMode", "origin")
        raw["attachment"] = (
            {key: attachment[key] for key in keys if key in attachment}
            if attachment.get("type") == _QUEUED_ATTACHMENT
            else {"type": attachment.get("type")}
        )
    value = raw.get("toolUseResult")
    if isinstance(value, dict):
        raw["toolUseResult"] = {
            key: value[key] for key in _TOOL_USE_RESULT_KEPT_KEYS if key in value
        }


_DIGEST_MAX_ENTRIES = 60
_DIGEST_TEXT_CAP = 200
_TASK_TEXT_CAP = 500


def _as_bool(value: Any) -> bool:
    """Coerce a JSON-ish truthy flag, tolerating the string forms.

    ``isSidechain`` / ``isMeta`` normally arrive as real booleans, but transcript
    records are heterogeneous external data — some tooling has emitted ``"false"``
    as a string, where a naive ``bool("false")`` is ``True``. Narrow at the edge.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes"}
    return bool(value)


def _parse_timestamp(value: Any) -> datetime | None:
    """ISO-8601 (``...Z`` accepted) → aware datetime, or ``None`` on anything odd.

    Always aware: a tz-less string is assumed UTC rather than returned naive —
    downstream freshness math subtracts these from ``utcnow`` and a naive
    datetime would raise mid-poll instead of degrading.
    """
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _nonempty_str(value: Any) -> str | None:
    """A non-blank string, else ``None`` — the head read's one narrowing rule."""
    return value if isinstance(value, str) and value else None


def _decode_head_line(line: str) -> dict[str, Any] | None:
    """One head line as a record dict, or ``None`` for anything unusable.

    Blank lines, malformed JSON and non-object records are all "skip this line",
    so they collapse into one predicate rather than three branches at each of
    the head read's call sites.
    """
    stripped = line.strip()
    if not stripped:
        return None
    try:
        rec = json.loads(stripped)
    except json.JSONDecodeError:
        return None
    return rec if isinstance(rec, dict) else None


def _head_prompt(rec: dict[str, Any], index: int) -> str | None:
    """A head record's first-prompt text, through the SAME real-human-turn rule
    the parser applies — never a looser one, or a preamble becomes a label."""
    wrapped = _Record(rec, index)
    return _truncate(wrapped.text(), _TASK_TEXT_CAP) if wrapped.is_human_turn else None


class _ClaudeHome:
    """Resolves *where* Claude Code keeps its transcripts.

    Pure path logic + read-only globbing. Reads the task-local config-dir
    override before the process environment on every call, so one workspace's
    pinned profile never leaks to another concurrent reader.
    """

    @classmethod
    def config_signature(cls) -> tuple[str, ...]:
        """The resolved config-dir cascade, as a cache key component.

        A session id is unique per PROFILE, not globally, and the cascade is
        resolved from a task-local override or the ambient environment — so any
        memo of a located path set has to carry which roots produced it, or a
        workspace pinned to one profile serves another's answer.
        """
        return tuple(str(base) for base in cls.config_dirs())

    @staticmethod
    def config_dirs() -> list[Path]:
        """Every config-dir BASE appropriate to this read, de-duplicated.

        An explicit task-local override is strict source identity: only the
        listed root(s) are searched, never this process's ambient or fallback
        roots.  With no override, preserve Claude's normal environment → XDG →
        legacy cascade.  The distinction stops a workspace pinned to one
        profile from attributing an identically named session in another.
        """
        override = config_dir_override("CLAUDE_CONFIG_DIR")
        raw = override if override is not None else os.environ.get("CLAUDE_CONFIG_DIR", "")
        candidates: list[Path] = []
        for part in raw.split(","):
            cleaned = part.strip()
            if cleaned:
                candidates.append(Path(cleaned).expanduser())
        if override is None or not raw.strip():
            home = Path.home()
            candidates.append(home / ".config" / "claude")
            candidates.append(home / ".claude")

        seen: set[Path] = set()
        out: list[Path] = []
        for base in candidates:
            key = base.resolve() if base.exists() else base
            if key not in seen:
                seen.add(key)
                out.append(base)
        return out

    @classmethod
    def projects_dirs(cls) -> list[Path]:
        """Every existing ``projects/`` dir across the config-dir cascade
        (:meth:`config_dirs`), de-duplicated, only the ones that exist.
        """
        seen: set[Path] = set()
        out: list[Path] = []
        for base in cls.config_dirs():
            projects = base / "projects"
            key = projects.resolve() if projects.exists() else projects
            if key in seen:
                continue
            seen.add(key)
            if projects.is_dir():
                out.append(projects)
        return out

    @staticmethod
    def encode_cwd(cwd: Path) -> str:
        """Forward-encode a cwd to Claude's folder name.

        The documented rule (Agent SDK sessions guide) is *every*
        non-alphanumeric character → ``-`` — not just ``/`` ``.`` ``_`` — so a
        cwd containing ``@``, ``+``, or a space still hits the fast path. Only
        used to *guess* the most-likely directory; the encoding is lossy, so a
        miss falls back to a UUID glob — we never rely on decoding this back
        into a path.
        """
        return re.sub(r"[^A-Za-z0-9]", "-", str(cwd))

    @classmethod
    def locate_in(cls, projects: Path, cwd: Path, session_id: str) -> list[Path]:
        """Locate ``session_id`` under one ``projects/`` root.

        The caller supplies the root so a maintained discovery index can inspect
        only the roots whose directory snapshots changed. This stays the one
        provider-specific discovery algorithm; :meth:`locate` is its broad
        compatibility projection.
        """
        encoded = cls.encode_cwd(cwd)
        mains: list[Path] = []
        subagents: list[Path] = []
        # Fast path: the cwd we expect, checked directly before any glob.
        fast = projects / encoded / f"{session_id}.jsonl"
        if fast.is_file():
            mains.append(fast)
        for match in projects.glob(f"*/{session_id}.jsonl"):
            if match.is_file() and match not in mains:
                mains.append(match)
        # Sub-agent transcripts (Claude Code 2.1.2+) live under
        # <uuid>/subagents/, and only the LIVE ones join the session's spine.
        for subagents_dir in projects.glob(f"*/{session_id}/subagents"):
            subagents.extend(cls.live_workers(subagents_dir))

        return [*mains, *subagents]

    #: A sub-agent transcript untouched for this long has settled: the worker
    #: returned or died, and Claude Code writes no terminal marker into the
    #: file either way. It is the window the hook sidecar trusts a WORKING push
    #: for, so a worker and its parent cannot disagree about what "quiet" means.
    SUBAGENT_SETTLED_AFTER_SECONDS: ClassVar[int] = DEFAULT_SIDECAR_MAX_AGE_SECONDS

    @classmethod
    def live_workers(cls, subagents_dir: Path, *, now: float | None = None) -> list[Path]:
        """Sub-agent transcripts under one session's ``subagents/`` still in the live window.

        Measured 2026-10-29 on a real host: one session had spawned 3,239
        Workflow workers (1.5 GB of ``agent-*.jsonl``), every one finished two
        days earlier. Folding them all into the session's spine put the fold
        6x over the transcript cache budget, so every read re-parsed the whole
        1.5 GB (~9 s on one core) and each finished worker read WORKING
        forever off its ``tool_result`` tail. The mtime is the one liveness
        fact a settled file still carries, and it costs a ``stat`` rather than
        a parse. A settled worker stays on disk and is read alone by
        :meth:`locate_worker` when its thread is drilled into.

        Args:
            subagents_dir: A session's ``<uuid>/subagents`` directory; may not exist.
            now: Wall-clock seconds the window is measured against; ``None``
                reads the clock.

        Returns:
            Worker files whose mtime is within
            :attr:`SUBAGENT_SETTLED_AFTER_SECONDS`, recursive so a Workflow
            worker under ``workflows/wf_<id>/`` counts. Empty when none are live.
        """
        # ``**`` matches zero or more intermediate directories, so the flat
        # ``subagents/agent-*.jsonl`` layout and the nested Workflow one
        # (``subagents/workflows/wf_<runId>/agent-*.jsonl``) share one glob.
        cutoff = (time.time() if now is None else now) - cls.SUBAGENT_SETTLED_AFTER_SECONDS
        live: list[Path] = []
        for worker in subagents_dir.glob("**/agent-*.jsonl"):
            try:
                stat = worker.stat()
            except OSError:
                # Vanished between the glob and the stat: not live by definition.
                continue
            if stat.st_mtime >= cutoff:
                live.append(worker)
        return live

    @classmethod
    def locate_worker(cls, session_id: str, thread_id: str) -> Path | None:
        """One sub-agent thread's transcript, live or settled, across the cascade.

        Args:
            session_id: The parent session whose ``subagents/`` tree holds the worker.
            thread_id: Claude's ``agentId`` for the worker (the fleet row's session id).

        Returns:
            The first ``agent-<thread_id>.jsonl`` found under any project
            folder of any config dir, or ``None`` when no such file exists.
        """
        for projects in cls.projects_dirs():
            for match in projects.glob(f"*/{session_id}/subagents/**/agent-{thread_id}.jsonl"):
                if match.is_file():
                    return match
        return None

    @classmethod
    def ordered_locations(cls, cwd: Path, session_id: str, paths: Sequence[Path]) -> list[Path]:
        """Main threads first, keeping only cwd-matching mains when one exists.

        Matching has to happen AFTER roots are unioned: one profile root can
        contain a collision while another holds the transcript that records the
        requested cwd. Applying this per root would retain the collision too.
        """
        mains = [path for path in paths if path.name == f"{session_id}.jsonl"]
        subagents = [path for path in paths if path.name != f"{session_id}.jsonl"]
        if len(mains) > 1:
            preferred = [path for path in mains if cls._first_cwd(path) == str(cwd)]
            if preferred:
                mains = preferred
        return [*mains, *subagents]

    @classmethod
    def locate(cls, cwd: Path, session_id: str) -> list[Path]:
        """All transcript files for ``session_id``: main thread first, sub-agents after.

        Globs by the unique UUID across every config dir (never by the lossy
        folder name). When the same UUID resolves under multiple project folders
        — a real collision, since the cwd encoding is lossy — the one whose
        first record's ``cwd`` matches ``cwd`` wins; otherwise all are returned
        and the parser's content-level de-dup sorts it out.
        """
        return cls.ordered_locations(
            cwd,
            session_id,
            [
                path
                for projects in cls.projects_dirs()
                for path in cls.locate_in(projects, cwd, session_id)
            ],
        )

    @staticmethod
    def read_subagent_meta(path: Path) -> dict[str, Any]:
        """Best-effort read of one sub-agent transcript's sibling ``.meta.json``
        (``{agentType, description, toolUseId}``, verified on-host — Claude Code
        writes it fire-and-forget beside ``agent-{agentId}.jsonl``) — the fleet
        reader's identity + spawn-correlation source. ``toolUseId`` is
        the exact spawning tool_use id on the MAIN thread; this is deliberately
        NOT the same thing as ``sourceToolAssistantUUID`` (surfaced on the spine
        as ``AgentMessage.parent_tool_use_id``) — verified against 1300+ real
        on-host sub-agent transcripts, that field mirrors the
        record's own ``parentUuid`` in every sample (same-thread chaining), never
        the main transcript's spawning call, so it cannot correlate a thread back
        to its spawn. Missing or malformed sidecar → ``{}``, never raised —
        identity degrades to ``None``, the same defensive posture as every other
        parse path here.
        """
        meta_path = path.with_name(f"{path.stem}.meta.json")
        try:
            raw = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return raw if isinstance(raw, dict) else {}

    @classmethod
    def team_name(cls, paths: Sequence[Path]) -> str | None:
        """The team this session belongs to, off the first sub-agent sidecar that
        names one (``teamName``, verified on-host) — ``None`` for a session that
        spawned none.

        The team is what owns the shared task board, and a session's id is NOT a
        reliable key for it: the id rotates in place (``/clear``, a fork) while
        the team — and its board — persist under the id the LEAD started with.
        NOT compaction, despite the long-standing note here that said so: over
        36 real compacted transcripts every one carried exactly ONE
        ``sessionId``, history and all, so a compaction keeps both the id and
        the file. (``/clear`` was not re-tested and its rotation claim stands
        unverified either way.) Takes the already-located transcript paths so this costs
        one ``read`` of a file the fleet reader opens anyway; a main transcript
        has no sidecar and simply contributes nothing.

        **This session's own sidecars are the ONLY admissible evidence, and
        widening to the siblings recorded under ``cwd`` is refused.** That
        widening shipped, to rescue a rotated id that had not yet spawned a
        teammate of its own — and a cwd is not an identity: every ROOT-placement
        workspace in a repo scans the shared repo root, as do hand-started
        agents, so the scan returned the newest sibling that happened to name
        ANY team and served its board as this session's checklist. Measured on
        the reference host, 6 of 8 live workspaces were reading a stranger's
        list, two of them the same 27-item board. The rotation gap it was
        built for is real and it degrades to this session's own transcript
        fold, which under-reports its OWN work; the widening mis-attributed
        somebody else's. **Re-open only against an identity signal, never a
        shared path** — and note there is none on disk today: over 60 real
        ``~/.claude/teams/<board>/config.json`` files only 5 name a
        ``leadSessionId`` that is a transcript on this host, and 19 of 34
        non-empty boards match no session id at all, so the board name is
        minted by the harness rather than derived from the id Grove holds.
        """
        for path in paths:
            name = cls.read_subagent_meta(path).get("teamName")
            if isinstance(name, str) and name:
                return name
        return None

    @classmethod
    def discover(cls, cwd: Path, *, exclude_id: str | None) -> list[str]:
        """Session ids of transcripts recorded for ``cwd`` (excluding ``exclude_id``),
        ordered **most-recently-active first** (by transcript mtime).

        The newest-first order is load-bearing for the dashboard: a workspace
        with no Grove-minted id adopts the *live* session by taking the first
        result, so an arbitrary alphabetical order would surface a dead one.
        """
        return [sid for sid, *_ in cls.discover_paths(cwd, exclude_id=exclude_id)]

    @classmethod
    def discover_paths(
        cls, cwd: Path, *, exclude_id: str | None = None
    ) -> list[tuple[str, Path, float, datetime | None]]:
        """``(session_id, transcript_path, mtime, birth)`` for every session
        recorded in ``cwd``, newest-first by mtime — the one scan behind
        ``discover`` (ids for the dashboard), ``discover_births`` (the cheap
        adoption pre-filter), and ``list_sessions`` (summaries for the
        explorer).

        Scans the forward-encoded candidate folder under each config dir — a
        single directory listing, not a recursive glob — and confirms each by
        the in-line ``cwd`` rather than trusting the lossy folder name.
        Sub-agent files (in a ``<uuid>/subagents/`` subdir) are skipped; only
        top-level ``<uuid>.jsonl`` session files count. ``birth`` rides out of
        the SAME bounded head read that confirms the cwd — no extra I/O — so the
        adoption gate can reject a historical transcript without a full parse.
        """
        encoded = cls.encode_cwd(cwd)
        target = str(cwd)
        # id → (path, newest mtime, birth) — one id can appear under multiple dirs.
        found: dict[str, tuple[Path, float, datetime | None]] = {}
        for projects in cls.projects_dirs():
            folder = projects / encoded
            if not folder.is_dir():
                continue
            for path in folder.glob("*.jsonl"):
                session_id = path.stem
                if session_id == exclude_id or not path.is_file():
                    continue
                recorded_cwd, birth, _branch, _first_prompt = cls._head_cwd_and_birth(path)
                if recorded_cwd != target:
                    continue
                try:
                    mtime = path.stat().st_mtime
                except OSError:  # best-effort: a vanished file just sorts oldest
                    mtime = 0.0
                prior = found.get(session_id)
                if prior is None or mtime > prior[1]:
                    found[session_id] = (path, mtime, birth)
        # Newest first (the running session); ties broken by id for a stable order.
        return [
            (sid, path, mtime, birth)
            for sid, (path, mtime, birth) in sorted(
                found.items(), key=lambda kv: (-kv[1][1], kv[0])
            )
        ]

    @classmethod
    def _first_cwd(cls, path: Path, *, max_lines: int = 200) -> str | None:
        """The ``cwd`` this session recorded, from the first line that carries one.

        Kept for callers that want only the cwd (``locate`` tie-breaking); a
        projection of :meth:`_head_cwd_and_birth`, whose docstring carries the
        preamble-scan rationale."""
        return cls._head_cwd_and_birth(path, max_lines=max_lines)[0]

    @staticmethod
    def _head_cwd_and_birth(
        path: Path, *, max_lines: int = 200
    ) -> tuple[str | None, datetime | None, str | None, str | None]:
        """The ``(cwd, birth, git_branch, first_prompt)`` this session recorded,
        from ONE bounded head read.

        Modern transcripts open with cwd-less preamble lines (``mode``,
        ``file-history-snapshot``, ``summary``); the ``cwd`` first appears a few
        lines in (the first ``attachment``/``user`` record) and the earliest
        timestamped record in the bounded head is the session BIRTH. Line 0
        usually carries neither, so reading only that line silently breaks cwd
        discovery and locate tie-breaking. ``git_branch`` rides the same record
        as ``cwd``; ``first_prompt`` uses the parser's real-human-turn predicate,
        so provider/harness preambles never become labels. The scan stays bounded
        by ``max_lines``: a transcript whose prompt appears later degrades to
        ``None`` rather than turning a listing back into a full-file read.
        """
        first_cwd: str | None = None
        first_birth: datetime | None = None
        first_branch: str | None = None
        first_prompt: str | None = None
        try:
            with path.open(encoding="utf-8") as fh:
                for index, line in enumerate(fh):
                    if index >= max_lines:
                        break
                    rec = _decode_head_line(line)
                    if rec is None:
                        continue
                    if first_cwd is None:
                        first_cwd = _nonempty_str(rec.get("cwd"))
                    if first_branch is None:
                        first_branch = _nonempty_str(rec.get("gitBranch"))
                    if first_birth is None:
                        first_birth = _parse_timestamp(rec.get("timestamp"))
                    if first_prompt is None:
                        first_prompt = _head_prompt(rec, index)
                    if None not in (first_cwd, first_birth, first_branch, first_prompt):
                        break
        except OSError:
            return (None, None, None, None)
        return (first_cwd, first_birth, first_branch, first_prompt)

    @classmethod
    def discover_all(cls) -> tuple[SessionRef, ...]:
        """Every session across EVERY folder in the projects cascade — the
        deliberately broader host-wide walk, distinct from :meth:`discover_paths`.

        ``discover_paths(cwd)`` jumps straight to the one forward-encoded
        folder for ``cwd`` (a single directory listing) because Claude's cwd
        encoding is a deterministic one-way function — that is what keeps it
        cheap enough for the 2 s activity poll, and this method must NOT be
        used to re-implement it (a host-wide walk on every poll tick would
        peg the daemon's CPU). This method exists only for
        catalog requests: it walks every ``<encoded-cwd>/`` folder under every
        ``projects_dirs()`` root and head-reads every top-level ``*.jsonl`` in
        each — the SAME bounded head read :meth:`discover_paths` already uses
        per file (``_head_cwd_and_birth``), just applied over every folder
        instead of one. Sub-agent files (``subagents/``) are skipped, exactly
        like ``discover_paths``. Best-effort: a malformed or vanished file is
        skipped, never raised; a file whose head read can't recover a cwd
        still yields a ref with ``cwd=None`` rather than being dropped.
        ``size_bytes`` comes free too, off the same ``stat()`` call that
        already produces ``mtime`` — a single ``stat_result`` answers both.
        """
        found: dict[str, SessionRef] = {}
        for projects in cls.projects_dirs():
            for folder in projects.iterdir():
                if not folder.is_dir():
                    continue
                for path in folder.glob("*.jsonl"):
                    if not path.is_file():
                        continue
                    session_id = path.stem
                    cwd, birth, branch, _first_prompt = cls._head_cwd_and_birth(path)
                    try:
                        st = path.stat()
                        mtime = st.st_mtime
                        size_bytes: int | None = st.st_size
                    except OSError:
                        mtime = 0.0
                        size_bytes = None
                    prior = found.get(session_id)
                    if prior is not None and prior.mtime >= mtime:
                        continue
                    found[session_id] = SessionRef(
                        session_id=session_id,
                        adapter_kind="claude_code",
                        cwd=cwd,
                        transcript_path=path,
                        birth=birth,
                        mtime=mtime,
                        git_branch=branch,
                        size_bytes=size_bytes,
                    )
        return tuple(sorted(found.values(), key=lambda ref: (-ref.mtime, ref.session_id)))


class _ClaudeTasks:
    """Resolves *where the live task board is* and reads it — the Task system's
    own store, not a transcript reconstruction.

    **The board is a directory of one JSON file per task**
    (``<config>/tasks/<board>/<id>.json``, fields ``id``/``subject``/``status``/
    ``activeForm`` — the same names the tool payloads carry, which is why the
    record maps through :class:`TaskBoard` rather than a second field mapping).
    Reading it is not an optimization over folding ``TaskCreate``/``TaskUpdate``
    out of the transcript: **that fold cannot be correct, and it is wrong in one
    direction — always too many.** Three losses, measured on a real 5000-line
    on-host session whose live board held 58 tasks while the fold reported 84:

    * **A deletion emits no tool call at all.** Tasks are removed from the board
      (a stale item cleared, a whole planning epoch dropped) by deleting the
      file; nothing lands in any transcript, so a fold can only ever grow.
    * **Ids restart when the board does.** A re-issued id silently overwrote an
      earlier task in the fold, merging two generations of one list.
    * **A shared board has several writers.** Teammates hold the same board and
      each ``TaskUpdate`` lands in ITS OWN transcript, so a session's own
      transcript carries a fraction of the mutations — 21 of 58 tasks read
      ``pending`` in the fold while the board had them completed.

    Same discipline as :class:`_ClaudeHome`: pure path logic plus a read-only
    listing, the config-dir cascade read live on each call, and every failure
    (missing dir, unreadable file, malformed JSON) degrades to "no board" so the
    transcript fold still answers.
    """

    #: The board directory a session gets when it is not part of a team — the
    #: leading 8 hex characters of its own id, e.g. ``session-b3b5108d``.
    _OWN_BOARD_PREFIX_LEN = 8

    @classmethod
    def locate(cls, session_id: str, *, team: str | None) -> list[Path]:
        """Every task file of the board ``session_id`` writes to, ordered by id;
        ``[]`` when no board holds anything (a ``TodoWrite`` session, a session
        that never called a Task tool, a board the reader cannot reach).

        ``team`` wins over the session's own name because a session that joined
        a team writes to the team's board — including when its own id has since
        rotated away from the one the board is named for. An empty directory is
        *not* a board: Claude Code creates one per session eagerly, so "exists"
        would claim an authoritative empty list for every session on the host.
        """
        candidates = [
            name for name in (team, cls._own_board(session_id)) if name and cls._is_safe(name)
        ]
        for name in candidates:
            for base in _ClaudeHome.config_dirs():
                files = cls._task_files(base / "tasks" / name)
                if files:
                    return files
        return []

    @classmethod
    def read(cls, paths: Sequence[Path]) -> TodoList | None:
        """The board those files describe, as the shared checklist shape.

        Each record folds through :meth:`TaskBoard.create` + :meth:`TaskBoard.update`
        — the identical field mapping and defensive coercion the transcript fold
        applies to the tool payloads, because a stored task and a ``TaskCreate``
        payload carry the same field names. An unreadable file is skipped, never
        raised; ``None`` when nothing readable remains.
        """
        board = TaskBoard()
        for path in paths:
            raw = cls._record(path)
            if raw is None:
                continue
            task_id = raw.get("id")
            if not isinstance(task_id, str) or not task_id:
                task_id = path.stem
            if board.create(task_id, raw):
                board.update(task_id, raw)
        snapshot = board.snapshot()
        return snapshot if snapshot.items else None

    @classmethod
    def _own_board(cls, session_id: str) -> str:
        return f"session-{session_id[: cls._OWN_BOARD_PREFIX_LEN]}"

    @staticmethod
    def _is_safe(name: str) -> bool:
        """A board name is a single directory entry. It arrives from a file
        Grove did not write (``teamName`` in a sub-agent sidecar), so a name that
        could climb out of ``tasks/`` is refused rather than resolved."""
        return name not in {".", ".."} and "/" not in name and "\\" not in name

    @classmethod
    def _task_files(cls, board: Path) -> list[Path]:
        try:
            entries = [
                path
                for path in board.iterdir()
                if path.suffix == ".json" and not path.name.startswith(".")
            ]
        except OSError:
            return []
        return sorted(entries, key=cls._id_order)

    @staticmethod
    def _id_order(path: Path) -> tuple[int, int, str]:
        """Numeric ids in numeric order (``#2`` before ``#10``), anything else
        after them alphabetically — the order the agent's own list is shown in."""
        return (0, int(path.stem), "") if path.stem.isdigit() else (1, 0, path.stem)

    @staticmethod
    def _record(path: Path) -> dict[str, Any] | None:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return raw if isinstance(raw, dict) else None


class _ClaudeControls:
    """Resolves *which input controls* a Claude Code session in a cwd exposes.

    Pure filesystem enumeration: reads the worktree's ``.claude/``
    plus the user-level config-dir cascade, no running session needed. Every scan
    is best-effort — a missing dir, an unreadable file, or malformed JSON drops
    that source and never raises, exactly like :class:`_ClaudeHome`. Reads the
    environment live on each call so a relocated ``CLAUDE_CONFIG_DIR`` is picked
    up without a restart (the ``projects_dirs`` discipline).
    """

    # Bound the scan so a pathological tree (a symlink loop, a vendored node_modules
    # under .claude) can't turn a control panel read into an unbounded walk.
    _MAX_ENTRIES = 500

    #: The project-scoped MCP registry, committed at the repo root — so a Grove
    #: worktree inherits it, and a container reaches it through the workspace
    #: mount. Named once here because two callers resolve it now.
    PROJECT_MCP_FILENAME = ".mcp.json"

    @classmethod
    def scan(cls, cwd: Path) -> SessionControls:
        """The commands / skills / MCP-servers this session can invoke.

        Project scope is the worktree's own ``<cwd>/.claude`` + ``<cwd>/.mcp.json``
        (committed, so a Grove worktree inherits them); user scope is
        ``~/.claude`` (and the XDG config dir) — the same cascade Claude Code
        itself consults. Only the filesystem-scanned lists are filled; the model
        catalog and permission posture are config concerns the manager adds.
        """
        commands: list[SessionControl] = []
        skills: list[SessionControl] = []
        mcp_servers: list[SessionControl] = []
        seen_cmd: set[str] = set()
        seen_skill: set[str] = set()
        seen_mcp: set[str] = set()
        # (base .claude dir, scope) pairs — project worktree first, then the user
        # cascade; a name found earlier (project) wins, later dupes are skipped.
        bases: list[tuple[Path, ControlScope]] = [(cwd / ".claude", "project")]
        for cfg_dir in cls._user_config_dirs():
            bases.append((cfg_dir, "user"))
        for base, scope in bases:
            for ctrl in cls._scan_commands(base / "commands", scope):
                if ctrl.name not in seen_cmd:
                    seen_cmd.add(ctrl.name)
                    commands.append(ctrl)
            for ctrl in cls._scan_skills(base / "skills", scope):
                if ctrl.name not in seen_skill:
                    seen_skill.add(ctrl.name)
                    skills.append(ctrl)
        # MCP servers: the project registry followed by the user registry. An
        # explicit profile is strict here too; falling back to the ambient home
        # would display controls belonging to a different launch identity.
        mcp_files: list[tuple[Path, ControlScope]] = [(cwd / cls.PROJECT_MCP_FILENAME, "project")]
        override = config_dir_override("CLAUDE_CONFIG_DIR")
        if override is None:
            mcp_files.append((Path.home() / ".claude.json", "user"))
        else:
            mcp_files.extend((base / ".claude.json", "user") for base in _ClaudeHome.config_dirs())
        for path, scope in mcp_files:
            for ctrl in cls._scan_mcp(path, scope):
                if ctrl.name not in seen_mcp:
                    seen_mcp.add(ctrl.name)
                    mcp_servers.append(ctrl)
        return SessionControls(
            commands=tuple(commands),
            skills=tuple(skills),
            mcp_servers=tuple(mcp_servers),
        )

    @staticmethod
    def _user_config_dirs() -> list[Path]:
        """The user-level config-dir bases the ``.claude/commands`` + ``skills``
        + ``.mcp.json`` cascade consults — the single cascade defined on
        ``_ClaudeHome.config_dirs`` (``CLAUDE_CONFIG_DIR`` → XDG → legacy home), so
        a relocated profile's controls are found the same way its transcripts
        are."""
        return _ClaudeHome.config_dirs()

    @classmethod
    def _scan_commands(cls, root: Path, scope: ControlScope) -> list[SessionControl]:
        """``*.md`` under a ``commands/`` dir → slash commands. Nested dirs are a
        namespace (``git/commit.md`` → ``git:commit``), matching Claude Code's own
        namespacing so the enumerated name is exactly what ``/name`` invokes."""
        if not root.is_dir():
            return []
        out: list[SessionControl] = []
        try:
            for path in sorted(root.rglob("*.md"))[: cls._MAX_ENTRIES]:
                if not path.is_file():
                    continue
                rel = path.relative_to(root).with_suffix("")
                name = ":".join(rel.parts)
                out.append(SessionControl(name=name, scope=scope, detail=cls._front_matter(path)))
        except OSError:
            return out
        return out

    @classmethod
    def _scan_skills(cls, root: Path, scope: ControlScope) -> list[SessionControl]:
        """Each ``skills/<name>/SKILL.md`` → one skill named for its dir."""
        if not root.is_dir():
            return []
        out: list[SessionControl] = []
        try:
            for skill_md in sorted(root.glob("*/SKILL.md"))[: cls._MAX_ENTRIES]:
                if not skill_md.is_file():
                    continue
                name = skill_md.parent.name
                out.append(
                    SessionControl(name=name, scope=scope, detail=cls._front_matter(skill_md))
                )
        except OSError:
            return out
        return out

    @classmethod
    def mcp_server_names(cls, path: Path) -> tuple[str, ...]:
        """The ``mcpServers`` object keys of an ``.mcp.json``-shaped file.

        The primitive under :meth:`_scan_mcp`, public because a second caller
        needs the bare names rather than controls: the container trust stamp
        pre-approves exactly the project-scoped servers this returns, and a
        second parser for one JSON object is how the two lists come to disagree.
        Best-effort like every scan here — an absent or malformed file is ``()``.
        """
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return ()
        servers = raw.get("mcpServers") if isinstance(raw, dict) else None
        if not isinstance(servers, dict):
            return ()
        return tuple(str(name) for name in list(servers)[: cls._MAX_ENTRIES])

    @classmethod
    def _scan_mcp(cls, path: Path, scope: ControlScope) -> list[SessionControl]:
        """Those server names as scoped controls."""
        return [SessionControl(name=name, scope=scope) for name in cls.mcp_server_names(path)]

    @staticmethod
    def _front_matter(path: Path) -> str | None:
        """A one-line ``description:`` from a command/skill's YAML front-matter, or
        ``None``. A best-effort head read (front-matter is at the top), so a big
        body never costs a full read; malformed input just yields ``None``."""
        try:
            with path.open(encoding="utf-8") as fh:
                head = fh.read(2048)
        except OSError:
            return None
        for line in head.splitlines():
            stripped = line.strip()
            if stripped.lower().startswith("description:"):
                value = stripped.split(":", 1)[1].strip().strip("\"'")
                return value or None
        return None


@dataclass(slots=True, frozen=True)
class _Record:
    """One transcript line, wrapped so every classification rule has one home.

    Holds the raw ``dict`` (heterogeneous external JSON, narrowed only through
    these typed accessors) plus the parse index for a stable sort tiebreak. The
    raw field stays ``Any``-typed on purpose — it's exactly the "genuinely
    heterogeneous external data, narrowed at the boundary" escape hatch.
    """

    raw: dict[str, Any]
    index: int

    # ── identity ──────────────────────────────────────────────────────────
    @property
    def type(self) -> str:
        value = self.raw.get("type")
        return value if isinstance(value, str) else ""

    @property
    def uuid(self) -> str | None:
        value = self.raw.get("uuid")
        return value if isinstance(value, str) else None

    @property
    def timestamp(self) -> datetime | None:
        return _parse_timestamp(self.raw.get("timestamp"))

    @property
    def is_sidechain(self) -> bool:
        return _as_bool(self.raw.get("isSidechain"))

    @property
    def is_meta(self) -> bool:
        return _as_bool(self.raw.get("isMeta"))

    @property
    def _message(self) -> dict[str, Any]:
        msg = self.raw.get("message")
        return msg if isinstance(msg, dict) else {}

    # ── content extraction ────────────────────────────────────────────────
    def _content_blocks(self) -> list[dict[str, Any]]:
        content = self._message.get("content")
        if isinstance(content, list):
            return [b for b in content if isinstance(b, dict)]
        return []

    def text(self) -> str:
        """Concatenated human-readable text (string content, or ``text`` blocks).

        Falls back to a delivered queued message's own ``prompt``: an
        ``attachment`` record carries no ``message`` key at all, so every
        predicate below that reads text — and every projection downstream of
        them — saw the empty string for the whole class of records a user's
        queued steer arrives in.
        """
        content = self._message.get("content")
        if isinstance(content, str):
            return content
        parts = [
            block.get("text", "")
            for block in self._content_blocks()
            if block.get("type") == "text" and isinstance(block.get("text"), str)
        ]
        joined = "\n".join(p for p in parts if p)
        return joined or self.queued_prompt

    # ── the harness queue ─────────────────────────────────────────────────
    @property
    def _queued_command(self) -> dict[str, Any]:
        """The ``queued_command`` attachment payload, or ``{}`` for every other
        record — so each accessor below is a plain read with no type guard."""
        attachment = self.raw.get("attachment")
        if not isinstance(attachment, dict) or attachment.get("type") != _QUEUED_ATTACHMENT:
            return {}
        return attachment

    @property
    def queued_prompt(self) -> str:
        """The delivered queued message's text, or ``""``."""
        value = self._queued_command.get("prompt")
        return value if isinstance(value, str) else ""

    @property
    def _queued_mode(self) -> str:
        value = self._queued_command.get("commandMode")
        return value if isinstance(value, str) else ""

    @property
    def _queued_origin(self) -> str:
        """``origin.kind``, or ``""`` when the payload carries no origin at all.

        Absent is the ordinary case for a ``task-notification`` (999/999
        on-host), which is precisely why it must never DEFAULT to human: the
        cheapest possible mistake here files every background notice as a user
        turn."""
        origin = self._queued_command.get("origin")
        kind = origin.get("kind") if isinstance(origin, dict) else None
        return kind if isinstance(kind, str) else ""

    @property
    def _queued_unattributed_prompt(self) -> bool:
        """A ``prompt``-mode queued message that names NO origin at all.

        Interactive builds stamp ``origin.kind``; the headless ``-p`` stream a
        native session runs on does not (measured 2026-10-10 across 2.1.272 to
        2.1.289 ``sdk-cli`` transcripts: 348 of 370 queued prompts with human
        text carried no ``origin`` key). The mode already rules out a task
        notice, so such a message is classified exactly as a plain user line
        with the same text would be, by its envelope.
        """
        return (
            self._queued_mode == _QUEUED_MODE_PROMPT
            and not self._queued_origin
            and not self.is_sidechain
        )

    @property
    def is_queued_prompt(self) -> bool:
        """A queued HUMAN steer the harness has now delivered — a real user turn.

        ``commandMode`` is checked FIRST because it is the total partition; the
        origin then separates the human from the peer inside the ``prompt``
        mode. With no origin at all (a native ``-p`` session), the text decides,
        through the same markers a plain user line is filtered by.
        """
        if self._queued_unattributed_prompt:
            prompt = self.queued_prompt
            return not any(marker in prompt for marker in _NON_HUMAN_MARKERS) and not (
                prompt.lstrip().startswith(_PEER_MESSAGE_MARKER)
            )
        return (
            self._queued_mode == _QUEUED_MODE_PROMPT
            and self._queued_origin == _QUEUED_ORIGIN_HUMAN
            and not self.is_sidechain
        )

    @property
    def is_queued_peer_message(self) -> bool:
        """A queued relay from a peer session — the queued form of
        :attr:`is_teammate_message`, which is where it is routed."""
        if self._queued_unattributed_prompt:
            prompt = self.queued_prompt.lstrip()
            return prompt.startswith(
                (_PEER_MESSAGE_MARKER, _TEAMMATE_MESSAGE_MARKER, "<cross-session-message")
            )
        return (
            self._queued_mode == _QUEUED_MODE_PROMPT
            and self._queued_origin == _QUEUED_ORIGIN_PEER
            and not self.is_sidechain
        )

    @property
    def is_queued_task_notification(self) -> bool:
        """A queued background notice — the queued form of
        :attr:`is_task_notification`, which is where it is routed."""
        return self._queued_mode == _QUEUED_MODE_TASK_NOTIFICATION and not self.is_sidechain

    @property
    def is_queued(self) -> bool:
        """Any delivered queued message, whatever it turned out to be — the one
        test for "these two clocks differ", used by the ordering pass and by the
        spine mapping so they cannot disagree about which records have a send
        instant worth carrying."""
        return bool(self._queued_command) and not self.is_sidechain

    @property
    def queue_operation(self) -> tuple[str, str] | None:
        """``(operation, content)`` for a ``queue-operation`` record, else ``None``.

        ``content`` is ``""`` whenever the harness recorded the pop without
        saying what it popped — every ``dequeue`` (278/278 on-host) and a
        minority of ``remove``s (22/1403). That is what makes the FIFO fallback
        in :meth:`_TranscriptParser.pending_queue` an assumption, and why the
        fallback keys on the ABSENT content rather than on the op name.
        """
        if self.type != _QUEUE_OPERATION_TYPE:
            return None
        operation = self.raw.get("operation")
        if not isinstance(operation, str) or not operation:
            return None
        content = self.raw.get("content")
        return (operation, content if isinstance(content, str) else "")

    @property
    def delivered_at(self) -> datetime | None:
        """When this record entered the conversation, as opposed to when it was
        written — the two differ only for a queued message, and only there does
        the difference change the reading of the transcript.

        A ``queued_command``'s own ``timestamp`` is the SEND instant (it equals
        its enqueue op's timestamp on 2358/2517 real records) while its FILE
        POSITION is after that op on 2517/2517. So position is the delivery
        signal and :func:`_stamp_deliveries` writes it here; everything else
        answers with its own timestamp.
        """
        stamped = self.raw.get(_DELIVERED_AT_KEY)
        if isinstance(stamped, datetime):
            return stamped
        return self.timestamp

    def stamp_delivery(self, at: datetime | None) -> None:
        """Record the instant this queued message was delivered — written once
        per fold pass by :func:`_stamp_deliveries`, which is the only caller."""
        if at is not None:
            self.raw[_DELIVERED_AT_KEY] = at

    def _has_block(self, block_type: str) -> bool:
        return any(b.get("type") == block_type for b in self._content_blocks())

    # ── classification ────────────────────────────────────────────────────
    @property
    def is_human_turn(self) -> bool:
        """A real user message — the filter that separates 5 turns from 48 lines.

        ``type:"user"``, not a sub-agent line, not meta, carrying no
        ``tool_result`` block, and whose text isn't a slash-command echo, bash
        I/O, caveat banner, or compaction summary.

        A message the user typed while the agent was busy is NOT a ``type:"user"``
        line at all — the harness delivers it as a ``queued_command`` attachment
        — so that shape is admitted here first. Admitting it HERE rather than at
        each projection is what makes one edit reach the turn count, the tail,
        the spine, the digest and the rendered turns at once: every one of them
        already asks this question.
        """
        if self.is_queued_prompt:
            return bool(self.queued_prompt.strip()) and not self.is_grove_reminder
        if self.type != "user" or self.is_sidechain or self.is_meta:
            return False
        if _as_bool(self.raw.get("isCompactSummary")):
            return False
        if self._has_block("tool_result"):
            return False
        body = self.text()
        if not body.strip() or self.is_grove_reminder:
            return False
        return not any(marker in body for marker in _NON_HUMAN_MARKERS)

    @property
    def is_assistant(self) -> bool:
        """A main-thread assistant API response (one reply in the turn loop)."""
        return self.type == "assistant" and not self.is_sidechain

    @property
    def is_tool_result(self) -> bool:
        """A main-thread tool result (``type:"user"`` carrier, not a human turn)."""
        return self.type == "user" and not self.is_sidechain and self._has_block("tool_result")

    @property
    def is_compact_boundary(self) -> bool:
        """The record marking where the harness replaced history with a summary.

        ``type:"system"`` + ``subtype:"compact_boundary"``, written INLINE in the
        same transcript file (measured: 55 boundaries across 36 real on-host
        sessions). Not to be confused with ``type:"summary"``, which is an
        unrelated session-title record and appears zero times in that corpus —
        keying on it would find nothing and mean nothing.
        """
        return self.type == "system" and self.raw.get("subtype") == "compact_boundary"

    @property
    def is_compact_summary(self) -> bool:
        """A ``type:"user"`` record carrying a compaction's replacement summary.

        Already excluded from :attr:`is_human_turn` (it is the harness talking,
        not the user); this is the same flag read positively, so the boundary can
        claim the text as its own payload instead of it vanishing entirely.
        """
        return self.type == "user" and _as_bool(self.raw.get("isCompactSummary"))

    @property
    def _compact_metadata(self) -> dict[str, Any]:
        value = self.raw.get("compactMetadata")
        return value if isinstance(value, dict) else {}

    @property
    def cumulative_dropped_tokens(self) -> int | None:
        """``compactMetadata.cumulativeDroppedTokens`` — a SESSION-RUNNING TOTAL.

        Never a per-event figure: it is the sum of everything dropped since the
        session began, so it only becomes an answer after the previous
        boundary's total is subtracted (see
        :meth:`_TranscriptParser._compaction_boundaries`).
        """
        value = self._compact_metadata.get("cumulativeDroppedTokens")
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    @property
    def compaction_duration_ms(self) -> int | None:
        """``compactMetadata.durationMs`` — how long the harness spent compacting.

        Native and per-event (unlike ``cumulativeDroppedTokens`` beside it, which
        needs a delta), present on 52 of 52 real boundaries on-host. Read
        defensively anyway: a negative value would be a clock artefact rather
        than a duration, and is refused instead of being published as one.
        """
        value = self._compact_metadata.get("durationMs")
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            return value
        return None

    def compaction_boundary(
        self, *, summary: str = "", previous_total: int = 0, model: str | None = None
    ) -> CompactionBoundary:
        """This boundary record as a :class:`CompactionBoundary`.

        ``previous_total`` is the preceding boundary's own
        ``cumulativeDroppedTokens`` within the SAME file (0 before the first,
        which is what makes a first boundary's delta equal its own total —
        verified exactly, 55/55, against the independent
        ``preTokens - postTokens`` the same record carries). A total that went
        backwards yields ``None`` rather than a negative count: that would mean
        the counter restarted under us, and "cannot tell" must not be spelled as
        an answer.

        ``trigger`` is passed through only when it is one of the two values
        Claude Code actually writes — a third spelling is a provider change we
        have not measured, and coercing it would invent a fact.

        ``model`` is supplied by the caller because the record cannot answer it:
        the boundary carries no model-shaped key at all (0 of 52 on-host), so the
        value is the model in effect when it was written, which only a walk over
        the surrounding records can establish.
        """
        trigger = self._compact_metadata.get("trigger")
        total = self.cumulative_dropped_tokens
        dropped = None if total is None or total < previous_total else total - previous_total
        return CompactionBoundary(
            trigger=trigger if trigger in ("manual", "auto") else None,
            at=self.timestamp,
            dropped_tokens=dropped,
            summary=summary,
            duration_ms=self.compaction_duration_ms,
            model=model,
        )

    @property
    def is_task_notification(self) -> bool:
        """A delivered background-task notice (``type:"user"`` carrier of the
        ``<task-notification>`` envelope) — the agent being told a sub-agent or
        background command finished. A notification the agent *received*, so it
        advances the tail (the agent's move) but is never a human turn.

        A notice that waited in the queue arrives as a ``queued_command``
        attachment instead, carrying the identical envelope in its ``prompt``.
        Same fact, same routing: keeping the queued form out would let 999
        background notices per busy session read as user turns."""
        if self.is_queued_task_notification:
            return True
        return (
            self.type == "user"
            and not self.is_sidechain
            and not self._has_block("tool_result")
            and _NOTIFICATION_MARKER in self.text()
        )

    def notification_text(self) -> str:
        """The notice, human-readable: the envelope's ``<summary>`` plus result.

        Falls back to a status line built from the envelope fields so a shape
        drift never yields raw XML — degraded text beats leaked markup.
        """
        body = self.text()
        summary = self._xml_field(body, "summary")
        if not summary:
            status = self._xml_field(body, "status") or "update"
            summary = f"background task {self._xml_field(body, 'task-id') or '?'}: {status}"
        result = self._xml_field(body, "result")
        return f"{summary}\n{result}" if result else summary

    def notification_tool_use_id(self) -> str | None:
        """The spawning ``tool_use`` id this notice closes (in-flight tracking)."""
        return self._xml_field(self.text(), "tool-use-id")

    @staticmethod
    def _xml_field(body: str, tag: str) -> str | None:
        match = re.search(rf"<{tag}>(.*?)</{tag}>", body, re.DOTALL)
        return match.group(1).strip() if match else None

    @property
    def is_teammate_message(self) -> bool:
        """A relayed message from a peer teammate session — the
        completion signal for a named (in-process-teammate) Agent
        spawn, a plain ``type:"user"`` STRING-content carrier (same shape
        :attr:`is_task_notification` guards against) wrapping
        ``<teammate-message teammate_id="...">…</teammate-message>``. A
        notice the agent *received*, so it advances the tail exactly like a
        task-notification, but is never a human turn.

        A relay that waited in the queue arrives as a ``queued_command``
        attachment with ``origin.kind == "peer"`` — classified by that origin
        and never by the marker, because the queued form wears a DIFFERENT
        envelope (``<agent-message from=…>``) and one observed record wears none
        at all."""
        if self.is_queued_peer_message:
            return True
        return (
            self.type == "user"
            and not self.is_sidechain
            and not self._has_block("tool_result")
            and any(
                marker in self.text()
                for marker in (_TEAMMATE_MESSAGE_MARKER, "<cross-session-message")
            )
        )

    @property
    def is_agent_notice(self) -> bool:
        """Either received-notice shape that advances the tail without being
        a human turn: a ``<task-notification>``, a peer ``<teammate-message>``,
        or Grove's own ``<grove-mailbox>``. One combined predicate so the
        tail-loop dispatch (:meth:`_TranscriptParser.activity`) stays a single
        branch — ``_SubagentFleet.on_notice`` does the actual routing.

        **Excluding the mailbox here would have cost the whole payload, not
        just the classification**: ``_spine_role`` reads this to reach
        ``"notification"``, and only that role calls :meth:`mailbox_message`.
        A marker added to ``_NON_HUMAN_MARKERS`` alone stops the turn being
        counted as human and then drops the record on the floor."""
        return (
            self.is_task_notification
            or self.is_teammate_message
            or self.is_grove_mailbox
            or self.is_grove_reminder
        )

    @property
    def is_grove_reminder(self) -> bool:
        """A message the Grove daemon sent on its own: a trigger rule's instruction.

        Checked on BOTH arrival shapes because a trigger is sent only to a
        WORKING agent, so it almost always lands in the harness queue, and a
        queued prompt is otherwise admitted as a human turn before any marker
        is consulted.
        """
        if self.is_sidechain:
            return False
        if self.is_queued:
            return GroveInstruction.is_authored(self.queued_prompt)
        return self.type == "user" and GroveInstruction.is_authored(self.text())

    def teammate_message_text(self) -> str:
        """The relayed notice, human-readable — never the raw
        ``<teammate-message>`` wrapper or CC's fixed disclaimer boilerplate
        around every relay.

        The wrapped body is either structured JSON (e.g.
        ``{"type":"idle_notification","from":...,"idleReason":...}``) or a
        peer's own plain-text message; both are handled, falling back
        gracefully rather than ever leaking markup.
        """
        sender = self.teammate_message_sender() or "a teammate"
        inner = self._teammate_message_inner()
        if inner is None:
            # No envelope: a queued peer relay is sometimes bare prose, and the
            # prose IS the message — dropping it for a placeholder would lose
            # the only content the record carries.
            body = self.text().strip()
            return body or f"message from {sender}"
        try:
            payload = json.loads(inner)
        except json.JSONDecodeError:
            return inner or f"message from {sender}"
        if not isinstance(payload, dict):
            return inner or f"message from {sender}"
        kind = payload.get("type")
        if kind == "idle_notification":
            reason = payload.get("idleReason") or "idle"
            return f"{sender} is now idle ({reason})"
        if isinstance(kind, str) and kind:
            return f"{sender}: {kind}"
        return inner or f"message from {sender}"

    @property
    def is_grove_mailbox(self) -> bool:
        """A peer message Grove itself delivered, fenced by ``MailboxEnvelope``.

        Separate from :attr:`is_teammate_message` because the two have different
        AUTHORS: that one is Claude Code's own relay between its in-process
        teammates, this one is Grove carrying bytes between two independent
        workspaces. They agree on being machine traffic rather than a human
        turn, which is why both sit in ``_NON_HUMAN_MARKERS``.
        """
        return any(marker in self.text() for marker in _MAILBOX_MARKERS)

    def mailbox_text(self) -> str:
        """The peer's own words, for the short display digest — never the fence.

        The digest is a ~200-char line on the ~1 Hz activity path; rendering the
        raw envelope there would spend all of it on JSON and show the reader
        none of the message. The full structured payload rides
        :meth:`mailbox_message` onto the fetched turn view, which is where a
        client draws the handoff card.
        """
        facts = MailboxEnvelope.parse(self.text())
        if facts is None:
            return self.text().strip()
        body = facts.body.strip()
        sender = facts.sender or "a peer agent"
        return f"{sender}: {body}" if body else f"message from {sender}"

    def mailbox_message(self) -> MailboxMessage | None:
        """Keep identity and full body before the display digest discards them."""
        # Grove's own fence first: it is the only envelope whose grammar Grove
        # controls at both ends, so it is parsed structurally rather than by
        # regex over prose. `MailboxEnvelope.parse` owns that grammar — a second
        # copy here is precisely how the prose-era reader came to recognise
        # every OTHER provider's envelope and not this one.
        facts = MailboxEnvelope.parse(self.text())
        if facts is not None:
            return MailboxMessage(
                kind="peer",
                sender=facts.sender,
                recipient=facts.recipient,
                # The writer's own subject line, carried verbatim. `None` for a
                # message predating the field — never synthesized from the
                # body's first line, which would summarise a stranger's words
                # in Grove's voice.
                subject=facts.subject,
                body=facts.body,
            )
        envelope = _PEER_ENVELOPE_RE.search(self.text())
        if envelope:
            opening = envelope.group(0).split(">", 1)[0]
            attributes = dict(re.findall(r'([\w-]+)="([^"]*)"', opening))
            return MailboxMessage(
                sender=attributes.get("from-name")
                or attributes.get("teammate_id")
                or attributes.get("from"),
                recipient=attributes.get("to") or attributes.get("recipient"),
                subject=attributes.get("summary") or attributes.get("subject"),
                body=envelope.group(2).strip(),
            )
        if self.is_task_notification:
            return MailboxMessage(
                sender=self._xml_field(self.text(), "task-id"),
                recipient=None,
                subject=self._xml_field(self.text(), "summary"),
                body=self._xml_field(self.text(), "result") or self.notification_text(),
            )
        return None

    def teammate_message_sender(self) -> str | None:
        """The sending teammate's name — the embedded JSON's ``from``, else
        the opening tag's ``teammate_id`` attribute."""
        payload = self._teammate_message_payload()
        if payload is not None:
            sender = payload.get("from")
            if isinstance(sender, str) and sender:
                return sender
        match = _PEER_SENDER_RE.search(self.text())
        return match.group(1) if match else None

    @property
    def is_teammate_idle_notification(self) -> bool:
        """True only for the structured ``{"type":"idle_notification",...}``
        relay — the one teammate-message shape that means "this agent is done
        with its current work". Teammates also relay INTERIM messages while
        still running (progress reports, receipt acks, questions back to the
        lead); closing a spawn on those would undercount the live fleet, so
        the fleet close keys on this predicate, never on
        :attr:`is_teammate_message` alone."""
        payload = self._teammate_message_payload()
        return payload is not None and payload.get("type") == "idle_notification"

    def _teammate_message_payload(self) -> dict[str, Any] | None:
        """The embedded JSON payload of a ``<teammate-message>`` relay, or
        ``None`` when the body is plain prose / unparseable."""
        inner = self._teammate_message_inner()
        if inner is None:
            return None
        try:
            payload = json.loads(inner)
        except json.JSONDecodeError:
            return None
        return payload if isinstance(payload, dict) else None

    def _teammate_message_inner(self) -> str | None:
        """The raw text between the relay tags, stripped — JSON for a structured
        relay, plain prose for a peer's own message.

        Matches either envelope spelling (see :data:`_PEER_MESSAGE_MARKER`).
        ``None`` for a relay wearing neither, whose body is already the whole
        message — the callers fall back to the bare text rather than to markup.
        """
        match = _PEER_ENVELOPE_RE.search(self.text())
        return match.group(2).strip() if match else None

    @property
    def tool_use_result(self) -> dict[str, Any]:
        """The top-level ``toolUseResult`` object CC writes on a tool_result
        line — metadata ABOUT the call (e.g. ``status``), distinct from
        ``message.content``'s ``tool_result`` block itself. ``{}`` when
        absent or not a dict (defensive — heterogeneous shape)."""
        value = self.raw.get("toolUseResult")
        return value if isinstance(value, dict) else {}

    @property
    def stop_reason(self) -> str | None:
        value = self._message.get("stop_reason")
        return value if isinstance(value, str) else None

    @property
    def model(self) -> str | None:
        value = self._message.get("model")
        if isinstance(value, str) and value and value != _SYNTHETIC_MODEL:
            return value
        return None

    @property
    def git_branch(self) -> str | None:
        value = self.raw.get("gitBranch")
        return value if isinstance(value, str) and value else None

    @property
    def tool_use_count(self) -> int:
        return sum(1 for b in self._content_blocks() if b.get("type") == "tool_use")

    # ── spine mapping ─────────────────────────────────────────────────────────
    def to_message(self, compaction: CompactionBoundary | None = None) -> AgentMessage | None:
        """Map this record onto one agentic-loop spine message, or ``None`` for a
        record that is not a loop message (stream metadata, machinery, preamble).

        The role IS the classification (reusing the same predicates the status
        path trusts): a real human turn → ``user`` (its text as one block); a
        delivered ``<task-notification>`` OR a peer ``<teammate-message>``
        → ``notification`` (the cooked summary as text; the former's
        spawning tool id rides ``tool_use_id``, the latter carries none — it
        closes its spawn by name, not by tool-use id); a main-thread assistant
        reply → ``assistant``; a ``tool_result`` carrier → ``tool``. Sub-agent
        (sidechain) records ride with ``is_sidechain`` + their lineage
        (``parent_tool_use_id`` = ``sourceToolAssistantUUID``, ``thread_id`` =
        ``agentId``), classified by their underlying shape.

        A compaction boundary → ``compaction``, CONTENTLESS: its payload cannot
        be derived from content blocks, and its summary lives in a *later*
        record, so :meth:`_TranscriptParser.messages` resolves it and hands it in
        via *compaction*. Called without one (a lone record mapped in isolation)
        the boundary still maps honestly, just with no summary and no delta."""
        role = self._spine_role()
        if role is None:
            return None
        if role == "compaction":
            return AgentMessage(
                role=role,
                timestamp=self.timestamp,
                compaction=compaction if compaction is not None else self.compaction_boundary(),
            )
        content: tuple[ContentBlock, ...]
        if role == "user":
            text = self.text()
            content = (ContentBlock(type="text", text=text),) if text.strip() else ()
        elif role == "notification":
            note = (
                GroveInstruction.unwrap(self.text())
                if self.is_grove_reminder
                else self.mailbox_text()
                if self.is_grove_mailbox
                else self.teammate_message_text()
                if self.is_teammate_message
                else self.notification_text()
            )
            content = (ContentBlock(type="text", text=note),)
        else:
            content = self._map_blocks()
        return AgentMessage(
            role=role,
            content=content,
            message_id=self._message_id,
            tool_use_id=self.notification_tool_use_id() if role == "notification" else None,
            parent_tool_use_id=self._source_tool_uuid,
            model=self.model,
            usage=self._spine_usage(),
            # Delivery orders the loop; the submit instant rides beside it and
            # is set only where the two genuinely differ (see `sent_at`).
            timestamp=self.delivered_at,
            sent_at=self.timestamp if self.is_queued else None,
            is_sidechain=self.is_sidechain,
            thread_id=self._agent_id,
            mailbox=self.mailbox_message() if role == "notification" else None,
        )

    def _spine_role(self) -> MessageRole | None:
        # The main-thread predicates all exclude sidechain, so a sidechain record
        # only reaches ``_sidechain_role`` — where it keeps its real role plus the
        # ``is_sidechain`` flag, so lineage survives but projections can filter it.
        if self.is_compact_boundary:
            return "compaction"
        if self.is_human_turn:
            return "user"
        if self.is_agent_notice:
            return "notification"
        if self.is_assistant:
            return "assistant"
        if self.is_tool_result:
            return "tool"
        return self._sidechain_role() if self.is_sidechain else None

    def _sidechain_role(self) -> MessageRole | None:
        """A sub-agent (sidechain) record's role, from its underlying shape."""
        if self.type == "assistant":
            return "assistant"
        if self._has_block("tool_result"):
            return "tool"
        if self.type == "user" and self.text().strip():
            return "user"
        return None

    def _map_blocks(self) -> tuple[ContentBlock, ...]:
        """This record's raw content blocks as provider-neutral ContentBlocks.

        A ``tool_result``'s content is normalized to text the same way the
        answer map is (bare str / joined text blocks / ``None``), so a resolved
        question reads the identical answer whether sourced here or from the
        old record-level scan."""
        out: list[ContentBlock] = []
        for block in self._content_blocks():
            kind = block.get("type")
            if kind == "text":
                text = block.get("text")
                out.append(ContentBlock(type="text", text=text if isinstance(text, str) else None))
            elif kind == "thinking":
                text = block.get("thinking")
                out.append(
                    ContentBlock(type="thinking", text=text if isinstance(text, str) else None)
                )
            elif kind == "tool_use":
                name = block.get("name")
                raw_input = block.get("input")
                out.append(
                    ContentBlock(
                        type="tool_use",
                        tool_name=str(name) if name else None,
                        tool_use_id=str(block.get("id")) if block.get("id") else None,
                        tool_input=raw_input if isinstance(raw_input, dict) else None,
                    )
                )
            elif kind == "tool_result":
                out.append(
                    ContentBlock(
                        type="tool_result",
                        tool_use_id=(
                            str(block.get("tool_use_id")) if block.get("tool_use_id") else None
                        ),
                        text=self._result_text(block.get("content")),
                        is_error=_as_bool(block.get("is_error")),
                    )
                )
        return tuple(out)

    def _spine_usage(self) -> TokenUsage | None:
        """Per-message token usage, each field ``None`` when the record omitted it
        (never fabricated). Cache reads/writes stay SEPARATE here — the spine is
        faithful; the ``activity`` metrics fold them into ``tokens_in``."""
        usage = self._message.get("usage")
        if not isinstance(usage, dict):
            return None

        def _int(key: str) -> int | None:
            value = usage.get(key)
            return value if isinstance(value, int) else None

        return TokenUsage(
            input=_int("input_tokens"),
            output=_int("output_tokens"),
            cache_creation=_int("cache_creation_input_tokens"),
            cache_read=_int("cache_read_input_tokens"),
            reasoning=None,  # Claude's usage carries no reasoning-token count.
        )

    @property
    def _message_id(self) -> str | None:
        value = self._message.get("id")
        return value if isinstance(value, str) and value else None

    @property
    def _source_tool_uuid(self) -> str | None:
        """``sourceToolAssistantUUID`` — the assistant record carrying the
        tool_use that spawned this sub-agent thread (the on-disk lineage link,
        the streaming API's ``parent_tool_use_id``)."""
        value = self.raw.get("sourceToolAssistantUUID")
        return value if isinstance(value, str) and value else None

    @property
    def _agent_id(self) -> str | None:
        """``agentId`` — the sub-agent thread id (present only on sub-agent files)."""
        value = self.raw.get("agentId")
        return value if isinstance(value, str) and value else None

    def tool_names(self) -> list[str]:
        return [
            str(b.get("name"))
            for b in self._content_blocks()
            if b.get("type") == "tool_use" and b.get("name")
        ]

    def subagent_spawns(self) -> list[tuple[str, bool, str | None]]:
        """``(tool_use id, runs_in_background, teammate name)`` per sub-agent
        this record spawns.

        The background flag decides what closes the id: a foreground spawn ends
        with its ``tool_result``, but a backgrounded one gets an *immediate*
        launch-ack ``tool_result`` while the agent keeps running — only its
        later ``task-notification`` is the real return (verified on-host;
        closing on the ack read every background fleet as size 0). ``name`` is
        ``input.name`` when present (the in-process-teammate flavor,
        verified CC 2.1.209 — this flavor carries NO ``run_in_background`` at
        all, backgrounding is implicit) — the identity a later
        ``<teammate-message>`` completion line correlates against, since that
        line carries no tool-use id to match by.
        """
        out: list[tuple[str, bool, str | None]] = []
        for b in self._content_blocks():
            is_spawn = b.get("type") == "tool_use" and b.get("name") in _SUBAGENT_TOOLS
            if not is_spawn or not b.get("id"):
                continue
            raw_input = b.get("input") or {}
            name = raw_input.get("name")
            out.append(
                (
                    str(b.get("id")),
                    _as_bool(raw_input.get("run_in_background")),
                    name if isinstance(name, str) and name else None,
                )
            )
        return out

    def task_output_calls(self) -> list[tuple[str, str]]:
        """``(tool_use id, requested taskId)`` per ``TaskOutput`` poll call
        this record makes — the async-job id a Workflow spawn is closed by.
        A Workflow's own async id (``toolUseResult.taskId`` on its
        ``async_launched`` launch ack) is a DIFFERENT id space than the
        Task-board ``taskId`` TaskCreate/TaskUpdate use, but it IS the value
        ``TaskOutput`` polls with."""
        out: list[tuple[str, str]] = []
        for b in self._content_blocks():
            if b.get("type") == "tool_use" and b.get("name") == "TaskOutput" and b.get("id"):
                requested = (b.get("input") or {}).get("taskId")
                if isinstance(requested, str) and requested:
                    out.append((str(b.get("id")), requested))
        return out

    def tool_result_ids(self) -> list[str]:
        """``tool_use_id``s this record resolves (the call's return arriving)."""
        return [
            str(b.get("tool_use_id"))
            for b in self._content_blocks()
            if b.get("type") == "tool_result" and b.get("tool_use_id")
        ]

    @staticmethod
    def _result_text(content: Any) -> str | None:
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = [
                blk.get("text", "")
                for blk in content
                if isinstance(blk, dict)
                and blk.get("type") == "text"
                and isinstance(blk.get("text"), str)
            ]
            joined = "\n".join(p for p in parts if p)
            return joined or None
        return None

    @property
    def usage_tokens(self) -> tuple[int, int]:
        """``(input, output)`` token totals, cache reads/writes folded into input.

        Folding cache tokens into "in" reflects the true context size the user is
        paying to carry, which is the dashboard-relevant number — not just the
        fresh, uncached slice.
        """
        usage = self._message.get("usage")
        if not isinstance(usage, dict):
            return (0, 0)

        def _int(key: str) -> int:
            v = usage.get(key)
            return v if isinstance(v, int) else 0

        tokens_in = (
            _int("input_tokens")
            + _int("cache_read_input_tokens")
            + _int("cache_creation_input_tokens")
        )
        return (tokens_in, _int("output_tokens"))

    @property
    def ai_title(self) -> str | None:
        if self.type != "ai-title":
            return None
        value = self.raw.get("aiTitle")
        return value if isinstance(value, str) and value else None

    @property
    def last_prompt(self) -> str | None:
        if self.type != "last-prompt":
            return None
        value = self.raw.get("lastPrompt")
        return value if isinstance(value, str) and value else None

    @property
    def dedup_key(self) -> str:
        """Stable identity of the LOGICAL record (one API response = one key).

        Assistant lines key on ``message.id`` + ``requestId`` (ccusage's usage
        de-dup), so the split lines of one response collapse to one logical
        record and a re-emitted response from a forked file counts once. Other
        lines key on ``uuid``; with neither, the line is unique by parse index.
        """
        if self.type == "assistant":
            msg_id = self._message.get("id")
            req_id = self.raw.get("requestId")
            if isinstance(msg_id, str) and msg_id:
                return f"a:{msg_id}:{req_id if isinstance(req_id, str) else ''}"
        if self.uuid:
            return f"u:{self.uuid}"
        return f"i:{self.index}"

    def absorb_continuation(self, other: _Record) -> None:
        """Fold a same-message sibling line's content blocks into this record.

        This legacy mutator remains for direct parser fixtures. The incremental
        folder uses :meth:`with_continuation`, so a snapshot handed to another
        reader never observes a half-mutated raw record.
        """
        mine = self._message.get("content")
        theirs = other._message.get("content")
        if isinstance(mine, list) and isinstance(theirs, list):
            mine.extend(b for b in theirs if isinstance(b, dict))

    def with_continuation(self, other: _Record) -> _Record:
        """Return this logical response with ``other``'s split blocks appended.

        The cache serves snapshots concurrently. Copying only the provider's
        mutable message envelope makes a split-block append invalidate precisely
        this record's frozen message instead of racing readers of the old one.
        """
        raw = dict(self.raw)
        message = dict(self._message)
        mine = message.get("content")
        theirs = other._message.get("content")
        if isinstance(mine, list) and isinstance(theirs, list):
            message["content"] = [*mine, *(block for block in theirs if isinstance(block, dict))]
        raw["message"] = message
        raw.pop(_NORMALIZED_MESSAGE_KEY, None)
        raw.pop(_NORMALIZED_READY_KEY, None)
        return _Record(raw=raw, index=self.index)

    def with_compaction(self, boundary: CompactionBoundary) -> _Record:
        """Return this boundary record with a freshly derived payload cached."""
        raw = dict(self.raw)
        raw.pop(_NORMALIZED_MESSAGE_KEY, None)
        raw.pop(_NORMALIZED_READY_KEY, None)
        raw[_COMPACTION_BOUNDARY_KEY] = boundary
        return _Record(raw=raw, index=self.index)

    def cached_message(self) -> tuple[bool, AgentMessage | None]:
        """The folder-produced immutable message, including a cached ``None``."""
        if not _as_bool(self.raw.get(_NORMALIZED_READY_KEY)):
            return (False, None)
        message = self.raw.get(_NORMALIZED_MESSAGE_KEY)
        return (True, message if isinstance(message, AgentMessage) else None)

    def cache_message(self, message: AgentMessage | None) -> None:
        """Mark the folder's one normalized result for this private raw dict."""
        self.raw[_NORMALIZED_READY_KEY] = True
        if message is not None:
            self.raw[_NORMALIZED_MESSAGE_KEY] = message


class _ActivityFolder:
    """Incremental aggregate for :meth:`_TranscriptParser.activity`.

    The record folder appends in file order while record projections consume
    timestamp order. Activity's rules depend on the latter, so a late timestamp
    or replacement marks the aggregate stale; ordinary monotonic appends only
    fold the delta. The bounded replay is deliberately local to the exceptional
    ordering case rather than duplicating parser policy at the call site.
    """

    __slots__ = (
        "_assistant_replies",
        "_buckets",
        "_current_task",
        "_fleet",
        "_last_event_at",
        "_model",
        "_started_at",
        "_tail",
        "_title",
        "_tokens_in",
        "_tokens_out",
        "_tool_calls",
    )

    def __init__(self) -> None:
        self._buckets: list[int] = []
        self._assistant_replies = 0
        self._tool_calls = 0
        self._tokens_in = 0
        self._tokens_out = 0
        self._model: str | None = None
        self._title: str | None = None
        self._last_event_at: datetime | None = None
        self._started_at: datetime | None = None
        self._tail: _Record | None = None
        self._fleet = _SubagentFleet()
        self._current_task: str | None = None

    def add(self, rec: _Record) -> None:
        ts = rec.timestamp
        if ts is not None:
            if self._started_at is None:
                self._started_at = ts
            if self._last_event_at is None or ts > self._last_event_at:
                self._last_event_at = ts

        if rec.ai_title:
            self._title = rec.ai_title
            return
        if rec.last_prompt:
            if not any(marker in rec.last_prompt for marker in _NON_HUMAN_MARKERS):
                self._current_task = rec.last_prompt
            return
        if rec.is_human_turn:
            self._buckets.append(0)
            self._tail = rec
            if self._current_task is None:
                self._current_task = rec.text()
        elif rec.is_assistant:
            if self._buckets:
                self._buckets[-1] += 1
            self._assistant_replies += 1
            self._tool_calls += rec.tool_use_count
            self._tokens_in += rec.usage_tokens[0]
            self._tokens_out += rec.usage_tokens[1]
            self._model = rec.model or self._model
            self._fleet.spawn(rec)
            self._tail = rec
        elif rec.is_agent_notice:
            self._fleet.on_notice(rec)
            self._tail = rec
        elif rec.is_tool_result:
            self._fleet.on_tool_result(rec)
            self._tail = rec

    def activity(self) -> AgentActivity:
        state = _TranscriptParser._tail_state(self._tail)
        if state is AgentActivityState.WAITING and self._fleet.active > 0:
            state = AgentActivityState.WORKING
        task = self._current_task
        return AgentActivity(
            state=state,
            title=self._title,
            current_task=_truncate(task, _TASK_TEXT_CAP) if task is not None else None,
            human_turns=len(self._buckets),
            assistant_replies=self._assistant_replies,
            replies_per_turn=tuple(self._buckets),
            tool_calls=self._tool_calls,
            active_subagents=self._fleet.active,
            model=self._model,
            tokens_in=self._tokens_in,
            tokens_out=self._tokens_out,
            last_event_at=self._last_event_at,
            started_at=self._started_at,
        )


#: The ``isMeta`` turn a respawned Claude process opens with.
_RESUME_NUDGE = "Continue from where you left off."


class _QueueFolder:
    """The harness's own queue ledger, folded one record at a time.

    Incremental because the ~1 Hz activity tick asks every workspace for its
    queue DEPTH, and the fold's inputs are a handful of ``queue-operation``
    records scattered through a history that is mostly assistant work: rebuilding
    it per tick read the whole transcript to answer a question whose state had
    not moved. Folding on admission makes an idle session cost one ``stat`` and a
    busy one only its appended records, which is what every other projection here
    already does.

    Claude Code narrates its queue as it mutates it: ``enqueue`` pushes,
    ``remove`` pops a named message (the delivery pop — it sits immediately
    before the ``queued_command`` attachment), ``popAll`` clears, and ``dequeue``
    pops the front.

    **An op that names nothing pops the FRONT, and that is an assumption rather
    than a reading.** Measured over 3548 real ops: every one of the 278
    ``dequeue`` records is contentless, and so are 22 of the 1403 ``remove``
    records — so the contentless branch is not a ``dequeue`` special case but the
    shape either op can take, and keying it to the op NAME would leave those 22
    removes silently unapplied. Where the assumption could disagree with the
    ``queued_command`` attachment, the attachment wins: it is a WITNESS to an
    actual delivery where FIFO is an inference about one.

    That precedence is why a contentless dequeue is DEFERRED rather than applied
    where it is read. A dequeue and the delivery that follows it are one event,
    so popping eagerly and then dropping the witness by content removes TWO
    messages for one delivery — which is what the first version of this fold did,
    silently, and only for the shape the assumption was written for. **The
    deferred pop is therefore settled at READ time as well as on the next op**:
    incrementally there is no "end of the records", so :meth:`pending` resolves
    an outstanding deferral against the queue as it stands without consuming it,
    and a witness arriving in a later chunk still answers it.

    Ordered by the position the harness currently implies (insertion order),
    which is what it reports and not a promise about what it will do.

    **A finished session can legitimately report a residual queue**, and it is the
    harness's ledger rather than a fold bug: across the 25 busiest sessions on the
    reference host the ops record 1811 enqueues against 1737 pops, leaving 70
    messages the harness took and never narrated delivering (mostly re-queued
    background notices). Reconciling that away would mean Grove keeping a second,
    corrected queue — the one thing this axis must not do.
    """

    __slots__ = ("_deferred_pop", "_queued", "_removed_identity")

    def __init__(self) -> None:
        self._queued: list[tuple[str, datetime | None]] = []
        # A contentless dequeue awaiting either its witness or its FIFO fallback.
        self._deferred_pop = False
        self._removed_identity: str | None = None

    def add(self, rec: _Record) -> None:
        """Apply one record's queue effect, if it has one."""
        if rec.is_queued:
            if self._removed_identity == _TranscriptParser._queue_identity(rec.queued_prompt):
                self._removed_identity = None
                return
            self._removed_identity = None
            # The delivery this record witnesses is the one a preceding dequeue
            # popped, so the witness ANSWERS that pop rather than adding to it.
            # It answers nothing when the message is already gone, and then the
            # FIFO fallback still owes a pop.
            if self._drop(rec.queued_prompt):
                self._deferred_pop = False
            else:
                self._settle_pop()
            return
        if self._deferred_pop and self._answers_pop(rec):
            return
        operation = rec.queue_operation
        if operation is None:
            return
        self._settle_pop()
        self._removed_identity = None
        name, content = operation
        if name == "enqueue":
            # Since Claude Code 2.1.314 a headless (`sdk-cli`) session writes
            # EVERY prompt enqueue contentless (2756/2850 on-host) and names the
            # text only on the delivering `remove`. So a contentless enqueue is
            # an ordinary queued message, not the resume nudge it was once read
            # as: clearing on it wiped a queue the moment a second steer landed.
            self._queued.append((content, rec.timestamp))
        elif name == "popAll":
            self._queued.clear()
        elif content:
            # The named message, or else the oldest contentless entry it was
            # queued as: the remove is the first record that carries its text.
            if self._drop(content) or self._drop(""):
                self._removed_identity = _TranscriptParser._queue_identity(content)
        else:
            self._deferred_pop = True

    def pending(self) -> tuple[QueuedMessage, ...]:
        """The queue as it stands, with any outstanding deferral applied.

        Applied to a COPY: the deferral is settled non-destructively because a
        witness may still arrive in a later chunk, and consuming it here would
        pop the same message twice.
        """
        queued = self._queued
        if self._deferred_pop and queued:
            queued = queued[1:]
        return tuple(
            QueuedMessage(text=text, sent_at=at, position=i) for i, (text, at) in enumerate(queued)
        )

    def depth(self) -> int:
        """How many messages are pending — the ~1 Hz tick's whole question."""
        return max(0, len(self._queued) - (1 if self._deferred_pop else 0))

    def _answers_pop(self, rec: _Record) -> bool:
        """Settle an owed pop from the PLAIN user line that delivered it.

        A contentless ``dequeue`` is usually answered by a plain ``type:"user"``
        line rather than a ``queued_command`` attachment, and that line is a
        witness too: it names what was taken. Claude does not take in FIFO
        order (a human prompt jumps background notices), may merge several
        queued items into one turn, and may wrap a relay in its own preamble,
        so popping the front instead removed the WRONG message and left the
        delivered one pending for the rest of the session — measured on 55 of
        the 144 residual queue entries across this host's transcripts. Every
        queued text the line contains is taken; a line containing none leaves
        the FIFO fallback owed, as before.
        """
        if rec.type != "user" or rec.is_sidechain or rec._has_block("tool_result"):
            return False
        body = rec.text()
        if not body:
            return False
        if rec.is_meta and body.strip() == _RESUME_NUDGE:
            # A respawned process: the queue was the dead one's memory.
            self._queued.clear()
            self._deferred_pop = False
            return True
        taken = [
            i
            for i, (text, _) in enumerate(self._queued)
            if (text.strip() and text.strip() in body) or (not text and rec.is_meta)
        ]
        if not taken:
            return False
        for i in reversed(taken):
            del self._queued[i]
        self._deferred_pop = False
        return True

    def _drop(self, content: str) -> bool:
        identity = _TranscriptParser._queue_identity(content)
        for i, (text, _) in enumerate(self._queued):
            if _TranscriptParser._queue_identity(text) == identity:
                del self._queued[i]
                return True
        return False

    def _settle_pop(self) -> None:
        if self._deferred_pop:
            if self._queued:
                del self._queued[0]
            self._deferred_pop = False


class _SubagentFleet:
    """Tracks spawned-but-unreturned sub-agents across one record stream.

    The closing rule differs by spawn mode (see ``_Record.subagent_spawns``):
    a foreground id closes on its ``tool_result``; a backgrounded id survives
    its immediate launch-ack result and closes only on a later signal —
    ``<task-notification>`` (the ``run_in_background`` flag), a
    ``<teammate-message>`` matched by name (in-process teammate), or a
    ``TaskOutput`` poll matched by async job id (Workflow run).
    """

    __slots__ = (
        "_background",
        "_in_flight",
        "_pending_task_output",
        "_teammate_names",
        "_workflow_task_ids",
    )

    def __init__(self) -> None:
        self._in_flight: set[str] = set()
        self._background: set[str] = set()
        # spawn id → the identity/correlation a later close signal matches on.
        self._teammate_names: dict[str, str] = {}
        self._workflow_task_ids: dict[str, str] = {}
        # TaskOutput's own call id → the Workflow taskId it asked about.
        self._pending_task_output: dict[str, str] = {}

    def spawn(self, rec: _Record) -> None:
        for spawn_id, in_background, name in rec.subagent_spawns():
            self._in_flight.add(spawn_id)
            if in_background:
                self._background.add(spawn_id)
            if name:
                self._teammate_names[spawn_id] = name
        for call_id, task_id in rec.task_output_calls():
            self._pending_task_output[call_id] = task_id

    def on_tool_result(self, rec: _Record) -> None:
        result_ids = set(rec.tool_result_ids())
        ack = rec.tool_use_result
        status = ack.get("status")
        if status in _ASYNC_ACK_STATUSES:
            # A launch ack (in-process-teammate mailbox, or a Workflow run),
            # never the real return — needs a later external close signal,
            # exactly like the legacy run_in_background flag.
            pending = result_ids & self._in_flight
            self._background.update(pending)
            name = ack.get("name")
            if isinstance(name, str) and name:
                for spawn_id in pending:
                    self._teammate_names.setdefault(spawn_id, name)
            if status == "async_launched":
                task_id = ack.get("taskId")
                if isinstance(task_id, str) and task_id:
                    for spawn_id in pending:
                        self._workflow_task_ids[spawn_id] = task_id
        else:
            self._in_flight.difference_update(result_ids - self._background)
        # A TaskOutput poll's own result closes the Workflow spawn it asked
        # about, keyed by the async taskId from that spawn's launch ack —
        # "leave open" (no invented poll) is the honest default otherwise.
        for call_id in result_ids:
            requested = self._pending_task_output.pop(call_id, None)
            if requested is None:
                continue
            for spawn_id, task_id in list(self._workflow_task_ids.items()):
                if task_id == requested:
                    self._in_flight.discard(spawn_id)
                    self._background.discard(spawn_id)
                    del self._workflow_task_ids[spawn_id]

    def on_notice(self, rec: _Record) -> None:
        """Routes a received notice (:attr:`_Record.is_agent_notice`) to its
        matching close rule — the single call site :meth:`activity` uses so
        the tail-loop dispatch stays one branch."""
        if rec.is_task_notification:
            self.on_notification(rec)
        else:
            self.on_teammate_message(rec)

    def on_notification(self, rec: _Record) -> None:
        self._in_flight.discard(rec.notification_tool_use_id() or "")

    def on_teammate_message(self, rec: _Record) -> None:
        """Closes the matching in-process-teammate spawn on its IDLE
        notification — the name-matched counterpart of
        :meth:`on_notification`'s tool-use-id match, since a
        ``<teammate-message>`` carries no machine-readable tool-use id.
        Only the structured idle_notification closes: an interim
        relay (progress report, receipt ack) means the teammate is still
        running, and an idle notification always follows the real finish."""
        if not rec.is_teammate_idle_notification:
            return
        sender = rec.teammate_message_sender()
        if not sender:
            return
        for spawn_id, name in list(self._teammate_names.items()):
            if spawn_id in self._in_flight and self._names_match(name, sender):
                self._in_flight.discard(spawn_id)
                self._background.discard(spawn_id)

    @staticmethod
    def _names_match(remembered: str, sender: str) -> bool:
        """Bare-name equality, ignoring an optional ``@<team>`` suffix either
        side may or may not carry — the spawn's ``input.name`` is bare; a
        launch ack's ``name``/``agent_id`` and a completion line's ``from``
        have both been observed bare and ``name@team``-qualified."""
        return remembered.split("@", 1)[0] == sender.split("@", 1)[0]

    @property
    def active(self) -> int:
        return len(self._in_flight)


class _TranscriptParser:
    """Aggregates de-duplicated, time-sorted records into one :class:`AgentActivity`.

    Single pass. Owns the per-turn bucketing that yields ``replies_per_turn`` and
    the tail-status rule. Constructed from already-read records so it stays pure
    and unit-testable without touching the filesystem.
    """

    def __init__(self, records: Sequence[_Record]) -> None:
        self._records = records

    def activity(self) -> AgentActivity:
        if not self._records:
            return AgentActivity.empty(AgentActivityState.UNKNOWN)

        buckets: list[int] = []
        tool_calls = 0
        tokens_in = 0
        tokens_out = 0
        model: str | None = None
        title: str | None = None
        last_event_at: datetime | None = None
        # The last record that is a human turn or an assistant reply — the tail
        # the status rule reads. Side records (titles, attachments) don't move it.
        tail: _Record | None = None
        fleet = _SubagentFleet()

        for rec in self._records:
            ts = rec.timestamp
            if ts is not None and (last_event_at is None or ts > last_event_at):
                last_event_at = ts

            if rec.ai_title:
                title = rec.ai_title
                continue
            if rec.last_prompt:
                continue

            if rec.is_human_turn:
                buckets.append(0)
                tail = rec
            elif rec.is_assistant:
                if buckets:
                    buckets[-1] += 1
                tool_calls += rec.tool_use_count
                fleet.spawn(rec)
                t_in, t_out = rec.usage_tokens
                tokens_in += t_in
                tokens_out += t_out
                model = rec.model or model
                tail = rec
            elif rec.is_agent_notice:
                # The agent was just told a background task finished, or a
                # peer teammate relayed a message (often idle/completion)
                # → its move either way; `on_notice` routes the close.
                fleet.on_notice(rec)
                tail = rec
            elif rec.is_tool_result:
                # A tool just returned → it's the agent's move. Without this the
                # tail stays the PREVIOUS assistant record through the whole tool
                # run, and its stop_reason can mis-report a busy session (one
                # whole turn of status lag).
                fleet.on_tool_result(rec)
                tail = rec

        # The task text comes from ONE selection helper shared with
        # `current_task_text()`, so the capped field on this ~1 Hz-delivered
        # activity and the uncapped per-request read can never name different
        # text. The cap applies to BOTH branches of that selection: a
        # `last-prompt` record carries a whole pasted prompt verbatim, and
        # putting that on the poll path is precisely what the cap prevents.
        raw_task = self.current_task_text()
        current_task = _truncate(raw_task, _TASK_TEXT_CAP) if raw_task is not None else None

        state = self._tail_state(tail)
        if state is AgentActivityState.WAITING and fleet.active > 0:
            # A backgrounded Agent/Task spawn can close the orchestrator's OWN
            # turn (tail stop_reason == end_turn) while its sidechain fleet
            # keeps working — a session whose fleet is running IS working, so
            # a bare tail-derived WAITING is the wrong read here. BLOCKED (and
            # ERROR, were it ever tail-derived) are never promoted: an
            # unanswered question needs the human regardless of the fleet.
            # No separate "is the fleet actually alive" check is needed — the
            # loop above already folds sidechain timestamps into
            # `last_event_at` (it scans every record in `self._records`, main
            # + sub-agent), so a fleet that dies mid-run goes stale and
            # `ActivityService._blend`'s existing freshness/settle rules are
            # the safety net that demotes a dead fleet back down.
            state = AgentActivityState.WORKING

        return AgentActivity(
            state=state,
            title=title,
            current_task=current_task,
            human_turns=len(buckets),
            assistant_replies=sum(buckets),
            replies_per_turn=tuple(buckets),
            tool_calls=tool_calls,
            active_subagents=fleet.active,
            model=model,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            last_event_at=last_event_at,
            started_at=self.created_at(),
        )

    def messages(self) -> tuple[AgentMessage, ...]:
        """The normalized spine, reusing the folder's frozen record products.

        A cache-backed parser receives records whose folder already resolved
        delivery ordering and compaction joins. Direct parser construction stays
        useful for focused unit tests, so it retains the old one-shot fallback.
        """
        cached = [rec.cached_message() for rec in self._records]
        if all(ready for ready, _ in cached):
            return tuple(message for _, message in cached if message is not None)
        boundaries = self._compaction_boundaries()
        return tuple(
            msg
            for index, rec in enumerate(self._records)
            if (msg := rec.to_message(boundaries.get(index))) is not None
        )

    def _compaction_boundaries(self) -> dict[int, CompactionBoundary]:
        """Every compaction boundary in this transcript, keyed by its position in
        the (time-sorted) record list.

        Two facts a boundary record cannot answer about itself, both pinned
        against the real on-host corpus (36 sessions, 55 boundaries):

        * **The summary is a SEPARATE record** — a ``type:"user"`` line with
          ``isCompactSummary`` — and it is joined by ``parentUuid``, which equals
          the boundary's own ``uuid`` on 55 of 55. That exact link is used
          instead of a positional scan because **position here is a trap in both
          directions**: the summary is written AFTER the boundary in file order
          but carries an EARLIER timestamp (55/55, by up to 1.6 s), so by the
          time :meth:`ClaudeCodeAdapter._read` has time-sorted the records the
          summary sits BEFORE the boundary in 47 of 55 cases. A forward scan is
          correct against the raw file and wrong against the stream this parser
          actually sees. The same clock-versus-order conflict ``_stamp_deliveries``
          exists for; an id join sidesteps it entirely.
        * **``cumulativeDroppedTokens`` is a running total**, so the per-event
          delta needs the previous boundary's total. A session compacts
          repeatedly (up to 5 observed in one file) and reporting the raw total
          would inflate every boundary after the first by the whole session's
          history. The running total is accumulated in FOLD order (``index``,
          i.e. what the writer appended) rather than sorted order, for the same
          reason the join is by id.

        **The MODEL that compacted is not on the record either** — 0 of 52 real
        boundaries carry a model-shaped key anywhere — so it is taken from the
        nearest preceding assistant message, which is the model that was in
        effect when the harness compacted. That walk runs in SORTED order,
        unlike the two joins above, and deliberately: "which model was running
        just before this moment" is a question about the conversation's
        chronology, where the id-joined facts are questions about one record's
        own fields. A boundary with no assistant message before it (measured: 1
        of 48) keeps ``None``; the session's configured default is NOT used as a
        stand-in, because a mid-session ``/model`` switch makes it wrong exactly
        when it differs from the running model.
        """
        summaries: dict[str, str] = {}
        for rec in self._records:
            parent = rec.raw.get("parentUuid")
            if rec.is_compact_summary and isinstance(parent, str) and rec.text().strip():
                summaries[parent] = rec.text()

        positions = {id(rec): position for position, rec in enumerate(self._records)}
        # The model in effect at each boundary, by the boundary's SORTED
        # position — one forward walk rather than a rescan per boundary.
        models: dict[int, str | None] = {}
        running: str | None = None
        for position, rec in enumerate(self._records):
            if rec.type == "assistant" and rec.model:
                running = rec.model
            elif rec.is_compact_boundary:
                models[position] = running

        out: dict[int, CompactionBoundary] = {}
        previous_total = 0
        for rec in sorted(
            (r for r in self._records if r.is_compact_boundary), key=lambda r: r.index
        ):
            position = positions[id(rec)]
            out[position] = rec.compaction_boundary(
                summary=summaries.get(rec.uuid or "", ""),
                previous_total=previous_total,
                model=models.get(position),
            )
            total = rec.cumulative_dropped_tokens
            if total is not None:
                previous_total = total
        return out

    @staticmethod
    def _queue_identity(content: str) -> str:
        """Ignore hop routing metadata removed by the harness before delivery.

        Only the opening peer envelope is normalized. Sender attributes and the
        full body remain identity-bearing, including similar text inside the body.
        """
        opening = re.match(r"<cross-session-message\b[^>]*>", content)
        if opening is None:
            return content
        header = re.sub(r'\s+hop-chain="[^"]*"', "", opening.group(), count=1)
        return header + content[opening.end() :]

    def pending_queue(self) -> tuple[QueuedMessage, ...]:
        """What the harness is still holding — :class:`_QueueFolder` owns the
        rules. A direct-parse caller replays the whole record list into a fresh
        folder; the cached read path folds each appended record once and never
        walks history again."""
        folder = _QueueFolder()
        for rec in self._records:
            folder.add(rec)
        return folder.pending()

    def digest(self) -> OrderedDigest:
        """Ordered ``user / assistant / tool`` skeleton, ``tool_result`` stripped
        — a projection of :meth:`messages`."""
        entries: list[DigestEntry] = []
        for message in self.messages():
            if message.is_sidechain:
                continue
            if message.role == "user":
                entries.append(DigestEntry("user", _truncate(message.text(), _DIGEST_TEXT_CAP)))
            elif message.role == "notification":
                note = _truncate(message.text(), _DIGEST_TEXT_CAP)
                entries.append(DigestEntry("notification", note))
            elif message.role == "compaction" and message.compaction is not None:
                # Headline only: the digest is the cheap LLM-interpreter seam and
                # strips payloads by design, and a compaction summary is the
                # largest single thing a transcript carries (13.9-55.3 KB across
                # the real corpus). The rendered turn below carries it whole.
                entries.append(DigestEntry("compaction", message.compaction.headline()))
            elif message.role == "assistant":
                names = message.tool_names()
                if names:
                    entries.append(DigestEntry("tool", ", ".join(names)))
                else:
                    text = _truncate(message.text(), _DIGEST_TEXT_CAP)
                    if text:
                        entries.append(DigestEntry("assistant", text))
            # role == "tool": a result carrier — excluded from the skeleton.
        return OrderedDigest(tuple(entries[-_DIGEST_MAX_ENTRIES:]))

    def turns(self, *, last: int | None = None) -> tuple[SessionTurn, ...]:
        """The conversation as :class:`SessionTurn` rows, oldest first — a
        projection of :meth:`messages`.

        Assistant messages that precede any human turn (a resumed or compacted
        session whose head was filtered out) collect under a leading turn with
        an empty ``user_text`` rather than being dropped — `sessions show`
        renders it as a continuation block. Sub-agent (sidechain) messages are
        lineage, not main-thread turns, so they are skipped here (the shared
        builder this delegates to is also how :meth:`ClaudeCodeAdapter.subagent_turns`
        renders ONE sidechain thread's own turns).
        """
        return self._turns_from_messages(self.messages(), last=last)

    @classmethod
    def render_turn_span(
        cls, messages: Sequence[AgentMessage], board: TaskBoard
    ) -> tuple[SessionTurn, ...]:
        """Render ONE span of the spine against a carried task board.

        The incremental projection's entry into the one builder: it renders a
        frozen span once and the open span per read, so the board must be the
        caller's rather than a fresh one per call.
        """
        return cls._turns_from_messages(messages, board=board)

    @staticmethod
    def starts_turn(message: AgentMessage, *, include_sidechain: bool = False) -> bool:
        """Whether ``message`` opens a new turn in :meth:`_turns_from_messages`.

        Published beside the builder because the incremental projection freezes
        turns at these boundaries: a predicate that disagreed with the builder's
        own cut would freeze a prefix corresponding to no turn it would emit.
        """
        if message.is_sidechain and not include_sidechain:
            return False
        return message.role == "user"

    @classmethod
    def _turns_from_messages(
        cls,
        messages: Sequence[AgentMessage],
        *,
        last: int | None = None,
        include_sidechain: bool = False,
        board: TaskBoard | None = None,
    ) -> tuple[SessionTurn, ...]:
        """The one turn-builder behind :meth:`turns` (main thread,
        ``include_sidechain=False``) and :meth:`ClaudeCodeAdapter.subagent_turns`
        (one already-thread-filtered sidechain, ``include_sidechain=True``) —
        so a sub-agent's rendered turns (question/file-edit/todo structuring,
        leading-continuation handling) can never drift from the main thread's.

        ``board`` lets the incremental projection carry ONE running task fold
        across a frozen turn boundary — a ``TaskUpdate`` in the open turn
        routinely names a ``TaskCreate`` dozens of turns back, so restarting the
        board per span would silently drop it. A caller that omits it gets the
        per-parse board this builder has always created, unchanged.
        """
        turns: list[SessionTurn] = []
        entries: list[DigestEntry] = []
        # Pre-scan every tool_result block so a question entry renders resolved
        # and every tool entry knows its response, error flag and end time, no
        # matter where they landed (a tool_result is a forward reference — it
        # always follows the tool_use it resolves). Sidechain results are
        # included, exactly as the record-level scan was. `tool_outcomes` is the
        # shared seam so the two adapters cannot build different maps.
        outcomes = tool_outcomes(messages)

        # One board per parse (session-scoped, never persisted) — folds
        # TaskCreate/TaskUpdate calls into the running task list. `outcomes`
        # above already carries each call's own tool_result, which is also
        # where a TaskCreate's server-assigned id lives (see `TaskBoard`).
        # An incremental caller supplies its own carried board instead.
        if board is None:
            board = TaskBoard()

        def _flush(user_text: str, started_at: datetime | None, sent_at: datetime | None) -> None:
            turns.append(
                SessionTurn(
                    user_text=user_text,
                    started_at=started_at,
                    entries=tuple(entries),
                    sent_at=sent_at,
                )
            )
            entries.clear()

        # (text, delivered-at, submitted-at) — the third element is set only for
        # a queued prompt, whose two clocks genuinely differ.
        current: tuple[str, datetime | None, datetime | None] | None = None
        for message in messages:
            if message.is_sidechain and not include_sidechain:
                continue
            if message.role == "user":
                if current is not None or entries:
                    _flush(*(current or ("", None, None)))
                current = (message.text(), message.timestamp, message.sent_at)
            elif message.role == "notification":
                # A notice the agent received mid-turn — an entry inside the
                # current turn, never a new turn of its own.
                entries.append(
                    DigestEntry(
                        "notification",
                        message.text(),
                        mailbox=message.mailbox,
                        at=message.timestamp,
                    )
                )
            elif message.role == "compaction" and message.compaction is not None:
                # Same placement rule as a notification: the harness cut the
                # context mid-turn, so the marker belongs inside the turn it
                # happened in rather than starting one.
                entries.append(
                    DigestEntry(
                        "compaction",
                        message.compaction.headline(),
                        compaction=message.compaction,
                        at=message.timestamp,
                    )
                )
            elif message.role == "assistant":
                if current is None and not entries and message.timestamp is not None:
                    # Leading continuation block inherits the first reply's time.
                    current = ("", message.timestamp, None)
                entries.extend(
                    replace(entry, at=message.timestamp)
                    for entry in cls._assistant_entries(message, outcomes, board)
                )
            # role == "tool": a result carrier — feeds `answered`, no entry.
        if current is not None or entries:
            _flush(*(current or ("", None, None)))

        if last is not None:
            return tuple(turns[-last:]) if last > 0 else ()
        return tuple(turns)

    @classmethod
    def _assistant_entries(
        cls, message: AgentMessage, outcomes: Mapping[str, ToolOutcome], board: TaskBoard
    ) -> list[DigestEntry]:
        """One assistant message's content projected to turn entries, in block
        order — text, structured questions, structured file edits, structured
        todo lists, and plain tool calls exactly as they appeared (the full-text
        `sessions show` view).

        A question tool (``AskUserQuestion`` / ``ExitPlanMode``) yields one
        ``question`` entry per question (a batch → N), stamped resolved when its
        group_id is in ``outcomes``; a file-edit tool yields one ``file_edit``
        per edit (a ``MultiEdit`` → N); a todo tool (``TodoWrite``) yields one
        ``todo`` entry carrying the whole list; a Task-system call
        (``TaskCreate``/``TaskUpdate``, see :data:`TASK_TOOL_NAMES`) folds into
        ``board`` and — when it actually changed anything — also yields one
        ``todo`` entry carrying the board's current snapshot, so the SAME pinned
        card TodoWrite feeds renders the Task system too; any other tool keeps
        its single ``tool`` entry — as does a recognized edit/todo/task call
        whose payload didn't parse or apply. ``thinking`` blocks are dropped (the
        render never showed them).

        EVERY entry a ``tool_use`` block produced also carries that block's
        :class:`ToolCall` — request, response, duration, running-or-settled —
        including the structured cards, which say nothing about the invocation
        itself. One call built once per block and shared by the N entries a
        batch fans out to: the fan-out is a rendering of one invocation, so N
        rows reporting one duration is the truth."""
        entries: list[DigestEntry] = []
        for block in message.content:
            if block.type == "text":
                if block.text and block.text.strip():
                    entries.append(DigestEntry("assistant", block.text))
            elif block.type == "tool_use" and block.tool_name:
                name = block.tool_name
                call = ToolCall.from_block(block, outcomes, called_at=message.timestamp)
                if AgentQuestion.recognizes(name):
                    # ``tool_use_id or ""``: an id-less block yields a group_id
                    # that simply never matches the outcome map, never "None".
                    for q in AgentQuestion.from_tool_call(
                        name, block.tool_input, block.tool_use_id or ""
                    ):
                        resolved = (
                            q.resolved(outcomes[q.group_id].text) if q.group_id in outcomes else q
                        )
                        entries.append(
                            DigestEntry("question", resolved.prompt, question=resolved, tool=call)
                        )
                elif FileEdit.recognizes(name) and (
                    edits := FileEdit.from_tool_call(name, block.tool_input)
                ):
                    entries.extend(
                        DigestEntry(
                            "file_edit", f"{name} {edit.path}".strip(), file_edit=edit, tool=call
                        )
                        for edit in edits
                    )
                elif TodoList.recognizes(name) and (
                    todos := TodoList.from_tool_call(name, block.tool_input)
                ):
                    entries.extend(
                        DigestEntry("todo", lst.summary, todo=lst, tool=call) for lst in todos
                    )
                elif name in TASK_TOOL_NAMES and board.apply(name, block, outcomes):
                    snapshot = board.snapshot()
                    entries.append(DigestEntry("todo", snapshot.summary, todo=snapshot, tool=call))
                else:
                    entries.append(
                        DigestEntry("tool", cls._tool_display(name, block.tool_input), tool=call)
                    )
        return entries

    @staticmethod
    def _tool_display(name: str, tool_input: dict[str, Any] | None) -> str:
        """One tool call as a display line — bare name for most tools, but a
        spawn tool (``Agent`` / ``Task``) carries the sub-agent type + description
        clients need (a bare ``Agent`` row hid the whole fleet). Question and
        file-edit tools never reach here — :meth:`_assistant_entries` routes them
        to structured entries first."""
        if not isinstance(tool_input, dict):
            return name
        if name in _SUBAGENT_TOOLS:
            agent_type = tool_input.get("subagent_type") or "agent"
            description = tool_input.get("description") or ""
            label = f"{name}({agent_type})"
            return f"{label}: {description}" if description else label
        return name

    def first_human_text(self) -> str | None:
        """The first real prompt, truncated — the SDK's ``first_prompt`` analogue."""
        return self._first_human_text()

    def last_prompt_text(self) -> str | None:
        """The newest ``last-prompt`` record that actually carries text.

        Some ``last-prompt`` records are leafUuid-only pointers (verified
        on-host) — those are skipped, not treated as an empty prompt.
        """
        for rec in reversed(self._records):
            if rec.last_prompt:
                return rec.last_prompt
        return None

    def last_human_prompt_text(self) -> str | None:
        """The newest ``last-prompt`` record a HUMAN submitted.

        The same scan as :meth:`last_prompt_text`, minus the records whose text
        carries a ``_NON_HUMAN_MARKERS`` envelope. **The classification is not
        new and no text is rewritten** — a record is selected or skipped by the
        one constant ``is_human_turn`` already uses to decide that a
        ``type:"user"`` line is not a prompt somebody typed. That is what
        separates it from stripping a wrapper, which would be reading another
        tool's markup for meaning and would go stale on its next format.

        Why it is a separate method from :meth:`last_prompt_text`: that one
        backs ``SessionSummary.last_prompt``, which asks *what was submitted
        last* — and a relayed teammate message genuinely was. This one backs
        *what is this agent working on*, where the same record is somebody
        else's news.
        """
        for rec in reversed(self._records):
            text = rec.last_prompt
            if text and not any(marker in text for marker in _NON_HUMAN_MARKERS):
                return text
        return None

    def current_task_text(self) -> str | None:
        """The session's task text, UNCAPPED — the ONE selection
        :meth:`activity` caps onto ``AgentActivity.current_task``.

        The rule: the newest HUMAN ``last-prompt`` record wins, else the FIRST
        real human turn's text. Both readers share this method precisely so a
        future change to the rule cannot move one and leave the other behind.
        Whitespace-only text is ``None`` — the honest "this session carries no
        task text".

        **Both arms are filtered by the same classification, and for a while
        only one of them was.** ``_first_human_raw`` has always honoured
        ``is_human_turn``, which counts a ``<teammate-message>`` or a
        ``<task-notification>`` as machine traffic rather than a prompt; the
        ``last-prompt`` arm asked nothing, so a session whose newest submission
        was a relay published that envelope, wrapper and all, as what the agent
        was doing (reproduced on 4 real on-host sessions). The two adapters that
        never had the second arm were right by omission: codex selects the first
        real human turn, and mewbo the newest plan step or tool label — the
        agent's own work, never its inbox.
        """
        text = self.last_human_prompt_text() or self._first_human_raw()
        return text if text and text.strip() else None

    def created_at(self) -> datetime | None:
        """Timestamp of the earliest timestamped record (records are time-sorted)."""
        for rec in self._records:
            if rec.timestamp is not None:
                return rec.timestamp
        return None

    def git_branch(self) -> str | None:
        """The branch the session first recorded (records carry ``gitBranch``)."""
        for rec in self._records:
            if rec.git_branch:
                return rec.git_branch
        return None

    def recorded_cwd(self) -> str | None:
        """The working directory the session recorded (first record carrying one)."""
        for rec in self._records:
            cwd = rec.raw.get("cwd")
            if isinstance(cwd, str) and cwd:
                return cwd
        return None

    def _first_human_text(self) -> str | None:
        raw = self._first_human_raw()
        return _truncate(raw, _TASK_TEXT_CAP) if raw is not None else None

    def _first_human_raw(self) -> str | None:
        for rec in self._records:
            if rec.is_human_turn:
                return rec.text()
        return None

    @staticmethod
    def _tail_state(tail: _Record | None) -> AgentActivityState:
        """Transcript-only status from the tail (epic §6).

        A human turn at the tail → WORKING (the agent's turn to respond). An
        assistant tail → WORKING while in the tool loop or mid-stream
        (``tool_use`` / no ``stop_reason``), WAITING once the turn closes
        (``end_turn`` / ``stop_sequence``). The IDLE refinement (tmux quiet) and
        STARTING (no file) are the ``ActivityService``'s blend, not the
        transcript's call.
        """
        if tail is None:
            return AgentActivityState.UNKNOWN
        if tail.is_human_turn or tail.is_agent_notice:
            return AgentActivityState.WORKING
        if tail.stop_reason in ("end_turn", "stop_sequence"):
            return AgentActivityState.WAITING
        # An assistant tail still holding an unanswered ask-the-human call is
        # action-required, not "working": the question/plan-approval prompt is
        # the one transcript-visible BLOCKED signal (permission prompts need the
        # hook sidecar — they never reach the JSONL).
        if any(AgentQuestion.recognizes(name) for name in tail.tool_names()):
            return AgentActivityState.BLOCKED
        return AgentActivityState.WORKING


def _truncate(text: str, cap: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= cap else text[: cap - 1].rstrip() + "…"


@dataclass(frozen=True, slots=True)
class _LocationEntry:
    """One bounded discovery result and its direct root/session dependencies."""

    paths: tuple[Path, ...]
    roots: tuple[Path, ...]
    root_stamps: tuple[tuple[str, tuple[int, int, int, int] | None], ...]
    revalidate_at_ns: int


class _TranscriptLocationIndex:
    """Keep known session locations cheap without making unknown locations permanent.

    On every warm read, the index checks the directly addressed main transcript
    and recursively lists only its ``subagents/`` subtree. That is the complete
    dependency set for workers at arbitrary depth, including an empty root that
    receives its first file. If a known main disappears, Claude Code relocated
    it and the index immediately performs the UUID search again.

    A new same-id transcript in an already-existing *unrelated* project folder
    has no direct dependency a prior answer can name. A bounded full
    revalidation is the honest fallback for that impossible-to-observe edge;
    until it runs the old answer may stand, but it can never stand forever. This
    is deliberately a consistency window, not evidence that metadata timestamps
    prove a concurrent glob saw every entry.

    An EMPTY result is never cached. A session's first file materializing
    inside an ALREADY-EXISTING project directory changes only that directory's
    contents, never the tracked ``projects/`` root's own metadata — so a
    missing-main answer would have no dependency that could ever invalidate it,
    and would stand for the full window regardless of how long ago the file
    actually appeared. Every lookup with no known main therefore repeats the
    full UUID search.
    """

    MAX_ENTRIES = 512
    REVALIDATE_NS = 5_000_000_000

    def __init__(self) -> None:
        self._entries: OrderedDict[tuple[str, str, tuple[str, ...]], _LocationEntry] = OrderedDict()
        self._lock = threading.RLock()

    def locate(self, cwd: Path, session_id: str) -> list[Path]:
        """Return known paths cheaply or perform the bounded UUID revalidation."""
        key = (str(cwd), session_id, _ClaudeHome.config_signature())
        now = time.monotonic_ns()
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None and now < entry.revalidate_at_ns:
                known, moved = self._known_paths(cwd, session_id, entry.paths)
                root_stamps = self._stamps(entry.roots)
                if not moved and root_stamps == entry.root_stamps:
                    self._store(key, known, entry.roots, root_stamps, entry.revalidate_at_ns)
                    return known

            # Initial discovery, a relocated main, an empty root materializing,
            # and expiry intentionally use the existing complete UUID search.
            #
            # Root identities are sampled BEFORE the scan, not after. A stamp
            # taken after the scan already reflects anything that changed
            # while the scan ran — including a sibling directory that arrived
            # too late for the glob to see — so the NEXT comparison would read
            # "nothing changed since" and never retry. Sampling before means
            # any such overlap leaves the live state newer than the recorded
            # baseline, so the very next check detects the drift and rescans.
            roots = self._project_roots()
            root_stamps = self._stamps(roots)
            paths = _ClaudeHome.locate(cwd, session_id)
            main_name = f"{session_id}.jsonl"
            if any(path.name == main_name for path in paths):
                self._store(key, paths, roots, root_stamps, now + self.REVALIDATE_NS)
            else:
                # No main to anchor a cheap warm read against. Caching this
                # answer is what let a session's first file go unnoticed for
                # the whole revalidation window when its project folder
                # already existed: a file materializing inside an existing
                # directory never touches that directory's own PARENT (the
                # tracked ``projects/`` root), so no root stamp would ever
                # change to trigger a recheck. Never cache "not found yet" —
                # always pay the full search until a main is seen.
                self._entries.pop(key, None)
            return paths

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def _store(
        self,
        key: tuple[str, str, tuple[str, ...]],
        paths: Sequence[Path],
        roots: Sequence[Path],
        root_stamps: tuple[tuple[str, tuple[int, int, int, int] | None], ...],
        revalidate_at_ns: int,
    ) -> None:
        self._entries[key] = _LocationEntry(
            tuple(paths), tuple(roots), root_stamps, revalidate_at_ns
        )
        self._entries.move_to_end(key)
        while len(self._entries) > self.MAX_ENTRIES:
            self._entries.popitem(last=False)

    @staticmethod
    def _known_paths(cwd: Path, session_id: str, paths: Sequence[Path]) -> tuple[list[Path], bool]:
        """Refresh known main/subagent paths without walking project siblings.

        Returning ``moved`` separately prevents an absent main path from being
        mistaken for a valid absent-directory stamp. A rename is immediately
        visible through ``is_file()`` and forces the next complete lookup.
        """
        mains = [path for path in paths if path.name == f"{session_id}.jsonl"]
        found: list[Path] = []
        moved = False
        for main in mains:
            if not main.is_file():
                moved = True
                continue
            found.append(main)
            found.extend(_ClaudeHome.live_workers(main.parent / session_id / "subagents"))
        return _ClaudeHome.ordered_locations(cwd, session_id, found), moved

    @staticmethod
    def _project_roots() -> tuple[Path, ...]:
        """Track even absent roots; their creation changes a missing answer."""
        return tuple(base / "projects" for base in _ClaudeHome.config_dirs())

    @staticmethod
    def _stamps(
        roots: Sequence[Path],
    ) -> tuple[tuple[str, tuple[int, int, int, int] | None], ...]:
        """Directory identities whose absence is distinct from a readable root."""
        stamps: list[tuple[str, tuple[int, int, int, int] | None]] = []
        for root in roots:
            try:
                stat = root.stat()
            except OSError:
                stamp = None
            else:
                stamp = (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns)
            stamps.append((str(root), stamp))
        return tuple(stamps)


_LOCATION_INDEX = _TranscriptLocationIndex()


class ClaudeCodeAdapter:
    """Introspect Claude Code sessions (the first concrete :class:`AgentAdapter`).

    Stateless: every method is read-only over the filesystem or pure, so one
    shared instance serves every workspace. Filesystem reads are funnelled
    through :class:`_ClaudeHome`; all parsing through :class:`_TranscriptParser`.
    """

    kind = "claude_code"
    remote = False
    resumable = True
    # The queue narrates itself in the transcript (`queue-operation` records).
    reports_queue = True
    # `tool_result` blocks carry a native `is_error`, so a `False` here really
    # does mean the call succeeded. Measured over this host's whole Claude
    # store: 1,067 of 49,505 real `tool_result` blocks across 333 transcripts
    # set it.
    reports_tool_errors = True
    # `claude --help` on 2.1.289 lists exactly these for `--effort`. An unknown
    # level is ignored by the CLI with a warning, so the list is the census.
    efforts: tuple[str, ...] = ("low", "medium", "high", "xhigh", "max")
    native_controls: frozenset[str] = frozenset({"compact", "command"})

    def mint_session_id(self, *, fork: bool = False) -> str:
        """A dashed UUID, the only id form ``--session-id`` accepts; a fork takes one too."""
        del fork
        return str(uuid.uuid4())

    def launch_decoration(self, session_id: str, *, resume: bool = False) -> list[str]:
        """``--session-id <uuid>`` for a fresh session — what makes correlation
        deterministic — or ``--resume <uuid>`` to CONTINUE an existing one.
        Plain ``--resume`` keeps the same session id/file (it does NOT
        rotate the id — that needs ``--fork-session``), so pinning
        ``agent_session_id`` to the resumed id stays correct by construction."""
        if resume:
            return ["--resume", session_id]
        return ["--session-id", session_id]

    def fork_decoration(self, source_session_id: str, *, native: bool = False) -> list[str]:
        """``--resume <id> --fork-session``, beside the launch's own ``--session-id``.

        Measured 2.1.318: Claude accepts ``--session-id`` with ``--resume`` only
        when ``--fork-session`` is present. The copy is written under the new
        id in the launch's cwd, even from another worktree of the same repo, so
        the minted id stays the transcript's address.

        Args:
            source_session_id: The session whose conversation is copied.
            native: Unused; both launch shapes take the same tokens.

        Returns:
            The three tokens.
        """
        del native
        return ["--resume", source_session_id, "--fork-session"]

    def model_decoration(self, model: str, *, native: bool = False) -> list[str]:
        """``--model <id>`` — Claude Code's per-launch model selector."""
        del native
        return ["--model", model]

    def prompt_decoration(self, prompt: str) -> list[str]:
        """The prompt as the trailing positional, so Claude boots already working on it."""
        return [prompt]

    def effort_decoration(self, effort: str) -> list[str]:
        """``--effort <level>``, accepted by both the interactive TUI and ``-p``."""
        return ["--effort", effort]

    def offline_decoration(self) -> list[str]:
        """``--disallowedTools WebFetch,WebSearch`` — Claude Code's flag for
        dropping the two network-facing built-in tools."""
        return ["--disallowedTools", "WebFetch,WebSearch"]

    def telemetry_env(self) -> dict[str, str]:
        """Claude Code's native-telemetry switch: the master
        enable plus the OTLP exporter selection for its metrics + logs. The
        OTLP *endpoint/headers* ride in from ``TelemetryConfig.derive_env``, so
        with all three present Claude Code streams its own token-usage/cost/tool
        metrics and ``api_request`` events straight to LangFuse. Spans (TTFT) are
        a beta opt-in — set ``OTEL_TRACES_EXPORTER=otlp`` +
        ``CLAUDE_CODE_ENHANCED_TELEMETRY_BETA=1`` via the agent's ``env`` — kept
        out of the default because the beta schema can shift between releases."""
        return {
            "CLAUDE_CODE_ENABLE_TELEMETRY": "1",
            "OTEL_METRICS_EXPORTER": "otlp",
            "OTEL_LOGS_EXPORTER": "otlp",
        }

    # Claude Code exposes NO CLI model enumeration — model discovery is the
    # interactive ``/model`` picker only (there is no ``claude --list-models``).
    # Its tier ALIASES, however, are the stable public ``--model`` vocabulary:
    # each re-points to the current model for that tier every release (a new
    # Opus keeps ``opus``), so offering them never goes stale the way a dated
    # id would — exactly the "don't hard-code model ids" goal. A full id or a
    # gateway model still works (forwarded verbatim); a deployment that wants a
    # different set pins ``AgentSpec.models`` in config, which the resolver
    # prefers over this default.
    #
    # An alias never goes stale, but this TUPLE does, the day the vendor adds a
    # tier — and nothing fails when it happens, because a short list of valid
    # aliases is indistinguishable from a complete one. ``claude --help``'s own
    # ``--model`` prose is the census; re-read it on a major release rather than
    # trusting this line. Ordered most- to least-capable.
    #
    # **There is no native enumeration to prefer over this, and that was
    # MEASURED rather than assumed (2.1.274, 2026-09-17).** Three candidates
    # were probed and all three refuse: the stream-json ``system/init`` frame
    # carries the session's CURRENT ``model`` and no catalog; the binary's
    # ``supportedModels`` is an SDK HOST DELEGATE (``supportedModels: () =>
    # Promise.resolve(typeof Q === "function" ? Q() : Qt.models)``), so the
    # embedding application supplies that list and a client launching the CLI
    # has nobody to ask; and there is no ``--list-models`` or model subcommand
    # on the CLI at all. So this tuple is the maintained fallback by necessity,
    # not by preference — do not re-open it from the SDK's documentation, which
    # describes a surface only an SDK host can reach.
    _MODEL_ALIASES: tuple[str, ...] = ("fable", "opus", "sonnet", "haiku")

    def available_models(self, command: str) -> tuple[str, ...]:
        """Claude Code's stable tier aliases (``fable``/``opus``/``sonnet``/``haiku``).

        Not read from the CLI (none enumerates models); the aliases are the
        provider's durable ``--model`` vocabulary, so this is a mechanism
        default, not a hard-coded dated id. Overridden by ``AgentSpec.models``.
        """
        del command
        return self._MODEL_ALIASES

    def tool_version(self, command: str) -> str | None:
        """``claude --version``, recorded verbatim (on-host: ``2.1.226 (Claude
        Code)`` — the product name rides along and is kept, since trimming it
        would be interpreting the vendor's format)."""
        return AgentVersionProbe.version(command, "--version")

    def locate_transcripts(self, cwd: Path, session_id: str) -> list[Path]:
        """Every transcript file for this session through the shared location index.

        The cached dependencies include missing/empty subagent roots, known
        project roots and every discovered nested worker directory, so creating
        the first file, adding a nested workflow worker, deleting a worker or
        relocating a main transcript invalidates immediately. Warm reads only
        stat those paths. The bounded revalidation handles the unavoidable
        unknown root — an existing unrelated project folder that later gains the
        same session id — without making absence permanent or bringing a
        host-wide glob back to the ordinary poll path.
        """
        try:
            return _LOCATION_INDEX.locate(cwd, session_id)
        except OSError as exc:  # best-effort: a scan failure must not break peek
            logger.debug("locate_transcripts({}, {}) failed: {}", cwd, session_id, exc)
            return []

    def transcript_root(self, path: Path) -> Path | None:
        """The config dir of the cascade that holds ``path``: ``<root>/projects/…``
        is Claude Code's layout under every root, so the host copy keeps the
        same shape under its own root."""
        return containing_root(path, _ClaudeHome.config_dirs())

    def transcript_home(self) -> Path | None:
        """Where Claude Code writes: the first ``CLAUDE_CONFIG_DIR`` entry, else ``~/.claude``."""
        override = config_dir_override("CLAUDE_CONFIG_DIR")
        raw = override if override is not None else os.environ.get("CLAUDE_CONFIG_DIR", "")
        first = next((part.strip() for part in raw.split(",") if part.strip()), "")
        return Path(first).expanduser() if first else Path.home() / ".claude"

    def discover_sessions(self, cwd: Path, *, exclude_id: str | None = None) -> list[str]:
        """Session ids of transcripts whose recorded cwd is ``cwd`` but that Grove
        didn't launch (out-of-band discovery).

        Scans only the forward-encoded candidate folder per config dir (one
        directory listing — bounded), and confirms each by the in-line ``cwd``
        rather than trusting the lossy folder name. Excludes ``exclude_id`` (the
        Grove-launched session) so only the user's hand-started ``claude`` runs
        surface. Best-effort: returns ``[]`` on any error.
        """
        try:
            return _ClaudeHome.discover(cwd, exclude_id=exclude_id)
        except OSError as exc:
            logger.debug("discover_sessions({}) failed: {}", cwd, exc)
            return []

    def discover_births(
        self, cwd: Path, *, exclude_id: str | None = None
    ) -> list[tuple[str, datetime | None, float]]:
        """``(session_id, birth, mtime)`` for discovered sessions — the cheap
        adoption pre-filter. Birth rides out of the same bounded head read
        ``discover_sessions`` already does; no full transcript parse. Best-effort:
        ``[]`` on any error."""
        try:
            return [
                (sid, birth, mtime)
                for sid, _path, mtime, birth in _ClaudeHome.discover_paths(
                    cwd, exclude_id=exclude_id
                )
            ]
        except OSError as exc:
            logger.debug("discover_births({}) failed: {}", cwd, exc)
            return []

    def discover_all(self) -> tuple[SessionRef, ...]:
        """Every session across every folder in the projects cascade — the
        host-wide catalog scan (never the 2 s poll; see
        ``_ClaudeHome.discover_all`` for why this must stay separate from
        ``discover_paths``). Best-effort: ``()`` on any error."""
        try:
            return _ClaudeHome.discover_all()
        except OSError as exc:
            logger.debug("discover_all() failed: {}", exc)
            return ()

    def list_sessions(self, cwd: Path) -> list[SessionSummary]:
        """Metadata-only summaries for every session in ``cwd``, newest-first.

        One bounded head read per main transcript; no full parser construction.
        Parse products (activity/title/last prompt) stay ``None``. Best-effort:
        a session whose head cannot be read still lists with empty metadata.
        """
        try:
            scanned = _ClaudeHome.discover_paths(cwd)
        except OSError as exc:
            logger.debug("list_sessions({}) failed: {}", cwd, exc)
            return []
        return [self._summarize(sid, path, mtime) for sid, path, mtime, _ in scanned]

    def session_summary(
        self, cwd: Path, session_id: str, *, full: bool = False
    ) -> SessionSummary | None:
        """One known session's row, found by UUID even after Claude Code has
        RE-HOMED its transcript — the relocation-tolerant read.

        Reuses :meth:`locate_transcripts` (the UUID glob), so it costs one glob
        per config dir and never walks the store the way ``discover_all`` does.
        The main transcript leads that list, and it is the only file a summary
        describes — sub-agent files are sidechain detail, the same scope
        ``list_sessions`` keeps. Best-effort: ``None`` when nothing is on disk.
        """
        paths = self.locate_transcripts(cwd, session_id)
        main = next((p for p in paths if p.stem == session_id), None)
        if main is None:
            return None
        try:
            mtime = main.stat().st_mtime
        except OSError:  # vanished between the glob and the stat
            return None
        if full:
            return self._summarize_full(session_id, main, mtime)
        return self._summarize(session_id, main, mtime)

    def read_turns(
        self, cwd: Path, session_id: str, *, last: int | None = None
    ) -> tuple[SessionTurn, ...]:
        """The session's rendered turns, oldest first, windowed by ``last``.

        Folder-owned for the reason ``read_messages`` is: an outer memo keyed on
        a stat signature invalidates on any appended byte, and the rebuild then
        re-renders every historical turn — O(history) per append on a file that
        only ever grows. ``last`` is applied HERE, as a slice over the complete
        tuple, so it is part of no cache key and two clients asking for
        different windows share one projection.
        """
        paths = self.locate_transcripts(cwd, session_id)
        return window_turns(self._turns(paths), last)

    def read_messages(self, cwd: Path, session_id: str) -> tuple[AgentMessage, ...]:
        """The session's agentic-loop spine — the lineage-preserving
        message list ``read_turns`` / ``transcript_digest`` project from, and the
        seam downstream fleet / trace / final-result consumers read. Reads the
        main + sub-agent transcripts, so sub-agent messages ride with their
        ``is_sidechain`` / ``parent_tool_use_id`` / ``thread_id`` lineage set."""
        paths = self.locate_transcripts(cwd, session_id)
        # The folder owns this immutable projection and its byte accounting. An
        # outer ResultMemo would re-size the complete tuple after every append,
        # turning an O(delta) normalization back into an O(history) graph walk.
        return self._messages(paths)

    def final_result(self, cwd: Path, session_id: str) -> FinalResult | None:
        """The session's terminal outcome — a projection of
        :meth:`read_messages`, never a second parser."""
        return final_result_from_messages(self.read_messages(cwd, session_id))

    def latest_todo(self, cwd: Path, session_id: str) -> TodoList | None:
        """The session's current todo/checklist state.

        The Task system keeps its board on disk (:class:`_ClaudeTasks`), so that
        is read first and read WHOLE: the board is the list, where the transcript
        holds only the mutations one participant made to it and no deletion at
        all. The transcript projection stays as the answer for everything the
        board does not cover — a ``TodoWrite`` session (no board), a session that
        never called a Task tool, a board this process cannot reach — so nothing
        that reported a checklist before stops reporting one.

        Memoized on the board files' own stat signature, exactly like the
        transcript projections: a task edited in place, added or deleted all move
        it, so the ~1 Hz activity poll costs one ``stat`` per task file while the
        list stands still.
        """
        paths = self.locate_transcripts(cwd, session_id)
        board = _ClaudeTasks.locate(session_id, team=_ClaudeHome.team_name(paths))
        if board:
            return _MEMO.get_or_compute(
                ("task-board", str(board[0].parent)), board, lambda: _ClaudeTasks.read(board)
            )
        return _MEMO.get_or_compute(
            ("transcript-todo", str(cwd), session_id),
            paths,
            lambda: latest_todo_from_messages(self.read_messages(cwd, session_id)),
        )

    def pending_queue(self, cwd: Path, session_id: str) -> tuple[QueuedMessage, ...]:
        """What Claude Code is still holding for this session, oldest first.

        Folded from the ``queue-operation`` records the transcript already
        carries, through the SAME incremental read every other projection here
        uses — no new file, no new scan, and one ``stat`` on an idle session.

        Projected through the FOLDER (:class:`_QueueFolder`) rather than built
        from ``_read``: the ~1 Hz activity tick asks every workspace on the host
        for its queue depth, and ``_read`` hands back the whole record history
        for a parser to walk each time. Here the fold advanced on admission, so
        an unchanged transcript costs a ``stat`` and a changed one costs its
        appended records — the same shape ``parse_activity`` already has.
        """
        paths = self.locate_transcripts(cwd, session_id)
        return _MEMO.get_or_compute(
            ("queue", str(cwd), session_id),
            paths,
            lambda: _TRANSCRIPTS.project(
                paths,
                lambda folder: (cast(_RecordFolder, folder).pending_queue(), None),
            ),
        )

    def latest_task(self, cwd: Path, session_id: str) -> str | None:
        """The session's task text, uncapped — the same
        :meth:`_TranscriptParser.current_task_text` selection
        :meth:`parse_activity` caps onto ``AgentActivity.current_task``.

        Rides the same incremental record read + stat-signature memo every
        other projection here does, so it costs a ``stat`` on an unchanged
        transcript and only the appended bytes on a live one.
        """
        paths = self.locate_transcripts(cwd, session_id)
        return _MEMO.get_or_compute(
            ("task", str(cwd), session_id),
            paths,
            lambda: _TranscriptParser(self._read(paths)).current_task_text(),
        )

    @staticmethod
    def project_mcp_servers(cwd: Path) -> tuple[str, ...]:
        """Server names the worktree's committed ``.mcp.json`` registers.

        A read-only projection of the same scan :meth:`session_controls` uses,
        surfaced publicly (rather than left inside ``_ClaudeControls``) because
        the container trust stamp pre-approves this exact list before the
        container starts — a per-folder approval nobody is there to give
        interactively. The USER-scoped registry is deliberately not included:
        it names host commands a container cannot run, which is why the seed
        drops it wholesale. Deliberately NOT on ``AgentAdapter`` — that seam is
        the normalized session-read surface, and this is a launch-time fact
        about one tool's project config.
        """
        return _ClaudeControls.mcp_server_names(cwd / _ClaudeControls.PROJECT_MCP_FILENAME)

    def session_controls(self, cwd: Path, session_id: str) -> SessionControls:
        """Enumerate the session's input controls — a filesystem scan.

        Delegates the whole scan to :class:`_ClaudeControls` (all the ``.claude``
        path logic has one home, like ``_ClaudeHome`` for transcripts). Fills only
        the filesystem-scanned lists; the model catalog / permission posture are
        the manager's to add. ``session_id`` is unused — the controls surface is a
        property of the worktree, not the specific session — but stays in the
        signature per the seam contract. Best-effort: an empty surface on any
        error, never raises."""
        del session_id
        try:
            return _ClaudeControls.scan(cwd)
        except OSError as exc:  # best-effort: a scan hiccup must not break the panel
            logger.debug("session_controls({}) failed: {}", cwd, exc)
            return SessionControls.empty()

    # ── fleet reader ──────────────────────────────────────────────────────────
    def fleet_activity(
        self, cwd: Path, session_id: str
    ) -> list[tuple[AgentSession, AgentActivity]]:
        """Per-sub-agent identity + point-in-time activity for this session's
        in-session fleet — the itemized counterpart to the bare
        ``AgentActivity.active_subagents`` COUNT (unchanged; still derived by
        ``_SubagentFleet`` inside :meth:`parse_activity`, whose foreground-vs-
        background closing rule this does not touch).

        Builds on the already-normalized spine (:meth:`read_messages`) —
        never a second transcript re-read. A sidechain ``AgentMessage`` already
        carries ``thread_id`` (Claude's ``agentId``); grouping by it recovers
        one worker's own ordered turns. Each thread's own tail then gives its
        status — the ``AgentMessage`` analogue of the main thread's tail rule,
        read off content-block SHAPE (an assistant reply ending in a
        ``tool_use`` block is exactly when Claude's own ``stop_reason`` would
        read ``"tool_use"``) since the spine deliberately omits the raw
        ``stop_reason``. Identity comes from the sidecar ``.meta.json``
        (:meth:`_ClaudeHome.read_subagent_meta`), preferring ``name`` then
        ``agentType`` then a truncated first-task-prompt fallback (a Workflow
        worker's sparse meta carries neither name nor description),
        never fabricated. Only the in-session sidechain fleet is covered
        here; a CLI ``--bg`` background session is a separate top-level
        session Grove would track like any other, not a sub-agent thread.

        Returns ``()`` when the session spawned no sub-agents (no
        ``subagents/`` dir anywhere under it — the glob is recursive,
        so a Workflow worker nested under ``subagents/workflows/wf_<id>/``
        is covered too) — the common case, cheap: no message read is paid.
        """
        subagent_paths = {
            p.stem: p for p in self.locate_transcripts(cwd, session_id) if "subagents" in p.parts
        }
        if not subagent_paths:
            return []
        by_thread: dict[str, list[AgentMessage]] = {}
        for msg in self.read_messages(cwd, session_id):
            if msg.is_sidechain and msg.thread_id:
                by_thread.setdefault(msg.thread_id, []).append(msg)

        out: list[tuple[AgentSession, AgentActivity]] = []
        for thread_id, thread_messages in by_thread.items():
            if not thread_messages:
                continue
            path = subagent_paths.get(f"agent-{thread_id}")
            meta = _ClaudeHome.read_subagent_meta(path) if path is not None else {}
            # Identity prefers the teammate's own chosen `name` over
            # `agentType` — a Workflow worker's sparse meta carries neither,
            # degrading further to `_fallback_description` below.
            name = meta.get("name")
            agent_type = meta.get("agentType")
            title = name if isinstance(name, str) and name else None
            if title is None and isinstance(agent_type, str) and agent_type:
                title = agent_type
            description = meta.get("description")
            spawn = meta.get("toolUseId")
            out.append(
                (
                    AgentSession(
                        session_id=thread_id,
                        transcript_path=path,
                        adapter_kind=self.kind,
                        provenance="fs_discovered",
                        tmux_window=None,
                        parent_session_id=session_id,
                        spawn_tool_use_id=spawn if isinstance(spawn, str) and spawn else None,
                    ),
                    self._fleet_thread_activity(
                        thread_messages,
                        title=title,
                        current_task=(
                            description
                            if isinstance(description, str) and description
                            else self._fallback_description(thread_messages)
                        ),
                    ),
                )
            )
        return out

    @classmethod
    def _fleet_thread_activity(
        cls, messages: Sequence[AgentMessage], *, title: str | None, current_task: str | None
    ) -> AgentActivity:
        """One sub-agent's own metrics, folded from its messages in the exact
        shape :meth:`_TranscriptParser.activity` folds the main thread's — same
        cache-into-``tokens_in`` convention, same last-non-empty-wins ``model``."""
        human_turns = 0
        assistant_replies = 0
        tool_calls = 0
        model: str | None = None
        tokens_in = 0
        tokens_out = 0
        for msg in messages:
            if msg.role == "user":
                human_turns += 1
            elif msg.role == "assistant":
                assistant_replies += 1
                tool_calls += len(msg.tool_names())
                model = msg.model or model
                if msg.usage is not None:
                    tokens_in += (
                        (msg.usage.input or 0)
                        + (msg.usage.cache_creation or 0)
                        + (msg.usage.cache_read or 0)
                    )
                    tokens_out += msg.usage.output or 0
        return AgentActivity(
            state=cls._fleet_tail_state(messages[-1]),
            title=title,
            current_task=current_task,
            human_turns=human_turns,
            assistant_replies=assistant_replies,
            tool_calls=tool_calls,
            model=model,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            last_event_at=messages[-1].timestamp,
            started_at=messages[0].timestamp,
        )

    @staticmethod
    def _fleet_tail_state(tail: AgentMessage) -> AgentActivityState:
        """One sub-agent's status from its tail message's block SHAPE — the
        ``AgentMessage`` analogue of ``_TranscriptParser._tail_state``. A fresh
        task or a just-returned tool result is the worker's move (WORKING); an
        assistant reply ending in an unresolved question tool is BLOCKED (rare
        for a sub-agent, but a real transcript-visible signal, same rule as the
        main thread); ending in any other ``tool_use`` is WORKING (mid tool
        loop); plain trailing text is WAITING (the worker's own turn closed)."""
        if tail.role != "assistant":
            return AgentActivityState.WORKING
        tool_calls = [b for b in tail.content if b.type == "tool_use"]
        if not tool_calls:
            return AgentActivityState.WAITING
        if any(AgentQuestion.recognizes(b.tool_name) for b in tool_calls if b.tool_name):
            return AgentActivityState.BLOCKED
        return AgentActivityState.WORKING

    @staticmethod
    def _fallback_description(messages: Sequence[AgentMessage]) -> str | None:
        """The truncated initial task prompt — used only when the ``.meta.json``
        sidecar is missing/malformed and carries no ``description``."""
        for msg in messages:
            if msg.role == "user":
                text = msg.text()
                return _truncate(text, _TASK_TEXT_CAP) if text.strip() else None
        return None

    def subagent_turns(
        self, cwd: Path, session_id: str, thread_id: str, *, last: int | None = None
    ) -> tuple[SessionTurn, ...]:
        """One sub-agent thread's own conversation, oldest first — the turns
        sibling of :meth:`fleet_activity`.

        A fleet row's ``session_id`` (used e.g. as the webapp's fleet-child
        transcript route param) IS the Claude sub-agent thread id
        (``agentId``) — never a top-level session id, since ``discover_paths``
        deliberately skips ``subagents/``. So no listing anywhere ever carries
        it, and the normal ``read_turns(cwd, thread_id)`` lookup always misses.
        This reads the ALREADY-normalized spine (:meth:`read_messages`, no
        second parser), filters to the one thread, and projects it through the
        SAME turn-builder the main thread uses
        (:meth:`_TranscriptParser._turns_from_messages`) so a fleet child's
        turns render with identical rules (question/file-edit/todo
        structuring). A thread that has SETTLED out of the live spine
        (:meth:`_ClaudeHome.live_workers`) is read from its own file alone, so
        drilling into a finished worker keeps working for as long as Claude
        Code keeps the file; an unknown ``thread_id`` degrades to ``()``,
        never raises.
        """
        thread_messages = [
            msg
            for msg in self.read_messages(cwd, session_id)
            if msg.is_sidechain and msg.thread_id == thread_id
        ]
        if not thread_messages:
            settled = _ClaudeHome.locate_worker(session_id, thread_id)
            if settled is None:
                return ()
            # One fold per settled file, LRU-bounded like any other: a reader
            # pays this worker's parse once, never the whole session's.
            thread_messages = [
                msg for msg in self._messages([settled]) if msg.thread_id == thread_id
            ]
        if not thread_messages:
            return ()
        return _TranscriptParser._turns_from_messages(
            thread_messages, last=last, include_sidechain=True
        )

    def parse_activity(self, cwd: Path, session_id: str) -> AgentActivity:
        paths = self.locate_transcripts(cwd, session_id)
        return _MEMO.get_or_compute(
            ("activity", str(cwd), session_id),
            paths,
            lambda: _TRANSCRIPTS.project(
                paths,
                lambda folder: (cast(_RecordFolder, folder).activity(), None),
            ),
        )

    def transcript_digest(self, cwd: Path, session_id: str) -> OrderedDigest:
        paths = self.locate_transcripts(cwd, session_id)
        return _MEMO.get_or_compute(
            ("digest", str(cwd), session_id),
            paths,
            lambda: _TranscriptParser(self._read(paths)).digest(),
        )

    @staticmethod
    def configure_caches(cfg: TranscriptCacheConfig) -> None:
        """Resize the process-owned caches without replacing their locks."""
        _TRANSCRIPTS.configure(
            max_retained_bytes=cfg.max_retained_bytes, max_source_bytes=cfg.max_source_bytes
        )
        _MEMO.configure(maxsize=cfg.memo_max_entries, max_bytes=cfg.memo_max_bytes)

    @staticmethod
    def clear_caches() -> None:
        """Drop the incremental transcript cache + derived-result memo.

        A test seam (module-level caches outlive per-test tmp dirs) and an
        operational escape hatch; never needed on the hot path."""
        _TRANSCRIPTS.clear()
        _MEMO.clear()
        _LOCATION_INDEX.clear()

    # ── internal ──────────────────────────────────────────────────────────
    def _summarize(self, session_id: str, path: Path, mtime: float) -> SessionSummary:
        """One metadata-only listing row, from one bounded transcript head read."""
        return self._summarize_uncached(session_id, path, mtime)

    def _summarize_uncached(self, session_id: str, path: Path, mtime: float) -> SessionSummary:
        cwd, birth, branch, first_prompt = _ClaudeHome._head_cwd_and_birth(path)
        try:
            size_bytes = path.stat().st_size
        except OSError:
            size_bytes = 0
        return SessionSummary(
            session_id=session_id,
            adapter_kind=self.kind,
            transcript_path=path,
            cwd=cwd,
            created_at=birth,
            modified_at=(datetime.fromtimestamp(mtime, tz=UTC) if mtime > 0 else None),
            size_bytes=size_bytes,
            git_branch=branch,
            first_prompt=first_prompt,
        )

    def _summarize_full(self, session_id: str, path: Path, mtime: float) -> SessionSummary:
        """One identity-keyed row, with the parse products an explicit read earns."""
        return _MEMO.get_or_compute(
            ("summary-full", session_id, str(path)),
            [path],
            lambda: self._summarize_full_uncached(session_id, path, mtime),
        )

    def _summarize_full_uncached(self, session_id: str, path: Path, mtime: float) -> SessionSummary:
        parser = _TranscriptParser(self._read([path]))
        try:
            size_bytes = path.stat().st_size
        except OSError:
            size_bytes = 0
        activity = parser.activity()
        return SessionSummary(
            session_id=session_id,
            adapter_kind=self.kind,
            transcript_path=path,
            cwd=parser.recorded_cwd(),
            created_at=parser.created_at(),
            modified_at=(datetime.fromtimestamp(mtime, tz=UTC) if mtime > 0 else None),
            size_bytes=size_bytes,
            git_branch=parser.git_branch(),
            title=activity.title,
            first_prompt=parser.first_human_text(),
            last_prompt=parser.last_prompt_text(),
            activity=activity,
        )

    @staticmethod
    def _read(paths: Sequence[Path]) -> list[_Record]:
        """The time-ordered raw snapshot for record-only projections.

        The folder stamps delivery and maintains the sort incrementally. This
        remains a list because activity and queue folds genuinely consume the
        records, but it no longer mutates shared records or sorts their full
        history on each caller.
        """
        return _TRANSCRIPTS.read(paths)

    @staticmethod
    def _turns(paths: Sequence[Path]) -> tuple[SessionTurn, ...]:
        """The folder's complete turn projection, under the fold lock."""
        return _TRANSCRIPTS.project(
            paths,
            lambda folder: cast(_RecordFolder, folder).turn_projection(),
        )

    @staticmethod
    def _messages(paths: Sequence[Path]) -> tuple[AgentMessage, ...]:
        """The folder's cached frozen spine snapshot.

        ``TranscriptCache.project`` holds the fold lock through this projection,
        so a split-block replacement cannot race a reader collecting pointers.
        The retained tuple contains pointers only; the records' immutable payloads
        were charged on admission by ``_RecordFolder.add``.
        """
        return _TRANSCRIPTS.project(
            paths,
            lambda folder: cast(_RecordFolder, folder).message_projection(),
        )


def _stamp_deliveries(records: list[_Record]) -> None:
    """Stamp every queued message with the instant it was DELIVERED, walking in
    FOLD order — which is file order, and must run before the sort.

    A ``queued_command``'s own timestamp is when the human hit enter, not when
    the harness injected it: measured on real transcripts it equals the enqueue
    op's timestamp on 2358/2517 records, while the attachment's file POSITION is
    after that op on 2517/2517. Sorting by it files a message sent 42 s earlier
    back among the assistant work that answered the PREVIOUS prompt — a causal
    lie in the rendered transcript, and the kind a reader trusts.

    Position is therefore the only honest delivery signal, and the newest
    timestamp seen before the record is how a position becomes a sort key: it is
    the preceding ``remove``/``dequeue`` op's own clock, which is exactly when
    the harness popped the message. The send instant is not discarded — it rides
    on as :attr:`_Record.timestamp` and reaches the wire as ``sent_at``.
    """
    newest: datetime | None = None
    for rec in records:
        if rec.is_queued:
            rec.stamp_delivery(newest)
            continue
        ts = rec.timestamp
        if ts is not None and (newest is None or ts > newest):
            newest = ts


def _sort_key(rec: _Record) -> tuple[float, int]:
    ts = rec.delivered_at
    # Records without a timestamp keep their parse position via the index, sorting
    # stably rather than jumping to the epoch.
    return (ts.timestamp() if ts is not None else 0.0, rec.index)


class _RecordFolder:
    """Incrementally folds Claude records and their frozen normalized messages.

    The transcript cache serializes every call into this class. Its mutable raw
    records therefore never escape as a shared working surface: a split-block
    continuation replaces the one kept record, rather than mutating it beneath a
    snapshot already serving another reader. The old frozen ``AgentMessage``
    remains valid; only the amended record is normalized again.

    ``_ordered`` is maintained by timestamp at admission, rather than re-sorting
    the complete history for each projection. A returned message tuple still
    costs O(N) references — an immutable tuple must contain every pointer — but
    no old payload is converted or walked after the first normalization.
    """

    __slots__ = (
        "_activity",
        "_activity_dirty",
        "_boundaries",
        "_boundary_previous_totals",
        "_by_key",
        "_index",
        "_last_boundary_total",
        "_messages_dirty",
        "_messages_snapshot",
        "_newest_timestamp",
        "_ordered",
        "_ordered_keys",
        "_queue",
        "_queue_dirty",
        "_seen_lines",
        "_summaries",
        "_turns",
        "_unique",
        "_unique_slots",
    )

    def __init__(self) -> None:
        self._seen_lines: set[str] = set()
        self._activity = _ActivityFolder()
        self._activity_dirty = False
        self._queue = _QueueFolder()
        self._queue_dirty = False
        self._by_key: dict[tuple[str, str], _Record] = {}
        self._unique: list[_Record] = []
        self._unique_slots: dict[int, int] = {}
        self._ordered: list[_Record] = []
        self._ordered_keys: list[tuple[float, int]] = []
        self._index = 0
        self._newest_timestamp: datetime | None = None
        self._summaries: dict[str, str] = {}
        self._boundaries: dict[str, _Record] = {}
        self._boundary_previous_totals: dict[str, int] = {}
        self._last_boundary_total = 0
        self._messages_snapshot: tuple[AgentMessage, ...] = ()
        self._messages_dirty = True
        self._turns: TurnProjection[TaskBoard] = TurnProjection(
            render=_TranscriptParser.render_turn_span,
            starts_turn=_TranscriptParser.starts_turn,
            fork_carry=_fork_board,
        )

    def add(self, raw: dict[str, Any], source: str) -> tuple[Any, ...]:
        """Fold one raw line and return every newly retained object graph root.

        ``TranscriptCache`` accounts these roots incrementally. Returning both a
        new record and its frozen message is essential: otherwise the cache sees
        only source bytes while the normalized wire history grows unbounded.

        Always returns a tuple, never ``None`` — a resume/fork replay drops the
        line and retains nothing, and the empty tuple says so exactly. Returning
        ``None`` here would hit ``TranscriptCache``'s legacy fallback for folders
        that report no roots at all, which conservatively charges the WHOLE
        discarded raw dict against the budget for every dropped duplicate line —
        a real cost on a resumed session replaying its own history.
        """
        _prune_tool_use_result(raw)
        rec = _Record(raw=raw, index=self._index)
        self._index += 1
        uid = rec.uuid
        if uid is not None:
            if uid in self._seen_lines:
                return ()
            self._seen_lines.add(uid)
        self._messages_dirty = True
        key = (source, rec.dedup_key)
        kept = self._by_key.get(key)
        if kept is not None:
            replacement = kept.with_continuation(rec)
            self._replace(key, kept, replacement)
            self._mark_dirty()
            return (replacement, *self._normalize(replacement))

        self._stamp_delivery(rec)
        self._by_key[key] = rec
        self._unique_slots[id(rec)] = len(self._unique)
        self._unique.append(rec)
        self._insert_ordered(rec)
        if self._ordered[-1] is rec:
            self._activity.add(rec)
            self._queue.add(rec)
        else:
            # An out-of-order arrival invalidates both folds for the same reason:
            # each is a sequence of ops whose ORDER decides the result.
            self._mark_dirty()

        boundary_uuid = rec.uuid
        if rec.is_compact_boundary and boundary_uuid:
            previous = self._last_boundary_total
            self._boundary_previous_totals[boundary_uuid] = previous
            boundary = rec.compaction_boundary(
                summary=self._summaries.get(boundary_uuid, ""), previous_total=previous
            )
            rec = rec.with_compaction(boundary)
            self._replace(key, self._by_key[key], rec)
            self._activity_dirty = True
            self._boundaries[boundary_uuid] = rec
            total = rec.cumulative_dropped_tokens
            if total is not None:
                self._last_boundary_total = total
        elif rec.is_compact_summary:
            parent = rec.raw.get("parentUuid")
            if isinstance(parent, str) and rec.text().strip():
                self._summaries[parent] = rec.text()
                refreshed = self._refresh_boundary(parent)
                return (rec, *self._normalize(rec), *refreshed)

        return (rec, *self._normalize(rec))

    def records(self) -> list[_Record]:
        """The cache-locked time-ordered records for record-derived projections.

        ``TranscriptCache.read`` makes the caller snapshot; returning the owned
        list here avoids copying all history once per appended line merely so the
        generic cache can detect an appender's retained root.
        """
        return self._ordered

    def messages(self) -> tuple[AgentMessage, ...]:
        """The time-ordered immutable spine, rebuilt only after a folder mutation."""
        if not self._messages_dirty:
            return self._messages_snapshot
        messages: list[AgentMessage] = []
        for rec in self._ordered:
            ready, message = rec.cached_message()
            if not ready:
                # A direct fixture can construct records outside the folder, but
                # a cache-owned record reaches here ready. Keep the defensive
                # fallback local rather than allowing a partial tuple.
                self._normalize(rec)
                _, message = rec.cached_message()
            if message is not None:
                messages.append(message)
        self._messages_snapshot = tuple(messages)
        self._messages_dirty = False
        return self._messages_snapshot

    def _stamp_delivery(self, rec: _Record) -> None:
        if rec.is_queued:
            rec.stamp_delivery(self._newest_timestamp)
            return
        timestamp = rec.timestamp
        if timestamp is not None and (
            self._newest_timestamp is None or timestamp > self._newest_timestamp
        ):
            self._newest_timestamp = timestamp

    def _insert_ordered(self, rec: _Record) -> None:
        key = _sort_key(rec)
        position = bisect_right(self._ordered_keys, key)
        self._ordered_keys.insert(position, key)
        self._ordered.insert(position, rec)

    def _replace(self, key: tuple[str, str], old: _Record, new: _Record) -> None:
        self._by_key[key] = new
        slot = self._unique_slots.pop(id(old))
        self._unique[slot] = new
        self._unique_slots[id(new)] = slot
        order_key = _sort_key(old)
        position = bisect_right(self._ordered_keys, order_key) - 1
        # ``index`` is unique, so the key identifies exactly one entry.
        self._ordered[position] = new

    def _mark_dirty(self) -> None:
        """Invalidate both order-dependent folds after an out-of-order mutation."""
        self._activity_dirty = True
        self._queue_dirty = True

    def activity(self) -> AgentActivity:
        """The current activity without a whole-history record walk on append."""
        if self._activity_dirty:
            self._activity = _ActivityFolder()
            for rec in self._ordered:
                self._activity.add(rec)
            self._activity_dirty = False
        return self._activity.activity()

    def pending_queue(self) -> tuple[QueuedMessage, ...]:
        """The harness's outstanding queue, without re-reading history.

        The replay on the dirty path is the same bounded exception
        :meth:`activity` makes: a record that arrived out of timestamp order (or
        a split-block replacement) changes what the op sequence means, and
        replaying is cheaper than teaching the fold to undo itself.
        """
        if self._queue_dirty:
            self._queue = _QueueFolder()
            for rec in self._ordered:
                self._queue.add(rec)
            self._queue_dirty = False
        return self._queue.pending()

    def turns(self) -> tuple[SessionTurn, ...]:
        """The complete turn projection, advanced only over appended messages."""
        return self._turns.turns(self.messages())

    def turn_projection(self) -> tuple[tuple[SessionTurn, ...], None]:
        """The turn tuple, for the ``TranscriptCache.project`` callback shape.

        The rendered turns point at objects already charged when their records
        entered the fold; the tuple itself is caught by the cache's own shallow
        re-measure of this folder, exactly as ``message_projection`` is.
        """
        return (self.turns(), None)

    def message_projection(self) -> tuple[tuple[AgentMessage, ...], None]:
        """The immutable spine, for the ``TranscriptCache.project`` callback shape.

        Each message graph is charged when its raw record enters the folder via
        ``add``'s returned roots. The tuple itself is a NEW container on every
        rebuild (``_messages_dirty``), so the cache charges it by re-measuring
        this folder's own shallow field sizes after the callback returns —
        O(fields), never a walk of the messages it points at.
        """
        return (self.messages(), None)

    def _refresh_boundary(self, uuid: str) -> tuple[Any, ...]:
        old = self._boundaries.get(uuid)
        if old is None:
            return ()
        previous = self._boundary_previous_totals.get(uuid, 0)
        replacement = old.with_compaction(
            old.compaction_boundary(summary=self._summaries[uuid], previous_total=previous)
        )
        key = next(key for key, record in self._by_key.items() if record is old)
        self._replace(key, old, replacement)
        self._activity_dirty = True
        self._boundaries[uuid] = replacement
        return (replacement, *self._normalize(replacement))

    @staticmethod
    def _normalize(rec: _Record) -> tuple[Any, ...]:
        ready, message = rec.cached_message()
        if ready:
            return (message,) if message is not None else ()
        boundary = rec.raw.get(_COMPACTION_BOUNDARY_KEY)
        message = rec.to_message(boundary if isinstance(boundary, CompactionBoundary) else None)
        rec.cache_message(message)
        return (message,) if message is not None else ()


def _fork_board(board: TaskBoard | None) -> TaskBoard:
    """A board the open turn may fold into without touching the frozen carry.

    The open turn is re-rendered on every read, so it must never advance the
    persistent board — a ``TaskUpdate`` would otherwise apply once per poll.
    """
    return TaskBoard() if board is None else board.copy()


_TRANSCRIPTS = TranscriptCache(_RecordFolder)
_MEMO = ResultMemo()
