"""Copy text to the system clipboard through the platform's helper program.

Textual copies with an escape sequence that some terminals ignore, so the
app hands the text to a native helper as well when one is installed.
"""

from __future__ import annotations

import logging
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


def native_command() -> list[str] | None:
    """The command of this platform's first helper on PATH; None without one."""
    for name, *args in HELPERS.get(sys.platform, ()):
        path = shutil.which(name)
        if path:
            return [path, *args]
    return None


def copy(text: str) -> bool:
    """Pass text to the native helper on stdin; False unless it took the text.

    A missing or failing helper is not an error: this never raises.
    """
    command = native_command()
    if command is None:
        return False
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
