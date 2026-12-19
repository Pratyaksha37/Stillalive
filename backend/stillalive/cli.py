"""Command line entry point: `stillalive <command>`."""

import argparse
import sys


def _api(args: argparse.Namespace) -> None:
    import uvicorn

    uvicorn.run("stillalive.api.app:app", host=args.host, port=args.port)


def _worker(args: argparse.Namespace) -> None:
    from stillalive.jobs.worker import run_forever

    run_forever()


def _migrate(args: argparse.Namespace) -> None:
    from pathlib import Path

    from alembic import command
    from alembic.config import Config

    cfg = Config(str(Path(__file__).resolve().parent.parent / "alembic.ini"))
    command.upgrade(cfg, "head")


def _gen_key(args: argparse.Namespace) -> None:
    from stillalive.security.crypto import generate_master_key

    print(generate_master_key())


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="stillalive", description="Free-tier lifecycle manager")
    sub = parser.add_subparsers(dest="command", required=True)

    api = sub.add_parser("api", help="run the HTTP API")
    api.add_argument("--host", default="0.0.0.0")
    api.add_argument("--port", type=int, default=8000)
    api.set_defaults(fn=_api)

    sub.add_parser("worker", help="run the scheduler and job worker").set_defaults(fn=_worker)
    sub.add_parser("migrate", help="apply database migrations").set_defaults(fn=_migrate)
    sub.add_parser("gen-key", help="print a new local master key").set_defaults(fn=_gen_key)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result = args.fn(args)
    return int(result or 0)


if __name__ == "__main__":
    sys.exit(main())
