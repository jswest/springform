"""GitHub access for `up --github` (SPEC §6.1): a per-container deploy key for
git, and a relay that runs the host's `gh` under an allowlist.

No GitHub token ever leaves the host. The guest gets a deploy key scoped to one
repo and a relay secret scoped to one container; the relay runs the real `gh`
with a child environment it builds itself and only for the commands below.
"""

from __future__ import annotations

import base64
import contextlib
import hmac
import json
import os
import re
import secrets
import selectors
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from springform import SpringformError, paths


class GitHubError(SpringformError):
    """A deploy-key or relay operation failed; the message says why."""


class PolicyError(Exception):
    """The relay refused a `gh` invocation."""


# --------------------------------------------------------------------------
# Deploy key


def key_title(container_id: str) -> str:
    return f"springform-{container_id}"


def private_key_path(container_id: str) -> Path:
    return paths.keys_dir(container_id) / "id_ed25519"


def _host_gh(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["gh", *args],
        check=False,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )


def key_cleanup_commands(container_id: str, repo: str) -> str:
    """The manual steps that finish a deploy-key removal GitHub refused."""
    return (
        f"  gh repo deploy-key list -R {repo}   # note the id of {key_title(container_id)!r}\n"
        f"  gh repo deploy-key delete <key-id> -R {repo}\n"
        f"  rm -r {paths.keys_dir(container_id)}"
    )


def gh_authenticated() -> bool:
    """Is the host's `gh` installed and logged in?"""
    try:
        return _host_gh("auth", "status").returncode == 0
    except FileNotFoundError:
        return False


def add_deploy_key(container_id: str, repo: str) -> Path:
    """Generate a keypair and register it as a write-enabled deploy key on
    `repo` (owner/name). Returns the private key path. On failure no key files
    are left behind."""
    keys = paths.keys_dir(container_id)
    if keys.exists():
        raise GitHubError(
            f"{keys} is left over from an earlier removal that could not delete deploy key "
            f"{key_title(container_id)!r} from GitHub. Delete it by hand, then retry:\n"
            + key_cleanup_commands(container_id, repo)
        )
    keys.mkdir(parents=True, mode=0o700)
    private = private_key_path(container_id)
    try:
        gen = subprocess.run(
            [
                "ssh-keygen",
                "-q",
                "-t",
                "ed25519",
                "-N",
                "",
                "-C",
                key_title(container_id),
                "-f",
                str(private),
            ],
            check=False,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
        )
        if gen.returncode != 0:
            raise GitHubError(f"ssh-keygen failed: {gen.stderr.strip()}")
        private.chmod(0o600)
        added = _host_gh(
            "repo",
            "deploy-key",
            "add",
            f"{private}.pub",
            "--allow-write",
            "--title",
            key_title(container_id),
            "-R",
            repo,
        )
        if added.returncode != 0:
            raise GitHubError(
                f"could not register a deploy key on {repo} (registering one needs admin on the repo): "
                f"{added.stderr.strip()}"
            )
    except BaseException:
        shutil.rmtree(keys, ignore_errors=True)
        raise
    return private


def remove_deploy_key(container_id: str, repo: str) -> None:
    """Delete the container's deploy key from GitHub, then from disk. Safe to
    call when it is already gone; raises if GitHub still holds it."""
    title = key_title(container_id)
    listed = _host_gh("repo", "deploy-key", "list", "-R", repo, "--json", "id,title")
    if listed.returncode != 0:
        raise GitHubError(
            f"could not list deploy keys on {repo} to remove {title!r}: {listed.stderr.strip()}"
        )
    for key in json.loads(listed.stdout or "[]"):
        if key.get("title") != title:
            continue
        deleted = _host_gh("repo", "deploy-key", "delete", str(key["id"]), "-R", repo)
        if deleted.returncode != 0:
            raise GitHubError(
                f"deploy key {title!r} (id {key['id']}) is STILL registered on {repo}; "
                f"delete it by hand: {deleted.stderr.strip()}"
            )
    shutil.rmtree(paths.keys_dir(container_id), ignore_errors=True)


