"""Lifecycle verbs: ps, down, rm, exec, shell, logs (SPEC §10).

Plain functions over an `Engine`. Docker is the source of truth for
containers; `$SPRINGFORM_HOME` holds the clone, relay record, and deploy key.
A container was started with `--github` iff `paths.keys_dir(id)` exists, and
its `springform.repo` label is then the GitHub slug the key was added to.

Neither `down` nor `rm` ever removes the form image.
"""

from __future__ import annotations

import shutil
import sys

from springform import SpringformError, github, paths
from springform.engine import ContainerState, Engine, Mount


class StateError(SpringformError):
    """A lifecycle verb failed; the message is one line for the user."""


def _get(engine: Engine, container_id: str) -> ContainerState:
    state = engine.inspect(container_id)
    if state is None:
        raise StateError(f"no such container: {container_id}")
    return state


def _targets(engine: Engine, container_id: str | None, all_: bool) -> list[ContainerState]:
    if all_:
        return engine.list_containers()
    assert container_id is not None
    return [_get(engine, container_id)]


def _mount(m: Mount) -> str:
    return f"{m.source}:{m.target}:{'ro' if m.read_only else 'rw'}"


def ps(engine: Engine) -> int:
    containers = engine.list_containers()
    if not containers:
        print("no containers")
        return 0
    rows = [("ID", "REPO", "BRANCH", "STATUS", "RELAY", "MOUNTS", "PORTS")]
    for c in containers:
        relay = github.relay_status(c.id)
        rows.append((
            c.id,
            c.repo or "-",
            c.branch or "-",
            "running" if c.running else "stopped",
            "-" if relay is None else "running" if relay else "dead",
            ", ".join(map(_mount, c.mounts)) or "-",
            ", ".join(f"{f.host}->{f.guest}" for f in c.forwards) or "-",
        ))  # fmt: skip
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    for r in rows:
        print("  ".join(cell.ljust(w) for cell, w in zip(r, widths)).rstrip())
    return 0


def _delete(engine: Engine, state: ContainerState) -> str | None:
    """Remove the container, its clone, relay record and log, and deploy key.

    Local cleanup finishes even if GitHub refuses to delete the key; the
    returned message then names the key. `remove_deploy_key` keeps the local
    key files in that case, so the user can still retry by hand.
    """
    github.stop_relay(state.id)
    github.remove_relay_log(state.id)
    engine.stop(state.id, rm=True)
    shutil.rmtree(paths.clone_dir(state.id), ignore_errors=True)
    if not paths.keys_dir(state.id).exists():
        return None
    try:
        github.remove_deploy_key(state.id, state.repo)
    except github.GitHubError as e:
        return (
            f"deploy key {github.key_title(state.id)!r} was NOT removed: {e}\n"
            f"finish by hand:\n{github.key_cleanup_commands(state.id, state.repo)}"
        )
    return None


def _finish(failures: list[str]) -> int:
    for f in failures:
        print(f"springform: {f}", file=sys.stderr)
    return 1 if failures else 0


def down(engine: Engine, container_id: str | None, *, all_: bool = False, rm: bool = False) -> int:
    """Stop containers and their relays; with `rm`, delete them as `rm` does.

    Stopping an already-stopped container is not an error.
    """
    targets = _targets(engine, container_id, all_)
    if not targets:
        print("no containers; nothing to do")
        return 0
    failures = []
    for state in targets:
        if rm:
            if failure := _delete(engine, state):
                failures.append(failure)
            else:
                print(f"removed {state.id}")
        else:
            github.stop_relay(state.id)
            engine.stop(state.id)
            print(f"stopped {state.id}")
    if not rm:
        print(
            "note: springform cannot restart a stopped container yet (see #21), and "
            "`down --rm` discards unpushed work in a snapshot container's /workspace"
        )
    return _finish(failures)


def rm(engine: Engine, container_id: str | None, *, all_: bool = False) -> int:
    """Delete stopped containers. A running container is refused (with a hint
    to use `down --rm`); with `--all`, running ones are skipped and the exit
    status is non-zero."""
    targets = _targets(engine, container_id, all_)
    if not targets:
        print("no containers; nothing to do")
        return 0
    failures = []
    for state in targets:
        if state.running:
            failures.append(f"{state.id} is running; use `springform down --rm {state.id}`")
        elif failure := _delete(engine, state):
            failures.append(failure)
        else:
            print(f"removed {state.id}")
    return _finish(failures)


def exec_(engine: Engine, container_id: str, argv: list[str]) -> int:
    """Run a command without a TTY; its exit code is the result."""
    _get(engine, container_id)
    if not argv:
        raise StateError("exec needs a command: springform exec <id> -- <cmd...>")
    return engine.exec(container_id, argv)


def shell(engine: Engine, container_id: str) -> int:
    """Interactive bash in /workspace (the form ships bash)."""
    _get(engine, container_id)
    return engine.exec(container_id, ["bash", "-c", "cd /workspace && exec bash"], tty=True)


def logs(engine: Engine, container_id: str, *, follow: bool = False) -> int:
    _get(engine, container_id)
    for line in engine.logs(container_id, follow=follow):
        sys.stdout.write(line)
        sys.stdout.flush()
    return 0
