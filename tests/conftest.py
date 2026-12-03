import shutil
import stat

import pytest

from springform import assemble, github, paths, repo
from tests.fakes import BASE_TOML, SECRET, FakeEngine, World, fresh_form


@pytest.fixture
def fake_engine() -> FakeEngine:
    return FakeEngine()


@pytest.fixture(autouse=True)
def springform_home(tmp_path, monkeypatch):
    """Never let a test see the real ~/.springform."""
    home = tmp_path / "springform-home"
    monkeypatch.setenv("SPRINGFORM_HOME", str(home))
    return home


@pytest.fixture
def world(fake_engine, springform_home, tmp_path, monkeypatch):
    base_toml = tmp_path / "base.toml"
    shutil.copy(BASE_TOML, base_toml)
    w = World(fake_engine, base_toml)
    fresh_form(fake_engine, base_toml)
    fake_engine.shared = [springform_home, tmp_path]
    calls = fake_engine.calls

    def clone(ref, *, branch=None, commit=None, full_history=False):
        calls.append(("clone", ref.url, branch, commit, full_history))
        dest = paths.clone_dir(ref.container_id)
        dest.mkdir(parents=True)
        return dest

    def add_key(cid, slug):
        calls.append(("add_deploy_key", cid, slug))
        paths.keys_dir(cid).mkdir(parents=True)
        key = github.private_key_path(cid)
        key.write_text("PRIVATE KEY")
        return key

    def remove_key(cid, slug):
        calls.append(("remove_deploy_key", cid, slug))
        shutil.rmtree(paths.keys_dir(cid))

    def start_relay(cid, slug):
        calls.append(("start_relay", cid, slug))
        w.relays.add(cid)
        return github.Relay(4242, 50123, SECRET)

    def stop_relay(cid):
        calls.append(("stop_relay", cid))
        w.relays.discard(cid)

    real_create = fake_engine.create

    def create(container):
        if container.env_file is not None:
            mode = stat.S_IMODE(container.env_file.stat().st_mode)
            w.env_files.append((container.env_file.read_text(), mode))
        real_create(container)

    monkeypatch.setattr(repo, "clone", clone)
    monkeypatch.setattr(repo, "host_git_identity", lambda: None)
    monkeypatch.setattr(github, "add_deploy_key", add_key)
    monkeypatch.setattr(github, "remove_deploy_key", remove_key)
    monkeypatch.setattr(github, "start_relay", start_relay)
    monkeypatch.setattr(github, "stop_relay", stop_relay)
    monkeypatch.setattr(assemble, "gh_authenticated", lambda: True)
    monkeypatch.setattr(fake_engine, "create", create)
    return w