# --------------------------------------------------------------------------
# Relay policy
#
# Each allowed (group, subcommand) names every flag it accepts, its one-letter
# shorthand, and the kind of value it takes (None for a boolean). Anything not
# listed is refused. An accepted invocation is re-emitted in a canonical form
# (`--long=value`, validated positionals first), so `gh` never parses anything
# the policy did not.

_NUMBER = re.compile(r"[1-9][0-9]{0,9}")
_BRANCH = re.compile(
    r"(?!-)(?!/)(?!.*\.\.)(?!.*//)(?!.*\.lock$)[A-Za-z0-9._/+-]{1,255}(?<![/.])"
)
_FIELDS = re.compile(r"[A-Za-z]+(,[A-Za-z]+)*")

_KINDS = {
    "text": lambda v: True,
    "number": _NUMBER.fullmatch,
    "branch": _BRANCH.fullmatch,
    "fields": _FIELDS.fullmatch,
    # `--body-file -` reads gh's own stdin, which is what the relay supplies.
    "stdin": lambda v: v == "-",
    "color": lambda v: v in ("always", "never", "auto"),
}
# A pr may be named by number or branch; an issue by number only. Never a URL.
_KINDS["ref"] = lambda v: bool(_NUMBER.fullmatch(v) or _BRANCH.fullmatch(v))


@dataclass(frozen=True)
class Flag:
    short: str | None
    value: str | None


@dataclass(frozen=True)
class Command:
    flags: dict[str, Flag]
    positional: str | None = None
    min_args: int = 0
    max_args: int = 0


def _flags(**spec: tuple[str | None, str | None]) -> dict[str, Flag]:
    flags = {"help": Flag("h", None)}
    flags.update({name.replace("_", "-"): Flag(*s) for name, s in spec.items()})
    return flags


_JSON = {"json": (None, "fields"), "jq": ("q", "text")}
_BODY = {"body": ("b", "text"), "body_file": ("F", "stdin")}

POLICY: dict[tuple[str, str], Command] = {
    ("issue", "list"): Command(
        _flags(
            app=(None, "text"),
            assignee=("a", "text"),
            author=("A", "text"),
            label=("l", "text"),
            limit=("L", "number"),
            mention=(None, "text"),
            milestone=("m", "text"),
            state=("s", "text"),
            **_JSON,
        )
    ),
    ("issue", "view"): Command(_flags(comments=("c", None), **_JSON), "number", 1, 1),
    ("issue", "create"): Command(
        _flags(
            assignee=("a", "text"),
            label=("l", "text"),
            milestone=("m", "text"),
            project=("p", "text"),
            title=("t", "text"),
            **_BODY,
        )
    ),
    ("issue", "comment"): Command(_flags(**_BODY), "number", 1, 1),
    ("issue", "edit"): Command(
        _flags(
            add_assignee=(None, "text"),
            add_label=(None, "text"),
            add_project=(None, "text"),
            milestone=("m", "text"),
            remove_assignee=(None, "text"),
            remove_label=(None, "text"),
            remove_milestone=(None, None),
            remove_project=(None, "text"),
            title=("t", "text"),
            **_BODY,
        ),
        "number",
        1,
        100,
    ),
    ("issue", "close"): Command(
        _flags(
            comment=("c", "text"),
            duplicate_of=(None, "number"),
            reason=("r", "text"),
        ),
        "number",
        1,
        1,
    ),
    ("issue", "reopen"): Command(_flags(comment=("c", "text")), "number", 1, 1),
    ("pr", "list"): Command(
        _flags(
            app=(None, "text"),
            assignee=("a", "text"),
            author=("A", "text"),
            base=("B", "branch"),
            draft=("d", None),
            head=("H", "branch"),
            label=("l", "text"),
            limit=("L", "number"),
            state=("s", "text"),
            **_JSON,
        )
    ),
    ("pr", "view"): Command(_flags(comments=("c", None), **_JSON), "ref", 0, 1),
    ("pr", "create"): Command(
        _flags(
            assignee=("a", "text"),
            base=("B", "branch"),
            draft=("d", None),
            dry_run=(None, None),
            head=("H", "branch"),
            label=("l", "text"),
            milestone=("m", "text"),
            no_maintainer_edit=(None, None),
            project=("p", "text"),
            reviewer=("r", "text"),
            title=("t", "text"),
            **_BODY,
        )
    ),
    ("pr", "comment"): Command(_flags(**_BODY), "ref", 0, 1),
    ("pr", "edit"): Command(
        _flags(
            add_assignee=(None, "text"),
            add_label=(None, "text"),
            add_project=(None, "text"),
            add_reviewer=(None, "text"),
            base=("B", "branch"),
            milestone=("m", "text"),
            remove_assignee=(None, "text"),
            remove_label=(None, "text"),
            remove_milestone=(None, None),
            remove_project=(None, "text"),
            remove_reviewer=(None, "text"),
            title=("t", "text"),
            **_BODY,
        ),
        "ref",
        0,
        1,
    ),
    ("pr", "diff"): Command(
        _flags(
            color=(None, "color"),
            exclude=("e", "text"),
            name_only=(None, None),
            patch=(None, None),
        ),
        "ref",
        0,
        1,
    ),
    ("pr", "checks"): Command(
        _flags(required=(None, None), **_JSON),
        "ref",
        0,
        1,
    ),
    ("pr", "ready"): Command(_flags(undo=(None, None)), "ref", 0, 1),
}


