"""``grove notes``: host-local note editing, prefix matching, and session guard."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest
from typer.testing import CliRunner

from grove.core.notes import NoteStore
from grove.core.phase import PhaseFile
from grove.tui.cli import app
from grove.tui.cli_notes import NotesCli
from tests.conftest import FakeTmux


@pytest.fixture
def project(
    monkeypatch: pytest.MonkeyPatch,
    tmp_state_dir: Path,
    tmp_repo: Path,
    fake_tmux: FakeTmux,
) -> Path:
    """Place the CLI inside a temporary repo with isolated state and fake tmux."""
    del tmp_state_dir, fake_tmux
    monkeypatch.chdir(tmp_repo)
    return tmp_repo


def _create_workspace(runner: CliRunner, title: str = "notes test") -> str:
    """Create a workspace via the CLI and return its id."""
    created = runner.invoke(app, ["create", title, "--agent", "claude", "--no-attach"])
    assert created.exit_code == 0, created.output
    for line in created.output.splitlines():
        if "created " in line:
            return line.split("created ", 1)[1].strip()
    raise AssertionError(f"no created id line in CLI output:\n{created.output}")


def test_edit_creates_lists_and_updates_note_by_prefix(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Editing with no ref adds a note, ``ls`` shows it, and editing by prefix updates it."""
    del project
    runner = CliRunner()
    ws_id = _create_workspace(runner)
    buffers = iter(["First heading\nmore detail  \n", "Updated heading\n"])
    monkeypatch.setattr(
        "grove.tui.cli_notes.build_notes_cli",
        lambda: NotesCli(edit=lambda _text: next(buffers)),
    )

    created = runner.invoke(app, ["notes", "edit", "-w", ws_id[:8]])
    assert created.exit_code == 0, created.output
    short_id = created.output.strip()
    assert len(short_id) == 8

    listed = runner.invoke(app, ["notes", "ls", "-w", ws_id[:8]])
    assert listed.exit_code == 0, listed.output
    assert ws_id in listed.output
    assert short_id in listed.output
    assert "First heading" in listed.output

    updated = runner.invoke(app, ["notes", "edit", short_id[:6], "-w", ws_id[:8]])
    assert updated.exit_code == 0, updated.output
    assert updated.output.strip() == short_id

    saved = NoteStore().notes(ws_id)
    assert [note.body for note in saved] == ["Updated heading"]


def test_editor_none_and_whitespace_leave_store_unchanged(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Closing the editor without saving or saving whitespace writes nothing."""
    del project
    runner = CliRunner()
    ws_id = _create_workspace(runner)
    store = NoteStore()
    existing = store.add(ws_id, "keep this")

    monkeypatch.setattr(
        "grove.tui.cli_notes.build_notes_cli",
        lambda: NotesCli(edit=lambda _text: None),
    )
    aborted = runner.invoke(app, ["notes", "edit", "-w", ws_id[:8]])
    assert aborted.exit_code == 0, aborted.output
    assert "unchanged" in aborted.output

    monkeypatch.setattr(
        "grove.tui.cli_notes.build_notes_cli",
        lambda: NotesCli(edit=lambda _text: "   \n\t "),
    )
    blank_new = runner.invoke(app, ["notes", "edit", "-w", ws_id[:8]])
    assert blank_new.exit_code == 0, blank_new.output
    assert "not saved" in blank_new.output

    blank_existing = runner.invoke(app, ["notes", "edit", existing.id[:8], "-w", ws_id[:8]])
    assert blank_existing.exit_code == 0, blank_existing.output
    assert "grove notes rm" in blank_existing.output

    assert [(note.id, note.body) for note in store.notes(ws_id)] == [(existing.id, "keep this")]


def test_ambiguous_unknown_and_rm_by_unique_prefix(project: Path) -> None:
    """Ambiguous and unknown note refs fail loudly; ``rm`` removes a unique prefix."""
    del project
    runner = CliRunner()
    ws_id = _create_workspace(runner)
    store = NoteStore()
    # 17 hex ids guarantee at least one shared leading hex digit by pigeonhole.
    ids = [store.add(ws_id, f"note {index}").id for index in range(17)]
    shared_prefix = next(ch for ch, count in Counter(nid[0] for nid in ids).items() if count > 1)

    ambiguous = runner.invoke(app, ["notes", "rm", shared_prefix, "-w", ws_id[:8]])
    assert ambiguous.exit_code != 0
    assert "ambiguous" in ambiguous.output.lower()

    unknown = runner.invoke(app, ["notes", "rm", "zzzzzzzz", "-w", ws_id[:8]])
    assert unknown.exit_code != 0
    assert "no note" in unknown.output.lower()

    target = ids[0]
    removed = runner.invoke(app, ["notes", "rm", target[:8], "-w", ws_id[:8]])
    assert removed.exit_code == 0, removed.output
    assert target[:8] in removed.output
    remaining_ids = {note.id for note in store.notes(ws_id)}
    assert target not in remaining_ids
    assert remaining_ids == set(ids[1:])


def test_refuses_every_command_inside_workspace_session(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """All three commands refuse when ``GROVE_PHASE_FILE`` is set, leaving notes intact."""
    runner = CliRunner()
    ws_id = _create_workspace(runner)
    store = NoteStore()
    note = store.add(ws_id, "operator secret")
    monkeypatch.setenv(PhaseFile.PATH_ENV, str(PhaseFile.path_for(project, ws_id)))
    monkeypatch.setattr(
        "grove.tui.cli_notes.build_notes_cli",
        lambda: NotesCli(edit=lambda _text: "should never be saved"),
    )

    for argv in (
        ["notes", "ls", "-w", ws_id[:8]],
        ["notes", "edit", note.id[:8], "-w", ws_id[:8]],
        ["notes", "rm", note.id[:8], "-w", ws_id[:8]],
    ):
        result = runner.invoke(app, argv)
        assert result.exit_code != 0, argv
        assert "workspace session" in result.output

    assert [(n.id, n.body) for n in store.notes(ws_id)] == [(note.id, "operator secret")]
