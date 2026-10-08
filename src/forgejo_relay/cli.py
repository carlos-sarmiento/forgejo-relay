"""Command line: ``forgejo-relay serve`` and ``forgejo-relay validate-config``."""

from __future__ import annotations

import argparse
import logging
import sys

from .config import ConfigError, config_path, load_config

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"


def _serve() -> int:
    import uvicorn

    from .api import build_app

    try:
        config = load_config(config_path())
    except ConfigError as exc:
        logging.getLogger("forgejo_relay").error("config invalid: %s", exc)
        return 1
    app = build_app(config)
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="0.0.0.0",
            port=8080,
            workers=1,
            log_level="info",
            proxy_headers=False,
            server_header=False,
        )
    )
    app.state.server = server
    server.run()
    return int(app.state.exit_code)


def _validate(path: str | None) -> int:
    try:
        load_config(path or config_path())
    except ConfigError as exc:
        print(f"config invalid: {exc}", file=sys.stderr)
        return 1
    print("config ok")
    return 0


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)
    # httpx logs every request at INFO; the relay logs its own summaries.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(prog="forgejo-relay")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("serve", help="run the relay")
    check = sub.add_parser("validate-config", help="parse a config file and exit")
    check.add_argument("path", nargs="?")
    args = parser.parse_args(argv)
    if args.command == "serve":
        sys.exit(_serve())
    sys.exit(_validate(args.path))