def check(argv: list[str]) -> list[str]:
    """Validate a guest `gh` argv (without the leading `gh`) against POLICY and
    return the canonical argv to run. Raises PolicyError."""
    if not isinstance(argv, list) or not all(isinstance(a, str) for a in argv):
        raise PolicyError("argv must be a list of strings")
    if any("\0" in a for a in argv):
        raise PolicyError("NUL in argument")
    if len(argv) < 2 or (argv[0], argv[1]) not in POLICY:
        raise PolicyError(f"`gh {' '.join(argv[:2])}` is not allowed")
    group, sub, rest = argv[0], argv[1], argv[2:]
    cmd = POLICY[group, sub]
    shorts = {f.short: name for name, f in cmd.flags.items() if f.short}

    parsed: list[tuple[str, str | None]] = []
    positionals: list[str] = []
    i = 0

    def next_value(name: str) -> str:
        nonlocal i
        if i >= len(rest):
            raise PolicyError(f"--{name} needs a value")
        i += 1
        return rest[i - 1]

    while i < len(rest):
        arg = rest[i]
        i += 1
        if arg == "--":
            raise PolicyError("arguments after `--` are not allowed")
        if arg.startswith("--"):
            name, eq, value = arg[2:].partition("=")
            flag = cmd.flags.get(name)
            if flag is None:
                raise PolicyError(
                    f"flag --{name} is not allowed for `gh {group} {sub}`"
                )
            if flag.value is None:
                if eq:
                    raise PolicyError(f"--{name} takes no value")
                parsed.append((name, None))
            else:
                parsed.append((name, value if eq else next_value(name)))
        elif arg.startswith("-") and arg != "-":
            j = 1
            while j < len(arg):
                name = shorts.get(arg[j])
                if name is None:
                    raise PolicyError(
                        f"flag -{arg[j]} is not allowed for `gh {group} {sub}`"
                    )
                if cmd.flags[name].value is None:
                    parsed.append((name, None))
                    j += 1
                    continue
                attached = arg[j + 1 :].removeprefix("=")
                parsed.append((name, attached or next_value(name)))
                break
        else:
            positionals.append(arg)

    for name, value in parsed:
        kind = cmd.flags[name].value
        if value is not None and not _KINDS[kind](value):
            raise PolicyError(f"--{name} {value!r} is not allowed (expects {kind})")
    if not cmd.min_args <= len(positionals) <= cmd.max_args:
        raise PolicyError(
            f"`gh {group} {sub}` takes {cmd.min_args}-{cmd.max_args} positional arguments"
        )
    for value in positionals:
        if not _KINDS[cmd.positional](value):
            want = (
                "an issue number"
                if cmd.positional == "number"
                else "a PR number or branch name"
            )
            raise PolicyError(f"{value!r} is not {want}")

    return [
        group,
        sub,
        *positionals,
        *(f"--{n}" if v is None else f"--{n}={v}" for n, v in parsed),
    ]


# --------------------------------------------------------------------------
# Relay server

