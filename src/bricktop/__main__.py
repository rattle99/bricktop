"""Command-line entry point for bricktop."""

from __future__ import annotations

import argparse
import functools
import sys
import tomllib
from pathlib import Path

from bricktop import __version__
from bricktop import config as cfg
from bricktop import logging_setup, paths
from bricktop.app import prompt_for_config, run
from bricktop.services.factory import ClientSpec, build_client

_INVALID_TOML = (tomllib.TOMLDecodeError, UnicodeDecodeError)


def _cfg_path(arg: str | None) -> Path | None:
    return Path(arg).expanduser() if arg else None


def _resolve(args: argparse.Namespace) -> tuple[cfg.Config | None, str]:
    return cfg.resolve(
        cli_config=_cfg_path(args.config),
        cli_databricks_cfg=_cfg_path(args.databricks_cfg),
        profile=args.profile,
    )


def _client_spec(args: argparse.Namespace, resolved: cfg.Config) -> ClientSpec:
    return ClientSpec(
        transport=args.transport,
        host=resolved.workspace.host or None,
        token=resolved.workspace.token or None,
        config_file=_cfg_path(args.databricks_cfg),
        profile=args.profile,
    )


def _invalid_config(args: argparse.Namespace, exc: Exception) -> int:
    path = _cfg_path(args.config) or paths.CONFIG_FILE
    print(
        f"bricktop: {path} is not valid TOML ({exc}); "
        "fix the file or delete it with --reset-config",
        file=sys.stderr,
    )
    return 1


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="bricktop", description=__doc__)
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    parser.add_argument("--debug", action="store_true", help="Enable debug logging")
    parser.add_argument(
        "--reset-config",
        action="store_true",
        help="Delete bricktop's config.toml before launching",
    )
    parser.add_argument(
        "--config",
        metavar="PATH",
        help="Alternate bricktop config.toml path (overrides XDG location)",
    )
    parser.add_argument(
        "--databricks-cfg",
        metavar="PATH",
        help="Alternate ~/.databrickscfg path (passed to the SDK)",
    )
    parser.add_argument(
        "--profile",
        metavar="NAME",
        default=None,
        help="Take host and token from this profile of the databricks cfg; "
        "when given it wins over DATABRICKS_HOST/DATABRICKS_TOKEN and config.toml",
    )
    parser.add_argument(
        "--transport",
        choices=["sdk", "cli"],
        default=None,
        help="Force a specific transport. Omit to use the default behaviour: "
        "try the Python SDK and fall back to the databricks CLI on failure.",
    )

    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("configure", help="Open the first-run config dialog and exit")
    sub.add_parser("doctor", help="Print resolved paths and credential source")

    return parser.parse_args(argv)


def _run_configure(args: argparse.Namespace) -> int:
    cli_config = _cfg_path(args.config)
    try:
        existing = cfg.load(cli_config)
    except _INVALID_TOML as exc:
        return _invalid_config(args, exc)
    initial_host = existing.workspace.host if existing else ""
    result = prompt_for_config(initial_host=initial_host)
    if not result:
        print("configure: cancelled", file=sys.stderr)
        return 1
    new_cfg = existing or cfg.Config()
    new_cfg.workspace.host = result["host"]
    new_cfg.workspace.token = result["token"]
    path = cfg.save(new_cfg, cli_config)
    print(f"saved {path}")
    return 0


def _run_doctor(args: argparse.Namespace) -> int:
    print("bricktop doctor")
    print(f"  CONFIG_DIR : {paths.CONFIG_DIR}")
    print(f"  CACHE_DIR  : {paths.CACHE_DIR}")
    print(f"  STATE_DIR  : {paths.STATE_DIR}")
    print(f"  config.toml: {paths.CONFIG_FILE}  (exists={paths.CONFIG_FILE.exists()})")
    print(f"  log file   : {paths.LOG_FILE}")

    try:
        resolved, source = _resolve(args)
    except _INVALID_TOML as exc:
        return _invalid_config(args, exc)
    print(f"  credentials: {source}")
    if not resolved:
        # `bricktop configure` writes config.toml, which --profile ignores.
        hint = "" if args.profile is not None else ", run `bricktop configure`"
        print(f"  status     : no usable credentials{hint}")
        return 1

    spec = _client_spec(args, resolved)
    print(f"  transport  : {spec.transport or 'auto (default)'}")
    try:
        client = build_client(spec)
    except Exception as exc:  # noqa: BLE001
        print(f"  host       : {resolved.workspace.host}")
        print(f"  status     : client setup failed: {exc}")
        return 2
    print(f"  host       : {client.host or resolved.workspace.host}")
    try:
        me = client.me()
        active = getattr(client, "active_transport", spec.transport)
        print(f"  user       : {me}")
        print(f"  status     : ok (active transport: {active})")
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"  status     : connectivity failed: {exc}")
        return 2


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    logging_setup.configure(debug=args.debug)
    paths.ensure_dirs()

    cli_config = _cfg_path(args.config)

    if args.cmd == "configure":
        return _run_configure(args)
    if args.cmd == "doctor":
        return _run_doctor(args)

    if args.reset_config:
        cfg.reset(cli_config)

    try:
        resolved, source = _resolve(args)
    except _INVALID_TOML as exc:
        return _invalid_config(args, exc)

    if not resolved:
        if args.profile is not None:
            # The setup dialog writes config.toml, which --profile ignores.
            print(f"bricktop: {source}", file=sys.stderr)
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
        resolved = new_cfg
        source = "first-run prompt"

    import logging

    logging.getLogger(__name__).info(
        "credentials source: %s, transport: %s", source, args.transport or "auto"
    )
    run(
        resolved,
        client_factory=functools.partial(build_client, _client_spec(args, resolved)),
        config_path=cli_config,
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
