"""Command-line entry point for bricktop."""

from __future__ import annotations

import argparse
import dataclasses
import functools
import json
import logging
import os
import sys
import threading
import time
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

from bricktop import __version__
from bricktop import config as cfg
from bricktop import logging_setup, paths
from bricktop.app import ONE_HOUR_MS, prompt_for_config, run
from bricktop.scope import SCOPES, Scope
from bricktop.services.cli import is_cli_available
from bricktop.services.demo import DEMO_HOST, TAG_PREFIX, TAG_USER, DemoClient
from bricktop.services.factory import ClientSpec, build_client, sign_in_command
from bricktop.services.protocol import Client
from bricktop.services.runs import combine_runs
from bricktop.services.text import printable
from bricktop.summary import FAILED_WINDOW_MS, as_json, one_line, summarize

log = logging.getLogger(__name__)

_INVALID_TOML = (tomllib.TOMLDecodeError, UnicodeDecodeError)

# How long `status` waits for the workspace. A status bar would rather show a
# placeholder than hang.
STATUS_TIMEOUT_SECONDS = 10

# One line in a status bar or a script's log, never a traceback.
_MAX_REASON = 200

# Where the cfg file and the CLI are found is no credential: these stay in the
# environment whichever source the credentials come from.
_KEPT_VARIABLES = frozenset({"DATABRICKS_CONFIG_FILE", "DATABRICKS_CLI_PATH"})


def _cfg_path(arg: str | None) -> Path | None:
    return Path(arg).expanduser() if arg else None


def _resolve(args: argparse.Namespace) -> cfg.Resolved:
    return cfg.resolve(
        cli_config=_cfg_path(args.config),
        cli_databricks_cfg=_cfg_path(args.databricks_cfg),
        profile=args.profile,
    )


def _client_spec(args: argparse.Namespace, resolved: cfg.Resolved) -> ClientSpec:
    assert resolved.config is not None
    workspace = resolved.config.workspace
    profile = args.profile
    if profile is None and not workspace.token:
        # Without a token the profile is what tells the SDK how to sign in.
        profile = resolved.profile
    return ClientSpec(
        transport=args.transport,
        host=workspace.host or None,
        token=workspace.token or None,
        config_file=cfg.databricks_cfg_path(_cfg_path(args.databricks_cfg)),
        profile=profile,
    )


def _align_environment(args: argparse.Namespace, resolved: cfg.Resolved) -> None:
    """Make the process environment match the one source of credentials.

    The SDK reads the environment before the profile, so without this a
    profile without a token would pick up DATABRICKS_TOKEN from the shell.
    The token helper the SDK starts reads the environment as well, so it is
    told which cfg file was asked for. Runs on the main thread, before any
    worker exists.
    """
    databricks_cfg = _cfg_path(args.databricks_cfg)
    if databricks_cfg is not None:
        os.environ["DATABRICKS_CONFIG_FILE"] = str(databricks_cfg)
    if resolved.from_env:
        return
    for name in list(os.environ):
        if name.startswith("DATABRICKS_") and name not in _KEPT_VARIABLES:
            del os.environ[name]


def _invalid_config_reason(args: argparse.Namespace, exc: Exception) -> str:
    path = _cfg_path(args.config) or paths.CONFIG_FILE
    return (
        f"{path} is not valid TOML ({exc}); "
        "fix the file or delete it with --reset-config"
    )


def _invalid_config(args: argparse.Namespace, exc: Exception) -> int:
    print(f"bricktop: {_invalid_config_reason(args, exc)}", file=sys.stderr)
    return 1


# Options accepted both before and after a subcommand, defined once so the
# copies cannot drift apart.
_SHARED_OPTIONS: dict[str, dict] = {
    "--debug": {"action": "store_true", "help": "Enable debug logging"},
    "--config": {
        "metavar": "PATH",
        "help": "Alternate bricktop config.toml path (overrides XDG location)",
    },
    "--databricks-cfg": {
        "metavar": "PATH",
        "help": "Alternate ~/.databrickscfg path (passed to the SDK)",
    },
    "--profile": {
        "metavar": "NAME",
        "default": None,
        "help": "Take the workspace from this profile of the databricks cfg, which "
        "needs a host and may have a token; when given it wins over "
        "DATABRICKS_HOST/DATABRICKS_TOKEN and config.toml",
    },
    "--transport": {
        "choices": ["sdk", "cli"],
        "default": None,
        "help": "Force a specific transport. Omit to use the default behaviour: "
        "try the Python SDK and fall back to the databricks CLI on failure.",
    },
}


