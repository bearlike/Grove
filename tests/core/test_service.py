"""User services: the unit files rendered, and the manager commands that load them.

Every manager here is built with its own ``unit_dir`` and a recording ``run``,
so no test reaches launchd or systemd.
"""

from __future__ import annotations

import inspect
import plistlib
import subprocess
from pathlib import Path

import pytest

from grove.core import service
from grove.core.errors import GroveError
from grove.core.service import (
    ANY_HOST,
    LaunchdServices,
    ServiceSettings,
    SystemdServices,
    UserServices,
)
from grove.daemon.cli import serve as daemon_serve
from grove.tui.cli_web import serve_web


class Recorder:
    """A stand-in for ``launchctl`` / ``systemctl`` that records each call.

    Args:
        failing: Subcommands that exit non-zero, such as ``print`` for a job
            that is not loaded.
    """

    def __init__(self, failing: tuple[str, ...] = ()) -> None:
        self.calls: list[list[str]] = []
        self._failing = failing

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        failed = any(word in self._failing for word in argv)
        return subprocess.CompletedProcess(
            argv, 1 if failed else 0, "", "refused" if failed else ""
        )

    def verbs(self) -> list[str]:
        """The subcommand of each call, without the ``--user`` scope flag."""
        return [next(word for word in argv[1:] if not word.startswith("-")) for argv in self.calls]


def _settings(tmp_path: Path, **overrides: str) -> ServiceSettings:
    return ServiceSettings(
        grove_bin="/opt/grove/bin/grove", home=tmp_path, path="/x/bin:/usr/bin", **overrides
    )


def test_launchd_daemon_agent_runs_the_daemon_and_spares_what_it_forked(tmp_path: Path) -> None:
    agent = plistlib.loads(LaunchdServices(_settings(tmp_path)).render("daemon").encode())

    assert agent["Label"] == "com.grove.daemon"
    assert agent["ProgramArguments"] == [
        "/opt/grove/bin/grove",
        "daemon",
        "serve",
        "--host",
        "127.0.0.1",
        "--port",
        "7421",
    ]
    # launchd's KillMode=process: tmux servers and native workers outlive a restart.
    assert agent["AbandonProcessGroup"] is True
    assert agent["EnvironmentVariables"] == {"PATH": "/x/bin:/usr/bin"}
    assert agent["KeepAlive"] == {"SuccessfulExit": False}
    assert agent["StandardErrorPath"] == str(tmp_path / "Library/Logs/grove/daemon.log")


def test_launchd_webapp_agent_binds_where_the_user_asked(tmp_path: Path) -> None:
    local = plistlib.loads(LaunchdServices(_settings(tmp_path)).render("webapp").encode())
    lan = plistlib.loads(
        LaunchdServices(_settings(tmp_path, webapp_host=ANY_HOST)).render("webapp").encode()
    )

    assert local["ProgramArguments"][1:] == [
        "web",
        "--host",
        "127.0.0.1",
        "--port",
        "3000",
        "--daemon-url",
        "http://127.0.0.1:7421",
    ]
    assert lan["ProgramArguments"][2:4] == ["--host", "0.0.0.0"]


def test_a_path_holding_an_ampersand_still_renders_a_valid_plist(tmp_path: Path) -> None:
    settings = ServiceSettings(grove_bin="/g", home=tmp_path, path="/usr/bin:/tmp/a&b")

    agent = plistlib.loads(LaunchdServices(settings).render("daemon").encode())

    assert agent["EnvironmentVariables"]["PATH"] == "/usr/bin:/tmp/a&b"


def test_systemd_units_render_the_same_commands(tmp_path: Path) -> None:
    units = SystemdServices(_settings(tmp_path))

    assert (
        "ExecStart=/opt/grove/bin/grove daemon serve --host 127.0.0.1 --port 7421"
        in units.render("daemon")
    )
    assert "Environment=PATH=/x/bin:/usr/bin" in units.render("daemon")
    assert "KillMode=process" in units.render("daemon")
    assert "web --host 127.0.0.1 --port 3000 --daemon-url http://127.0.0.1:7421" in units.render(
        "webapp"
    )


