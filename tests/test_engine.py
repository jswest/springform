import json
import subprocess
from pathlib import Path

import pytest

from springform import engine as eng
from springform.engine import ColimaEngine, Container, EngineError, Forward, Mount
from tests.fakes import FakeEngine

CTX = ["docker", "--context", "colima-springform"]


class Recorder:
    """Stands in for subprocess.run; replies come from `replies` in order."""

    def __init__(self, monkeypatch, *replies):
        self.calls: list[tuple[list[str], dict]] = []
        self.replies = list(replies)
        monkeypatch.setattr(eng.subprocess, "run", self)

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        out, code = self.replies.pop(0) if self.replies else (b"", 0)
        return subprocess.CompletedProcess(argv, code, out, b"boom")

    @property
    def argvs(self):
        return [a for a, _ in self.calls]


def make_container(**kw):
    defaults = {
        "id": "jswest-bartleby",
        "image": "springform/form:abc",
        "repo": "jswest/bartleby",
        "branch": "main",
    }
    return Container(**{**defaults, **kw})


def test_create_argv(monkeypatch, tmp_path):
    rec = Recorder(monkeypatch)
    ColimaEngine().create(
        make_container(
            env_file=tmp_path / ".env",
            mounts=(Mount(tmp_path / "d", "/data"), Mount(tmp_path / "r", "/ref", True)),
            forwards=(Forward(8080, 80),),
        )
    )
    argv = rec.argvs[0]
    assert argv[:5] == [*CTX, "create", "--name"]
    assert argv[5] == "springform-jswest-bartleby"
    assert "springform.repo=jswest/bartleby" in argv
    assert "springform.branch=main" in argv
    assert "springform.form=springform/form:abc" in argv
    assert argv[argv.index("--env-file") + 1] == str(tmp_path / ".env")
    assert f"{tmp_path / 'd'}:/data" in argv
    assert f"{tmp_path / 'r'}:/ref:ro" in argv
    assert "8080:80" in argv
    assert argv[-3:] == ["springform/form:abc", "sleep", "infinity"]
    assert "--add-host" not in argv


@pytest.mark.parametrize(
    "mount",
    [
        Mount(Path("/var/run/docker.sock"), "/var/run/docker.sock"),
        Mount(Path("/anywhere/docker.sock"), "/sock"),
    ],
)
def test_create_refuses_dangerous_mounts(monkeypatch, mount):
    rec = Recorder(monkeypatch)
    with pytest.raises(EngineError):
        ColimaEngine().create(make_container(mounts=(mount,)))
    assert rec.calls == []


@pytest.fixture
def user_home(tmp_path, monkeypatch):
    """A stand-in for the Mac user's home, so nothing real is resolved."""
    home = tmp_path / "Users" / "me"
    home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    return home


# (case, source as a function of (user home, $SPRINGFORM_HOME), what it exposes)
REFUSED_MOUNTS = [
    ("~", lambda h, s: h, ".pi"),
    ("/", lambda h, s: Path("/"), ".pi"),
    ("/Users", lambda h, s: h.parent, ".pi"),
    ("~/.ssh", lambda h, s: h / ".ssh", ".ssh"),
    ("~/.config", lambda h, s: h / ".config", "gh"),
    ("~/.config/gh", lambda h, s: h / ".config" / "gh", "gh"),
    ("~/.pi", lambda h, s: h / ".pi", ".pi"),
    ("~/.pi/agent", lambda h, s: h / ".pi" / "agent", ".pi"),
    ("~/.colima", lambda h, s: h / ".colima", "docker.sock"),
    ("$SPRINGFORM_HOME", lambda h, s: s, "keys"),
    ("$SPRINGFORM_HOME/keys/x", lambda h, s: s / "keys" / "x", "keys"),
    ("$SPRINGFORM_HOME/relay", lambda h, s: s / "relay", "relay"),
    ("~/.SSH (case variant)", lambda h, s: h / ".SSH", ".ssh"),
    ("~/.Config/GH (case variant)", lambda h, s: h / ".Config" / "GH", "gh"),
    ("~/.aws", lambda h, s: h / ".aws", ".aws"),
    ("~/Library", lambda h, s: h / "Library", "Keychains"),
]


