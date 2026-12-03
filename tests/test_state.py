from pathlib import Path

import pytest

from springform import github, paths, state
from springform.engine import Container, Forward, Mount

FORM = "springform-form:latest"


class Calls(list):
    running: set[str]


@pytest.fixture
def relays(monkeypatch):
    """Fake out the github functions; record what was asked of them."""
    calls = Calls()
    calls.running = set()
    monkeypatch.setattr(github, "stop_relay", lambda i: calls.append(("stop_relay", i)))
    monkeypatch.setattr(
        github, "remove_deploy_key", lambda i, repo: calls.append(("remove_key", i, repo))
    )
    monkeypatch.setattr(
        github,
        "relay_status",
        lambda i: github.RelayStatus(1, 9, True) if i in calls.running else None,
    )
    return calls


def add(engine, cid="jswest-bartleby", *, up=False, repo="jswest/bartleby", **kw):
    engine.containers[cid] = Container(
        id=cid, image=FORM, repo=repo, branch="main", form=FORM, **kw
    )
    if up:
        engine.running.add(cid)


def make_local(cid, github_key=False):
    clone = paths.clone_dir(cid)
    clone.mkdir(parents=True)
    (clone / "f").write_text("x")
    if github_key:
        paths.keys_dir(cid).mkdir(parents=True)
        (paths.keys_dir(cid) / "id_ed25519").write_text("k")
    return clone


def test_ps_empty(fake_engine, capsys):
    assert state.ps(fake_engine) == 0
    assert "no containers" in capsys.readouterr().out


def test_ps_lists_everything(fake_engine, relays, capsys):
    add(
        fake_engine,
        up=True,
        mounts=(Mount(Path("/d"), "/data", read_only=True), Mount(Path("/e"), "/e2")),
        forwards=(Forward(8080, 80),),
    )
    add(fake_engine, "other", repo="https://x/y.git")
    relays.running.add("jswest-bartleby")
    assert state.ps(fake_engine) == 0
    out = capsys.readouterr().out
    assert "jswest-bartleby" in out and "jswest/bartleby" in out
    assert "running" in out and "stopped" in out
    assert "/d:/data:ro" in out and "/e:/e2:rw" in out
    assert "8080->80" in out
    bart = next(line for line in out.splitlines() if "jswest-bartleby" in line)
    other = next(line for line in out.splitlines() if line.startswith("other"))
    assert "running  running" in bart  # status, then relay
    assert "stopped  -" in other


def test_down_stops_container_and_relay(fake_engine, relays):
    add(fake_engine, up=True)
    clone = make_local("jswest-bartleby", github_key=True)
    assert state.down(fake_engine, "jswest-bartleby") == 0
    assert ("stop", "jswest-bartleby", False) in fake_engine.calls
    assert ("stop_relay", "jswest-bartleby") in relays
    assert clone.exists() and paths.keys_dir("jswest-bartleby").exists()
    assert not any(c[0] == "remove_key" for c in relays)


def test_down_warns_it_cannot_restart(fake_engine, relays, capsys):
    add(fake_engine, up=True)
    state.down(fake_engine, "jswest-bartleby")
    out = capsys.readouterr().out
    assert "cannot restart a stopped container yet (see #21)" in out
    assert "`down --rm` discards unpushed work" in out


def test_relay_log_kept_on_down_deleted_on_removal(fake_engine, relays):
    log = paths.relay_file("jswest-bartleby").with_suffix(".log")
    log.parent.mkdir(parents=True)
    log.write_text("audit")
    add(fake_engine, up=True)
    state.down(fake_engine, "jswest-bartleby")
    assert log.exists()
    state.rm(fake_engine, "jswest-bartleby")
    assert not log.exists()


def test_down_already_stopped_is_fine(fake_engine, relays):
    add(fake_engine)
    assert state.down(fake_engine, "jswest-bartleby") == 0


def test_down_all(fake_engine, relays):
    add(fake_engine, "a", up=True)
    add(fake_engine, "b")
    assert state.down(fake_engine, None, all_=True) == 0
    assert [c for c in fake_engine.calls if c[0] == "stop"] == [
        ("stop", "a", False),
        ("stop", "b", False),
    ]


@pytest.mark.parametrize("verb", ["down", "rm"])
def test_all_with_no_containers(fake_engine, relays, capsys, verb):
    fn = state.down if verb == "down" else state.rm
    assert fn(fake_engine, None, all_=True) == 0
    assert "nothing to do" in capsys.readouterr().out
    assert "stop" not in fake_engine.methods()


@pytest.mark.parametrize(
    "call",
    [
        lambda e: state.down(e, "nope"),
        lambda e: state.down(e, "nope", rm=True),
        lambda e: state.rm(e, "nope"),
        lambda e: state.exec_(e, "nope", ["ls"]),
        lambda e: state.shell(e, "nope"),
        lambda e: state.logs(e, "nope"),
    ],
)
def test_unknown_id(fake_engine, relays, call):
    with pytest.raises(state.StateError, match="no such container: nope"):
        call(fake_engine)