@pytest.mark.parametrize("manager", [LaunchdServices, SystemdServices])
def test_no_template_token_survives_rendering(manager: type[UserServices], tmp_path: Path) -> None:
    services = manager(_settings(tmp_path))

    for name in ("daemon", "webapp"):
        assert "@" not in services.render(name)


def test_launchd_install_unloads_waits_then_loads_each_agent(tmp_path: Path) -> None:
    # `print` failing is launchd saying the old job is gone, so the wait ends at once.
    run = Recorder(failing=("print",))
    services = LaunchdServices(_settings(tmp_path), unit_dir=tmp_path / "agents", run=run)

    written = services.install(["daemon", "webapp"])

    assert [path.name for path in written] == ["com.grove.daemon.plist", "com.grove.webapp.plist"]
    assert run.verbs() == ["bootout", "print", "enable", "bootstrap"] * 2
    assert run.calls[3][-1] == str(tmp_path / "agents" / "com.grove.daemon.plist")
    assert (tmp_path / "Library/Logs/grove").is_dir()


def test_a_label_prefix_keeps_a_test_agent_off_the_live_one(tmp_path: Path) -> None:
    run = Recorder(failing=("print",))
    services = LaunchdServices(
        _settings(tmp_path), unit_dir=tmp_path, run=run, label_prefix="com.grove-smoke"
    )

    services.install(["daemon"])

    assert plistlib.loads(services.unit_path("daemon").read_bytes())["Label"] == (
        "com.grove-smoke.daemon"
    )
    assert all("com.grove.daemon" not in word for argv in run.calls for word in argv)


def test_install_keeps_a_hand_edited_unit_beside_the_new_one(tmp_path: Path) -> None:
    services = LaunchdServices(
        _settings(tmp_path), unit_dir=tmp_path, run=Recorder(failing=("print",))
    )
    unit = services.unit_path("daemon")
    unit.write_text("<plist>edited by hand</plist>", encoding="utf-8")

    services.install(["daemon"])
    backup = unit.with_name(f"{unit.name}.bak")
    assert backup.read_text(encoding="utf-8") == "<plist>edited by hand</plist>"

    backup.unlink()
    services.install(["daemon"])
    assert not backup.exists(), "an unchanged unit must not be backed up over the real one"


def test_a_refused_load_raises_with_what_the_manager_said(tmp_path: Path) -> None:
    services = LaunchdServices(
        _settings(tmp_path), unit_dir=tmp_path, run=Recorder(failing=("print", "bootstrap"))
    )

    with pytest.raises(GroveError, match=r"launchctl bootstrap .* failed: refused"):
        services.install(["daemon"])


def test_systemd_install_reloads_enables_and_restarts(tmp_path: Path) -> None:
    run = Recorder()
    services = SystemdServices(_settings(tmp_path), unit_dir=tmp_path / "units", run=run)

    services.install(["daemon"])

    assert (tmp_path / "units" / "grove-daemon.service").is_file()
    # restart, not start: a unit already running has to pick up the new file.
    assert run.verbs() == ["daemon-reload", "enable", "restart"]


def test_uninstall_stops_and_removes_only_what_is_installed(tmp_path: Path) -> None:
    run = Recorder(failing=("print",))
    services = LaunchdServices(_settings(tmp_path), unit_dir=tmp_path, run=run)
    services.install(["daemon"])
    run.calls.clear()

    removed = services.uninstall(["webapp", "daemon"])

    assert removed == [tmp_path / "com.grove.daemon.plist"]
    assert not removed[0].exists()
    assert run.verbs() == ["bootout"]
    assert services.uninstall(["webapp", "daemon"]) == []


def test_service_ports_track_the_cli_defaults() -> None:
    """One policy written twice: the units must serve where the commands serve by default."""
    daemon_port = inspect.signature(daemon_serve).parameters["port"].default.default
    web_port = inspect.signature(serve_web).parameters["port"].default.default

    assert daemon_port == service.DAEMON_PORT
    assert web_port == service.WEBAPP_PORT