MAX_REQUEST_BYTES = 1 << 20
GH_TIMEOUT_SECONDS = 120
# At most this many host `gh` processes per relay; a request that cannot get a
# slot within BUSY_WAIT_SECONDS is answered "relay busy" rather than queued.
MAX_CONCURRENT_GH = 4
BUSY_WAIT_SECONDS = 5
SECRET_HEADER = "X-Springform-Secret"

# What the child `gh` inherits from the relay's environment. Everything else —
# notably GH_TOKEN / GITHUB_TOKEN — is dropped; gh uses its stored login.
_INHERITED_ENV = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "LANG",
    "LC_ALL",
    "TMPDIR",
    "XDG_CONFIG_HOME",
    "GH_CONFIG_DIR",
)


def child_env(repo: str) -> dict[str, str]:
    env = {k: os.environ[k] for k in _INHERITED_ENV if k in os.environ}
    env.update(
        GH_REPO=repo,
        GH_PROMPT_DISABLED="1",
        GH_NO_UPDATE_NOTIFIER="1",
        GH_NO_EXTENSION_UPDATE_NOTIFIER="1",
        GH_SPINNER_DISABLED="1",
        NO_COLOR="1",
    )
    return env


def run_gh(
    gh: str, repo: str, argv: list[str], stdin: bytes
) -> tuple[int, bytes, bytes]:
    with tempfile.TemporaryDirectory(prefix="springform-relay-") as cwd:
        try:
            done = subprocess.run(
                [gh, *argv],
                check=False,
                input=stdin,
                capture_output=True,
                env=child_env(repo),
                cwd=cwd,
                timeout=GH_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired:
            return (
                124,
                b"",
                f"springform relay: gh timed out after {GH_TIMEOUT_SECONDS}s\n".encode(),
            )
    return done.returncode, done.stdout, done.stderr


def make_server(repo: str, secret: str, gh: str, log: Path | None = None) -> ThreadingHTTPServer:
    """A relay bound to a free port on 127.0.0.1; call serve_forever()."""
    slots = threading.BoundedSemaphore(MAX_CONCURRENT_GH)

    def record(line: str) -> None:
        if log is None:
            return
        stamp = datetime.now(UTC).isoformat(timespec="seconds")
        fd = os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "a") as f:
            f.write(f"{stamp} {line}\n")

    class Handler(BaseHTTPRequestHandler):
        timeout = 30

        def log_message(self, format: str, *args: object) -> None:
            pass

        def _send(self, status: int, payload: dict) -> None:
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _result(self, code: int, out: bytes, err: bytes) -> None:
            self._send(
                200,
                {
                    "exit": code,
                    "stdout": base64.b64encode(out).decode(),
                    "stderr": base64.b64encode(err).decode(),
                },
            )

        def do_POST(self) -> None:
            offered = self.headers.get(SECRET_HEADER, "").encode()
            if not hmac.compare_digest(offered, secret.encode()):
                record("forbidden: bad or missing secret")
                self._send(403, {"error": "forbidden"})
                return
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                self._send(411, {"error": "Content-Length required"})
                return
            if not 0 <= length <= MAX_REQUEST_BYTES:
                record(f"refused: request of {length} bytes")
                self._send(
                    413, {"error": f"request larger than {MAX_REQUEST_BYTES} bytes"}
                )
                return
            try:
                request = json.loads(self.rfile.read(length))
                argv = request["argv"]
                stdin = base64.b64decode(request.get("stdin", ""), validate=True)
            except (ValueError, KeyError, TypeError):
                self._send(400, {"error": "expected JSON {argv, stdin(base64)}"})
                return
            try:
                canonical = check(argv)
            except PolicyError as e:
                record(f"refused: {e}")
                self._result(1, b"", f"springform relay refused: {e}\n".encode())
                return
            if not slots.acquire(timeout=BUSY_WAIT_SECONDS):
                record(f"busy: gh {json.dumps(canonical)}")
                self._result(
                    1, b"", b"springform relay busy: too many gh commands running; retry shortly\n"
                )
                return
            try:
                code, out, err = run_gh(gh, repo, canonical, stdin)
            finally:
                slots.release()
            record(f"ran (exit {code}): gh {json.dumps(canonical)}")
            self._result(code, out, err)

    return ThreadingHTTPServer(("127.0.0.1", 0), Handler)


# --------------------------------------------------------------------------
# Relay process lifecycle