@pytest.mark.parametrize(
    ("source", "exposes"), [c[1:] for c in REFUSED_MOUNTS], ids=[c[0] for c in REFUSED_MOUNTS]
)
def test_forbid_mount_refuses(user_home, springform_home, source, exposes):
    with pytest.raises(EngineError, match=f"would expose .*{exposes}"):
        eng.forbid_mount(Mount(source(user_home, springform_home), "/data"))


def test_forbid_mount_refuses_default_home(user_home, monkeypatch):
    monkeypatch.delenv("SPRINGFORM_HOME")
    with pytest.raises(EngineError, match="would expose .*keys"):
        eng.forbid_mount(Mount(user_home / ".springform", "/data"))


def test_forbid_mount_resolves_symlinks(user_home, tmp_path):
    (user_home / ".ssh").mkdir()
    link = tmp_path / "innocent"
    link.symlink_to(user_home / ".ssh")
    with pytest.raises(EngineError, match="would expose"):
        eng.forbid_mount(Mount(link, "/data"))


@pytest.mark.parametrize("sub", ["clone/x", "data", "base", "../elsewhere"])
def test_forbid_mount_allows(user_home, springform_home, sub):
    eng.forbid_mount(Mount(springform_home / sub, "/data"))


def test_every_docker_call_uses_context(monkeypatch, tmp_path):
    rec = Recorder(monkeypatch, (b"", 1))
    e = ColimaEngine()
    e.inspect("a")
    e.build_form(tmp_path, "t")
    e.form_exists("t")
    e.start("a")
    e.stop("a", rm=True)
    e.inject("a", tmp_path / "f.txt", "/w")
    e.exec("a", ["ls"], tty=True)
    e.write_file("a", "/k", b"x", mode=0o600)
    for argv in rec.argvs:
        assert argv[:3] == CTX


def test_lifecycle_argv(monkeypatch, tmp_path):
    rec = Recorder(monkeypatch)
    e = ColimaEngine()
    e.start("a")
    e.stop("a", rm=True)
    (tmp_path / "tree").mkdir()
    e.inject("a", tmp_path / "tree", "/workspace")
    assert rec.argvs == [
        [*CTX, "start", "springform-a"],
        [*CTX, "stop", "springform-a"],
        [*CTX, "rm", "springform-a"],
        [*CTX, "cp", f"{tmp_path / 'tree'}/.", "springform-a:/workspace"],
    ]


def test_exec_returns_exit_code_and_flags(monkeypatch):
    rec = Recorder(monkeypatch, (b"", 3), (b"", 0), (b"", 0))
    e = ColimaEngine()
    assert e.exec("a", ["false"]) == 3
    e.exec("a", ["bash"], tty=True)
    e.exec("a", ["cat"], input=b"hi")
    e.exec("a", ["chown"], user="root")
    assert rec.argvs[0] == [*CTX, "exec", "springform-a", "false"]
    assert rec.argvs[1] == [*CTX, "exec", "-it", "springform-a", "bash"]
    assert rec.argvs[2] == [*CTX, "exec", "-i", "springform-a", "cat"]
    assert rec.argvs[3] == [*CTX, "exec", "--user", "root", "springform-a", "chown"]
    assert rec.calls[2][1]["input"] == b"hi"


def test_write_file_pipes_data_over_stdin(monkeypatch):
    rec = Recorder(monkeypatch)
    ColimaEngine().write_file("a", "/home/u/.ssh/id", b"KEY", mode=0o600)
    argv, kw = rec.calls[0]
    assert argv[:6] == [*CTX, "exec", "-i", "springform-a"]
    assert argv[-2:] == ["/home/u/.ssh/id", "600"]
    assert kw["input"] == b"KEY"


def test_failure_raises_engine_error(monkeypatch):
    Recorder(monkeypatch, (b"", 1))
    with pytest.raises(EngineError, match="boom"):
        ColimaEngine().start("a")


def test_form_exists(monkeypatch):
    Recorder(monkeypatch, (b"", 0), (b"", 1))
    e = ColimaEngine()
    assert e.form_exists("t") is True
    assert e.form_exists("t") is False


RAW = {
    "Name": "/springform-jswest-bartleby",
    "Config": {
        "Image": "springform/form:abc",
        "Labels": {
            "springform.repo": "jswest/bartleby",
            "springform.branch": "main",
            "springform.form": "abc",
        },
    },
    "State": {"Status": "exited"},
    "Mounts": [
        {"Type": "bind", "Source": "/s/data", "Destination": "/data", "RW": True},
        {"Type": "bind", "Source": "/s/ref", "Destination": "/ref", "RW": False},
        {"Type": "volume", "Source": "/v", "Destination": "/vol", "RW": True},
    ],
    "HostConfig": {"PortBindings": {"80/tcp": [{"HostIp": "", "HostPort": "8080"}]}},
}


