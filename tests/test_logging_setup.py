"""Tests for the log file: private to its owner, whatever opened it."""

from __future__ import annotations

import logging
import os
import stat

import pytest

from bricktop import logging_setup, paths


@pytest.fixture
def root_logger():
    """The root logger, put back as it was after configure() has changed it."""
    root = logging.getLogger()
    handlers = root.handlers[:]
    loggers = (root, logging.getLogger("urllib3"), logging.getLogger("databricks.sdk"))
    levels = [logger.level for logger in loggers]
    umask = os.umask(0o022)
    yield root
    os.umask(umask)
    for handler in root.handlers:
        if handler not in handlers:
            handler.close()
    root.handlers[:] = handlers
    for logger, level in zip(loggers, levels, strict=True):
        logger.setLevel(level)


def test_the_log_and_its_backups_are_private(root_logger):
    backup = paths.STATE_DIR / "bricktop.log.1"
    backup.parent.mkdir(parents=True)
    backup.touch()
    backup.chmod(0o644)

    logging_setup.configure()
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    assert stat.S_IMODE(paths.LOG_FILE.stat().st_mode) == 0o600
    root_logger.handlers[0].doRollover()
    assert stat.S_IMODE(paths.LOG_FILE.stat().st_mode) == 0o600


def test_a_log_that_cannot_be_made_private_says_so_in_the_log(root_logger, monkeypatch):
    def refuse(path, mode):
        raise PermissionError("not the owner")

    monkeypatch.setattr(paths.os, "chmod", refuse)
    logging_setup.configure()
    assert paths.LOG_FILE.read_text(encoding="utf-8").count("WARNING") == 1
    root_logger.handlers[0].doRollover()
    assert paths.LOG_FILE.read_text(encoding="utf-8").count("WARNING") == 1