RELAY_PREFIX = "SPRINGFORM_RELAY_"


@dataclass(frozen=True)
class Relay:
    pid: int
    port: int
    secret: str

    def guest_env(self) -> dict[str, str]:
        """The variables `up` passes into the container for the stand-in `gh`."""
        return {
            f"{RELAY_PREFIX}URL": f"http://host.docker.internal:{self.port}",
            f"{RELAY_PREFIX}SECRET": self.secret,
        }


RELAY_STARTUP_SECONDS = 10


def start_relay(container_id: str, repo: str) -> Relay:
    """Start a detached relay for one container and record its pid and port.

    The secret and repo travel to the child over a stdin pipe, so they never
    appear in argv (world-readable in `ps`) or on disk."""
    gh = shutil.which("gh")
    if gh is None:
        raise GitHubError(
            "`gh` is not on PATH; --github needs the GitHub CLI logged in on the host"
        )
    stop_relay(container_id)
    secret = secrets.token_urlsafe(32)
    record = paths.relay_file(container_id)
    record.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    proc = subprocess.Popen(
        [sys.executable, "-m", "springform.github", "relay", container_id],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        cwd="/",
        start_new_session=True,
    )
    proc.stdin.write(json.dumps({"repo": repo, "secret": secret, "gh": gh}).encode())
    proc.stdin.close()
    with selectors.DefaultSelector() as sel:
        sel.register(proc.stdout, selectors.EVENT_READ)
        line = proc.stdout.readline() if sel.select(RELAY_STARTUP_SECONDS) else b""
    proc.stdout.close()
    try:
        port = int(json.loads(line)["port"])
    except (ValueError, KeyError, TypeError):
        proc.kill()
        proc.wait()
        raise GitHubError(f"relay for {container_id} failed to start") from None
    record.write_text(json.dumps({"pid": proc.pid, "port": port}))
    return Relay(proc.pid, port, secret)


def _alive(pid: int) -> bool:
    with contextlib.suppress(ChildProcessError):
        os.waitpid(pid, os.WNOHANG)  # reap it if it is our own exited child
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _is_our_relay(pid: int, container_id: str) -> bool:
    """Guard against pid reuse: the live process must be this container's relay."""
    if not _alive(pid):
        return False
    ps = subprocess.run(
        ["ps", "-o", "command=", "-p", str(pid)],
        check=False,
        capture_output=True,
        text=True,
    )
    return ps.stdout.strip().endswith(f"-m springform.github relay {container_id}")


def _read_record(container_id: str) -> dict | None:
    try:
        return json.loads(paths.relay_file(container_id).read_text())
    except (FileNotFoundError, ValueError):
        return None


def relay_status(container_id: str) -> bool | None:
    """Is the container's recorded relay running? None if it has none."""
    rec = _read_record(container_id)
    if rec is None:
        return None
    return _is_our_relay(rec["pid"], container_id)


def stop_relay(container_id: str) -> None:
    """Stop the container's relay if it is running and forget it. Idempotent."""
    rec = _read_record(container_id)
    if rec is not None and _is_our_relay(rec["pid"], container_id):
        pid = rec["pid"]
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGTERM)
        deadline = time.monotonic() + 5
        while _alive(pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        if _alive(pid):
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
    paths.relay_file(container_id).unlink(missing_ok=True)


def _log_path(container_id: str) -> Path:
    return paths.relay_file(container_id).with_suffix(".log")


def remove_relay_log(container_id: str) -> None:
    """Delete the relay's audit log; kept across `down`, dropped on removal."""
    _log_path(container_id).unlink(missing_ok=True)


def _serve(container_id: str) -> None:
    config = json.loads(sys.stdin.buffer.read())
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    server = make_server(
        config["repo"], config["secret"], config["gh"], log=_log_path(container_id)
    )
    print(json.dumps({"port": server.server_address[1]}), flush=True)
    devnull = os.open(os.devnull, os.O_RDWR)
    os.dup2(devnull, 0)
    os.dup2(devnull, 1)
    server.serve_forever()


if __name__ == "__main__":
    if sys.argv[1:2] == ["relay"] and len(sys.argv) == 3:
        _serve(sys.argv[2])
    else:
        sys.exit("usage: python -m springform.github relay <container-id>")