def test_inspect_parses_state(monkeypatch):
    Recorder(monkeypatch, (json.dumps([RAW]).encode(), 0))
    s = ColimaEngine().inspect("jswest-bartleby")
    assert s.id == "jswest-bartleby"
    assert s.status == "exited" and not s.running
    assert (s.repo, s.branch, s.form) == ("jswest/bartleby", "main", "abc")
    assert s.mounts == (Mount(Path("/s/data"), "/data"), Mount(Path("/s/ref"), "/ref", True))
    assert s.forwards == (Forward(8080, 80),)


def test_inspect_missing_is_none(monkeypatch):
    Recorder(monkeypatch, (b"", 1))
    assert ColimaEngine().inspect("nope") is None


def test_list_containers_filters_by_label(monkeypatch):
    rec = Recorder(monkeypatch, (b"id1\nid2\n", 0), (json.dumps([RAW, RAW]).encode(), 0))
    assert len(ColimaEngine().list_containers()) == 2
    assert rec.argvs[0] == [*CTX, "ps", "--all", "--quiet", "--filter", "label=springform.repo"]
    assert rec.argvs[1] == [*CTX, "inspect", "id1", "id2"]


def test_list_containers_empty(monkeypatch):
    rec = Recorder(monkeypatch, (b"", 0))
    assert ColimaEngine().list_containers() == []
    assert len(rec.calls) == 1


def test_preflight_missing_tools(monkeypatch):
    monkeypatch.setattr(eng.shutil, "which", lambda t: None if t == "docker" else "/bin/x")
    with pytest.raises(EngineError, match="brew install colima docker"):
        ColimaEngine().preflight()


def test_preflight_stopped_vm_prints_start_command(monkeypatch, springform_home):
    monkeypatch.setattr(eng.shutil, "which", lambda t: "/bin/x")
    rec = Recorder(monkeypatch, (b"", 1))
    with pytest.raises(EngineError) as exc:
        ColimaEngine().preflight()
    assert f"colima start --profile springform --mount {springform_home}:w" in str(exc.value)
    assert rec.argvs == [["colima", "status", "--profile", "springform"]]


def test_preflight_ok(monkeypatch):
    monkeypatch.setattr(eng.shutil, "which", lambda t: "/bin/x")
    Recorder(monkeypatch, (b"", 0))
    ColimaEngine().preflight()


MOUNTS = """\
overlay / overlay rw 0 0
tmpfs /tmp tmpfs rw 0 0
mount0 /Users/me/.springform virtiofs rw 0 0
mount1 /Volumes/My\\040Data virtiofs rw 0 0
"""


def test_parse_shared_mounts():
    assert eng.parse_shared_mounts(MOUNTS) == ["/Users/me/.springform", "/Volumes/My Data"]


def test_is_shared(monkeypatch, tmp_path):
    rec = Recorder(monkeypatch, *[(MOUNTS.encode(), 0)] * 4)
    e = ColimaEngine()
    assert e.is_shared(Path("/Users/me/.springform")) is True
    assert e.is_shared(Path("/Users/me/.springform/clone/a")) is True
    assert e.is_shared(Path("/Volumes/My Data/x")) is True
    assert e.is_shared(Path("/Users/me/other")) is False
    assert rec.argvs[0] == ["colima", "ssh", "--profile", "springform", "--", "cat", "/proc/mounts"]


def test_fake_engine_matches_protocol_and_records(tmp_path):
    f: FakeEngine = FakeEngine()
    f.shared = [tmp_path]
    f.create(make_container())
    f.start("jswest-bartleby")
    f.write_file("jswest-bartleby", "/k", b"x", mode=0o600)
    assert f.methods() == ["create", "start", "write_file"]
    assert f.inspect("jswest-bartleby").running
    assert f.files[("jswest-bartleby", "/k")] == (b"x", 0o600)
    assert f.is_shared(tmp_path / "a") and not f.is_shared(Path("/elsewhere"))
    with pytest.raises(EngineError):
        f.create(make_container())
