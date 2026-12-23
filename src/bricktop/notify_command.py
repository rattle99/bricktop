"""The user's own command for notices: split once, run once for each notice.

Imports nothing from the widgets or Textual.
"""

from __future__ import annotations

import os
import shlex
import subprocess

from bricktop.services.text import short_error

# How long the command of the user's own may take over one notice.
NOTIFY_COMMAND_SECONDS = 10


def split_command(setting: str) -> tuple[list[str], str]:
    """The arguments of the notify_command setting, and why it is ignored.

    The reason is empty unless a quote is left open. The arguments are empty
    then: no guess is made at what was meant, so no command runs.
    """
    try:
        return shlex.split(setting), ""
    except ValueError as exc:
        return [], str(exc)


def run_command(argv: list[str]) -> str:
    """Run argv once, without a shell; empty, or the reason it failed."""
    # The process may hold a token in a DATABRICKS_* variable, and the
    # command has no use for one.
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith("DATABRICKS_")
    }
    try:
        done = subprocess.run(  # noqa: S603
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            timeout=NOTIFY_COMMAND_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return f"timed out after {NOTIFY_COMMAND_SECONDS} seconds"
    except Exception as exc:  # noqa: BLE001
        return short_error(exc)
    return f"exit code {done.returncode}" if done.returncode else ""
