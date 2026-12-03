import json
import socket

import pytest

from springform import assemble, form, github, paths, repo
from springform.assemble import UpError, parse_env_file
from springform.engine import EngineError, Mount
from tests.fakes import BASE_TOML, CID, CLEAN, SECRET
from tests.test_state import add

# --------------------------------------------------------------------------
# Happy paths


def test_snapshot_happy_path(world, capsys):
    assert world.up() == 0
    assert world.side_effects() == [
        "clone", "create", "inject", "start", "exec chown", "exec git", "exec git",
        "exec node", "exec grep",
    ]  # fmt: skip
    clone = paths.clone_dir(CID)
    assert ("inject", CID, clone, "/workspace") in world.engine.calls
    chown = next(c for c in world.engine.calls if c[0] == "exec" and c[2][0] == "chown")
    assert chown[2] == ["chown", "-R", "node:node", "/workspace"] and chown[4] == "root"
    c = world.engine.containers[CID]
    assert c.repo == "jswest/bartleby" and c.image == form.current_tag(world.base_toml)
    assert c.env_file is None and c.mounts == ()
    assert CID in world.engine.running

    out = capsys.readouterr().out
    assert f"container {CID} is ready" in out
    assert "workspace: snapshot" in out
    assert "http://host.docker.internal:11434/v1" in out
    assert "github:    not wired" in out
    assert "egress:    OPEN" in out
    assert f"springform shell {CID}" in out
    assert f"springform exec {CID} -- " in out
    assert "data:      none" in out and "ports:     none" in out and "env:       none" in out


def test_mount_repo_happy_path(world, capsys):
    assert world.up(mount_repo=True) == 0
    clone = paths.clone_dir(CID)
    assert ("is_shared", clone) in world.engine.calls
    assert world.side_effects() == [
        "clone", "create", "start", "exec test", "exec git", "exec git", "exec git",
        "exec node", "exec grep",
    ]  # fmt: skip
    assert world.engine.containers[CID].mounts == (Mount(clone, "/workspace"),)
    assert "workspace: --mount-repo" in capsys.readouterr().out


def test_mount_repo_not_writable_rolls_back(world):
    world.engine.exec_codes[("test", "-w", "/workspace")] = 1
    with pytest.raises(UpError, match="not writable by node"):
        world.up(mount_repo=True)
    assert world.leftovers() == CLEAN


def test_data_forwards_upstream_and_models(world, tmp_path, capsys):
    data = tmp_path / "data"
    data.mkdir()
    port = free_port()
    world.up(
        data=data, data_ro=True, forwards=[f"{port}:80"],
        upstream_url="http://host.docker.internal:9000/v1", models=["m1", "m2"],
        branch="dev", name="custom",
    )  # fmt: skip
    c = world.engine.containers["custom"]
    assert c.mounts == (Mount(data.resolve(), "/data", read_only=True),)
    assert [(f.host, f.guest) for f in c.forwards] == [(port, 80)]
    assert c.branch == "dev"
    assert ("clone", "git@github.com:jswest/bartleby.git", "dev", None, False) in world.engine.calls
    provider = json.loads(world.engine.exec_inputs[-2][2])
    assert provider["baseUrl"] == "http://host.docker.internal:9000/v1"
    assert [m["id"] for m in provider["models"]] == ["m1", "m2"]
    out = capsys.readouterr().out
    assert f"{data.resolve()} -> /data (ro)" in out
    assert f"host {port} -> guest 80" in out
    assert "http://host.docker.internal:9000/v1 (models: m1, m2)" in out


def test_non_github_repo_label_is_the_url(world, tmp_path):
    src = tmp_path / "local-repo"
    src.mkdir()
    world.up(str(src))
    assert world.engine.containers["local-repo"].repo == str(src.resolve())


def test_auto_prebake_builds_when_stale(world):
    world.engine.forms.clear()
    world.up(auto_prebake=True)
    assert world.side_effects()[:2] == ["build_form", "clone"]
    assert CID in world.engine.containers


def test_stale_form_refused_without_auto_prebake(world):
    world.engine.forms.clear()
    with pytest.raises(UpError, match="springform prebake"):
        world.up()
    assert "build_form" not in world.side_effects()
    assert world.leftovers() == CLEAN


