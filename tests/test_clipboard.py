"""Tests for the native clipboard helper: which one is picked and how it runs.

No test here runs a real helper. The ones that start a process start the
Python interpreter in its place.
"""

from __future__ import annotations

import logging
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from bricktop import clipboard

XCLIP = ["/usr/bin/xclip", "-selection", "clipboard"]


def _on_path(*names: str) -> Callable[[str], str | None]:
    return lambda name: f"/usr/bin/{name}" if name in names else None


def _native_command(platform: str, *installed: str) -> list[str] | None:
    """What native_command picks on platform with the installed programs on PATH."""
    # Undone before the test goes on: both names belong to the whole process.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(clipboard.sys, "platform", platform)
        patch.setattr(clipboard.shutil, "which", _on_path(*installed))
        return clipboard.native_command()


@pytest.mark.parametrize(
    ("platform", "installed", "command"),
    [
        ("darwin", ["pbcopy"], ["/usr/bin/pbcopy"]),
        ("linux", ["wl-copy"], ["/usr/bin/wl-copy"]),
        ("linux", ["xclip"], XCLIP),
        ("linux", ["xclip", "wl-copy"], ["/usr/bin/wl-copy"]),
        ("darwin", [], None),
        ("linux", [], None),
        # The helper of another platform is left alone.
        ("darwin", ["wl-copy", "xclip"], None),
        ("linux", ["pbcopy"], None),
        ("win32", ["pbcopy", "wl-copy", "xclip"], None),
    ],
)
def test_native_command_is_the_first_helper_of_the_platform_on_path(
    platform, installed, command
):
    assert _native_command(platform, *installed) == command


def _use(monkeypatch, command: list[str] | None) -> None:
    monkeypatch.setattr(clipboard, "native_command", lambda: command)


def test_copy_hands_the_text_to_the_helper_on_stdin_without_a_shell(monkeypatch):
    calls: list[tuple[Any, dict[str, Any]]] = []

    def run(command: Any, **kwargs: Any) -> subprocess.CompletedProcess:
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0)

    _use(monkeypatch, XCLIP)
    monkeypatch.setattr(subprocess, "run", run)

    assert clipboard.copy("0512-abc") is True
    ((command, kwargs),) = calls
    assert command == XCLIP
    assert kwargs["input"] == b"0512-abc"
    assert not kwargs.get("shell")
    assert 0 < kwargs["timeout"] <= 5
    # A helper that stays behind to serve the clipboard must not hold a pipe.
    assert kwargs["stdout"] is subprocess.DEVNULL
    assert kwargs["stderr"] is subprocess.DEVNULL


def test_copy_without_a_helper_runs_nothing(monkeypatch):
    def run(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("no helper, so nothing to run")

    _use(monkeypatch, None)
    monkeypatch.setattr(subprocess, "run", run)

    assert clipboard.copy("0512-abc") is False


@pytest.mark.parametrize(
    "failure",
    [
        FileNotFoundError(2, "No such file or directory"),
        PermissionError(13, "Permission denied"),
        subprocess.TimeoutExpired(XCLIP, 2),
        ValueError("embedded null byte"),
    ],
)
def test_helper_that_cannot_be_run_raises_nothing(monkeypatch, caplog, failure):
    def run(*args: Any, **kwargs: Any) -> None:
        raise failure

    _use(monkeypatch, XCLIP)
    monkeypatch.setattr(subprocess, "run", run)

    with caplog.at_level(logging.DEBUG, logger="bricktop.clipboard"):
        assert clipboard.copy("0512-abc") is False
    assert [r.levelno for r in caplog.records] == [logging.DEBUG]
    assert "/usr/bin/xclip" in caplog.text


def _python(code: str, *args: object) -> list[str]:
    return [sys.executable, "-c", code, *map(str, args)]


@pytest.fixture
def patient(monkeypatch) -> None:
    """Give a process that is meant to finish the time a busy machine needs."""
    monkeypatch.setattr(clipboard, "HELPER_TIMEOUT_SECONDS", 30)


def test_copy_delivers_the_text_to_a_real_process(monkeypatch, patient, tmp_path: Path):
    target = tmp_path / "copied"
    save = "import sys; open(sys.argv[1], 'wb').write(sys.stdin.buffer.read())"
    _use(monkeypatch, _python(save, target))

    assert clipboard.copy("0512-abc") is True
    assert target.read_bytes() == b"0512-abc"


def test_helper_that_exits_with_an_error_raises_nothing(monkeypatch, patient, caplog):
    _use(monkeypatch, _python("import sys; sys.stdin.read(); sys.exit(3)"))

    with caplog.at_level(logging.DEBUG, logger="bricktop.clipboard"):
        assert clipboard.copy("0512-abc") is False
    assert [r.levelno for r in caplog.records] == [logging.DEBUG]
    assert "exited 3" in caplog.text


def test_helper_that_is_not_there_raises_nothing(monkeypatch, tmp_path: Path):
    _use(monkeypatch, [str(tmp_path / "no-such-helper")])

    assert clipboard.copy("0512-abc") is False


def test_helper_that_hangs_is_given_up_on_after_the_timeout(monkeypatch):
    _use(monkeypatch, _python("import time; time.sleep(60)"))
    monkeypatch.setattr(clipboard, "HELPER_TIMEOUT_SECONDS", 0.2)

    started = time.monotonic()
    assert clipboard.copy("0512-abc") is False
    assert time.monotonic() - started < 10