def test_down_rm_deletes_everything(fake_engine, relays):
    add(fake_engine, up=True)
    clone = make_local("jswest-bartleby", github_key=True)
    assert state.down(fake_engine, "jswest-bartleby", rm=True) == 0
    assert ("stop", "jswest-bartleby", True) in fake_engine.calls
    assert "jswest-bartleby" not in fake_engine.containers
    assert not clone.exists()
    assert ("stop_relay", "jswest-bartleby") in relays
    assert ("remove_key", "jswest-bartleby", "jswest/bartleby") in relays


def test_rm_stopped_deletes_everything(fake_engine, relays):
    add(fake_engine)
    clone = make_local("jswest-bartleby", github_key=True)
    assert state.rm(fake_engine, "jswest-bartleby") == 0
    assert "jswest-bartleby" not in fake_engine.containers
    assert not clone.exists()
    assert ("stop_relay", "jswest-bartleby") in relays
    assert ("remove_key", "jswest-bartleby", "jswest/bartleby") in relays


@pytest.mark.parametrize("verb", ["down", "rm"])
def test_no_key_removal_without_keys_dir(fake_engine, relays, verb):
    add(fake_engine)
    make_local("jswest-bartleby")
    if verb == "down":
        state.down(fake_engine, "jswest-bartleby", rm=True)
    else:
        state.rm(fake_engine, "jswest-bartleby")
    assert not any(c[0] == "remove_key" for c in relays)


def test_rm_refuses_running(fake_engine, relays, capsys):
    add(fake_engine, up=True)
    clone = make_local("jswest-bartleby")
    assert state.rm(fake_engine, "jswest-bartleby") == 1
    assert "down --rm jswest-bartleby" in capsys.readouterr().err
    assert "stop" not in fake_engine.methods()
    assert clone.exists() and "jswest-bartleby" in fake_engine.containers


def test_rm_all_skips_running(fake_engine, relays):
    add(fake_engine, "up1", up=True)
    add(fake_engine, "old")
    assert state.rm(fake_engine, None, all_=True) == 1
    assert set(fake_engine.containers) == {"up1"}


@pytest.mark.parametrize("verb", ["down", "rm"])
def test_never_removes_image(fake_engine, relays, verb):
    add(fake_engine)
    fake_engine.forms.add(FORM)
    if verb == "down":
        state.down(fake_engine, "jswest-bartleby", rm=True)
    else:
        state.rm(fake_engine, "jswest-bartleby")
    assert not any("image" in m or "build" in m for m in fake_engine.methods())
    assert set(fake_engine.methods()) <= {"inspect", "stop", "list_containers"}
    assert FORM in fake_engine.forms


@pytest.mark.parametrize("verb", ["down", "rm"])
def test_github_deletion_failure(fake_engine, relays, monkeypatch, capsys, verb):
    add(fake_engine)
    clone = make_local("jswest-bartleby", github_key=True)

    def boom(cid, repo):
        raise github.GitHubError("still registered on jswest/bartleby")

    monkeypatch.setattr(github, "remove_deploy_key", boom)
    if verb == "down":
        code = state.down(fake_engine, "jswest-bartleby", rm=True)
    else:
        code = state.rm(fake_engine, "jswest-bartleby")
    cap = capsys.readouterr()
    assert code == 1
    assert "springform-jswest-bartleby" in cap.err and "NOT removed" in cap.err
    assert "gh repo deploy-key list -R jswest/bartleby" in cap.err
    assert "gh repo deploy-key delete <key-id> -R jswest/bartleby" in cap.err
    assert f"rm -r {paths.keys_dir('jswest-bartleby')}" in cap.err
    assert "removed jswest-bartleby" not in cap.out
    # Local cleanup finished; the key files stay for a retry.
    assert "jswest-bartleby" not in fake_engine.containers
    assert not clone.exists()
    assert (paths.keys_dir("jswest-bartleby") / "id_ed25519").exists()


def test_exec_returns_exit_code(fake_engine):
    add(fake_engine, up=True)
    fake_engine.exec_codes[("false",)] = 3
    assert state.exec_(fake_engine, "jswest-bartleby", ["false"]) == 3
    assert ("exec", "jswest-bartleby", ["false"], False, None) in fake_engine.calls


def test_exec_needs_command(fake_engine):
    add(fake_engine, up=True)
    with pytest.raises(state.StateError):
        state.exec_(fake_engine, "jswest-bartleby", [])


def test_shell_is_interactive_bash_in_workspace(fake_engine):
    add(fake_engine, up=True)
    state.shell(fake_engine, "jswest-bartleby")
    *_, argv, tty, _user = fake_engine.calls[-1]
    assert tty and argv[0] == "bash" and "/workspace" in " ".join(argv)


def test_logs(fake_engine, capsys):
    add(fake_engine, up=True)
    fake_engine.log_lines = ["a\n", "b\n"]
    assert state.logs(fake_engine, "jswest-bartleby", follow=True) == 0
    assert capsys.readouterr().out == "a\nb\n"
    assert ("logs", "jswest-bartleby", True) in fake_engine.calls