# --------------------------------------------------------------------------
# Preflight refusals: nothing is touched


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def write(path, text):
    path.write_text(text)
    return path


def refusal(world, match, repo_arg="jswest/bartleby", **kw):
    with pytest.raises((UpError, EngineError, repo.RepoError), match=match):
        world.up(repo_arg, **kw)
    assert world.side_effects() == []
    assert world.leftovers() == CLEAN


def test_refuses_when_engine_preflight_fails(world):
    world.engine.preflight_error = EngineError("colima start --profile springform")
    refusal(world, "colima start")


def test_refuses_without_host_git(world, monkeypatch):
    monkeypatch.setattr(assemble.shutil, "which", lambda name: None)
    refusal(world, "git is not on PATH")


@pytest.mark.parametrize("spec", ["8080", "a:b", "0:80", "8080:70000", "1:2:3"])
def test_refuses_malformed_forward(world, spec):
    refusal(world, "HOST:GUEST", forwards=[spec])


def test_refuses_busy_forward_port(world):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        refusal(world, "already in use", forwards=[f"{s.getsockname()[1]}:80"])


def test_refuses_duplicate_forward_port(world):
    port = free_port()
    refusal(world, "more than once", forwards=[f"{port}:80", f"{port}:81"])


def test_refuses_missing_env_file(world, tmp_path):
    refusal(world, "--env file not found", env_file=tmp_path / "nope.env")


def test_refuses_env_file_setting_relay_vars(world, tmp_path):
    env = write(tmp_path / ".env", "SPRINGFORM_RELAY_SECRET=x\n")
    refusal(world, "reserved", env_file=env)


def test_refuses_missing_data_dir(world, tmp_path):
    refusal(world, "--data directory not found", data=tmp_path / "nope")


def test_refuses_data_dir_exposing_protected_paths(world, springform_home):
    refusal(world, f"would expose {springform_home / 'keys'}", data=springform_home)


def test_refuses_unshared_data_dir(world, tmp_path, springform_home):
    data = tmp_path / "data"
    data.mkdir()
    world.engine.shared = [springform_home]
    with pytest.raises(UpError) as e:
        world.up(data=data)
    msg = str(e.value)
    assert "does not share" in msg and "stops EVERY running" in msg
    assert "colima stop --profile springform" in msg
    assert (
        f"colima start --profile springform --mount {springform_home}:w "
        f"--mount {data.resolve()}:w"
    ) in msg
    assert world.leftovers() == CLEAN


def test_refuses_unshared_clone_dir_under_mount_repo(world, springform_home):
    world.engine.shared = []
    refusal(world, f"--mount {springform_home}:w", mount_repo=True)


def test_refuses_id_in_use(world):
    add(world.engine)
    with pytest.raises(UpError, match=f"springform down --rm {CID}"):
        world.up()
    assert "clone" not in world.side_effects()


def test_refuses_github_on_non_github_repo(world):
    refusal(world, "needs a GitHub repo", "https://gitlab.com/a/b.git", github_access=True)


def test_refuses_github_without_gh_login(world, monkeypatch):
    monkeypatch.setattr(assemble, "gh_authenticated", lambda: False)
    refusal(world, "gh auth login", github_access=True)


def test_refuses_bad_repo_argument(world):
    refusal(world, "does not exist", "./no/such/repo")


# --------------------------------------------------------------------------
# --env and secrets


def test_env_names_shown_values_never(world, tmp_path, capsys):
    env = write(tmp_path / ".env", "API_KEY=supersecretvalue\nexport OTHER='hush hush'\n")
    world.up(env_file=env, github_access=True)
    out = capsys.readouterr()
    text = out.out + out.err
    assert "env:       API_KEY, OTHER" in text
    for secret in ("supersecretvalue", "hush hush", SECRET):
        assert secret not in text
    [(content, mode)] = world.env_files
    assert mode == 0o600
    assert content.splitlines() == [
        "API_KEY=supersecretvalue",
        "OTHER=hush hush",
        "SPRINGFORM_RELAY_URL=http://host.docker.internal:50123",
        f"SPRINGFORM_RELAY_SECRET={SECRET}",
    ]
    assert world.leftovers()["env files"] == []


