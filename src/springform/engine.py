"""The container substrate: an `Engine` seam and its one real backend (SPEC §4).

`ColimaEngine` shells out to `colima` and `docker`, always against the
dedicated `springform` profile. Every docker call passes
`--context colima-springform`, so the user's current Docker context is never
relied on or changed.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from springform import SpringformError, paths

PROFILE = "springform"
DOCKER_CONTEXT = "colima-springform"
NAME_PREFIX = "springform-"
LABEL_REPO = "springform.repo"
LABEL_BRANCH = "springform.branch"
LABEL_FORM = "springform.form"

# Filesystem types colima uses to share Mac paths into the VM.
_SHARED_FSTYPES = {"virtiofs", "9p", "fuse.sshfs", "sshfs", "vboxsf"}


class EngineError(SpringformError):
    """Preflight or engine failure; the message says what to do about it."""


def container_name(container_id: str) -> str:
    return NAME_PREFIX + container_id


@dataclass(frozen=True)
class Mount:
    source: Path  # host path
    target: str  # guest path
    read_only: bool = False


@dataclass(frozen=True)
class Forward:
    host: int
    guest: int


@dataclass(frozen=True)
class Container:
    """What `create` needs. `id` is the short id (`jswest-bartleby`); the
    Docker name is `springform-<id>`.

    `env_file` is a host file in Docker `--env-file` format; only its
    variables cross into the guest (SPEC §9).
    """

    id: str
    image: str
    repo: str
    branch: str
    env_file: Path | None = None
    mounts: tuple[Mount, ...] = ()
    forwards: tuple[Forward, ...] = ()


@dataclass(frozen=True)
class ContainerState:
    id: str
    image: str
    status: str  # docker's State.Status: running, exited, created, ...
    labels: dict[str, str] = field(default_factory=dict)
    mounts: tuple[Mount, ...] = ()
    forwards: tuple[Forward, ...] = ()

    @property
    def running(self) -> bool:
        return self.status == "running"

    @property
    def repo(self) -> str:
        return self.labels.get(LABEL_REPO, "")

    @property
    def branch(self) -> str:
        return self.labels.get(LABEL_BRANCH, "")

    @property
    def form(self) -> str:
        return self.labels.get(LABEL_FORM, "")


class Engine(Protocol):
    def preflight(self) -> None: ...
    def is_shared(self, host_path: Path) -> bool: ...
    def build_form(self, context: Path, tag: str) -> None: ...
    def form_exists(self, tag: str) -> bool: ...
    def create(self, container: Container) -> None: ...
    def inject(self, container_id: str, src: Path, dest: str) -> None: ...
    def write_file(self, container_id: str, dest: str, data: bytes, *, mode: int) -> None: ...
    def start(self, container_id: str) -> None: ...
    def stop(self, container_id: str, *, rm: bool = False) -> None: ...
    def exec(
        self,
        container_id: str,
        argv: list[str],
        *,
        tty: bool = False,
        input: bytes | None = None,
        user: str | None = None,
    ) -> int: ...
    def logs(self, container_id: str, *, follow: bool = False) -> Iterator[str]: ...
    def inspect(self, container_id: str) -> ContainerState | None: ...
    def list_containers(self) -> list[ContainerState]: ...


def _protected_paths() -> list[Path]:
    """Host paths no bind mount may equal, sit inside, or contain (SPEC §9)."""
    home = Path.home()
    return [
        home / ".pi",
        home / ".ssh",
        home / ".config" / "gh",
        home / ".git-credentials",
        home / ".netrc",
        home / ".aws",
        home / ".gnupg",
        home / ".kube",
        home / ".docker",
        home / "Library" / "Keychains",
        Path("/var/run/docker.sock"),
        home / ".colima" / PROFILE / "docker.sock",
        paths.home() / "keys",
        paths.home() / "relay",
    ]


def _folded(path: Path) -> tuple[str, ...]:
    return tuple(part.casefold() for part in path.parts)


def forbid_mount(m: Mount) -> None:
    """Refuse a bind source that is, is inside, or is a parent of a protected
    path, so a mount of `~` or `$SPRINGFORM_HOME` cannot expose them either.
    The clone dir and other children of `$SPRINGFORM_HOME` stay mountable.
    Paths are compared case-insensitively: on a default macOS volume `~/.SSH`
    is `~/.ssh`, and `resolve()` does not normalise case."""
    src = m.source.expanduser().resolve()
    if src.name == "docker.sock" or m.target.endswith("docker.sock"):
        raise EngineError(f"refusing to mount the Docker socket ({m.source})")
    src_parts = _folded(src)
    for protected in _protected_paths():
        p_parts = _folded(protected.resolve())
        shared = min(len(src_parts), len(p_parts))
        if src_parts[:shared] == p_parts[:shared]:
            raise EngineError(
                f"refusing to mount {m.source}: it would expose {protected} in the container"
            )


def run_guest(
    engine: Engine,
    container_id: str,
    argv: list[str],
    failure: str,
    *,
    user: str | None = None,
    input: bytes | None = None,
) -> None:
    """Run `argv` in the guest; raise EngineError(`failure`) if it exits non-zero."""
    code = engine.exec(container_id, argv, user=user, input=input)
    if code != 0:
        raise EngineError(f"{failure} (exit {code})")


def _mount_arg(m: Mount) -> str:
    return f"{m.source}:{m.target}" + (":ro" if m.read_only else "")


def _parse_state(raw: dict) -> ContainerState:
    name = raw["Name"].lstrip("/")
    mounts = tuple(
        Mount(Path(m["Source"]), m["Destination"], read_only=not m.get("RW", True))
        for m in raw.get("Mounts", [])
        if m.get("Type") == "bind"
    )
    forwards = tuple(
        Forward(int(b["HostPort"]), int(port.split("/")[0]))
        for port, bindings in (raw.get("HostConfig", {}).get("PortBindings") or {}).items()
        for b in bindings or []
    )
    return ContainerState(
        id=name.removeprefix(NAME_PREFIX),
        image=raw["Config"]["Image"],
        status=raw["State"]["Status"],
        labels=raw["Config"].get("Labels") or {},
        mounts=mounts,
        forwards=forwards,
    )


def _unescape_mount_path(s: str) -> str:
    # /proc/mounts octal-escapes space, tab, newline and backslash.
    for esc, ch in (("\\040", " "), ("\\011", "\t"), ("\\012", "\n"), ("\\134", "\\")):
        s = s.replace(esc, ch)
    return s


def parse_shared_mounts(proc_mounts: str) -> list[str]:
    """Mount points in a `/proc/mounts` dump that are Mac shares."""
    points = []
    for line in proc_mounts.splitlines():
        fields = line.split()
        if len(fields) >= 3 and fields[2] in _SHARED_FSTYPES:
            points.append(_unescape_mount_path(fields[1]))
    return points


class ColimaEngine:
    def _run(
        self, argv: list[str], *, input: bytes | None = None, check: bool = True
    ) -> subprocess.CompletedProcess[bytes]:
        proc = subprocess.run(argv, input=input, capture_output=True, check=False)
        if check and proc.returncode != 0:
            detail = proc.stderr.decode(errors="replace").strip()
            raise EngineError(f"`{' '.join(argv)}` failed ({proc.returncode}): {detail}")
        return proc

    def _docker(self, *args: str) -> list[str]:
        return ["docker", "--context", DOCKER_CONTEXT, *args]

    def preflight(self) -> None:
        missing = [t for t in ("colima", "docker") if shutil.which(t) is None]
        if missing:
            raise EngineError(
                f"missing host tools: {', '.join(missing)}. Install with: brew install colima docker"
            )
        if self._run(["colima", "status", "--profile", PROFILE], check=False).returncode != 0:
            raise EngineError(
                f"the colima '{PROFILE}' VM is missing or stopped. Start it with:\n"
                f"  colima start --profile {PROFILE} --mount {paths.home()}:w"
            )

    def is_shared(self, host_path: Path) -> bool:
        proc = self._run(["colima", "ssh", "--profile", PROFILE, "--", "cat", "/proc/mounts"])
        target = host_path.expanduser().resolve()
        return any(
            target == Path(point) or Path(point) in target.parents
            for point in parse_shared_mounts(proc.stdout.decode())
        )

    def build_form(self, context: Path, tag: str) -> None:
        self._run(self._docker("build", "--tag", tag, str(context)))

    def form_exists(self, tag: str) -> bool:
        return self._run(self._docker("image", "inspect", tag), check=False).returncode == 0

    def create(self, container: Container) -> None:
        for m in container.mounts:
            forbid_mount(m)
        argv = self._docker(
            "create",
            "--name", container_name(container.id),
            "--label", f"{LABEL_REPO}={container.repo}",
            "--label", f"{LABEL_BRANCH}={container.branch}",
            "--label", f"{LABEL_FORM}={container.image}",
        )  # fmt: skip
        if container.env_file:
            argv += ["--env-file", str(container.env_file)]
        for m in container.mounts:
            argv += ["--volume", _mount_arg(m)]
        for f in container.forwards:
            argv += ["--publish", f"{f.host}:{f.guest}"]
        argv += [container.image, "sleep", "infinity"]
        self._run(argv)

    def inject(self, container_id: str, src: Path, dest: str) -> None:
        # `dir/.` copies the directory's contents into dest, not the dir itself.
        source = f"{src}/." if src.is_dir() else str(src)
        self._run(self._docker("cp", source, f"{container_name(container_id)}:{dest}"))

    def write_file(self, container_id: str, dest: str, data: bytes, *, mode: int) -> None:
        script = 'umask 077 && cat > "$1" && chmod "$2" "$1"'
        argv = self._docker(
            "exec", "-i", container_name(container_id),
            "sh", "-c", script, "sh", dest, f"{mode:o}",
        )  # fmt: skip
        self._run(argv, input=data)

    def start(self, container_id: str) -> None:
        self._run(self._docker("start", container_name(container_id)))

    def stop(self, container_id: str, *, rm: bool = False) -> None:
        name = container_name(container_id)
        self._run(self._docker("stop", name))
        if rm:
            self._run(self._docker("rm", name))

    def exec(
        self,
        container_id: str,
        argv: list[str],
        *,
        tty: bool = False,
        input: bytes | None = None,
        user: str | None = None,
    ) -> int:
        flags = ["-it"] if tty else ["-i"] if input is not None else []
        if user is not None:
            flags += ["--user", user]
        cmd = self._docker("exec", *flags, container_name(container_id), *argv)
        # Output goes straight to the caller's stdout/stderr; only the code returns.
        return subprocess.run(cmd, input=input, check=False).returncode

    def logs(self, container_id: str, *, follow: bool = False) -> Iterator[str]:
        flags = ["--follow"] if follow else []
        cmd = self._docker("logs", *flags, container_name(container_id))
        with subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
        ) as proc:
            assert proc.stdout is not None
            yield from proc.stdout

    def inspect(self, container_id: str) -> ContainerState | None:
        proc = self._run(
            self._docker("inspect", container_name(container_id)), check=False
        )
        if proc.returncode != 0:
            return None
        return _parse_state(json.loads(proc.stdout)[0])

    def list_containers(self) -> list[ContainerState]:
        ids = self._run(
            self._docker("ps", "--all", "--quiet", "--filter", f"label={LABEL_REPO}")
        ).stdout.split()
        if not ids:
            return []
        raw = json.loads(self._run(self._docker("inspect", *map(bytes.decode, ids))).stdout)
        return [_parse_state(r) for r in raw]
