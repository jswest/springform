"""An in-memory Engine for tests: no docker, no colima."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

from springform import assemble, form, paths
from springform.engine import (
    LABEL_BRANCH,
    LABEL_FORM,
    LABEL_REPO,
    Container,
    ContainerState,
    EngineError,
)


class FakeEngine:
    """Records every call as `(method, *args)` in `calls`.

    Knobs: `preflight_error` (raised by preflight), `shared` (path prefixes
    `is_shared` accepts), `forms` (tags `form_exists` accepts), `exec_codes`
    (exit code per argv tuple, default 0). State: `containers` (id ->
    Container), `running` (ids), `injected` ([(id, src, dest)]), `files`
    ({(id, dest): (data, mode)}), `exec_inputs` ([(id, argv, input)]).
    """

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.preflight_error: EngineError | None = None
        self.shared: list[Path] = []
        self.forms: set[str] = set()
        self.exec_codes: dict[tuple[str, ...], int] = {}
        self.containers: dict[str, Container] = {}
        self.running: set[str] = set()
        self.injected: list[tuple[str, Path, str]] = []
        self.files: dict[tuple[str, str], tuple[bytes, int]] = {}
        self.exec_inputs: list[tuple[str, list[str], bytes | None]] = []
        self.log_lines: list[str] = []

    def methods(self) -> list[str]:
        return [c[0] for c in self.calls]

    def preflight(self) -> None:
        self.calls.append(("preflight",))
        if self.preflight_error:
            raise self.preflight_error

    def is_shared(self, host_path: Path) -> bool:
        self.calls.append(("is_shared", host_path))
        return any(host_path == p or p in host_path.parents for p in self.shared)

    def build_form(self, context: Path, tag: str) -> None:
        self.calls.append(("build_form", context, tag))
        self.forms.add(tag)

    def form_exists(self, tag: str) -> bool:
        self.calls.append(("form_exists", tag))
        return tag in self.forms

    def create(self, container: Container) -> None:
        self.calls.append(("create", container))
        if container.id in self.containers:
            raise EngineError(f"container {container.id} already exists")
        self.containers[container.id] = container

    def inject(self, container_id: str, src: Path, dest: str) -> None:
        self.calls.append(("inject", container_id, src, dest))
        self.injected.append((container_id, src, dest))

    def write_file(
        self, container_id: str, dest: str, data: bytes, *, mode: int = 0o644
    ) -> None:
        self.calls.append(("write_file", container_id, dest, data, mode))
        self.files[(container_id, dest)] = (data, mode)

    def start(self, container_id: str) -> None:
        self.calls.append(("start", container_id))
        self.running.add(container_id)

    def stop(self, container_id: str, *, rm: bool = False) -> None:
        self.calls.append(("stop", container_id, rm))
        self.running.discard(container_id)
        if rm:
            self.containers.pop(container_id, None)

    def exec(
        self,
        container_id: str,
        argv: list[str],
        *,
        tty: bool = False,
        input: bytes | None = None,
        user: str | None = None,
    ) -> int:
        self.calls.append(("exec", container_id, argv, tty, user))
        self.exec_inputs.append((container_id, argv, input))
        return self.exec_codes.get(tuple(argv), 0)

    def logs(self, container_id: str, *, follow: bool = False) -> Iterator[str]:
        self.calls.append(("logs", container_id, follow))
        yield from self.log_lines

    def inspect(self, container_id: str) -> ContainerState | None:
        self.calls.append(("inspect", container_id))
        c = self.containers.get(container_id)
        if c is None:
            return None
        return ContainerState(
            id=c.id,
            image=c.image,
            status="running" if c.id in self.running else "created",
            labels={LABEL_REPO: c.repo, LABEL_BRANCH: c.branch, LABEL_FORM: c.form},
            mounts=c.mounts,
            forwards=c.forwards,
        )

    def list_containers(self) -> list[ContainerState]:
        self.calls.append(("list_containers",))
        return [s for cid in self.containers if (s := self.inspect(cid))]


# The world `up` runs in: a FakeEngine plus fake clone and GitHub (see the
# `world` fixture in conftest).

BASE_TOML = Path(__file__).parents[1] / "base.toml"
SECRET = "relay-secret-do-not-print"
CID = "jswest-bartleby"


class World:
    """The fake engine plus fake GitHub; every side effect lands in `engine.calls`."""

    def __init__(self, engine, base_toml):
        self.engine = engine
        self.base_toml = base_toml
        self.relays: set[str] = set()
        self.env_files: list[tuple[str, int]] = []  # (content, mode) seen at create

    def up(self, repo_arg="jswest/bartleby", **kw):
        return assemble.up(self.engine, repo_arg, base_toml=self.base_toml, **kw)

    def side_effects(self):
        skip = {"preflight", "is_shared", "inspect", "form_exists"}
        out = []
        for c in self.engine.calls:
            if c[0] in skip:
                continue
            out.append(f"exec {c[2][0]}" if c[0] == "exec" else c[0])
        return out

    def leftovers(self):
        return {
            "containers": set(self.engine.containers),
            "relays": set(self.relays),
            "keys": paths.keys_dir(CID).exists(),
            "clone": paths.clone_dir(CID).exists(),
            "env files": list(paths.home().glob(".env-*")),
        }


CLEAN = {"containers": set(), "relays": set(), "keys": False, "clone": False, "env files": []}


def fresh_form(engine, base_toml):
    paths.base_dir().mkdir(parents=True, exist_ok=True)
    tag = form.current_tag(base_toml)
    form.manifest_path().write_text(json.dumps({"tag": tag}))
    engine.forms.add(tag)
    return tag
