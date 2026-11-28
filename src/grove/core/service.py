"""Grove's daemon and dashboard as user services: launchd on macOS, systemd on Linux.

The one owner of what ``grove setup`` and ``grove service`` install. The unit
files are templates under ``core/data/services``, shipped in the wheel so an
install from PyPI needs no checkout. The Makefile's ``systemd*`` targets render
the same systemd templates with sed, for a checkout that wants custom ports.

The two managers differ only in where a unit lives and which commands start and
stop it, so those are the subclass hooks and everything else is shared.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import ClassVar, Final, Literal
from xml.sax.saxutils import escape

from grove.core import paths
from grove.core.errors import GroveError

ServiceName = Literal["daemon", "webapp"]
Runner = Callable[[list[str]], "subprocess.CompletedProcess[str]"]

LOOPBACK: Final = "127.0.0.1"
ANY_HOST: Final = "0.0.0.0"
# Mirrors of the `grove daemon serve` and `grove web` defaults, which live in
# Typer signatures this layer may not import. A test binds the pairs.
DAEMON_PORT: Final = 7421
WEBAPP_PORT: Final = 3000


def run_command(argv: list[str]) -> subprocess.CompletedProcess[str]:
    """Run one service-manager command and capture its output.

    Args:
        argv: The command and its arguments.

    Returns:
        The finished process. A failing command is returned, never raised.
    """
    return subprocess.run(argv, capture_output=True, text=True, check=False)


@dataclass(frozen=True, slots=True)
class ServiceSettings:
    """The values a unit template is rendered with.

    Args:
        grove_bin: Absolute path of the ``grove`` command the units run.
        webapp_host: Interface the dashboard binds. Loopback unless the user
            asked to reach it from their network.
        path: The ``PATH`` baked into the daemon unit, which runs user init
            scripts under a manager that sources no shell profile.
        home: The user's home directory, where both managers keep units.
    """

    grove_bin: str
    webapp_host: str = LOOPBACK
    path: str = field(default_factory=lambda: os.environ.get("PATH", ""))
    home: Path = field(default_factory=Path.home)

    @property
    def dashboard_url(self) -> str:
        """The address a browser on this machine opens."""
        return f"http://{LOOPBACK}:{WEBAPP_PORT}"

    @property
    def daemon_url(self) -> str:
        """The daemon's loopback address."""
        return f"http://{LOOPBACK}:{DAEMON_PORT}"

    def tokens(self) -> dict[str, str]:
        """The ``@TOKEN@`` values every template shares."""
        return {
            "GROVE_BIN": self.grove_bin,
            "DAEMON_PATH": self.path,
            "DAEMON_HOST": LOOPBACK,
            "DAEMON_PORT": str(DAEMON_PORT),
            "WEBAPP_HOST": self.webapp_host,
            "WEBAPP_PORT": str(WEBAPP_PORT),
            "DAEMON_URL": self.daemon_url,
        }


class UserServices:
    """Install, start and remove Grove's user services under one service manager.

    Args:
        settings: The values the unit templates are rendered with.
        unit_dir: Where the manager reads unit files from.
        run: Runs one manager command. Injected so tests never reach the host.
    """

    def __init__(
        self, settings: ServiceSettings, *, unit_dir: Path, run: Runner = run_command
    ) -> None:
        self.settings = settings
        self.unit_dir = unit_dir
        self._run = run

    @staticmethod
    def for_host(settings: ServiceSettings) -> UserServices | None:
        """The service manager this machine runs.

        Args:
            settings: The values the unit templates are rendered with.

        Returns:
            launchd on macOS, systemd where a user manager answers, and
            ``None`` anywhere else, such as a container or Windows.
        """
        if sys.platform == "darwin":
            return LaunchdServices(settings)
        probe = ["systemctl", "--user", "show-environment"]
        if shutil.which("systemctl") and run_command(probe).returncode == 0:
            return SystemdServices(settings)
        return None

    def unit_name(self, name: ServiceName) -> str:
        """The manager's own name for one service."""
        raise NotImplementedError

    def unit_path(self, name: ServiceName) -> Path:
        """Where one service's unit file lives."""
        raise NotImplementedError

    def logs_command(self, name: ServiceName) -> str:
        """The command that shows one service's log."""
        raise NotImplementedError

    def render(self, name: ServiceName) -> str:
        """One unit file's text, with every template token filled in.

        Args:
            name: The service to render.

        Returns:
            The complete unit file.
        """
        template = resources.files("grove.core").joinpath("data", "services", self._template(name))
        text = template.read_text(encoding="utf-8")
        for token, value in self._tokens(name).items():
            text = text.replace(f"@{token}@", value)
        return text

    def install(self, names: Sequence[ServiceName]) -> list[Path]:
        """Write each unit, then start it now and at every login.

        A unit already on disk with different text is kept beside the new one
        as ``<file>.bak``. A hand edit there is its only copy.

        Args:
            names: The services to install, in start order.

        Returns:
            The unit files written.

        Raises:
            GroveError: The manager refused to load or start a unit.
        """
        written: list[Path] = []
        for name in names:
            path, text = self.unit_path(name), self.render(name)
            if path.exists() and path.read_text(encoding="utf-8") != text:
                shutil.copyfile(path, path.with_name(f"{path.name}.bak"))
            written.append(paths.write_atomic(path, text, mode=0o644))
        for name in names:
            self._start(name)
        return written

    def uninstall(self, names: Sequence[ServiceName]) -> list[Path]:
        """Stop each installed service and delete its unit file.

        Args:
            names: The services to remove.

        Returns:
            The unit files removed. Empty when none was installed.
        """
        removed: list[Path] = []
        for name in names:
            path = self.unit_path(name)
            if not path.exists():
                continue
            self._stop(name)
            path.unlink()
            removed.append(path)
        return removed

    def _template(self, name: ServiceName) -> str:
        raise NotImplementedError

    def _tokens(self, name: ServiceName) -> dict[str, str]:
        del name
        return self.settings.tokens()

    def _start(self, name: ServiceName) -> None:
        raise NotImplementedError

    def _stop(self, name: ServiceName) -> None:
        raise NotImplementedError

    def _checked(self, argv: list[str]) -> None:
        """Run a command that must succeed.

        Raises:
            GroveError: The command exited non-zero. Carries what it printed.
        """
        result = self._run(argv)
        if result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip() or f"exit {result.returncode}"
            raise GroveError(f"{' '.join(argv)} failed: {detail}")


