"""Tests for client construction, with the three client classes patched out."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from bricktop.services import factory
from bricktop.services.factory import ClientSpec, build_client, sign_in_command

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
    ("transport", "expected", "extra"),
    [
        ("sdk", "DatabricksClient", {}),
        ("cli", "CliDatabricksClient", {}),
        # Only the auto client changes transport, so only it gets the callback.
        (None, "AutoFallbackClient", {"on_transport_change": _on_change}),
    ],
)
def test_transport_picks_the_client(classes, transport, expected, extra):
    spec = ClientSpec(transport=transport, **SETTINGS)

    client = build_client(spec, on_transport_change=_on_change)

    assert client is classes[expected].return_value
    classes[expected].assert_called_once_with(**SETTINGS, **extra)
    for name in CLASS_NAMES:
        if name != expected:
            classes[name].assert_not_called()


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


@pytest.mark.parametrize(
    ("spec", "command"),
    [
        # A token needs no login, whatever else the spec holds.
        (ClientSpec(**SETTINGS), ""),
        (
            ClientSpec(host="https://dbc.example", profile="staging"),
            "databricks auth login --profile staging",
        ),
        (
            ClientSpec(host="https://dbc.example"),
            "databricks auth login --host https://dbc.example",
        ),
        (ClientSpec(profile="my team"), "databricks auth login --profile 'my team'"),
        (ClientSpec(), ""),
    ],
)
def test_sign_in_command_is_for_a_session_without_a_token(spec, command):
    assert sign_in_command(spec) == command


def test_client_spec_is_frozen():
    spec = ClientSpec(transport="sdk")
    with pytest.raises(FrozenInstanceError):
        spec.transport = "cli"
