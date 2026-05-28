from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler

from bricktop import paths


def configure(debug: bool = False) -> None:
    paths.STATE_DIR.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        paths.LOG_FILE, maxBytes=2_000_000, backupCount=3, encoding="utf-8"
    )
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    )
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(logging.DEBUG if debug else logging.INFO)
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("databricks.sdk").setLevel(logging.INFO)
    if debug:
        try:
            from textual.logging import TextualHandler

            root.addHandler(TextualHandler())
        except ImportError:
            pass
