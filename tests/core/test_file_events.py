"""Shared native filesystem watches stay bounded and recover visibly."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from grove.core.file_events import (
    FileEvent,
    FileEventBatch,
    FileEventKind,
    FileEventRecovery,
    FileEventRecoveryReason,
    FileEventSource,
    GroveWatchFilter,
)


class _WatchFactory:
    def __init__(self, watches: list[AsyncIterator[set[tuple[int, str]]]]) -> None:
        self._watches = iter(watches)
        self.calls: list[tuple[tuple[str, ...], dict[str, Any]]] = []

    def __call__(self, *paths: str, **kwargs: Any) -> AsyncIterator[set[tuple[int, str]]]:
        self.calls.append((paths, kwargs))
        return next(self._watches)


async def _changes(*batches: set[tuple[int, str]]) -> AsyncIterator[set[tuple[int, str]]]:
    for batch in batches:
        yield batch
    await asyncio.Event().wait()


async def _fails(error: Exception) -> AsyncIterator[set[tuple[int, str]]]:
    raise error
    yield set()


@pytest.mark.asyncio
async def test_roots_are_canonicalized_and_parent_watched_without_polling(tmp_path: Path) -> None:
    watched = tmp_path / "transcript.jsonl"
    watched.write_text("")
    events: list[FileEventBatch] = []
    factory = _WatchFactory([_changes({(2, str(watched))})])
    source = FileEventSource(
        [watched, tmp_path / "." / watched.name],
        events.append,
        debounce_ms=100,
        max_age_ms=500,
        watcher=factory,
    )

    await source.start()
    await _wait_for(lambda: len(events) == 1)
    await source.aclose()

    assert source.roots == (watched.resolve(),)
    assert factory.calls[0][0] == (str(tmp_path.resolve()),)
    kwargs = dict(factory.calls[0][1])
    assert isinstance(kwargs.pop("watch_filter"), GroveWatchFilter)
    assert kwargs == {
        "force_polling": False,
        "recursive": False,
        "step": 100,
        "debounce": 500,
        "yield_on_timeout": True,
        "rust_timeout": 1000,
    }
    assert events == [FileEventBatch((FileEvent(FileEventKind.MODIFIED, watched.resolve()),))]


@pytest.mark.asyncio
async def test_explicit_directory_root_filters_by_containment_and_can_opt_into_recursion(
    tmp_path: Path,
) -> None:
    watched = tmp_path / "transcripts"
    watched.mkdir()
    changed = watched / "nested" / "turn.jsonl"
    outside = tmp_path / "outside.jsonl"
    events: list[FileEventBatch] = []
    factory = _WatchFactory([_changes({(2, str(changed)), (2, str(outside))})])
    source = FileEventSource([watched], events.append, recursive=True, watcher=factory)

    await source.start()
    await _wait_for(lambda: len(events) == 1)
    await source.aclose()

    assert source.roots == (watched.resolve(),)
    assert factory.calls[0][0] == (str(watched.resolve()),)
    assert factory.calls[0][1]["recursive"] is True
    assert events == [FileEventBatch((FileEvent(FileEventKind.MODIFIED, changed.resolve()),))]


@pytest.mark.asyncio
async def test_a_root_that_does_not_exist_yet_admits_its_descendants(tmp_path: Path) -> None:
    """A PROFILE DIRECTORY THAT DOES NOT EXIST YET IS THE ORDINARY CASE.

    A provider creates ``<config>/projects`` on its FIRST session, routinely
    after the daemon started. Classification happens once at construction, so an
    absent root was filed as a FILE root forever — and file containment is exact
    equality, so every transcript later written beneath it was rejected. On a
    fresh profile the catalog therefore never saw a session again until restart,
    which is the case a watch on that root exists to serve.

    The nearest existing ancestor is watched either way; only what is ADMITTED
    changes, and a root that is genuinely a file still matches only itself.
    """
    absent = tmp_path / "config" / "projects"
    (tmp_path / "config").mkdir()
    transcript = absent / "proj" / "session.jsonl"
    outside = tmp_path / "config" / "elsewhere.jsonl"
    events: list[FileEventBatch] = []
    factory = _WatchFactory([_changes({(2, str(transcript)), (2, str(outside))})])
    source = FileEventSource([absent], events.append, recursive=True, watcher=factory)

    await source.start()
    await _wait_for(lambda: len(events) == 1)
    await source.aclose()

    # The ancestor is what can be armed, but containment still filters on the
    # real root — a sibling of the absent directory must not be admitted.
    assert factory.calls[0][0] == (str((tmp_path / "config").resolve()),)
    assert events == [FileEventBatch((FileEvent(FileEventKind.MODIFIED, transcript.resolve()),))]


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["darwin", "linux"])
async def test_macos_arms_only_the_topmost_paths_and_admits_exactly_the_same_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    """FSEVENTS ARMING IS QUADRATIC IN PATHS; WHAT IS ADMITTED MUST NOT DEPEND ON THE PLATFORM.

    Measured 2026-11-20: 3,684 non-recursive directories took 126 s to arm on
    macOS with the GIL held. Armed as their topmost paths it is milliseconds.
    """
    monkeypatch.setattr("grove.core.file_events.sys.platform", platform)
    top, nested, other, later = (
        tmp_path / "a",
        tmp_path / "a" / "b",
        tmp_path / "c",
        tmp_path / "a" / "new",
    )
    for directory in (nested, other, later, nested / "deep", top / "untracked"):
        directory.mkdir(parents=True)
    feed: asyncio.Queue[set[tuple[int, str]]] = asyncio.Queue()

    async def watch() -> AsyncIterator[set[tuple[int, str]]]:
        while True:
            yield await feed.get()

    events: list[FileEventBatch] = []
    factory = _WatchFactory([watch()])
    source = FileEventSource([top, nested, other], events.append, watcher=factory)
    wider = FileEventSource([top, nested, other, later], events.append, watcher=factory)

    await source.start()
    feed.put_nowait(
        {
            (2, str(nested / "kept.py")),
            (2, str(nested / "deep" / "dropped.py")),
            (2, str(top / "untracked" / "dropped.py")),
            (2, str(later / "not-yet.py")),
        }
    )
    await _wait_for(lambda: len(events) == 1)
    paths, kwargs = factory.calls[0]
    if platform == "darwin":
        assert paths == tuple(sorted((str(top.resolve()), str(other.resolve()))))
        assert kwargs["recursive"] is True
        assert source.arming == wider.arming
    else:
        assert len(paths) == 3
        assert kwargs["recursive"] is False
        assert source.arming != wider.arming
    assert events == [
        FileEventBatch((FileEvent(FileEventKind.MODIFIED, (nested / "kept.py").resolve()),))
    ]

    source.retarget(wider)
    feed.put_nowait({(2, str(later / "now.py"))})
    await _wait_for(lambda: len(events) == 2)
    await source.aclose()
    assert events[1] == FileEventBatch(
        (FileEvent(FileEventKind.MODIFIED, (later / "now.py").resolve()),)
    )
    assert len(factory.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("recursive", [False, True])
async def test_containment_does_not_walk_unrelated_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recursive: bool
) -> None:
    roots = [tmp_path / str(index) for index in range(512)]
    changed = roots[-1] / "turn.jsonl"
    outside = tmp_path / "outside" / "turn.jsonl"
    events: list[FileEventBatch] = []
    source = FileEventSource(
        roots,
        events.append,
        recursive=recursive,
        watcher=_WatchFactory([_changes({(2, str(changed)), (2, str(outside))})]),
    )
    comparisons = 0
    original = Path.is_relative_to

    def count(path: Path, other: Path) -> bool:
        nonlocal comparisons
        comparisons += 1
        return original(path, other)

    monkeypatch.setattr(Path, "is_relative_to", count)
    await source.start()
    try:
        await _wait_for(lambda: len(events) == 1)
    finally:
        await source.aclose()
    assert events == [FileEventBatch((FileEvent(FileEventKind.MODIFIED, changed.resolve()),))]
    assert comparisons == 0  # membership lookups, never one comparison per watched root


@pytest.mark.asyncio
async def test_nonrecursive_absent_file_root_admits_its_creation(tmp_path: Path) -> None:
    missing = tmp_path / "phase.json"
    events: list[FileEventBatch] = []
    source = FileEventSource(
        [missing], events.append, watcher=_WatchFactory([_changes({(1, str(missing))})])
    )
    await source.start()
    try:
        await _wait_for(lambda: len(events) == 1)
    finally:
        await source.aclose()
    assert events == [FileEventBatch((FileEvent(FileEventKind.ADDED, missing.resolve()),))]


@pytest.mark.asyncio
async def test_explicit_git_metadata_uses_the_native_watcher_without_its_default_filter(
    tmp_path: Path,
) -> None:
    metadata = tmp_path / ".git"
    metadata.mkdir()
    head = metadata / "HEAD"
    head.write_text("ref: refs/heads/main\n")
    arrived = asyncio.Event()
    events: list[FileEventBatch] = []

    def receive(batch: FileEventBatch) -> None:
        events.append(batch)
        arrived.set()

    source = FileEventSource([head], receive, include_ignored=True)
    await source.start()
    try:
        await source.wait_ready(timeout=3)
        head.write_text("ref: refs/heads/feature\n")
        await asyncio.wait_for(arrived.wait(), timeout=3)
    finally:
        await source.aclose()
    assert any(event.path == head for batch in events for event in batch.events)


@pytest.mark.asyncio
async def test_large_paths_are_rejected_before_batch_tuple_allocation(tmp_path: Path) -> None:
    watched = tmp_path / "transcript.jsonl"
    watched.write_text("")
    recoveries: list[FileEventRecovery] = []
    source = FileEventSource(
        [watched],
        lambda _: None,
        on_recovery=recoveries.append,
        max_batch_bytes=1,
        watcher=_WatchFactory([_changes({(2, str(watched))})]),
    )

    await source.start()
    await _wait_for(lambda: len(recoveries) == 1)
    await source.aclose()

    assert recoveries == [
        FileEventRecovery(FileEventRecoveryReason.OVERLOADED, reconnects_remaining=2)
    ]


@pytest.mark.asyncio
async def test_raw_changes_split_before_allocating_a_batch_larger_than_configured(
    tmp_path: Path,
) -> None:
    first = tmp_path / "first.jsonl"
    first.write_text("")
    second = tmp_path / "second.jsonl"
    second.write_text("")
    events: list[FileEventBatch] = []
    source = FileEventSource(
        [first, second],
        events.append,
        max_batch_items=1,
        watcher=_WatchFactory([_changes({(2, str(first)), (1, str(second))})]),
    )

    await source.start()
    await _wait_for(lambda: len(events) == 2)
    await source.aclose()

    assert {batch.events[0].path for batch in events} == {first.resolve(), second.resolve()}
    assert all(len(batch.events) == 1 for batch in events)


@pytest.mark.asyncio
async def test_watcher_errors_emit_a_rescan_signal_then_use_only_the_reconnect_budget(
    tmp_path: Path,
) -> None:
    watched = tmp_path / "transcript.jsonl"
    recoveries: list[FileEventRecovery] = []
    factory = _WatchFactory([_fails(RuntimeError("watch queue overflow")), _fails(OSError("gone"))])
    source = FileEventSource(
        [watched],
        lambda _: None,
        on_recovery=recoveries.append,
        max_reconnects=1,
        reconnect_delay_seconds=0,
        watcher=factory,
    )

    await source.start()
    await _wait_for(lambda: source.stopped)
    await source.aclose()

    assert len(factory.calls) == 2
    assert [recovery.reason for recovery in recoveries] == [
        FileEventRecoveryReason.WATCHER_FAILURE,
        FileEventRecoveryReason.WATCHER_FAILURE,
    ]
    assert [recovery.reconnects_remaining for recovery in recoveries] == [1, 0]


@pytest.mark.asyncio
async def test_close_is_idempotent_and_never_starts_a_second_watcher(tmp_path: Path) -> None:
    watched = tmp_path / "transcript.jsonl"
    factory = _WatchFactory([_changes()])
    source = FileEventSource([watched], lambda _: None, watcher=factory)

    await source.start()
    await _wait_for(lambda: len(factory.calls) == 1)
    await source.start()
    await source.aclose()
    await source.aclose()

    assert len(factory.calls) == 1
    assert source.closed is True


@pytest.mark.parametrize(
    ("keyword", "value"),
    [
        ("max_batch_items", 0),
        ("max_batch_bytes", 0),
        ("debounce_ms", 0),
        ("max_age_ms", 0),
        ("max_reconnects", -1),
        ("reconnect_delay_seconds", -1),
    ],
)
def test_invalid_knobs_are_refused_before_startup(tmp_path: Path, keyword: str, value: int) -> None:
    with pytest.raises(ValueError):
        FileEventSource([tmp_path / "watch"], lambda _: None, **{keyword: value})


def test_default_watch_filter_ignores_gitignore_build_and_cache_dirs_relative_to_root(
    tmp_path: Path,
) -> None:
    # A watched root living under a parent named `build` or `.cache` must not be silenced.
    root = (tmp_path / "build" / ".cache" / "repo").resolve()
    wf = GroveWatchFilter([root])

    assert wf(2, str(root / "src" / "app.py")) is True
    assert wf(2, str(root / ".grove" / "phase" / "abc.json")) is True
    for ignored in (
        root / "node_modules" / "pkg" / "index.js",
        root / "apps" / "web" / ".next" / "server.js",
        root / ".venv" / "lib" / "site.py",
        root / "target" / "debug" / "bin",
        root / "dist" / "bundle.js",
        root / ".turbo" / "cache" / "entry",
        root / "src" / "__pycache__" / "a.pyc",
        root / "pkg.egg-info" / "PKG-INFO",
        root / ".DS_Store",
        root / "tsconfig.tsbuildinfo",
    ):
        assert wf(2, str(ignored)) is False, f"expected {ignored} to be ignored"


@pytest.mark.asyncio
async def test_absent_recursive_root_watches_ancestor_nonrecursively_and_promotes_on_creation(
    tmp_path: Path,
) -> None:
    """A missing recursive root like `~/.codex/sessions` must NEVER arm `~` with
    `recursive=True` (which consumes hundreds of thousands of inotify watches).
    Once created, it promotes to recursive watching without spending a reconnect.
    """
    home = tmp_path / "home"
    existing = home / ".claude" / "projects"
    existing.mkdir(parents=True)
    absent = home / ".codex" / "sessions"
    events: list[FileEventBatch] = []

    pending_feed: asyncio.Queue[set[tuple[int, str]]] = asyncio.Queue()
    main_calls: list[tuple[tuple[str, ...], bool]] = []
    pending_calls: list[tuple[tuple[str, ...], bool]] = []

    def watcher(*paths: str, **kwargs: Any) -> AsyncIterator[set[tuple[int, str]]]:
        recursive = bool(kwargs["recursive"])
        if recursive:
            main_calls.append((paths, recursive))
            return _changes(set())
        pending_calls.append((paths, recursive))

        async def _pending() -> AsyncIterator[set[tuple[int, str]]]:
            while True:
                yield await pending_feed.get()

        return _pending()

    source = FileEventSource([existing, absent], events.append, recursive=True, watcher=watcher)
    await source.start()
    await _wait_for(lambda: len(main_calls) == 1 and len(pending_calls) == 1)

    # Existing root is recursive; absent root's ancestor (`home`) is NON-recursive.
    assert main_calls[0] == ((str(existing.resolve()),), True)
    assert pending_calls[0] == ((str(home.resolve()),), False)

    # Now create `~/.codex/sessions/rollout.jsonl` and notify the non-recursive watch.
    absent.mkdir(parents=True)
    rollout = absent / "rollout.jsonl"
    rollout.write_text("{}\n")
    pending_feed.put_nowait({(1, str((home / ".codex").resolve()))})

    await _wait_for(lambda: len(main_calls) == 2 and len(events) >= 1)
    await source.aclose()

    assert main_calls[1] == (tuple(sorted((str(existing.resolve()), str(absent.resolve())))), True)
    assert any(ev.path == rollout.resolve() for batch in events for ev in batch.events)


async def _wait_for(predicate: Any) -> None:
    for _ in range(20):
        if predicate():
            return
        await asyncio.sleep(0)
    raise AssertionError("condition did not become true")