# What the subcommands that talk to the workspace accept after their name.
_WORKSPACE_OPTIONS = (
    "--config",
    "--databricks-cfg",
    "--profile",
    "--transport",
    "--debug",
)


def _add_options(
    parser: argparse.ArgumentParser, *flags: str, after_command: bool = False
) -> None:
    for flag in flags:
        kwargs = _SHARED_OPTIONS[flag]
        if after_command:
            # A sub-parser default would overwrite the value given before the
            # subcommand; suppressed, an option left out sets nothing.
            kwargs = {**kwargs, "default": argparse.SUPPRESS}
        parser.add_argument(flag, **kwargs)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    # No abbreviations: Python 3.11 and 3.12+ match them differently after a
    # subcommand.
    parser = argparse.ArgumentParser(
        prog="bricktop", description=__doc__, allow_abbrev=False
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    _add_options(parser, "--debug")
    parser.add_argument(
        "--reset-config",
        action="store_true",
        help="Delete bricktop's config.toml before launching",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Run with built-in sample data: no workspace, no credentials, "
        "nothing saved",
    )
    _add_options(parser, "--config", "--databricks-cfg", "--profile", "--transport")

    sub = parser.add_subparsers(dest="cmd")
    configure = sub.add_parser(
        "configure",
        help="Open the first-run config dialog and exit",
        allow_abbrev=False,
    )
    _add_options(configure, "--config", "--debug", after_command=True)
    doctor = sub.add_parser(
        "doctor", help="Print resolved paths and credential source", allow_abbrev=False
    )
    _add_options(doctor, *_WORKSPACE_OPTIONS, after_command=True)
    status = sub.add_parser(
        "status",
        help="Print one line of running, failed and idle work, or JSON, and exit",
        allow_abbrev=False,
    )
    status.add_argument(
        "--json", action="store_true", help="Print the summary as JSON instead"
    )
    status.add_argument(
        "--scope",
        choices=SCOPES,
        default=None,
        help="Whose work to count; omit to use the scope saved in config.toml",
    )
    _add_options(status, *_WORKSPACE_OPTIONS, after_command=True)

    return parser.parse_args(argv)


def _run_configure(args: argparse.Namespace) -> int:
    cli_config = _cfg_path(args.config)
    try:
        existing = cfg.load(cli_config)
    except _INVALID_TOML as exc:
        return _invalid_config(args, exc)
    stored = existing.workspace if existing else cfg.WorkspaceCfg()
    # The stored token goes in too: saving an untouched field keeps it, and
    # clearing the field removes it.
    result = prompt_for_config(initial_host=stored.host, initial_token=stored.token)
    if not result:
        print("configure: cancelled", file=sys.stderr)
        return 1
    new_cfg = existing or cfg.Config()
    new_cfg.workspace.host = result["host"]
    new_cfg.workspace.token = result["token"]
    path = cfg.save(new_cfg, cli_config)
    print(f"saved {path}")
    return 0


def _print_sign_in(spec: ClientSpec) -> None:
    """Add the doctor line that names the way out of a failed sign-in."""
    command = sign_in_command(spec)
    if not command:
        return
    note = "" if is_cli_available() else "  (install the Databricks CLI first)"
    print(f"  sign in    : {command}{note}")


def _run_doctor(args: argparse.Namespace) -> int:
    print("bricktop doctor")
    print(f"  CONFIG_DIR : {paths.CONFIG_DIR}")
    print(f"  CACHE_DIR  : {paths.CACHE_DIR}")
    print(f"  STATE_DIR  : {paths.STATE_DIR}")
    print(f"  config.toml: {paths.CONFIG_FILE}  (exists={paths.CONFIG_FILE.exists()})")
    print(f"  log file   : {paths.LOG_FILE}")

    try:
        resolved = _resolve(args)
    except _INVALID_TOML as exc:
        return _invalid_config(args, exc)
    print(f"  credentials: {resolved.source}")
    if not resolved.config:
        # `bricktop configure` writes config.toml, which --profile ignores.
        hint = "" if args.profile is not None else ", run `bricktop configure`"
        print(f"  status     : no usable credentials{hint}")
        return 1
    workspace = resolved.config.workspace
    token = "yes" if workspace.token else "no (signs in without one)"
    print(f"  token      : {token}")

    spec = _client_spec(args, resolved)
    print(f"  transport  : {spec.transport or 'auto (default)'}")
    _align_environment(args, resolved)
    try:
        client = build_client(spec)
    except Exception as exc:  # noqa: BLE001
        print(f"  host       : {workspace.host}")
        print(f"  status     : client setup failed: {exc}")
        _print_sign_in(spec)
        return 2
    print(f"  host       : {client.host or workspace.host}")
    auth = getattr(client, "auth_type", "")
    if isinstance(auth, str) and auth:
        print(f"  auth       : {auth}")
    try:
        me = client.me()
        active = getattr(client, "active_transport", spec.transport)
        print(f"  user       : {me}")
        print(f"  status     : ok (active transport: {active})")
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"  status     : connectivity failed: {exc}")
        _print_sign_in(spec)
        return 2