def test_env_values_not_printed_on_failure(world, tmp_path, capsys, monkeypatch):
    env = write(tmp_path / ".env", "API_KEY=supersecretvalue\n")

    def boom(container_id):
        raise EngineError("start failed")

    monkeypatch.setattr(world.engine, "start", boom)
    with pytest.raises(UpError) as e:
        world.up(env_file=env, github_access=True)
    out = capsys.readouterr()
    text = out.out + out.err + str(e.value)
    assert "supersecretvalue" not in text and SECRET not in text
    assert world.leftovers() == CLEAN


def test_env_file_removed_when_create_fails(world, tmp_path, monkeypatch):
    env = write(tmp_path / ".env", "A=1\n")

    def boom(container):
        assert container.env_file.exists()
        raise EngineError("create failed")

    monkeypatch.setattr(world.engine, "create", boom)
    with pytest.raises(UpError, match="create failed"):
        world.up(env_file=env)
    assert world.leftovers() == CLEAN


ENV_CASES = [
    ("A=1", {"A": "1"}),
    ("  A = 1  ", {"A": "1"}),
    ("export A=1", {"A": "1"}),
    ("# comment\n\nA=1\n", {"A": "1"}),
    ("A=", {"A": ""}),
    ("A=x # trailing comment", {"A": "x"}),
    ("A=x#not-a-comment", {"A": "x#not-a-comment"}),
    ("A='single $HOME \\n # kept'", {"A": "single $HOME \\n # kept"}),
    ('A="double \\"quoted\\" \\\\ $X" # c', {"A": 'double "quoted" \\ $X'}),
    ("A=a=b=c", {"A": "a=b=c"}),
    ("A=1\nA=2", {"A": "2"}),
    ("A=1\r\nB=2\r\n", {"A": "1", "B": "2"}),
]


@pytest.mark.parametrize(("text", "expected"), ENV_CASES)
def test_parse_env_file(tmp_path, text, expected):
    assert parse_env_file(write(tmp_path / ".env", text)) == expected


@pytest.mark.parametrize(
    ("text", "match"),
    [
        ("SEKRIT", "expected KEY=VALUE"),
        ("1A=sekrit", "expected KEY=VALUE"),
        ("A='sekrit", "unterminated"),
        ('A="x" sekrit', "malformed"),
    ],
)
def test_parse_env_file_refusals_hide_values(tmp_path, text, match):
    with pytest.raises(UpError, match=match) as e:
        parse_env_file(write(tmp_path / ".env", text))
    assert ".env:1: " in str(e.value) and "sekrit" not in str(e.value).lower()


# --------------------------------------------------------------------------
# --github


def test_github_happy_path(world, capsys):
    assert world.up(github_access=True) == 0
    assert world.side_effects() == [
        "clone", "add_deploy_key", "start_relay", "create", "inject", "start",
        "exec chown", "exec git", "exec git", "exec chmod", "write_file", "exec git",
        "exec node", "exec grep",
    ]  # fmt: skip
    assert world.engine.files[(CID, "/home/node/.ssh/id_ed25519")] == (b"PRIVATE KEY", 0o600)
    set_url = [c[2] for c in world.engine.calls if c[0] == "exec" and "set-url" in c[2]]
    assert set_url == [
        ["git", "-C", "/workspace", "remote", "set-url", "origin", "git@github.com:jswest/bartleby.git"]
    ]
    assert world.relays == {CID}
    assert paths.keys_dir(CID).exists()
    out = capsys.readouterr().out
    assert "github:    wired" in out
    assert SECRET not in out


def git_config(world):
    return [c[2][3:] for c in world.engine.calls if c[0] == "exec" and c[2][:2] == ["git", "config"]]


def test_guest_git_identity_defaults_to_springform(world, capsys):
    world.up()
    assert git_config(world) == [
        ["user.name", "springform"], ["user.email", "springform@localhost"],
    ]  # fmt: skip
    assert "git:       commits as springform <springform@localhost>" in capsys.readouterr().out


def test_guest_git_identity_borrows_the_hosts(world, monkeypatch, capsys):
    monkeypatch.setattr(repo, "host_git_identity", lambda: ("Ada L", "ada@example.com"))
    world.up()
    assert git_config(world) == [["user.name", "Ada L"], ["user.email", "ada@example.com"]]
    assert "git:       commits as Ada L <ada@example.com>" in capsys.readouterr().out


