"""Deliver native filesystem edges from explicit roots without fallback polling."""

from __future__ import annotations

import asyncio
import os
import re
import sys
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Final, cast

from loguru import logger

from grove.core.admission import Admission, AdmissionLimits, BoundedInbox, InboxClosed

_BATCH_EVENT_OVERHEAD_BYTES = 16

#: Directory names skipped by the daemon's default filesystem watch filter and
#: worktree watch-root builder, drawn from common ``.gitignore`` templates.
#: Deliberately omits names that are routinely tracked source directories (such
#: as ``bin``, ``lib``, ``src``, ``vendor``, ``out``, ``site``, ``docs``) and
#: Grove/agent control directories (``.grove``, ``.claude``, ``.codex``).
DEFAULT_IGNORE_DIRS: Final[frozenset[str]] = frozenset(
    {
        # VCS
        ".git",
        ".hg",
        ".svn",
        # JavaScript / TypeScript / Web bundlers & package managers
        "node_modules",
        ".npm",
        ".pnpm-store",
        ".yarn",
        "bower_components",
        ".next",
        ".nuxt",
        ".svelte-kit",
        ".astro",
        ".angular",
        ".expo",
        ".turbo",
        ".parcel-cache",
        ".vite",
        ".webpack",
        ".docusaurus",
        ".vercel",
        ".netlify",
        ".nyc_output",
        "coverage",
        "storybook-static",
        ".storybook-static",
        # Python
        "__pycache__",
        ".venv",
        "venv",
        ".virtualenv",
        ".tox",
        ".nox",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".hypothesis",
        ".pytype",
        ".eggs",
        "htmlcov",
        ".ipynb_checkpoints",
        "site-packages",
        # Build outputs & compiled artifacts (Rust, JVM, C/C++, .NET, Mobile, Dart, Elixir)
        "dist",
        "build",
        "target",
        ".gradle",
        ".mvn",
        "obj",
        "Pods",
        "DerivedData",
        ".build",
        ".swiftpm",
        ".dart_tool",
        ".pub-cache",
        "cmake-build-debug",
        "cmake-build-release",
        "CMakeFiles",
        "_build",
        "deps",
        ".elixir_ls",
        # Infra / Dev tooling / Caches / IDEs / Test outputs
        ".terraform",
        ".terragrunt-cache",
        ".direnv",
        ".cache",
        ".idea",
        ".vs",
        ".vscode-test",
        ".playwright",
        "test-results",
        "playwright-report",
    }
)

#: Basename patterns skipped by :class:`GroveWatchFilter` (bytecode, editor swaps, OS junk).
DEFAULT_IGNORE_ENTITY_PATTERNS: Final[tuple[str, ...]] = (
    r"\.py[cod]$",
    r"\.egg-info$",
    r"\.___jb_...___$",
    r"\.sw[a-p]$",
    r"~$",
    r"^\.\#",
    r"^\.DS_Store$",
    r"^Thumbs\.db$",
    r"^flycheck_",
    r"\.tsbuildinfo$",
)

_IGNORE_ENTITY_REGEXES: Final[tuple[re.Pattern[str], ...]] = tuple(
    re.compile(pattern) for pattern in DEFAULT_IGNORE_ENTITY_PATTERNS
)


def is_ignored_dirname(name: str) -> bool:
    """Whether directory *name* is a generated/cache/dependency directory ignored by default."""
    return name in DEFAULT_IGNORE_DIRS or name.endswith(".egg-info")


def has_ignored_dir_part(relpath: str | Path) -> bool:
    """Whether any parent directory component of worktree-relative *relpath* is ignored."""
    return any(is_ignored_dirname(part) for part in Path(relpath).parent.parts)


