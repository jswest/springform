"""`springform up`: assemble a container end to end (SPEC §5).

Preflight refuses before any side effect. After that, every side effect
(clone, deploy key, relay, container) registers its undo; if a later step
fails, all of them are undone and the error says what was rolled back and
what, if anything, was left behind.
"""

from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path

from springform import form, github, paths, repo, upstream
from springform.engine import (
    PROFILE,
    Container,
    Engine,
    EngineError,
    Forward,
    Mount,
    forbid_mount,
)

WORKSPACE = "/workspace"
SUBAGENTS = "@tintinweb/pi-subagents"
RELAY_PREFIX = "SPRINGFORM_RELAY_"
# Who the guest commits as when the host has no git identity to borrow.
DEFAULT_GIT_IDENTITY = ("springform", "springform@localhost")


class UpError(Exception):
    """`up` refused or failed; the message says why and what to do."""


def find_base_toml() -> Path:
    """./base.toml if present, else the one at the springform source-tree root."""
    here = Path.cwd() / "base.toml"
    if here.is_file():
        return here
    root = Path(__file__).resolve().parents[2]
    if (root / "pyproject.toml").is_file() and (root / "base.toml").is_file():
        return root / "base.toml"
    raise form.FormError(
        "no base.toml in the current directory or the springform source tree"
    )


# --------------------------------------------------------------------------
# --env files
#
# The user's file is read as a dotenv file: blank lines and `#` comments are
# skipped, `export ` is allowed, values may be single-quoted (literal) or
# double-quoted (`\"` and `\\` unescaped), and an unquoted value ends at ` #`.
# Nothing is interpolated and a bare `KEY` (Docker's "copy from the host
# environment") is refused. The parsed values are re-written in Docker's
# literal `--env-file` format, so the guest sees what a reader of the file
# expects. Errors name the line, never the value.

_ENV_LINE = re.compile(r"(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)")


def _env_value(raw: str, where: str) -> str:
    if not raw or raw[0] not in "'\"":
        return re.split(r"\s+#", raw, maxsplit=1)[0].strip()
    quote, out, i = raw[0], [], 1
    while i < len(raw) and raw[i] != quote:
        if quote == '"' and raw[i] == "\\" and raw[i + 1 : i + 2] in ('"', "\\"):
            i += 1
        out.append(raw[i])
        i += 1
    rest = raw[i + 1 :].strip()
    if i == len(raw) or (rest and not rest.startswith("#")):
        raise UpError(f"{where}: unterminated or malformed quoted value")
    return "".join(out)


