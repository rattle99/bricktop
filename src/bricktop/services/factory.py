"""Client construction: the one place that maps a transport name to a class."""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from pathlib import Path

from bricktop.services.auto import AutoFallbackClient, TransportChangedCb
from bricktop.services.cli import CliDatabricksClient
from bricktop.services.databricks import DatabricksClient
from bricktop.services.protocol import Client


@dataclass(frozen=True)
class ClientSpec:
    """Everything needed to build a client. transport None means auto-fallback."""

    transport: str | None = None
    host: str | None = None
    token: str | None = None
    config_file: Path | None = None
    profile: str | None = None


def build_client(
    spec: ClientSpec, on_transport_change: TransportChangedCb | None = None
) -> Client:
    """Build the client for spec. Only the auto client can change transport."""
    kwargs = {
        "host": spec.host,
        "token": spec.token,
        "config_file": spec.config_file,
        "profile": spec.profile,
    }
    if spec.transport == "sdk":
        return DatabricksClient(**kwargs)
    if spec.transport == "cli":
        return CliDatabricksClient(**kwargs)
    if spec.transport is None:
        return AutoFallbackClient(**kwargs, on_transport_change=on_transport_change)
    raise ValueError(f"unknown transport: {spec.transport!r}")


def sign_in_command(spec: ClientSpec) -> str:
    """The command that signs a session built from spec in.

    Empty when the spec has a token, or names neither a profile nor a host.
    """
    if spec.token:
        return ""
    if spec.profile:
        return f"databricks auth login --profile {shlex.quote(spec.profile)}"
    if spec.host:
        return f"databricks auth login --host {shlex.quote(spec.host)}"
    return ""