class GroveWatchFilter:
    """Root-relative ``watchfiles`` filter over :data:`DEFAULT_IGNORE_DIRS`.

    Checks ignored directory names only *below* the armed root(s), never in
    leading ancestor segments — so a checkout or temp directory living under
    ``/tmp`` or a parent named ``build`` or ``.cache`` is never silenced.
    """

    __slots__ = ("_fallback_dirs", "_prefixes")

    def __init__(self, roots: Iterable[Path] = ()) -> None:
        resolved = tuple(sorted({str(root) for root in roots}, key=len, reverse=True))
        self._prefixes = tuple(
            (root, root if root.endswith(os.sep) else root + os.sep) for root in resolved
        )
        root_parts = {part for root in resolved for part in root.split(os.sep) if part}
        self._fallback_dirs = DEFAULT_IGNORE_DIRS - root_parts

    def __call__(self, _change: object, path: str) -> bool:
        """Return ``True`` if *path* should be reported, ``False`` if ignored."""
        rel: str | None = None
        for root, prefix in self._prefixes:
            if path == root:
                return True
            if path.startswith(prefix):
                rel = path[len(prefix) :]
                break
        if rel is not None:
            parts = [part for part in rel.split(os.sep) if part]
            if any(is_ignored_dirname(part) for part in parts):
                return False
            entity = parts[-1] if parts else ""
        else:
            parts = [part for part in path.lstrip(os.sep).split(os.sep) if part]
            if any(part in self._fallback_dirs or part.endswith(".egg-info") for part in parts):
                return False
            entity = parts[-1] if parts else ""
        return not any(regex.search(entity) for regex in _IGNORE_ENTITY_REGEXES)


type FileChange = tuple[int, str]
type FileWatcher = Callable[..., AsyncIterator[set[FileChange]]]


class FileEventKind(StrEnum):
    """The portable subset of filesystem changes consumers may observe."""

    ADDED = "added"
    MODIFIED = "modified"
    DELETED = "deleted"

    @classmethod
    def from_watchfiles(cls, change: int) -> FileEventKind:
        """Translate watchfiles' stable numeric change code at the boundary."""
        return (cls.ADDED, cls.MODIFIED, cls.DELETED)[change - 1]


@dataclass(frozen=True, slots=True)
class FileEvent:
    """One changed watched file in an admitted upstream batch."""

    kind: FileEventKind
    path: Path


@dataclass(frozen=True, slots=True)
class FileEventBatch:
    """A coherently observed upstream batch of changed explicit roots."""

    events: tuple[FileEvent, ...]


class FileEventRecoveryReason(StrEnum):
    """Why a consumer must reconcile its own filesystem state."""

    OVERLOADED = "overloaded"
    WATCHER_FAILURE = "watcher_failure"


@dataclass(frozen=True, slots=True)
class FileEventRecovery:
    """A watch gap that callers repair by rereading their explicit roots."""

    reason: FileEventRecoveryReason
    reconnects_remaining: int


type FileEventCallback = Callable[[FileEventBatch], None]
type FileEventRecoveryCallback = Callable[[FileEventRecovery], None]


