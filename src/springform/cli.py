"""springform — blow a prebaked colima container form into a per-repo container.

SKELETON. See SPEC.md. The substrate (colima, §4), the prebuilt-pi form (§7),
and the host-owned upstream (§6) are decided; the verbs below are stubs that
document the surface until they get built.
"""

from __future__ import annotations

import argparse
import sys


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

    for name, help in _COMMANDS:
        if name == "up":
            continue
        sub.add_parser(name, help=help)
    return p


def main(argv: list[str] | None = None) -> int:
    p = build_parser()
    args = p.parse_args(argv)
    print(f"[springform: SKELETON] {' '.join(sys.argv)} — "
          f"see SPEC.md §5/§6/§13. Verb '{args.cmd}' not yet wired.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
