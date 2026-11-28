"""``python -m grove`` — the CLI for an install whose ``grove`` script is not on PATH yet."""

from grove.cli import app

app(prog_name="grove")
