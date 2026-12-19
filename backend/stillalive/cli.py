"""Command line entry point: `stillalive <command>`.

Server commands (api, worker, migrate, gen-key) run Stillalive itself. Client commands
(login, validate, apply, status) talk to a running instance over its API.
"""

import argparse
import json
import os
import sys
from pathlib import Path

CREDENTIALS = (
    Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "stillalive" / "credentials.json"
)


# --- server -----------------------------------------------------------------------------


def _api(args: argparse.Namespace) -> int:
    import uvicorn

    uvicorn.run("stillalive.api.app:app", host=args.host, port=args.port)
    return 0


def _worker(args: argparse.Namespace) -> int:
    from stillalive.jobs.worker import run_forever

    run_forever()
    return 0


def _migrate(args: argparse.Namespace) -> int:
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(Path(__file__).resolve().parent.parent / "alembic.ini"))
    command.upgrade(cfg, "head")
    return 0


def _gen_key(args: argparse.Namespace) -> int:
    from stillalive.security.crypto import generate_master_key

    print(generate_master_key())
    return 0


# --- client -----------------------------------------------------------------------------


def _client():
    import httpx

    url = os.environ.get("STILLALIVE_URL")
    token = os.environ.get("STILLALIVE_TOKEN")
    if (not url or not token) and CREDENTIALS.exists():
        saved = json.loads(CREDENTIALS.read_text())
        url, token = url or saved.get("url"), token or saved.get("token")
    if not url or not token:
        sys.exit("Not logged in. Run `stillalive login` or set STILLALIVE_URL and STILLALIVE_TOKEN.")
    return httpx.Client(base_url=url.rstrip("/"), headers={"Authorization": f"Bearer {token}"}, timeout=60)


def _login(args: argparse.Namespace) -> int:
    import getpass

    import httpx

    password = getpass.getpass("Password: ")
    body = {"email": args.email, "password": password}
    if args.totp:
        body["totp"] = input("Two-factor code: ")
    with httpx.Client(base_url=args.url.rstrip("/"), timeout=30) as c:
        resp = c.post("/api/auth/login", json=body)
        if resp.status_code != 200:
            print(f"Login failed: {resp.text}", file=sys.stderr)
            return 1
        session_token = resp.json()["token"]
        resp = c.post("/api/auth/tokens", headers={"Authorization": f"Bearer {session_token}"})
        resp.raise_for_status()
    CREDENTIALS.parent.mkdir(parents=True, exist_ok=True)
    CREDENTIALS.write_text(json.dumps({"url": args.url, "token": resp.json()["token"]}))
    CREDENTIALS.chmod(0o600)
    print(f"Logged in. Token saved to {CREDENTIALS}")
    return 0


def _validate(args: argparse.Namespace) -> int:
    from stillalive import config_file

    errors = config_file.validate(args.file)
    for e in errors:
        print(e, file=sys.stderr)
    if not errors:
        spec = config_file.load(args.file)
        count = sum(len(p.resources) for p in spec.projects)
        print(f"{args.file} is valid: {len(spec.projects)} projects, {count} resources.")
    return 1 if errors else 0


def _apply(args: argparse.Namespace) -> int:
    from stillalive import config_file

    errors = config_file.validate(args.file)
    if errors:
        for e in errors:
            print(e, file=sys.stderr)
        return 1
    with _client() as client:
        applier = config_file.Applier(client, dry_run=args.dry_run)
        try:
            changes = applier.apply(config_file.load(args.file), prune=args.prune)
        except RuntimeError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
    prefix = "would " if args.dry_run else ""
    for change in changes:
        print(f"{prefix}{change}")
    print("No changes." if not changes else f"{len(changes)} change(s){' planned' if args.dry_run else ''}.")
    return 0


def _status(args: argparse.Namespace) -> int:
    with _client() as client:
        projects = client.get("/api/projects").json()
    worst = 0
    for p in projects:
        print(p["name"] + (" (archived)" if p["archived"] else ""))
        for r in p["resources"]:
            st = r.get("state") or {}
            risk = st.get("next_risk")
            when = st.get("next_risk_at") or ""
            line = f"  {r['name']:<24} {st.get('state', 'unknown'):<10} "
            line += f"{risk.replace('_', ' ')} {when[:16].replace('T', ' ')}" if risk else "no risk"
            print(line)
            if st.get("state") in ("suspended", "deleted"):
                worst = 2
    return worst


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

    login = sub.add_parser("login", help="log in to a Stillalive instance and save an API token")
    login.add_argument("--url", required=True)
    login.add_argument("--email", required=True)
    login.add_argument("--totp", action="store_true", help="prompt for a two-factor code")
    login.set_defaults(fn=_login)

    for name, fn, help_text in (
        ("validate", _validate, "check a .lifecycle.yml file"),
        ("apply", _apply, "sync a .lifecycle.yml file to your account"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("-f", "--file", default=".lifecycle.yml")
        if name == "apply":
            p.add_argument("--dry-run", action="store_true", help="show changes without making them")
            p.add_argument(
                "--prune", action="store_true", help="remove projects and resources not in the file"
            )
        p.set_defaults(fn=fn)

    sub.add_parser("status", help="show every resource's state and next risk").set_defaults(fn=_status)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.fn(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