class _StatusError(Exception):
    """Why status has no answer; code 1 for a local cause, 2 for the workspace."""

    def __init__(self, reason: str, code: int) -> None:
        super().__init__(reason)
        self.code = code


def _one_line_reason(reason: str) -> str:
    # An API error can quote workspace text, such as a name.
    line = " ".join(printable(reason).split())
    return line if len(line) <= _MAX_REASON else line[: _MAX_REASON - 3] + "..."


def _status_failed(args: argparse.Namespace, exc: _StatusError) -> int:
    reason = _one_line_reason(str(exc))
    log.warning("status: %s", reason)
    print(json.dumps({"error": reason}, indent=2) if args.json else "bricktop ?")
    print(f"bricktop: {reason}", file=sys.stderr)
    return exc.code


def _status_credentials(args: argparse.Namespace) -> cfg.Resolved:
    """The credentials for status, without the setup dialog."""
    try:
        resolved = _resolve(args)
    except _INVALID_TOML as exc:
        raise _StatusError(_invalid_config_reason(args, exc), 1) from exc
    if not resolved.config:
        if args.profile is not None:
            raise _StatusError(resolved.source, 1)
        raise _StatusError("no usable credentials, run `bricktop configure`", 1)
    return resolved


def _status_scope(args: argparse.Namespace, ui: cfg.UiCfg) -> Scope:
    """The scope asked for, else the saved one; me is filled in once known."""
    name = args.scope or ui.scope
    if name == "tagged" and not (ui.tag_prefix or ui.tag_user):
        raise _StatusError(
            "scope tagged needs tag_prefix or tag_user in config.toml", 1
        )
    return Scope(name, "", ui.tag_prefix, ui.tag_user)


def _status_answer(
    factory: Callable[[], Client], scope: Scope, window_ms: int, host: str
) -> tuple[Any, ...]:
    """For the worker thread: what the workspace holds in scope, summarized.

    Returns the summary, the host, the user, the truncated flag and the time.
    """
    try:
        client = factory()
    except Exception as exc:  # noqa: BLE001
        raise _StatusError(f"client setup failed: {exc}", 2) from exc
    try:
        me = client.me()
        clusters = client.fetch_all_purpose_clusters()
        # The window first: combine_runs needs the active runs to be the
        # later of the two.
        window = client.fetch_recent_runs(window_ms)
        runs = combine_runs(window, client.fetch_active_runs())
    except Exception as exc:  # noqa: BLE001
        raise _StatusError(f"request failed: {exc}", 2) from exc
    scope = dataclasses.replace(scope, me=me)
    now_ms = int(time.time() * 1000)
    summary = summarize(
        [c for c in clusters if scope.matches_cluster(c)],
        [r for r in runs.rows if scope.matches_run(r)],
        now_ms,
    )
    return summary, client.host or host, me, runs.truncated, now_ms


