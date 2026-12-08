"""Auto-fallback transport: try SDK first, fall back to the `databricks` CLI.

bricktop falls back to the CLI when the SDK gets no response from the
workspace, or when the workspace refuses even to identify the user. A
permission error on one resource does not switch. The choice is made once:
after the first SDK success the session stays on the SDK, and after a
switch every call goes straight to the CLI.

A failed setup of the SDK client switches to the CLI as well, but only when
a token was given. Without a token it is a sign-in problem that the CLI
would hit too, so the error is raised as it is.
"""

from __future__ import annotations

import functools
import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from databricks.sdk.errors import DatabricksError

from bricktop.services.cli import (
    CliDatabricksClient,
    CliNotFoundError,
    is_cli_available,
)
from bricktop.services.databricks import DatabricksClient

log = logging.getLogger(__name__)

TransportChangedCb = Callable[[str], None]


class AutoFallbackClient:
    """SDK-first client that moves to the CLI when the SDK is unusable, then sticks."""

    def __init__(
        self,
        host: str | None = None,
        token: str | None = None,
        config_file: Path | None = None,
        profile: str | None = None,
        on_transport_change: TransportChangedCb | None = None,
    ) -> None:
        """Build the SDK client, or the CLI client when that fails with a token.

        Without a token a failed setup is a sign-in problem that the CLI would
        hit as well. It is raised, so the app shows it as a setup error that
        `r` retries on the SDK.
        """
        self._init_args = {
            "host": host,
            "token": token,
            "config_file": config_file,
            "profile": profile,
        }
        self._sdk: DatabricksClient | None = None
        self._cli: CliDatabricksClient | None = None
        self._active_name = "sdk"
        self._sdk_healthy = False
        self._on_change = on_transport_change
        self._host_cache = host
        self._switch_lock = threading.Lock()
        try:
            sdk = DatabricksClient(**self._init_args)
        except Exception as exc:  # noqa: BLE001
            if not token:
                raise
            # No callback from here: the caller is still waiting for the client
            # and reads active_transport once it has it.
            self._use_cli(exc, "client setup")
        else:
            self._sdk = sdk
            self._host_cache = host or sdk.host

    @property
    def host(self) -> str:
        active = self._active
        return active.host if active is not None else (self._host_cache or "")

    @property
    def active_transport(self) -> str:
        return self._active_name

    @property
    def auth_type(self) -> str:
        """The sign-in of the SDK client while it is the active transport."""
        sdk = self._sdk if self._active_name == "sdk" else None
        return sdk.auth_type if sdk is not None else ""

    @property
    def _active(self) -> DatabricksClient | CliDatabricksClient | None:
        return self._sdk if self._active_name == "sdk" else self._cli

    def _use_cli(self, reason: BaseException, failed: str) -> None:
        """Make the CLI the active transport, or raise when it is not installed."""
        if not is_cli_available():
            # One sentence, so the reason survives the trimmed error banner.
            raise CliNotFoundError(
                f"SDK {failed} failed and `databricks` CLI is not installed for "
                f"fallback: {reason}"
            ) from reason
        log.warning(
            "SDK %s failed; switching to CLI transport. reason=%s", failed, reason
        )
        self._cli = CliDatabricksClient(**self._init_args)
        self._active_name = "cli"

    def _switch_to_cli(self, reason: BaseException) -> None:
        self._use_cli(reason, "call")
        if self._on_change is not None:
            try:
                self._on_change(self._active_name)
            except Exception:  # noqa: BLE001
                log.exception("transport-change callback raised")

    def _sdk_unusable(
        self, sdk: DatabricksClient, method_name: str, exc: Exception
    ) -> bool:
        """Whether a failure before any SDK success means the SDK cannot be used."""
        if isinstance(exc, DatabricksError):
            if method_name == "me":
                return True
            # The workspace answered. Asking who we are tells one refused
            # resource apart from a workspace that refuses this client outright.
            try:
                sdk.me()
            except (OSError, ValueError):
                # A call on another worker may have succeeded during the probe.
                return not self._sdk_healthy
            self._sdk_healthy = True
            return False
        # DatabricksError is an OSError too, hence the order. What is left is no
        # response at all: connection, TLS, timeout or local auth configuration.
        # Any other type is a bug and must not look like a network problem.
        return isinstance(exc, (OSError, ValueError))

    def _call(self, method_name: str, /, *args: Any, **kwargs: Any) -> Any:
        if self._active_name == "sdk":
            sdk = self._sdk
            assert sdk is not None
            try:
                result = getattr(sdk, method_name)(*args, **kwargs)
            except Exception as exc:  # noqa: BLE001
                # One worker at a time decides, so only one probes and switches.
                # A worker that finds the switch already made retries on the CLI.
                with self._switch_lock:
                    if self._active_name == "sdk":
                        if self._sdk_healthy or not self._sdk_unusable(
                            sdk, method_name, exc
                        ):
                            raise
                        self._switch_to_cli(exc)
            else:
                self._sdk_healthy = True
                return result
        cli = self._cli
        assert cli is not None
        return getattr(cli, method_name)(*args, **kwargs)

    def __getattr__(self, name: str) -> Callable[..., Any]:
        """Forward every other public name to the active transport through _call."""
        # copy, pickle and hasattr probe for private hooks, some of them on an
        # instance whose __init__ has not run, so those names must stay missing.
        # Python also lands here when a property of this class raises
        # AttributeError, and that error must not come back as a callable.
        if name.startswith("_") or hasattr(type(self), name):
            raise AttributeError(
                f"{type(self).__name__!r} object has no attribute {name!r}"
            )
        return functools.partial(self._call, name)
