"""Tests for client construction, with the three client classes patched out."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from bricktop.services import factory
from bricktop.services.factory import ClientSpec, build_client

CLASS_NAMES = ("DatabricksClient", "CliDatabricksClient", "AutoFallbackClient")

SETTINGS = {
    "host": "https://dbc.example",
    "token": "t",
    "config_file": Path("databrickscfg"),
    "profile": "staging",
}


@pytest.fixture
def classes(monkeypatch) -> dict[str, MagicMock]:
    mocks = {name: MagicMock(name=name) for name in CLASS_NAMES}
    for name, mock in mocks.items():
        monkeypatch.setattr(factory, name, mock)
    return mocks


def _on_change(name: str) -> None:
    pass


@pytest.mark.parametrize(
    ("transport", "expected"),
    [("sdk", "DatabricksClient"), ("cli", "CliDatabricksClient")],
)
def test_forced_transport_builds_that_client_without_the_callback(
    classes, transport, expected
):
    spec = ClientSpec(transport=transport, **SETTINGS)

    client = build_client(spec, on_transport_change=_on_change)

    assert client is classes[expected].return_value
    classes[expected].assert_called_once_with(**SETTINGS)
    for name in CLASS_NAMES:
        if name != expected:
            classes[name].assert_not_called()


def test_no_transport_builds_the_auto_client_with_the_callback(classes):
    spec = ClientSpec(transport=None, **SETTINGS)

    client = build_client(spec, on_transport_change=_on_change)

    assert client is classes["AutoFallbackClient"].return_value
    classes["AutoFallbackClient"].assert_called_once_with(
        **SETTINGS, on_transport_change=_on_change
    )
    classes["DatabricksClient"].assert_not_called()
    classes["CliDatabricksClient"].assert_not_called()


def test_callback_is_optional(classes):
    build_client(ClientSpec())

    classes["AutoFallbackClient"].assert_called_once_with(
        host=None,
        token=None,
        config_file=None,
        profile=None,
        on_transport_change=None,
    )


def test_unknown_transport_is_rejected(classes):
    with pytest.raises(ValueError, match="unknown transport"):
        build_client(ClientSpec(transport="rest", **SETTINGS))
    for name in CLASS_NAMES:
        classes[name].assert_not_called()


def test_client_spec_is_frozen():
    spec = ClientSpec(transport="sdk")
    with pytest.raises(FrozenInstanceError):
        spec.transport = "cli"
