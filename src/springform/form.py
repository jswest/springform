"""The form: the Docker image every container starts from (SPEC §7).

The Dockerfile is rendered from base.toml's `[form]` table only, so `[upstream]`
never affects the image or its tag.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tomllib
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from springform import SpringformError, paths
from springform.engine import Engine

GH_STANDIN = Path(__file__).parent / "guest" / "gh"
SUBAGENTS = "@tintinweb/pi-subagents"

# The base image's built-in uid-1000 user, reused rather than renamed.
USER = "node"
HOME = f"/home/{USER}"

# GitHub's published ssh host keys (https://api.github.com/meta, "ssh_keys").
GITHUB_HOST_KEYS = (
    "github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl",
    "github.com ecdsa-sha2-nistp256 AAAAE2VjZHNhLXNoYTItbmlzdHAyNTYAAAAIbmlzdHAyNTYAAABBBEmKSENjQEezOmxkZMy7opKgwFB9nkt5YRrYMjNuG5N87uRgg6CLrbo5wAdT/y6v0mKV0U2w0WZ2YB/++Tpockg=",
    "github.com ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABgQCj7ndNxQowgcQnjshcLrqPEiiphnt+VTTvDP6mHBL9j1aNUkY4Ue1gvwnGLVlOhGeYrnZaMgRK6+PKCUXaDbC7qtbW8gIkhL7aGCsOr/C56SJMy/BCZfxd1nWzAOxSDPgVsmerOBYfNqltV9/hWCqBywINIR+5dIg6JTJ72pcEpEjcYgXkE2YEFXV1JHnsKgbLWNlhScqb2UmyRkQyytRLtL+38TGxkxCflmO+5Z8CSSNY7GidjMIZ7Q4zMjA2n1nGrlTDkzwDCsw+wqFPGQA179cnfGWOWRVruj16z6XyvxvjJwbz0wQZ75XK5tKSb7FNyeIEs4TT4jk+S4dhPeAUC5y+bDYirYgM4GC7uEnztnZyaVWQ7B381AK4Qdrwt51ZqExKbQpTUNn+EjqoTwvqNj4kqx5QUCI0ThS/YkOxJCXmPUWZbhjpCg56i+2aB6CmK2JGhn57K5mj0MNdBXA4/WnwH6XoPWJzK5Nyu2zB3nAZp+S5hpQs+p1vN1/wsjk=",
)

_VERSION = re.compile(r"\d+\.\d+\.\d+")
_PACKAGE = re.compile(r"[a-z0-9][a-z0-9+.\-]*")
_PINNED = ("node", "pi", "pi_subagents", "uv")

_TEMPLATE = """\
FROM node:{node}-bookworm-slim

COPY --from=ghcr.io/astral-sh/uv:{uv} /uv /uvx /usr/local/bin/

RUN apt-get update \\
    && apt-get install -y --no-install-recommends {tools} \\
    && rm -rf /var/lib/apt/lists/*

RUN npm install -g @earendil-works/pi-coding-agent@{pi}

# springform's stand-in gh (SPEC 6.1): no token, no real gh.
COPY gh /usr/local/bin/gh
RUN chmod 755 /usr/local/bin/gh

RUN mkdir -p /workspace {home}/.ssh {home}/.pi/agent \\
    && chown -R {user}:{user} /workspace {home}

USER {user}
WORKDIR /workspace

RUN printf '%s\\n' {host_keys} > {home}/.ssh/known_hosts \\
    && echo '{{"providers": {{}}}}' > {home}/.pi/agent/models.json
RUN pi install npm:{subagents}@{pi_subagents}
"""


class FormError(SpringformError):
    """base.toml's [form] table is missing or invalid."""


def find_base_toml() -> Path:
    """./base.toml if present, else the one at the springform source-tree root."""
    here = Path.cwd() / "base.toml"
    if here.is_file():
        return here
    root = Path(__file__).resolve().parents[2]
    if (root / "pyproject.toml").is_file() and (root / "base.toml").is_file():
        return root / "base.toml"
    raise FormError("no base.toml in the current directory or the springform source tree")


def load_form(base_toml: Path) -> dict:
    """Read and validate `[form]`; every version must be pinned."""
    try:
        data = tomllib.loads(base_toml.read_text())
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise FormError(f"cannot read {base_toml}: {e}") from e
    form = data.get("form")
    if not isinstance(form, dict):
        raise FormError(f"{base_toml} has no [form] table")
    for key in _PINNED:
        value = form.get(key)
        if not isinstance(value, str) or not _VERSION.fullmatch(value):
            raise FormError(
                f"[form] {key} must be an exact version like 1.2.3, got {value!r} "
                '("latest", ranges and empty values are not pinned)'
            )
    tools = form.get("tools")
    if (
        not isinstance(tools, list)
        or not tools
        or not all(isinstance(t, str) and _PACKAGE.fullmatch(t) for t in tools)
    ):
        raise FormError("[form] tools must be a non-empty list of apt package names")
    return form


def render_dockerfile(form: dict) -> str:
    return _TEMPLATE.format(
        node=form["node"],
        uv=form["uv"],
        pi=form["pi"],
        pi_subagents=form["pi_subagents"],
        subagents=SUBAGENTS,
        tools=" ".join(form["tools"]),
        user=USER,
        home=HOME,
        host_keys=" ".join(f"'{k}'" for k in GITHUB_HOST_KEYS),
    )


def form_tag(dockerfile: str) -> str:
    """`springform/form:<hash>` over everything that determines the image."""
    digest = hashlib.sha256()
    digest.update(dockerfile.encode())
    digest.update(GH_STANDIN.read_bytes())
    return f"springform/form:{digest.hexdigest()[:12]}"


def current_tag(base_toml: Path) -> str:
    """The image name `up` should use for this base.toml."""
    return form_tag(render_dockerfile(load_form(base_toml)))


def manifest_path() -> Path:
    return paths.base_dir() / "base.json"


def assemble_context(dest: Path, dockerfile: str) -> None:
    """Write the build context (Dockerfile + stand-in gh) into `dest`."""
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "Dockerfile").write_text(dockerfile)
    shutil.copyfile(GH_STANDIN, dest / "gh")


def prebake(engine: Engine, base_toml: Path) -> str:
    """Build the form image and record the manifest; returns the tag.

    The manifest is written only after the build succeeds.
    """
    form = load_form(base_toml)
    dockerfile = render_dockerfile(form)
    tag = form_tag(dockerfile)
    context = paths.base_dir()
    assemble_context(context, dockerfile)
    engine.build_form(context, tag)
    manifest = {
        "tag": tag,
        "built_at": datetime.now(UTC).isoformat(timespec="seconds"),
        **{key: form[key] for key in _PINNED},
        "tools": form["tools"],
    }
    manifest_path().write_text(json.dumps(manifest, indent=2) + "\n")
    return tag


@dataclass(frozen=True)
class FormState:
    tag: str
    stale: bool
    reason: str | None = None


def check(engine: Engine, base_toml: Path) -> FormState:
    """Is the form built for this base.toml? Stale states carry a reason."""
    tag = current_tag(base_toml)
    try:
        built = json.loads(manifest_path().read_text()).get("tag")
    except (OSError, json.JSONDecodeError, AttributeError):
        return FormState(tag, True, "no manifest: the form has never been prebaked")
    if built != tag:
        return FormState(tag, True, f"base.toml [form] changed (built {built}, now {tag})")
    if not engine.form_exists(tag):
        return FormState(tag, True, f"image {tag} is not in the VM's image store")
    return FormState(tag, False)
