"""springform — blow a prebaked colima container form into a per-repo container.

SKELETON. See SPEC.md. The substrate (colima, §4), the prebuilt-pi form (§7),
and the host-owned upstream (§6) are decided; the verbs below are stubs that
document the surface until they get built.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable

from springform import state
from springform.engine import ColimaEngine, Engine, EngineError
from springform.github import GitHubError

# (name, one-line help) — surface only. Order is roughly the lifecycle you walk
# through. `up` is built separately below because it carries the flags.
_COMMANDS: list[tuple[str, str]] = [
    ("prebake", "build/refresh the form image from base.toml"),
    ("up", "start a container: clone <repo>, inject --env, mount --data, point pi upstream"),
    ("down", "stop a container ([<id>| --all]); --rm also deletes it"),
    ("ps", "list running + stopped containers, their mounts and ports"),
    ("exec", "run a command in a container (-- cmd...)"),
    ("shell", "interactive shell into a container"),
    ("logs", "show a container's logs"),
    ("rm", "delete a container (keeps the form)"),
]


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="springform",
        description="prebaked colima container form → per-repo container (see SPEC.md)",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    up = sub.add_parser("up", help="start a container from the form")
    up.add_argument("repo", help="GitHub shorthand: jswest/bartleby, a URL, or a local path")
    up.add_argument("--env", metavar="FILE", help="host env file to pass in (opt-in)")
    up.add_argument("--data", metavar="DIR", help="host dir bind-mounted at guest /data (rw)")
    up.add_argument("--data-ro", action="store_true", help="mount --data read-only")
    up.add_argument("--forward", metavar="H:G", action="append", default=[],
                    help="repeatable; publish guest port G on host port H")
    up.add_argument("--upstream", metavar="URL",
                    help="model server URL as seen by guest pi "
                         "(default from base.toml: host.docker.internal:11434)")
    up.add_argument("--model", metavar="ID", action="append", default=[],
                    help="repeatable; model id to list in guest pi's models.json")
    up.add_argument("--github", action="store_true",
                    help="push access + relayed `gh issue`/`gh pr` on this one repo (SPEC §6.1)")
    up.add_argument("--branch")
    up.add_argument("--commit", metavar="SHA", help="pin a checkout")
    up.add_argument("--shallow", action="store_true", help="shallow clone (default on)")
    up.add_argument("--full-history", action="store_true")
    up.add_argument("--mount-repo", action="store_true",
                    help="live write-through repo mount instead of a snapshot")
    up.add_argument("--auto-prebake", action="store_true",
                    help="build the form if missing/stale instead of refusing")
    up.add_argument("--name", help="override the container id")

    help_by_name = dict(_COMMANDS)
    for name in ("prebake", "ps"):
        sub.add_parser(name, help=help_by_name[name])
    for name in ("down", "rm"):
        sp = sub.add_parser(name, help=help_by_name[name])
        sp.add_argument("id", nargs="?", help="container id, e.g. jswest-bartleby")
        sp.add_argument("--all", action="store_true", help="every container")
        if name == "down":
            sp.add_argument("--rm", action="store_true", help="also delete the container")
    sp = sub.add_parser("exec", help=help_by_name["exec"])
    sp.add_argument("id")
    sp.add_argument("command", nargs=argparse.REMAINDER, help="-- cmd [args...]")
    sp = sub.add_parser("shell", help=help_by_name["shell"])
    sp.add_argument("id")
    sp = sub.add_parser("logs", help=help_by_name["logs"])
    sp.add_argument("id")
    sp.add_argument("-f", "--follow", action="store_true")
    return p


def _target(p: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if bool(args.id) == args.all:
        p.error(f"{args.cmd}: give a container id or --all (not both)")


def _down(args, engine):
    return state.down(engine, args.id, all_=args.all, rm=args.rm)


def _rm(args, engine):
    return state.rm(engine, args.id, all_=args.all)


def _exec(args, engine):
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    return state.exec_(engine, args.id, command)


# verb -> handler(args, engine). Verbs not listed print the skeleton stub;
# wiring one is adding an entry here.
_HANDLERS: dict[str, Callable[[argparse.Namespace, Engine], int]] = {
    "ps": lambda args, engine: state.ps(engine),
    "down": _down,
    "rm": _rm,
    "exec": _exec,
    "shell": lambda args, engine: state.shell(engine, args.id),
    "logs": lambda args, engine: state.logs(engine, args.id, follow=args.follow),
}


def make_engine() -> Engine:
    return ColimaEngine()


def main(argv: list[str] | None = None) -> int:
    p = build_parser()
    args = p.parse_args(argv)
    handler = _HANDLERS.get(args.cmd)
    if handler is None:
        print(f"[springform: SKELETON] {' '.join(sys.argv)} — "
              f"see SPEC.md §5/§6/§13. Verb '{args.cmd}' not yet wired.")
        return 0
    if args.cmd in ("down", "rm"):
        _target(p, args)
    try:
        return handler(args, make_engine())
    except (EngineError, GitHubError, state.StateError) as e:
        print(f"springform: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
