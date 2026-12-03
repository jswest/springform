import os
import subprocess
from pathlib import Path

import pytest

from springform import paths, repo


def git(cwd: Path, *args: str) -> str:
    env = {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
        "PATH": os.environ["PATH"],
        "HOME": str(cwd),
    }
    return subprocess.run(
        ["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def source(tmp_path):
    """A local repo with 3 commits on main and a `feature` branch."""
    src = tmp_path / "src" / "demo"
    src.mkdir(parents=True)
    git(src, "init", "-b", "main")
    for i in range(3):
        (src / "f.txt").write_text(str(i))
        git(src, "add", ".")
        git(src, "commit", "-m", f"c{i}")
    git(src, "branch", "feature")
    return src


@pytest.mark.parametrize(
    "arg",
    [
        "jswest/bartleby",
        "github.com/jswest/bartleby",
        "git@github.com:jswest/bartleby",
        "git@github.com:jswest/bartleby.git",
        "ssh://git@github.com/jswest/bartleby.git",
    ],
)
def test_github_ssh_forms(arg):
    ref = repo.resolve(arg)
    assert ref.url == "git@github.com:jswest/bartleby.git"
    assert ref.container_id == "jswest-bartleby"
    assert ref.github_slug == "jswest/bartleby"
    assert ref.ssh_url == "git@github.com:jswest/bartleby.git"
    assert ref.https_url == "https://github.com/jswest/bartleby.git"


def test_github_https_stays_https():
    ref = repo.resolve("https://github.com/jswest/bartleby")
    assert ref.url == "https://github.com/jswest/bartleby.git"
    assert ref.github_slug == "jswest/bartleby"


def test_other_url_passthrough():
    ref = repo.resolve("https://gitlab.com/Group/My_Repo.git")
    assert ref.url == "https://gitlab.com/Group/My_Repo.git"
    assert ref.container_id == "group-my_repo"
    assert ref.github_slug is ref.ssh_url is ref.https_url is None


def test_url_with_token_refused():
    with pytest.raises(repo.RepoError, match="token"):
        repo.resolve("https://user:secret@example.com/a/b.git")


def test_name_override_and_validation():
    assert repo.resolve("jswest/bartleby", name="mine").container_id == "mine"
    with pytest.raises(repo.RepoError):
        repo.resolve("jswest/bartleby", name="Bad Name")


def test_local_path(source):
    ref = repo.resolve(str(source))
    assert ref.url == str(source)
    assert ref.container_id == "demo"
    assert ref.github_slug is None


def test_missing_local_path(tmp_path):
    with pytest.raises(repo.RepoError, match="does not exist"):
        repo.resolve(str(tmp_path / "nope"))


def test_default_clone_is_shallow(source):
    dest = repo.clone(repo.resolve(str(source)))
    assert dest == paths.clone_dir("demo")
    assert git(dest, "rev-list", "--count", "HEAD") == "1"


def test_full_history(source):
    dest = repo.clone(repo.resolve(str(source)), full_history=True)
    assert git(dest, "rev-list", "--count", "HEAD") == "3"


def test_branch(source):
    git(source, "checkout", "-q", "feature")
    (source / "g.txt").write_text("x")
    git(source, "add", ".")
    git(source, "commit", "-m", "feat")
    git(source, "checkout", "-q", "main")
    dest = repo.clone(repo.resolve(str(source)), branch="feature")
    assert (dest / "g.txt").exists()


def test_pinned_commit_outside_shallow_depth(source):
    oldest = git(source, "rev-list", "--max-parents=0", "HEAD")
    dest = repo.clone(repo.resolve(str(source)), commit=oldest)
    assert git(dest, "rev-parse", "HEAD") == oldest
    assert (dest / "f.txt").read_text() == "0"


def test_unknown_commit_cleans_up(source):
    with pytest.raises(repo.RepoError):
        repo.clone(repo.resolve(str(source)), commit="deadbeef" * 5)
    assert not paths.clone_dir("demo").exists()


def test_existing_clone_dir_refused(source):
    ref = repo.resolve(str(source))
    repo.clone(ref)
    with pytest.raises(repo.RepoError, match="already exists"):
        repo.clone(ref)


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        ("[user]\n\tname = Ada L\n\temail = ada@example.com\n", ("Ada L", "ada@example.com")),
        ("[user]\n\tname = Ada L\n", None),
        ("", None),
    ],
)
def test_host_git_identity(tmp_path, monkeypatch, config, expected):
    gitconfig = tmp_path / "gitconfig"
    gitconfig.write_text(config)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.chdir(tmp_path)
    assert repo.host_git_identity() == expected


def test_head_branch(source):
    dest = repo.clone(repo.resolve(str(source)), branch="feature")
    assert repo.head_branch(dest) == "feature"
    git(dest, "checkout", "-q", "--detach")
    assert repo.head_branch(dest) == ""