def _in_time(task: Callable[[], Any]) -> Any:
    """task's result, or a _StatusError once STATUS_TIMEOUT_SECONDS have passed.

    task runs in a daemon thread: a request that hangs cannot be cancelled,
    and that thread does not hold the process at exit.
    """
    outcome: dict[str, Any] = {}

    def work() -> None:
        try:
            outcome["result"] = task()
        except BaseException as exc:  # noqa: BLE001
            outcome["error"] = exc

    thread = threading.Thread(target=work, name="bricktop-status", daemon=True)
    thread.start()
    thread.join(STATUS_TIMEOUT_SECONDS)
    if thread.is_alive():
        raise _StatusError(f"timed out after {STATUS_TIMEOUT_SECONDS:g}s", 2)
    if "error" in outcome:
        raise outcome["error"]
    return outcome["result"]


def _run_status(args: argparse.Namespace) -> int:
    """Print what is running, failed and idle in scope, without the interface."""
    try:
        # main() checks the subcommands before --demo, so status looks itself.
        resolved = None if args.demo else _status_credentials(args)
        config = _demo_config() if resolved is None else resolved.config
        assert config is not None
        scope = _status_scope(args, config.ui)
        if resolved is None:
            factory: Callable[[], Client] = DemoClient
        else:
            _align_environment(args, resolved)
            factory = functools.partial(build_client, _client_spec(args, resolved))
        # A status bar asks often, so the scan goes back no further than a
        # failure counts. A run that started before that and failed within
        # it counts on the Now tab but is missed here: the price of a fast
        # scan.
        window_ms = min(config.ui.run_window_hours * ONE_HOUR_MS, FAILED_WINDOW_MS)
        summary, host, user, truncated, now_ms = _in_time(
            functools.partial(
                _status_answer, factory, scope, window_ms, config.workspace.host
            )
        )
    except _StatusError as exc:
        return _status_failed(args, exc)
    if args.json:
        answer = as_json(
            summary,
            host=host,
            user=user,
            scope=scope.name,
            truncated=truncated,
            now_ms=now_ms,
        )
        print(json.dumps(answer, indent=2))
    else:
        print(one_line(summary))
    return 0


def _demo_config() -> cfg.Config:
    """The settings of the demo, built in code so no file is read."""
    return cfg.Config(
        workspace=cfg.WorkspaceCfg(host=DEMO_HOST),
        ui=cfg.UiCfg(refresh_seconds=2, tag_prefix=TAG_PREFIX, tag_user=TAG_USER),
    )


def _run_demo() -> int:
    """Run the app over sample data, away from every file and credential."""
    run(_demo_config(), client_factory=lambda **_: DemoClient(), demo=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    logging_setup.configure(debug=args.debug)
    paths.ensure_dirs()

    cli_config = _cfg_path(args.config)

    if args.cmd == "configure":
        return _run_configure(args)
    if args.cmd == "doctor":
        return _run_doctor(args)
    if args.cmd == "status":
        return _run_status(args)
    if args.demo:
        # Before --reset-config: the demo leaves config.toml as it is.
        return _run_demo()

    if args.reset_config:
        cfg.reset(cli_config)

    try:
        resolved = _resolve(args)
    except _INVALID_TOML as exc:
        return _invalid_config(args, exc)

    if not resolved.config:
        if args.profile is not None:
            # The setup dialog writes config.toml, which --profile ignores.
            print(f"bricktop: {resolved.source}", file=sys.stderr)
            return 1
        # Interactive prompt then re-resolve.
        result = prompt_for_config()
        if not result:
            print("bricktop: no credentials provided; exiting", file=sys.stderr)
            return 1
        new_cfg = cfg.load(cli_config) or cfg.Config()
        new_cfg.workspace.host = result["host"]
        new_cfg.workspace.token = result["token"]
        cfg.save(new_cfg, cli_config)
        resolved = cfg.Resolved(new_cfg, "first-run prompt")

    log.info(
        "credentials source: %s, transport: %s",
        resolved.source,
        args.transport or "auto",
    )
    _align_environment(args, resolved)
    spec = _client_spec(args, resolved)
    run(
        resolved.config,
        client_factory=functools.partial(build_client, spec),
        config_path=cli_config,
        sign_in=sign_in_command(spec),
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
