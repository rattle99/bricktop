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

WL_COPY = ["/usr/bin/wl-copy"]
XCLIP = ["/usr/bin/xclip", "-selection", "clipboard"]


def _on_path(*names: str) -> Callable[[str], str | None]:
    return lambda name: f"/usr/bin/{name}" if name in names else None


def _native_commands(platform: str, wayland: bool, *installed: str) -> list[list[str]]:
    """What native_commands picks on platform with the installed programs on PATH."""
    # Undone before the test goes on: these belong to the whole process.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(clipboard.sys, "platform", platform)
        patch.setattr(clipboard.shutil, "which", _on_path(*installed))
        if wayland:
            patch.setenv("WAYLAND_DISPLAY", "wayland-0")
        else:
            patch.delenv("WAYLAND_DISPLAY", raising=False)
        return clipboard.native_commands()


@pytest.mark.parametrize(
    ("platform", "wayland", "installed", "commands"),
    [
        ("darwin", False, ["pbcopy"], [["/usr/bin/pbcopy"]]),
        # wl-copy goes first only in a Wayland session; the other is the fallback.
        ("linux", True, ["xclip", "wl-copy"], [WL_COPY, XCLIP]),
        ("linux", False, ["xclip", "wl-copy"], [XCLIP, WL_COPY]),
        ("linux", True, ["wl-copy"], [WL_COPY]),
        ("linux", False, ["wl-copy"], [WL_COPY]),
        ("linux", True, ["xclip"], [XCLIP]),
        ("linux", False, ["xclip"], [XCLIP]),
        ("darwin", False, [], []),
        ("linux", True, [], []),
        # The helper of another platform is left alone.
        ("darwin", True, ["wl-copy", "xclip"], []),
        ("linux", False, ["pbcopy"], []),
        ("win32", False, ["pbcopy", "wl-copy", "xclip"], []),
    ],
)
def test_native_commands_are_the_helpers_of_the_platform_on_path(
    platform, wayland, installed, commands
):
    assert _native_commands(platform, wayland, *installed) == commands


def _use(monkeypatch, *commands: list[str]) -> None:
    monkeypatch.setattr(clipboard, "native_commands", lambda: list(commands))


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

    _use(monkeypatch)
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


@pytest.mark.parametrize(
    ("codes", "copied"), [([0], True), ([1, 0], True), ([1, 1], False)]
)
def test_copy_tries_the_next_helper_once_when_one_fails(monkeypatch, codes, copied):
    ran: list[Any] = []

    def run(command: Any, **kwargs: Any) -> subprocess.CompletedProcess:
        ran.append(command)
        return subprocess.CompletedProcess(command, codes[len(ran) - 1])

    _use(monkeypatch, WL_COPY, XCLIP)
    monkeypatch.setattr(subprocess, "run", run)

    assert clipboard.copy("0512-abc") is copied
    assert ran == [WL_COPY, XCLIP][: len(codes)]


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
