"""Copy text to the system clipboard through the platform's helper program.

Textual copies with an escape sequence that some terminals ignore, so the
app hands the text to a native helper as well when one is installed.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys

log = logging.getLogger(__name__)

# The copy runs on the interface thread, so a helper that hangs must not
# hold it for long.
HELPER_TIMEOUT_SECONDS = 2.0

# The helpers to look for on each platform, in order of preference.
HELPERS: dict[str, tuple[tuple[str, ...], ...]] = {
    "darwin": (("pbcopy",),),
    "linux": (("wl-copy",), ("xclip", "-selection", "clipboard")),
}


def native_commands() -> list[list[str]]:
    """The commands of this platform's helpers on PATH, in the order to try them."""
    helpers = HELPERS.get(sys.platform, ())
    if sys.platform == "linux" and not os.environ.get("WAYLAND_DISPLAY"):
        # wl-copy needs a Wayland session; outside one, xclip goes first.
        helpers = helpers[::-1]
    commands: list[list[str]] = []
    for name, *args in helpers:
        path = shutil.which(name)
        if path:
            commands.append([path, *args])
    return commands


def copy(text: str) -> bool:
    """Pass text to a native helper on stdin; False unless one took the text.

    When a helper fails, the next one on PATH gets one try. A missing or
    failing helper is not an error: this never raises.
    """
    return any(_run_helper(command, text) for command in native_commands())


def _run_helper(command: list[str], text: str) -> bool:
    """Pass text to one helper on stdin; False unless it took the text."""
    try:
        result = subprocess.run(  # noqa: S603
            command,
            input=text.encode("utf-8"),
            # Not captured: the Linux helpers stay behind in the background to
            # serve the clipboard, and would keep a pipe open until they exit.
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=HELPER_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        log.debug("clipboard helper %s failed: %r", command[0], exc)
        return False
    if result.returncode != 0:
        log.debug("clipboard helper %s exited %d", command[0], result.returncode)
        return False
    return True
