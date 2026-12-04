"""Command-line entry point for bricktop."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from bricktop import __version__
from bricktop import config as cfg
from bricktop import logging_setup, paths
from bricktop.app import prompt_for_config, run
from bricktop.services.auto import AutoFallbackClient
from bricktop.services.cli import CliDatabricksClient
from bricktop.services.databricks import DatabricksClient


def _cfg_path(arg: str | None) -> Path | None:
    return Path(arg).expanduser() if arg else None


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
        default="DEFAULT",
        help="Profile inside the databricks cfg (default: DEFAULT)",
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


def _run_configure(cli_config: Path | None) -> int:
    existing = cfg.load(cli_config)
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

    resolved, source = cfg.resolve(
        cli_config=_cfg_path(args.config),
        cli_databricks_cfg=_cfg_path(args.databricks_cfg),
        profile=args.profile,
    )
    print(f"  credentials: {source}")
    if not resolved:
        print("  status     : no usable credentials, run `bricktop configure`")
        return 1
    print(f"  host       : {resolved.workspace.host}")

    transport = getattr(args, "transport", None)
    factories = {
        "sdk": DatabricksClient,
        "cli": CliDatabricksClient,
    }
    factory = factories.get(transport or "", AutoFallbackClient)
    print(f"  transport  : {transport or 'auto (default)'}")
    try:
        client_kwargs: dict = {}
        if args.databricks_cfg:
            client_kwargs["config_file"] = _cfg_path(args.databricks_cfg)
        if args.profile and args.profile != "DEFAULT":
            client_kwargs["profile"] = args.profile
        client = factory(
            host=resolved.workspace.host or None,
            token=resolved.workspace.token or None,
            **client_kwargs,
        )
        me = client.me()
        active = getattr(client, "active_transport", transport)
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
    cli_dbx = _cfg_path(args.databricks_cfg)

    if args.cmd == "configure":
        return _run_configure(cli_config)
    if args.cmd == "doctor":
        return _run_doctor(args)

    if args.reset_config:
        cfg.reset(cli_config)

    resolved, source = cfg.resolve(
        cli_config=cli_config, cli_databricks_cfg=cli_dbx, profile=args.profile
    )

    if not resolved:
        # Interactive prompt then re-resolve.
        result = prompt_for_config()
        if not result:
            print("bricktop: no credentials provided; exiting", file=sys.stderr)
            return 1
        new_cfg = cfg.Config()
        new_cfg.workspace.host = result["host"]
        new_cfg.workspace.token = result["token"]
        cfg.save(new_cfg, cli_config)
        resolved = new_cfg
        source = "first-run prompt"

    client_kwargs: dict = {}
    if cli_dbx is not None:
        client_kwargs["config_file"] = cli_dbx
    if args.profile and args.profile != "DEFAULT":
        client_kwargs["profile"] = args.profile

    if args.transport == "sdk":
        factory = DatabricksClient
    elif args.transport == "cli":
        factory = CliDatabricksClient
    else:
        factory = AutoFallbackClient

    import logging

    logging.getLogger(__name__).info(
        "credentials source: %s, transport: %s", source, args.transport or "auto"
    )
    run(
        resolved,
        client_factory=factory,
        client_kwargs=client_kwargs,
        config_path=cli_config,
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
