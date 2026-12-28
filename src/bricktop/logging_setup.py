from __future__ import annotations

import logging
from io import TextIOWrapper
from logging.handlers import RotatingFileHandler
from pathlib import Path

from bricktop import paths


class _PrivateRotatingFileHandler(RotatingFileHandler):
    """A rotating log file that is private to its owner, also after a rollover."""

    def _open(self) -> TextIOWrapper:
        # Set before the call below: a warning from it comes back to this
        # handler, which opens the file again as long as it has no stream.
        self.stream = super()._open()
        paths.make_private(Path(self.baseFilename))
        return self.stream


def configure(debug: bool = False) -> None:
    paths.STATE_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    handler = _PrivateRotatingFileHandler(
        paths.LOG_FILE,
        maxBytes=2_000_000,
        backupCount=3,
        encoding="utf-8",
        delay=True,
    )
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    )
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(logging.DEBUG if debug else logging.INFO)
    # Opened only once the root logger has it, so that a warning about the
    # file's own mode goes into the log and not to stderr.
    handler.delay = False
    handler._open()
    for n in range(1, handler.backupCount + 1):
        paths.make_private(Path(f"{handler.baseFilename}.{n}"))
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("databricks.sdk").setLevel(logging.INFO)
    if debug:
        try:
            from textual.logging import TextualHandler

            root.addHandler(TextualHandler())
        except ImportError:
            pass
