"""``grove service`` — run the daemon and dashboard as background services.

Thin Typer shell over :mod:`grove.core.service`. It owns the three things the
engine stays out of: which ``grove`` the units run, whether this install has a
dashboard to serve, and waiting for the daemon to answer. ``grove setup`` calls
:func:`start_services`, so the wizard and this command cannot drift.
"""

from __future__ import annotations

import os
import shutil
import sys
import sysconfig
import time
from pathlib import Path

import typer

from grove.core.errors import GroveError
from grove.core.service import (
    ANY_HOST,
    LOOPBACK,
    ServiceName,
    ServiceSettings,
    UserServices,
)
from grove.tui.cli_web import WebappLauncher
from grove.tui.cli_workspace import clean_exit

service_app = typer.Typer(
    name="service",
    help="Run the daemon and dashboard as background services that start at login.",
    no_args_is_help=True,
)

# A daemon with a large fleet reconciles before it answers. A fresh one is instant.
_HEALTH_WAIT_SECONDS = 30


def grove_command() -> str:
    """The installed ``grove`` command, whether or not the shell can see it yet.

    Returns:
        The one on PATH when there is one. Otherwise the script beside this
        process or this interpreter, which is where uv, pipx and pip put it.
    """
    beside = [
        str(Path(sys.argv[0]).absolute().parent),
        sysconfig.get_path("scripts"),
        sysconfig.get_path("scripts", sysconfig.get_preferred_scheme("user")),
    ]
    search = os.pathsep.join([os.environ.get("PATH", ""), *beside])
    return shutil.which("grove", path=search) or str(Path(sys.argv[0]).absolute())


def host_services(*, lan: bool = False) -> UserServices | None:
    """The service manager on this machine, set up to run this ``grove``.

    Args:
        lan: Bind the dashboard to every interface instead of loopback.

    Returns:
        ``None`` where neither launchd nor a systemd user manager is available.
    """
    settings = ServiceSettings(grove_bin=grove_command(), webapp_host=ANY_HOST if lan else LOOPBACK)
    return UserServices.for_host(settings)


def service_names() -> list[ServiceName]:
    """The services this install can run.

    Returns:
        The daemon always. The dashboard too when its bundle and a Node to run
        it are present, which an install straight from git does not have.
    """
    launcher = WebappLauncher()
    try:
        launcher.server_script()
        launcher.node_binary()
    except GroveError:
        return ["daemon"]
    return ["daemon", "webapp"]


def daemon_healthy(url: str) -> bool:
    """Whether the daemon answers its health check within the wait window.

    Args:
        url: The daemon's base URL.

    Returns:
        ``True`` once ``/healthz`` answers 200. ``False`` if it never does.
    """
    # Deferred: this module loads on every `grove` call, and only this check needs urllib.
    import urllib.error  # noqa: PLC0415
    import urllib.request  # noqa: PLC0415

    for _ in range(_HEALTH_WAIT_SECONDS):
        try:
            with urllib.request.urlopen(f"{url}/healthz", timeout=2) as response:
                if response.status == 200:
                    return True
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(1)
    return False


def start_services(*, lan: bool) -> tuple[UserServices, list[ServiceName]]:
    """Install the services this machine can run and wait for the daemon.

    Args:
        lan: Bind the dashboard to every interface instead of loopback.

    Returns:
        The service manager used and the services now running.

    Raises:
        GroveError: No service manager is available, a unit failed to load, or
            the daemon never answered.
    """
    services = host_services(lan=lan)
    if services is None:
        raise GroveError(
            "no service manager here. Grove runs as a service under launchd on macOS "
            "or a systemd user manager on Linux. Run `grove daemon serve` and "
            "`grove web` in two terminals instead."
        )
    names = service_names()
    services.install(names)
    if not daemon_healthy(services.settings.daemon_url):
        raise GroveError(
            f"installed, but the daemon did not answer at {services.settings.daemon_url} "
            f"within {_HEALTH_WAIT_SECONDS}s. See `{services.logs_command('daemon')}`."
        )
    return services, names


@service_app.command("install")
def service_install(
    lan: bool = typer.Option(
        False, "--lan", help="Let other devices on your network open the dashboard."
    ),
) -> None:
    """Install the daemon and dashboard, start them now and at every login.

    Safe to run again: it rewrites the units and restarts both. A unit you
    edited by hand is kept beside the new one as ``<file>.bak``.
    """
    with clean_exit():
        services, names = start_services(lan=lan)
    for name in names:
        typer.secho(f"running {services.unit_name(name)}", fg=typer.colors.GREEN)
    if "webapp" in names:
        typer.echo(f"dashboard: {services.settings.dashboard_url}")
    else:
        typer.echo("no dashboard in this install: `uv tool install grove-factory` ships one")


@service_app.command("uninstall")
def service_uninstall() -> None:
    """Stop both services and remove their unit files."""
    with clean_exit():
        services = host_services()
        removed = services.uninstall(["webapp", "daemon"]) if services else []
    for path in removed:
        typer.secho(f"removed {path}", fg=typer.colors.GREEN)
    if not removed:
        typer.echo("no Grove service is installed")


def register(app: typer.Typer) -> None:
    """Graft ``grove service`` onto the top-level app."""
    app.add_typer(service_app, name="service")


__all__ = [
    "grove_command",
    "host_services",
    "register",
    "service_app",
    "service_names",
    "start_services",
]
