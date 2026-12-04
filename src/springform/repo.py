"""Resolve the positional repo argument and clone it on the host (SPEC §3, §5).

The clone uses the host's own git/gh/ssh auth and lands in
`paths.clone_dir(<id>)`. Nothing credential-shaped is ever written or returned.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from springform import SpringformError, paths


class RepoError(SpringformError):
    """Any failure resolving or cloning a repo."""


@dataclass(frozen=True)
class RepoRef:
    url: str  # what `git clone` is given
    container_id: str
    github_slug: str | None = None  # "owner/name", GitHub repos only
    ssh_url: str | None = None  # git@github.com:owner/name.git
    https_url: str | None = None  # https://github.com/owner/name.git


_SLUG = r"(?P<owner>[\w.-]+)/(?P<name>[\w.-]+?)"
_GITHUB_PATTERNS = [
    re.compile(rf"^{_SLUG}$"),
    re.compile(rf"^(?:https?://)?(?:www\.)?github\.com/{_SLUG}/?$"),
    re.compile(rf"^(?:ssh://)?git@github\.com[:/]{_SLUG}/?$"),
]
_LOCAL_PREFIXES = ("/", "./", "../", "~", "file://")
_ID_OK = re.compile(r"^[a-z0-9][a-z0-9_.-]*$")


def _github_ref(owner: str, name: str, url: str) -> RepoRef:
    slug = f"{owner}/{name}"
    return RepoRef(
        url=url,
        container_id=_safe_id(f"{owner}-{name}"),
        github_slug=slug,
        ssh_url=f"git@github.com:{slug}.git",
        https_url=f"https://github.com/{slug}.git",
    )


def _safe_id(text: str) -> str:
    """Lowercase and reduce to a valid Docker container-name suffix."""
    cleaned = re.sub(r"[^a-z0-9_.-]+", "-", text.lower()).strip("-_.")
    if not cleaned:
        raise RepoError(f"cannot derive a container id from {text!r}; pass --name")
    return cleaned


def resolve(repo: str, name: str | None = None) -> RepoRef:
    """Resolve a repo argument to a RepoRef. `name` overrides the container id."""
    repo = repo.strip()
    if not repo:
        raise RepoError("repo argument is empty")

    ref = _resolve(repo)
    if name is not None:
        if not _ID_OK.match(name):
            raise RepoError(
                f"invalid name {name!r}: use lowercase letters, digits, '_', '.', '-'"
            )
        ref = RepoRef(ref.url, name, ref.github_slug, ref.ssh_url, ref.https_url)
    return ref


def _resolve(repo: str) -> RepoRef:
    if repo.startswith(_LOCAL_PREFIXES):
        return _local_ref(repo)

    for pattern in _GITHUB_PATTERNS:
        m = pattern.match(repo)
        if m:
            owner, repo_name = m["owner"], m["name"].removesuffix(".git")
            ref = _github_ref(
                owner, repo_name, f"git@github.com:{owner}/{repo_name}.git"
            )
            # An explicit https URL stays https; everything else defaults to ssh.
            if repo.startswith(("http://", "https://")):
                return RepoRef(
                    ref.https_url,
                    ref.container_id,
                    ref.github_slug,
                    ref.ssh_url,
                    ref.https_url,
                )
            return ref

    return _other_url_ref(repo)


def _local_ref(repo: str) -> RepoRef:
    if repo.startswith("file://"):
        path = Path(urlsplit(repo).path)
    else:
        path = Path(repo).expanduser()
    path = path.resolve()
    if not path.is_dir():
        raise RepoError(f"local repo path does not exist: {path}")
    return RepoRef(url=str(path), container_id=_safe_id(path.name.removesuffix(".git")))


def _other_url_ref(url: str) -> RepoRef:
    parts = urlsplit(url)
    if parts.password:
        raise RepoError(
            "repo URL embeds a password or token; use host git/ssh auth instead"
        )
    # scp-style (host:path) has no scheme; take everything after the last ':'.
    path = parts.path if parts.scheme else url.rsplit(":", 1)[-1]
    segments = [s for s in path.removesuffix("/").removesuffix(".git").split("/") if s]
    if not segments:
        raise RepoError(f"cannot recognise repo argument {url!r}")
    return RepoRef(url=url, container_id=_safe_id("-".join(segments[-2:])))


def _git(*args: str, cwd: Path | None = None) -> str:
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=cwd,
            check=False,
            capture_output=True,
            text=True,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except FileNotFoundError:
        raise RepoError("git not found on the host") from None
    if result.returncode != 0:
        raise RepoError(f"git {args[0]} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def head_branch(checkout: Path) -> str:
    """The checked-out branch, or "" on a detached HEAD."""
    try:
        return _git("symbolic-ref", "--short", "-q", "HEAD", cwd=checkout)
    except RepoError:
        return ""


def host_git_identity() -> tuple[str, str] | None:
    """The host's `user.name` and `user.email`, or None unless both are set."""
    try:
        name = _git("config", "--get", "user.name")
        email = _git("config", "--get", "user.email")
    except RepoError:
        return None
    return (name, email) if name and email else None


def clone(
    ref: RepoRef,
    *,
    branch: str | None = None,
    commit: str | None = None,
    full_history: bool = False,
) -> Path:
    """Clone `ref` into its clone dir and return that path.

    Shallow (depth 1) unless `full_history`. A pinned `commit` is fetched
    directly; if the server won't serve it shallowly, history is deepened.
    """
    dest = paths.clone_dir(ref.container_id)
    if dest.exists():
        raise RepoError(
            f"{dest} already exists; remove it (or `springform down --rm`) first"
        )

    # A plain local path ignores --depth, so go through file://.
    source = Path(ref.url).as_uri() if ref.url.startswith("/") else ref.url
    shallow = not full_history

    args = ["clone"]
    if shallow:
        args += ["--depth", "1"]
    if commit:
        args.append("--no-checkout")
    if branch:
        args += ["--branch", branch]
    args += ["--", source, str(dest)]

    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        _git(*args)
        if commit:
            _checkout_commit(dest, commit, shallow)
    except RepoError:
        shutil.rmtree(dest, ignore_errors=True)
        raise
    return dest


def _checkout_commit(dest: Path, commit: str, shallow: bool) -> None:
    if shallow:
        try:
            _git("fetch", "--depth", "1", "origin", commit, cwd=dest)
        except RepoError:
            # Server refused a by-sha shallow fetch; fall back to full history.
            _git("fetch", "--unshallow", "origin", cwd=dest)
    try:
        _git("checkout", "--detach", commit, cwd=dest)
    except RepoError as e:
        raise RepoError(f"commit {commit} not found in {dest.name}: {e}") from None