def test_rollback_removes_the_relay_log(world, monkeypatch):
    log = paths.relay_file(CID).with_suffix(".log")
    log.parent.mkdir(parents=True)
    log.write_text("audit")
    _fail_method("start")(world, monkeypatch)
    with pytest.raises(UpError):
        world.up(github_access=True)
    assert not log.exists()


def test_without_github_origin_is_left_alone(world):
    world.up()
    assert not any(c[0] == "exec" and "set-url" in c[2] for c in world.engine.calls)
    assert not any(c[0] in ("add_deploy_key", "start_relay", "write_file") for c in world.engine.calls)


def _fail_method(name):
    def install(world, monkeypatch):
        def boom(*a, **kw):
            raise EngineError(f"{name} broke")

        monkeypatch.setattr(world.engine, name, boom)

    return install


def _fail_exec(word):
    def install(world, monkeypatch):
        real = world.engine.exec

        def exec_(cid, argv, **kw):
            code = real(cid, argv, **kw)
            return 1 if word in argv else code

        monkeypatch.setattr(world.engine, "exec", exec_)

    return install


def _fail_github(name):
    def install(world, monkeypatch):
        def boom(*a, **kw):
            raise github.GitHubError(f"{name} broke")

        monkeypatch.setattr(github, name, boom)

    return install


def _interrupt(world, monkeypatch):
    def boom(*a, **kw):
        raise KeyboardInterrupt

    monkeypatch.setattr(world.engine, "inject", boom)


FAILURES = {
    "add_deploy_key": _fail_github("add_deploy_key"),
    "start_relay": _fail_github("start_relay"),
    "create": _fail_method("create"),
    "inject": _fail_method("inject"),
    "start": _fail_method("start"),
    "chown": _fail_exec("chown"),
    "git identity": _fail_exec("user.email"),
    "chmod": _fail_exec("chmod"),
    "write_file": _fail_method("write_file"),
    "set-url": _fail_exec("set-url"),
    "upstream": _fail_exec("node"),
    "subagents": _fail_exec("grep"),
    "ctrl-c": _interrupt,
}


@pytest.mark.parametrize("step", FAILURES)
def test_github_failure_at_each_step_rolls_everything_back(world, monkeypatch, step):
    FAILURES[step](world, monkeypatch)
    with pytest.raises(UpError) as e:
        world.up(github_access=True)
    assert world.leftovers() == CLEAN
    msg = str(e.value)
    assert msg.startswith("up failed: ")
    assert "rolled back: " in msg and "removed clone" in msg
    assert "LEFT BEHIND" not in msg


def test_rollback_message_lists_each_undo(world, monkeypatch):
    _fail_exec("grep")(world, monkeypatch)
    with pytest.raises(UpError) as e:
        world.up(github_access=True)
    rolled = str(e.value).split("rolled back: ")[1]
    assert rolled.split("; ") == [
        f"removed container {CID}",
        "stopped the GitHub relay",
        f"deleted deploy key 'springform-{CID}' from jswest/bartleby and disk",
        f"removed clone {paths.clone_dir(CID)}",
    ]
    assert "@tintinweb/pi-subagents is missing" in str(e.value)


def test_partial_rollback_says_what_was_left_behind(world, monkeypatch):
    _fail_method("start")(world, monkeypatch)

    def stuck(cid, slug):
        raise github.GitHubError("deploy key 'springform-x' is STILL registered")

    monkeypatch.setattr(github, "remove_deploy_key", stuck)
    with pytest.raises(UpError) as e:
        world.up(github_access=True)
    msg = str(e.value)
    assert "LEFT BEHIND, clean up by hand: deleted deploy key" in msg
    assert "STILL registered" in msg
    left = world.leftovers()
    assert left["containers"] == set() and left["relays"] == set() and not left["clone"]


# --------------------------------------------------------------------------
# base.toml lookup


def test_find_base_toml_prefers_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    write(tmp_path / "base.toml", "")
    assert assemble.find_base_toml() == tmp_path / "base.toml"


def test_find_base_toml_falls_back_to_source_tree(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert assemble.find_base_toml() == BASE_TOML