class LaunchdServices(UserServices):
    """LaunchAgents in the user's ``gui`` domain, one ``<label>.plist`` each.

    Args:
        settings: The values the unit templates are rendered with.
        unit_dir: Defaults to ``~/Library/LaunchAgents``.
        run: Runs one ``launchctl`` command.
        label_prefix: The label is the job's identity, so a test that loads a
            real agent passes its own prefix and never touches a live one.
    """

    LABEL_PREFIX: ClassVar[str] = "com.grove"
    # bootout returns before the job is gone. 50 polls of 0.2 s is ten seconds.
    _GONE_POLLS: ClassVar[int] = 50

    def __init__(
        self,
        settings: ServiceSettings,
        *,
        unit_dir: Path | None = None,
        run: Runner = run_command,
        label_prefix: str = LABEL_PREFIX,
    ) -> None:
        super().__init__(
            settings, unit_dir=unit_dir or settings.home / "Library" / "LaunchAgents", run=run
        )
        self._label_prefix = label_prefix
        self.log_dir = settings.home / "Library" / "Logs" / "grove"

    def unit_name(self, name: ServiceName) -> str:
        return f"{self._label_prefix}.{name}"

    def unit_path(self, name: ServiceName) -> Path:
        return self.unit_dir / f"{self.unit_name(name)}.plist"

    def logs_command(self, name: ServiceName) -> str:
        return f"tail {self.log_dir / name}.log"

    def _template(self, name: ServiceName) -> str:
        return f"{self.LABEL_PREFIX}.{name}.plist.in"

    def _tokens(self, name: ServiceName) -> dict[str, str]:
        tokens = {
            **self.settings.tokens(),
            "LABEL": self.unit_name(name),
            "LOG_DIR": str(self.log_dir),
            "HOME": str(self.settings.home),
        }
        # A plist is XML, and a PATH entry may hold an ampersand.
        return {token: escape(value) for token, value in tokens.items()}

    def _domain(self) -> str:
        return f"gui/{os.getuid()}"

    def _start(self, name: ServiceName) -> None:
        target = f"{self._domain()}/{self.unit_name(name)}"
        # launchd opens the log files itself and fails quietly without the directory.
        paths.ensure_dir(self.log_dir)
        self._stop(name)
        # A bootstrap that races the bootout fails with a bare "Input/output error".
        for _ in range(self._GONE_POLLS):
            if self._run(["launchctl", "print", target]).returncode != 0:
                break
            time.sleep(0.2)
        self._checked(["launchctl", "enable", target])
        self._checked(["launchctl", "bootstrap", self._domain(), str(self.unit_path(name))])

    def _stop(self, name: ServiceName) -> None:
        # Fails when the job is not loaded, which is the state being asked for.
        self._run(["launchctl", "bootout", f"{self._domain()}/{self.unit_name(name)}"])


class SystemdServices(UserServices):
    """Units under the user's own systemd manager, ``grove-<name>.service`` each.

    Args:
        settings: The values the unit templates are rendered with.
        unit_dir: Defaults to ``~/.config/systemd/user``.
        run: Runs one ``systemctl`` command.
    """

    def __init__(
        self,
        settings: ServiceSettings,
        *,
        unit_dir: Path | None = None,
        run: Runner = run_command,
    ) -> None:
        super().__init__(
            settings, unit_dir=unit_dir or settings.home / ".config" / "systemd" / "user", run=run
        )

    def unit_name(self, name: ServiceName) -> str:
        return f"grove-{name}.service"

    def unit_path(self, name: ServiceName) -> Path:
        return self.unit_dir / self.unit_name(name)

    def logs_command(self, name: ServiceName) -> str:
        return f"journalctl --user -u {self.unit_name(name)}"

    def _template(self, name: ServiceName) -> str:
        return f"{self.unit_name(name)}.in"

    def _start(self, name: ServiceName) -> None:
        self._checked(["systemctl", "--user", "daemon-reload"])
        self._checked(["systemctl", "--user", "enable", self.unit_name(name)])
        # restart, not start: a unit already running must pick up the new file.
        self._checked(["systemctl", "--user", "restart", self.unit_name(name)])

    def _stop(self, name: ServiceName) -> None:
        self._run(["systemctl", "--user", "disable", "--now", self.unit_name(name)])


__all__ = [
    "ANY_HOST",
    "DAEMON_PORT",
    "LOOPBACK",
    "WEBAPP_PORT",
    "LaunchdServices",
    "ServiceName",
    "ServiceSettings",
    "SystemdServices",
    "UserServices",
    "run_command",
]
