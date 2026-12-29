"""Code outside the interface can use these modules: they load no Textual."""

from __future__ import annotations

import subprocess
import sys

PURE_MODULES = (
    "bricktop.activity",
    "bricktop.summary",
    "bricktop.notices",
    "bricktop.services.run_detail",
    "bricktop.scope",
    "bricktop.links",
    "bricktop.services.text",
    "bricktop.services.demo",
    "bricktop.notify_command",
    "bricktop.status",
    "bricktop.services.events",
    "bricktop.services.durations",
)

# Imports the modules it is given in turn, and prints the first one after
# which Textual or the widgets are loaded.
FIRST_TO_LOAD_THE_INTERFACE = """
import importlib
import sys

for module in sys.argv[1:]:
    importlib.import_module(module)
    if any(
        name.split(".")[0] == "textual" or name.startswith("bricktop.widgets")
        for name in sys.modules
    ):
        print(module)
        break
"""


def test_pure_modules_import_neither_the_widgets_nor_textual():
    # Other tests have already imported both, so ask a fresh interpreter.
    result = subprocess.run(
        [sys.executable, "-c", FIRST_TO_LOAD_THE_INTERFACE, *PURE_MODULES],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout == ""