def parse_env_file(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    for n, line in enumerate(path.read_text().split("\n"), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        where = f"{path}:{n}"
        m = _ENV_LINE.fullmatch(line)
        if m is None:
            raise UpError(f"{where}: expected KEY=VALUE")
        key = m[1]
        if key.startswith(RELAY_PREFIX):
            raise UpError(f"{where}: {key} is reserved for springform's GitHub relay")
        env[key] = _env_value(m[2], where)
    return env


def _write_env_file(env: dict[str, str]) -> Path:
    """A mode-600 Docker env file under $SPRINGFORM_HOME; the caller deletes it."""
    paths.home().mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".env-", dir=paths.home())
    with os.fdopen(fd, "w") as f:
        f.writelines(f"{k}={v}\n" for k, v in env.items())
    return Path(name)


# --------------------------------------------------------------------------
# Preflight helpers


def parse_forward(spec: str) -> Forward:
    m = re.fullmatch(r"(\d+):(\d+)", spec)
    if m is None or not all(1 <= int(p) <= 65535 for p in m.groups()):
        raise UpError(f"--forward {spec!r}: expected HOST:GUEST ports, e.g. 8080:80")
    return Forward(int(m[1]), int(m[2]))


def port_free(port: int) -> bool:
    for host in ("127.0.0.1", "0.0.0.0"):
        with socket.socket() as s:
            try:
                s.bind((host, port))
            except OSError:
                return False
    return True


def gh_authenticated() -> bool:
    if shutil.which("gh") is None:
        return False
    status = subprocess.run(
        ["gh", "auth", "status"], capture_output=True, stdin=subprocess.DEVNULL, check=False
    )
    return status.returncode == 0


def _unshared_message(unshared: list[Path]) -> str:
    home = paths.home()
    extra = [p for p in unshared if p != home and home not in p.parents]
    mounts = " ".join(f"--mount {p}:w" for p in [home, *extra])
    return (
        f"the springform VM does not share {', '.join(map(str, unshared))}; Docker "
        "would mount it as an empty directory. Restart the VM with it shared "
        "(this stops EVERY running springform container; keep any other --mount "
        f"you already use):\n  colima stop --profile {PROFILE}\n"
        f"  colima start --profile {PROFILE} {mounts}"
    )


def _head_branch(clone: Path) -> str:
    r = subprocess.run(
        ["git", "-C", str(clone), "symbolic-ref", "--short", "-q", "HEAD"],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    return r.stdout.strip()


# --------------------------------------------------------------------------
# Rollback


class _Rollback:
    def __init__(self) -> None:
        self._steps: list[tuple[str, Callable[[], None]]] = []

    def add(self, what: str, undo: Callable[[], None]) -> None:
        self._steps.append((what, undo))

    def run(self) -> str:
        done, left = [], []
        for what, undo in reversed(self._steps):
            try:
                undo()
                done.append(what)
            except Exception as e:  # noqa: BLE001 -- keep undoing the rest
                left.append(f"{what} ({e})")
        lines = [f"rolled back: {'; '.join(done) or 'nothing (no side effects yet)'}"]
        if left:
            lines.append(f"LEFT BEHIND, clean up by hand: {'; '.join(left)}")
        return "\n".join(lines)


def _guest(engine: Engine, cid: str, argv: list[str], failure: str, *, user=None) -> None:
    if engine.exec(cid, argv, user=user) != 0:
        raise EngineError(failure)


# --------------------------------------------------------------------------
# up


def up(
    engine: Engine,
    repo_arg: str,
    *,
    base_toml: Path,
    env_file: Path | None = None,
    data: Path | None = None,
    data_ro: bool = False,
    forwards: Sequence[str] = (),
    upstream_url: str | None = None,
    models: Sequence[str] = (),
    github_access: bool = False,
    branch: str | None = None,
    commit: str | None = None,
    full_history: bool = False,
    mount_repo: bool = False,
    auto_prebake: bool = False,
    name: str | None = None,
) -> int:
    # 1. Preflight: refuse before touching anything.
    engine.preflight()
    if shutil.which("git") is None:
        raise UpError("git is not on PATH; install it (e.g. `xcode-select --install`)")
    ref = repo.resolve(repo_arg, name)
    cid = ref.container_id

    ports = [parse_forward(f) for f in forwards]
    for f in ports:
        if [p.host for p in ports].count(f.host) > 1:
            raise UpError(f"host port {f.host} is given to --forward more than once")
        if not port_free(f.host):
            raise UpError(f"host port {f.host} is already in use; pick another for --forward")

    env: dict[str, str] = {}
    if env_file is not None:
        if not env_file.is_file():
            raise UpError(f"--env file not found: {env_file}")
        env = parse_env_file(env_file)
    if data is not None:
        data = data.expanduser().resolve()
        if not data.is_dir():
            raise UpError(f"--data directory not found: {data}")
        forbid_mount(Mount(data, "/data"))

    binds = [p for p in (data, paths.clone_dir(cid) if mount_repo else None) if p]
    unshared = [p for p in binds if not engine.is_shared(p)]
    if unshared:
        raise UpError(_unshared_message(unshared))

    if engine.inspect(cid) is not None:
        raise UpError(
            f"container {cid} already exists; remove it with `springform down --rm {cid}`"
            " or pick another --name"
        )

    slug = ref.github_slug
    if github_access:
        if slug is None:
            raise UpError(f"--github needs a GitHub repo; {repo_arg!r} is not one")
        if not gh_authenticated():
            raise UpError("--github needs the host's GitHub CLI logged in: run `gh auth login`")

    git_name, git_email = repo.host_git_identity() or DEFAULT_GIT_IDENTITY

    state = form.check(engine, base_toml)
    if state.stale:
        if not auto_prebake:
            raise UpError(
                f"the form is stale: {state.reason}. "
                "Run `springform prebake` (or pass --auto-prebake)."
            )
        print(f"building the form ({state.reason}) ...")
        form.prebake(engine, base_toml)

    # 2-5. Side effects, each undone on failure.
    rollback = _Rollback()
    try:
        print(f"cloning {ref.url} ...")
        clone = repo.clone(ref, branch=branch, commit=commit, full_history=full_history)
        rollback.add(f"removed clone {clone}", lambda: shutil.rmtree(clone))

        guest_env = dict(env)
        if github_access:
            assert slug is not None
            key = github.add_deploy_key(cid, slug)
            rollback.add(
                f"deleted deploy key {github.key_title(cid)!r} from {slug} and disk",
                lambda: github.remove_deploy_key(cid, slug),
            )
            relay = github.start_relay(cid, slug)

            def forget_relay() -> None:
                github.stop_relay(cid)
                github.remove_relay_log(cid)

            rollback.add("stopped the GitHub relay", forget_relay)
            guest_env |= relay.guest_env()

        mounts = []
        if data is not None:
            mounts.append(Mount(data, "/data", read_only=data_ro))
        if mount_repo:
            mounts.append(Mount(clone, WORKSPACE))
        print(f"creating container {cid} ...")
        env_path = _write_env_file(guest_env) if guest_env else None
        try:
            container = Container(
                id=cid,
                image=state.tag,
                repo=slug or ref.url,
                branch=branch or _head_branch(clone) or commit or "",
                form=state.tag,
                env_file=env_path,
                mounts=tuple(mounts),
                forwards=tuple(ports),
            )
            engine.create(container)
        finally:
            if env_path is not None:
                env_path.unlink(missing_ok=True)
        rollback.add(f"removed container {cid}", lambda: engine.stop(cid, rm=True))

        if not mount_repo:
            engine.inject(cid, clone, WORKSPACE)
        engine.start(cid)
        if mount_repo:
            _guest(engine, cid, ["test", "-w", WORKSPACE],
                   f"the mounted clone is not writable by {form.USER} in the guest")  # fmt: skip
            _guest(engine, cid, ["git", "config", "--global", "--add", "safe.directory", WORKSPACE],
                   "could not mark /workspace as a safe git directory")  # fmt: skip
        else:
            _guest(engine, cid, ["chown", "-R", f"{form.USER}:{form.USER}", WORKSPACE],
                   f"could not hand {WORKSPACE} to {form.USER}", user="root")  # fmt: skip
        for setting, value in (("user.name", git_name), ("user.email", git_email)):
            _guest(engine, cid, ["git", "config", "--global", setting, value],
                   f"could not set the guest's git {setting}")  # fmt: skip

        if github_access:
            _guest(engine, cid, ["chmod", "700", f"{form.HOME}/.ssh"], "could not chmod ~/.ssh")
            engine.write_file(cid, f"{form.HOME}/.ssh/id_ed25519", key.read_bytes(), mode=0o600)
            _guest(engine, cid, ["git", "-C", WORKSPACE, "remote", "set-url", "origin", ref.ssh_url],
                   "could not point origin at the ssh URL")  # fmt: skip

        print("pointing pi at the upstream ...")
        upstream.apply_upstream(
            engine, cid, url=upstream_url, models=list(models) or None, base_toml=base_toml
        )
        _guest(engine, cid, ["grep", "-q", SUBAGENTS, f"{form.HOME}/.pi/agent/settings.json"],
               f"{SUBAGENTS} is missing from the form; rebuild it with `springform prebake`")  # fmt: skip
    except BaseException as e:
        reason = str(e) or type(e).__name__
        raise UpError(f"up failed: {reason}\n{rollback.run()}") from e

    # 6. Report.
    url = upstream.resolve_url(upstream_url, base_toml)
    model_ids = upstream.resolve_models(list(models), base_toml)
    mode = (
        f"--mount-repo: {clone} is bind-mounted at {WORKSPACE}; edits write through to the host"
        if mount_repo
        else f"snapshot: {clone} was copied into {WORKSPACE}; edits stay in the container"
    )
    data_line = f"{data} -> /data ({'ro' if data_ro else 'rw'})" if data else "none"
    print(
        f"\ncontainer {cid} is ready (repo {container.repo}"
        f"{', branch ' + container.branch if container.branch else ''})\n"
        f"  workspace: {mode}\n"
        f"  data:      {data_line}\n"
        f"  ports:     {', '.join(f'host {f.host} -> guest {f.guest}' for f in ports) or 'none'}\n"
        f"  env:       {', '.join(env) or 'none'}"
        f"{f' (from {env_file})' if env else ''}\n"
        f"  upstream:  {url} (models: {', '.join(model_ids) or 'none'})\n"
        f"  git:       commits as {git_name} <{git_email}>\n"
        "  github:    "
        + (
            f"wired: push to {slug} with a deploy key, `gh issue`/`gh pr` via the relay"
            if github_access
            else "not wired: origin is left as cloned, pushes will fail"
        )
        + "\n  egress:    OPEN: the container can reach the whole internet\n"
        f"\nnext:\n  springform shell {cid}\n  springform exec {cid} -- <cmd...>"
    )
    return 0