class FileEventSource:
    """Watch explicit paths natively, batch them within budgets, and signal gaps.

    A file root watches its parent non-recursively for atomic replacement. A
    directory root is watched directly and only yields contained paths; it is
    recursive solely when the caller asks. Upstream ``watchfiles`` exposes no
    overflow event, so rejected source batches and watcher errors are explicit
    recovery edges rather than reasons to discover files by polling.
    """

    def __init__(
        self,
        roots: Iterable[Path],
        on_event: FileEventCallback,
        *,
        on_recovery: FileEventRecoveryCallback | None = None,
        limits: AdmissionLimits | None = None,
        recursive: bool = False,
        include_ignored: bool = False,
        max_batch_items: int = 64,
        max_batch_bytes: int = 256 * 1024,
        debounce_ms: int = 50,
        max_age_ms: int = 1_600,
        max_reconnects: int = 2,
        reconnect_delay_seconds: float = 1.0,
        watcher: FileWatcher | None = None,
    ) -> None:
        self._validate(
            max_batch_items=max_batch_items,
            max_batch_bytes=max_batch_bytes,
            debounce_ms=debounce_ms,
            max_age_ms=max_age_ms,
            max_reconnects=max_reconnects,
            reconnect_delay_seconds=reconnect_delay_seconds,
        )
        canonical_roots = tuple(dict.fromkeys(root.resolve() for root in roots))
        if not canonical_roots:
            raise ValueError("at least one watched root is required")
        # A root that does not exist YET is classified as a directory, not a
        # file, and the asymmetry is deliberate. Classification happens once, at
        # construction, while an agent provider creates `<config>/projects` on
        # its first session — routinely after the daemon started. Filed as a
        # file root, that root matched only itself forever (file containment is
        # exact equality), so every transcript later written beneath it was
        # rejected and a fresh profile never indexed a session until restart.
        #
        # Reading it the other way costs nothing, because the directory rule
        # DEGRADES correctly for a path that turns out to be a file: a file is
        # relative to itself, so it is still admitted, and nothing else can be
        # relative to it. Absence is therefore resolved toward the reading that
        # can still be right later.
        self._file_roots = frozenset(
            root for root in canonical_roots if root.exists() and not root.is_dir()
        )
        self._directory_roots = frozenset(
            root for root in canonical_roots if root not in self._file_roots
        )
        self._roots = canonical_roots
        self._on_event = on_event
        self._on_recovery = on_recovery or (lambda _: None)
        self._recursive = recursive
        # Git metadata is an explicit source, but watchfiles' default filter
        # suppresses every .git path. Containment still applies after this opt-in.
        self._include_ignored = include_ignored
        self._max_batch_items = max_batch_items
        self._max_batch_bytes = max_batch_bytes
        self._debounce_ms = debounce_ms
        self._max_age_ms = max_age_ms
        self._max_reconnects = max_reconnects
        self._reconnect_delay_seconds = reconnect_delay_seconds
        self._watcher = watcher or self._default_watcher()
        self._inbox = BoundedInbox[FileEventBatch](limits or AdmissionLimits())
        self._watch_task: asyncio.Task[None] | None = None
        self._delivery_task: asyncio.Task[None] | None = None
        self._closed = False
        self._stopped = False
        self._ready = asyncio.Event()
        self._arming = self._plan_arming()

    @property
    def arming(self) -> tuple[object, ...]:
        """What the native watcher is armed with. Sources with equal keys can share one."""
        return (*self._arming, self._include_ignored, self._on_event)

    def retarget(self, other: FileEventSource) -> None:
        """Admit ``other``'s roots through this watcher, which stays armed.

        Only for an ``other`` with an equal ``arming``: the same paths are
        observed, so only what is ADMITTED changes and no edge is lost.
        """
        self._roots = other._roots
        self._file_roots = other._file_roots
        self._directory_roots = other._directory_roots

    @property
    def roots(self) -> tuple[Path, ...]:
        """Return the canonical file or directory roots this source may report."""
        return self._roots

    @property
    def closed(self) -> bool:
        """Whether shutdown has permanently closed this source."""
        return self._closed

    @property
    def stopped(self) -> bool:
        """Whether the bounded reconnect budget has been exhausted."""
        return self._stopped

    async def start(self) -> None:
        """Start one watcher and one loop-owned delivery task, idempotently."""
        if self._closed:
            raise RuntimeError("file event source is closed")
        if self._watch_task is not None:
            return
        self._inbox.bind()
        self._delivery_task = asyncio.create_task(
            self._deliver(), name="grove-file-events-delivery"
        )
        self._watch_task = asyncio.create_task(self._watch(), name="grove-file-events-watch")

    async def wait_ready(self, timeout: float = 2.0) -> None:
        """Wait for the native watcher to complete its first read cycle."""
        await asyncio.wait_for(self._ready.wait(), timeout=timeout)
        if self._stopped:
            raise RuntimeError("filesystem source failed before readiness")

    async def aclose(self) -> None:
        """Stop both tasks and return accepted pending events to their producer."""
        if self._closed:
            return
        self._closed = True
        self._inbox.close()
        tasks = tuple(task for task in (self._watch_task, self._delivery_task) if task)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _watch(self) -> None:
        reconnects_remaining = self._max_reconnects
        while not self._closed:
            try:
                self._arming = self._plan_arming()
                paths, recursive, pending_ancestors = self._arming
                promoted = await self._run_watchers(
                    paths, recursive, pending_ancestors, reconnects_remaining
                )
                if self._closed:
                    return
                if promoted:
                    # A not-yet-existing root (or intermediate dir) appeared on
                    # disk; re-plan immediately without spending a reconnect.
                    continue
                raise RuntimeError("watchfiles ended unexpectedly")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._recover(FileEventRecoveryReason.WATCHER_FAILURE, reconnects_remaining)
                logger.warning("filesystem watcher failed: {}", exc)
            if reconnects_remaining == 0:
                self._stopped = True
                self._ready.set()
                return
            reconnects_remaining -= 1
            await asyncio.sleep(self._reconnect_delay_seconds)

    def _watch_kwargs(self, paths: frozenset[Path], *, recursive: bool) -> dict[str, object]:
        watch_filter: object = None if self._include_ignored else GroveWatchFilter(paths)
        return {
            "force_polling": False,
            "recursive": recursive,
            "step": self._debounce_ms,
            "debounce": self._max_age_ms,
            "yield_on_timeout": True,
            "rust_timeout": 1000,
            "watch_filter": watch_filter,
        }

    async def _run_watchers(
        self,
        paths: frozenset[Path],
        recursive: bool,
        pending_ancestors: frozenset[Path],
        reconnects_remaining: int,
    ) -> bool:
        """Run the active watcher(s). Returns ``True`` when a pending root appeared."""
        if not pending_ancestors:
            async for changes in self._watcher(
                *sorted(str(path) for path in paths),
                **self._watch_kwargs(paths, recursive=recursive),
            ):
                self._ready.set()
                self._admit_changes(changes, reconnects_remaining)
            return False

        next_hops = self._pending_next_hops()
        absent_roots = frozenset(root for root in self._directory_roots if root not in paths)
        if not paths:
            # All recursive roots are absent: watch only their nearest existing
            # ancestors NON-recursively so a missing dir under `$HOME` never
            # arms recursive inotify watches across the entire home tree.
            async for changes in self._watcher(
                *sorted(str(path) for path in pending_ancestors),
                **self._watch_kwargs(pending_ancestors, recursive=False),
            ):
                self._ready.set()
                self._admit_changes(changes, reconnects_remaining)
                if any(hop.exists() for hop in next_hops):
                    self._admit_newly_created_roots(absent_roots, reconnects_remaining)
                    return True
            return False

        # Both existing recursive roots and absent-root ancestors are present:
        # run the recursive watcher on existing roots and a non-recursive
        # watcher on the pending ancestors side-by-side.
        rearm = asyncio.Event()

        async def _watch_main() -> None:
            async for changes in self._watcher(
                *sorted(str(path) for path in paths),
                **self._watch_kwargs(paths, recursive=recursive),
            ):
                self._ready.set()
                self._admit_changes(changes, reconnects_remaining)

        async def _watch_pending() -> None:
            async for changes in self._watcher(
                *sorted(str(path) for path in pending_ancestors),
                **self._watch_kwargs(pending_ancestors, recursive=False),
            ):
                self._admit_changes(changes, reconnects_remaining)
                if any(hop.exists() for hop in next_hops):
                    rearm.set()
                    return

        main_task = asyncio.create_task(_watch_main(), name="grove-file-events-main")
        pending_task = asyncio.create_task(_watch_pending(), name="grove-file-events-pending")
        try:
            done, still_running = await asyncio.wait(
                {main_task, pending_task}, return_when=asyncio.FIRST_COMPLETED
            )
            for task in still_running:
                task.cancel()
            await asyncio.gather(*still_running, return_exceptions=True)
            for task in done:
                exc = task.exception()
                if exc is not None:
                    raise exc
            if rearm.is_set():
                self._admit_newly_created_roots(absent_roots, reconnects_remaining)
                return True
            return False
        except BaseException:
            for task in (main_task, pending_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(main_task, pending_task, return_exceptions=True)
            raise

    def _admit_newly_created_roots(
        self, previously_absent: frozenset[Path], reconnects_remaining: int
    ) -> None:
        """Emit creation edges for files already written inside newly promoted roots."""
        watch_filter = None if self._include_ignored else GroveWatchFilter(previously_absent)
        changes: set[FileChange] = set()
        for root in previously_absent:
            if not root.is_dir():
                continue
            with suppress(OSError):
                for entry in root.rglob("*"):
                    if entry.is_file() and (watch_filter is None or watch_filter(1, str(entry))):
                        changes.add((1, str(entry)))
        if changes:
            self._admit_changes(changes, reconnects_remaining)

    def _admit_changes(self, changes: set[FileChange], reconnects_remaining: int) -> None:
        batch: list[FileEvent] = []
        batch_bytes = 0
        for raw_kind, raw_path in changes:
            # `resolve()` is a syscall per event and this runs on the loop, so a
            # very large change set (a build, an extraction, a branch switch
            # under a recursive watch) blocks it — measured 525 ms for 20k paths.
            # A cheap unresolved prefix pre-filter was tried and REVERTED: a
            # root is resolved at construction, so a path arriving through a
            # symlinked parent is genuinely contained and still fails a raw
            # prefix test, which silently DROPS its events. Trading a latency
            # spike for lost edges is the wrong direction for a source whose
            # whole contract is that it does not miss one.
            path = Path(raw_path).resolve()
            if not self._contains(path):
                continue
            size_bytes = self._event_size(path)
            if size_bytes > self._max_batch_bytes:
                self._recover(FileEventRecoveryReason.OVERLOADED, reconnects_remaining)
                continue
            if batch and (
                len(batch) == self._max_batch_items
                or batch_bytes + size_bytes > self._max_batch_bytes
            ):
                self._admit_batch(batch, batch_bytes, reconnects_remaining)
                batch = []
                batch_bytes = 0
            batch.append(FileEvent(FileEventKind.from_watchfiles(raw_kind), path))
            batch_bytes += size_bytes
        if batch:
            self._admit_batch(batch, batch_bytes, reconnects_remaining)

    def _admit_batch(
        self, events: list[FileEvent], size_bytes: int, reconnects_remaining: int
    ) -> None:
        outcome = self._inbox.offer(FileEventBatch(tuple(events)), size_bytes=size_bytes)
        if outcome in (Admission.FULL, Admission.TOO_LARGE):
            self._recover(FileEventRecoveryReason.OVERLOADED, reconnects_remaining)

    async def _deliver(self) -> None:
        while True:
            try:
                delivery = await self._inbox.take()
            except InboxClosed:
                return
            try:
                self._on_event(delivery.value)
            except Exception:
                logger.exception("filesystem event callback failed")
            finally:
                self._inbox.complete(delivery)

    @staticmethod
    def _nearest_existing_dir(path: Path) -> Path:
        candidate = path
        while not candidate.is_dir() and candidate != candidate.parent:
            candidate = candidate.parent
        return candidate

    def _pending_next_hops(self) -> frozenset[Path]:
        """For each absent directory root, the immediate child of its nearest existing ancestor."""
        hops: set[Path] = set()
        for root in self._directory_roots:
            if root.is_dir():
                continue
            hop = root
            while not hop.parent.is_dir() and hop.parent != hop:
                hop = hop.parent
            if hop.parent.is_dir():
                hops.add(hop)
        return frozenset(hops)

    @property
    def _watch_paths(self) -> tuple[Path, ...]:
        # What can be ARMED is never what is ADMITTED. A watcher can only attach
        # to a directory that exists, so a file root and a not-yet-created
        # directory root both fall back to their nearest existing ancestor —
        # which widens what is OBSERVED and nothing else, because `_contains`
        # still filters every admitted path against the real root.
        paths: set[Path] = set()
        for root in (*self._directory_roots, *self._file_roots):
            candidate = root if root in self._directory_roots else root.parent
            paths.add(self._nearest_existing_dir(candidate))
        return tuple(paths)

    def _plan_arming(self) -> tuple[frozenset[Path], bool, frozenset[Path]]:
        """The paths to hand the native watcher, whether it recurses, and non-recursive
        ancestors for absent recursive roots.

        ARMING BLOCKS THE EVENT LOOP AND HOLDS THE GIL, AND ON MACOS IT IS
        QUADRATIC IN PATHS: the FSEvents backend rebuilds its whole stream for
        each path added. Measured 2026-11-20 on a 9-workspace host whose
        non-recursive worktree source held 3,684 directories: 250 paths armed
        in 4.8 s, 1,000 in 37.7 s, all of them in 126 s, and another thread
        was starved for the full duration. In the daemon that was a 54 s
        freeze of every route each time an agent created one directory.

        FSEvents observes a whole subtree per path whatever is asked, and the
        non-recursive filter runs in the backend. So on macOS a non-recursive
        set is armed as its topmost paths, recursively, and ``_contains`` does
        the same filtering here. What is ADMITTED is unchanged. Not on Linux,
        where a recursive inotify watch would attach to every ignored tree.

        A NOT-YET-EXISTING RECURSIVE ROOT IS NEVER ARMED RECURSIVELY ON ITS
        ANCESTOR. On Linux, falling back from ``~/.codex/sessions`` (absent) to
        ``~`` with ``recursive=True`` attached inotify watches to every
        directory in the entire home tree (measured 589k-963k watches on
        a Linux VM). Absent roots instead arm their nearest existing
        ancestor *non-recursively* until the target appears.
        """
        if self._recursive:
            existing: set[Path] = set()
            pending_ancestors: set[Path] = set()
            for root in self._file_roots:
                anc = self._nearest_existing_dir(root.parent)
                if root.parent.is_dir():
                    existing.add(anc)
                else:
                    pending_ancestors.add(anc)
            for root in self._directory_roots:
                if root.is_dir():
                    existing.add(root)
                else:
                    pending_ancestors.add(self._nearest_existing_dir(root.parent))
            # Drop any pending ancestor already covered by an existing recursive root.
            covered = frozenset(existing)
            uncovered_pending = frozenset(
                anc
                for anc in pending_ancestors
                if anc not in covered and covered.isdisjoint(anc.parents)
            )
            return covered, True, uncovered_pending

        paths = frozenset(self._watch_paths)
        if sys.platform == "darwin":
            covering = frozenset(path for path in paths if paths.isdisjoint(path.parents))
            if len(covering) < len(paths):
                return covering, True, frozenset()
        return paths, False, frozenset()

    def _contains(self, path: Path) -> bool:
        if path in self._file_roots or path in self._directory_roots:
            return True
        if not self._recursive:
            return path.parent in self._directory_roots
        # The path's depth bounds the lookup, not the host's watch count. Scanning
        # every root made each event O(all watched directories) on the event loop.
        return any(parent in self._directory_roots for parent in path.parents)

    @staticmethod
    def _event_size(path: Path) -> int:
        return len(str(path).encode()) + _BATCH_EVENT_OVERHEAD_BYTES

    def _recover(self, reason: FileEventRecoveryReason, reconnects_remaining: int) -> None:
        try:
            self._on_recovery(FileEventRecovery(reason, reconnects_remaining))
        except Exception:
            logger.exception("filesystem recovery callback failed")

    @staticmethod
    def _validate(
        *,
        max_batch_items: int,
        max_batch_bytes: int,
        debounce_ms: int,
        max_age_ms: int,
        max_reconnects: int,
        reconnect_delay_seconds: float,
    ) -> None:
        if max_batch_items <= 0:
            raise ValueError("max_batch_items must be positive")
        if max_batch_bytes <= 0:
            raise ValueError("max_batch_bytes must be positive")
        if debounce_ms <= 0:
            raise ValueError("debounce_ms must be positive")
        if max_age_ms <= 0:
            raise ValueError("max_age_ms must be positive")
        if max_reconnects < 0:
            raise ValueError("max_reconnects must not be negative")
        if reconnect_delay_seconds < 0:
            raise ValueError("reconnect_delay_seconds must not be negative")

    @staticmethod
    def _default_watcher() -> FileWatcher:
        # Imported only when the source is constructed so leaf core imports do
        # not make uvicorn's standard extra a module-import dependency.
        module = __import__("watchfiles", fromlist=["awatch"])
        return cast(FileWatcher, module.awatch)
