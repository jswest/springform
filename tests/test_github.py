import base64
import contextlib
import http.client
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from springform import github, paths

GUEST_GH = Path(github.__file__).parent / "guest" / "gh"
TOKEN = "ghp_HOSTTOKENthatmustneverleave"
REPO = "owner/name"
SECRET = "s3cret-for-this-container"

# Echoes what it was given as JSON; exits 3 if any argument mentions "fail".
# `--title=hold:<path>` creates <path>.started, then waits for <path>.release.
FAKE_GH = f"""#!{sys.executable}
import json, os, sys, time
for a in sys.argv:
    if a.startswith("--title=hold:"):
        path = a.split(":", 1)[1]
        open(path + ".started", "w").close()
        deadline = time.time() + 10
        while not os.path.exists(path + ".release") and time.time() < deadline:
            time.sleep(0.01)
stdin = sys.stdin.read()
print(json.dumps({{
    "argv": sys.argv[1:], "stdin": stdin, "env": dict(os.environ),
    "cwd_entries": os.listdir("."), "stdin_tty": sys.stdin.isatty(),
}}))
print("fake stderr", file=sys.stderr)
sys.exit(3 if any("fail" in a for a in sys.argv) else 0)
"""


@pytest.fixture
def fake_gh(monkeypatch, tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(FAKE_GH)
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("GH_TOKEN", TOKEN)
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    monkeypatch.setenv("GH_HOST", "evil.example")
    return gh


@contextlib.contextmanager
def serving(gh, log):
    server = github.make_server(REPO, SECRET, str(gh), log=log)
    thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def relay(fake_gh, tmp_path):
    log = tmp_path / "relay.log"
    with serving(fake_gh, log) as port:
        yield port, log


def post(port, payload, secret=SECRET, raw=None):
    data = raw if raw is not None else json.dumps(payload).encode()
    headers = {"Content-Type": "application/json"}
    if secret is not None:
        headers["X-Springform-Secret"] = secret
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/", data=data, headers=headers
    )
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def run_via(port, argv, stdin=b"", secret=SECRET):
    status, body = post(
        port, {"argv": argv, "stdin": base64.b64encode(stdin).decode()}, secret
    )
    assert status == 200
    reply = json.loads(body)
    return (
        reply["exit"],
        base64.b64decode(reply["stdout"]),
        base64.b64decode(reply["stderr"]),
        body,
    )


# --- relay -----------------------------------------------------------------


def test_correct_secret_runs_canonical_gh(relay):
    port, _ = relay
    code, out, err, _ = run_via(port, ["issue", "view", "12", "-c"])
    seen = json.loads(out)
    assert code == 0
    assert seen["argv"] == ["issue", "view", "12", "--comments"]
    assert seen["env"]["GH_REPO"] == REPO
    assert seen["env"]["GH_PROMPT_DISABLED"] == "1"
    assert seen["cwd_entries"] == []
    assert seen["stdin_tty"] is False
    assert err == b"fake stderr\n"


def test_exit_code_and_stdin_pass_through(relay):
    port, _ = relay
    code, out, _, _ = run_via(
        port, ["issue", "create", "-t", "fail", "-F", "-"], b"the body\n"
    )
    assert code == 3
    assert json.loads(out)["stdin"] == "the body\n"


@pytest.mark.parametrize("secret", [None, "", "wrong", SECRET + "x"])
def test_bad_secret_is_403_and_runs_nothing(relay, secret):
    port, log = relay
    status, body = post(port, {"argv": ["issue", "list"]}, secret=secret)
    assert status == 403
    assert b"fake stderr" not in body
    assert "ran" not in log.read_text()


def test_policy_refusal_runs_nothing(relay):
    port, log = relay
    code, out, err, _ = run_via(port, ["pr", "merge", "7"])
    assert code == 1 and out == b""
    assert b"refused" in err
    assert "ran" not in log.read_text()


def test_oversized_request_is_refused_unread(relay):
    port, log = relay
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.putrequest("POST", "/")
    conn.putheader("X-Springform-Secret", SECRET)
    conn.putheader("Content-Length", str(github.MAX_REQUEST_BYTES + 1))
    conn.endheaders()
    assert conn.getresponse().status == 413
    conn.close()
    assert "ran" not in log.read_text()


def test_malformed_request_is_400(relay):
    port, _ = relay
    assert post(port, None, raw=b"not json")[0] == 400
    assert post(port, {"stdin": ""})[0] == 400


def test_host_token_never_reaches_child_response_or_log(relay):
    port, log = relay
    _, out, _, body = run_via(port, ["issue", "list", "--jq", "$ENV"])
    env = json.loads(out)["env"]
    assert TOKEN not in body.decode() and TOKEN not in out.decode()
    assert TOKEN not in log.read_text()
    assert SECRET not in log.read_text()
    assert set(env) <= set(github._INHERITED_ENV) | {
        "GH_REPO",
        "GH_PROMPT_DISABLED",
        "GH_NO_UPDATE_NOTIFIER",
        "GH_NO_EXTENSION_UPDATE_NOTIFIER",
        "GH_SPINNER_DISABLED",
        "NO_COLOR",
        # macOS injects this into every process it starts.
        "__CF_USER_TEXT_ENCODING",
    }
    assert "GH_HOST" not in env


def test_busy_relay_answers_instead_of_queueing(fake_gh, tmp_path, monkeypatch):
    monkeypatch.setattr(github, "MAX_CONCURRENT_GH", 1)
    monkeypatch.setattr(github, "BUSY_WAIT_SECONDS", 0.1)
    hold = tmp_path / "hold"
    log = tmp_path / "relay.log"
    with serving(fake_gh, log) as port:
        first = {}
        thread = threading.Thread(
            target=lambda: first.update(
                result=run_via(port, ["issue", "create", "--title", f"hold:{hold}"])
            )
        )
        thread.start()
        for _ in range(1000):
            if hold.with_suffix(".started").exists():
                break
            time.sleep(0.01)
        code, out, err, _ = run_via(port, ["issue", "list"])
        assert code == 1 and out == b""
        assert err == b"springform relay busy: too many gh commands running; retry shortly\n"
        hold.with_suffix(".release").touch()
        thread.join(10)
        assert first["result"][0] == 0
        assert run_via(port, ["issue", "list"])[0] == 0  # the slot was released
    assert "busy: gh" in log.read_text()


def test_log_is_private(relay):
    port, log = relay
    run_via(port, ["issue", "list"])
    assert log.stat().st_mode & 0o777 == 0o600


# --- detached relay process ------------------------------------------------


def test_start_status_stop(fake_gh):
    relay = github.start_relay("c1", REPO)
    try:
        assert str(relay.port) in relay.guest_env()["SPRINGFORM_RELAY_URL"]
        assert relay.guest_env()["SPRINGFORM_RELAY_SECRET"] == relay.secret
        assert github.relay_status("c1") is True
        record = paths.relay_file("c1").read_text()
        assert json.loads(record) == {"pid": relay.pid, "port": relay.port}
        ps = subprocess.run(
            ["ps", "-o", "command=", "-p", str(relay.pid)],
            check=False,
            capture_output=True,
            text=True,
        )
        assert relay.secret not in ps.stdout and REPO not in ps.stdout

        code, out, _, _ = run_via(relay.port, ["pr", "view", "7"], secret=relay.secret)
        assert code == 0 and json.loads(out)["argv"] == ["pr", "view", "7"]
    finally:
        github.stop_relay("c1")
    assert github.relay_status("c1") is None
    assert not github._alive(relay.pid)
    github.stop_relay("c1")


def test_stop_does_not_kill_a_reused_pid():
    bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        record = paths.relay_file("c2")
        record.parent.mkdir(parents=True)
        record.write_text(json.dumps({"pid": bystander.pid, "port": 1}))
        assert github.relay_status("c2") is False
        github.stop_relay("c2")
        assert bystander.poll() is None
        assert not record.exists()
    finally:
        bystander.kill()
        bystander.wait()


def test_status_without_relay():
    assert github.relay_status("nope") is None


# --- deploy key ------------------------------------------------------------


class FakeHostGh:
    def __init__(self, add=0, keys=(), delete=0, list_rc=0):
        self.calls = []
        self.add, self.keys, self.delete, self.list_rc = (
            add,
            list(keys),
            delete,
            list_rc,
        )

    def __call__(self, *args):
        self.calls.append(args)
        verb = args[2]
        if verb == "add":
            return subprocess.CompletedProcess(
                args, self.add, "", "HTTP 404: admin needed"
            )
        if verb == "list":
            return subprocess.CompletedProcess(
                args, self.list_rc, json.dumps(self.keys), "boom"
            )
        if verb == "delete":
            if self.delete == 0:
                self.keys = [k for k in self.keys if str(k["id"]) != args[3]]
            return subprocess.CompletedProcess(args, self.delete, "", "HTTP 500")
        raise AssertionError(args)


@pytest.fixture
def host_gh(monkeypatch):
    def install(**kw):
        fake = FakeHostGh(**kw)
        monkeypatch.setattr(github, "_host_gh", fake)
        return fake

    return install


def test_gh_authenticated_without_gh(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    assert github.gh_authenticated() is False


def test_add_deploy_key(host_gh):
    fake = host_gh()
    private = github.add_deploy_key("c1", REPO)
    assert private == paths.keys_dir("c1") / "id_ed25519"
    assert private.stat().st_mode & 0o777 == 0o600
    assert private.with_suffix(".pub").read_text().startswith("ssh-ed25519 ")
    assert fake.calls == [
        (
            "repo",
            "deploy-key",
            "add",
            f"{private}.pub",
            "--allow-write",
            "--title",
            "springform-c1",
            "-R",
            REPO,
        )
    ]


def test_add_failure_leaves_no_files(host_gh):
    host_gh(add=1)
    with pytest.raises(github.GitHubError, match="admin"):
        github.add_deploy_key("c1", REPO)
    assert not paths.keys_dir("c1").exists()


def test_add_refuses_leftover_keys_dir_with_cleanup_steps(host_gh):
    fake = host_gh()
    paths.keys_dir("c1").mkdir(parents=True)
    with pytest.raises(github.GitHubError) as e:
        github.add_deploy_key("c1", REPO)
    msg = str(e.value)
    assert "left over from an earlier removal" in msg and "'springform-c1'" in msg
    assert f"gh repo deploy-key list -R {REPO}" in msg
    assert f"gh repo deploy-key delete <key-id> -R {REPO}" in msg
    assert f"rm -r {paths.keys_dir('c1')}" in msg
    assert fake.calls == []


def test_remove_relay_log():
    log = paths.relay_file("c1").with_suffix(".log")
    log.parent.mkdir(parents=True)
    log.write_text("audit")
    github.remove_relay_log("c1")
    assert not log.exists()
    github.remove_relay_log("c1")


def test_remove_deploy_key_twice(host_gh):
    host_gh()
    github.add_deploy_key("c1", REPO)
    fake = host_gh(
        keys=[{"id": 5, "title": "springform-c1"}, {"id": 6, "title": "springform-c10"}]
    )
    github.remove_deploy_key("c1", REPO)
    assert ("repo", "deploy-key", "delete", "5", "-R", REPO) in fake.calls
    assert not any(c[2] == "delete" and c[3] == "6" for c in fake.calls)
    assert not paths.keys_dir("c1").exists()
    github.remove_deploy_key("c1", REPO)
    assert [c[2] for c in fake.calls] == ["list", "delete", "list"]


def test_remove_failure_is_loud_and_keeps_key(host_gh):
    host_gh()
    github.add_deploy_key("c1", REPO)
    host_gh(keys=[{"id": 5, "title": "springform-c1"}], delete=1)
    with pytest.raises(github.GitHubError, match="springform-c1.*STILL registered"):
        github.remove_deploy_key("c1", REPO)
    assert paths.keys_dir("c1").exists()


def test_remove_list_failure_is_loud(host_gh):
    host_gh(list_rc=1)
    with pytest.raises(github.GitHubError, match="springform-c1"):
        github.remove_deploy_key("c1", REPO)


# --- guest stand-in --------------------------------------------------------

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node not on PATH")


def stand_in(args, port=None, secret=SECRET, stdin=None, cwd=None):
    env = {"PATH": os.environ["PATH"]}
    if port is not None:
        env["SPRINGFORM_RELAY_URL"] = f"http://127.0.0.1:{port}"
        env["SPRINGFORM_RELAY_SECRET"] = secret
    return subprocess.run(
        ["node", str(GUEST_GH), *args],
        check=False,
        input=stdin,
        capture_output=True,
        env=env,
        cwd=cwd,
        timeout=30,
    )


def test_stand_in_is_executable():
    assert os.access(GUEST_GH, os.X_OK)


@needs_node
def test_stand_in_round_trip(relay):
    port, _ = relay
    done = stand_in(
        ["issue", "create", "-t", "fail", "-F", "-"], port, stdin=b"body text"
    )
    assert done.returncode == 3
    seen = json.loads(done.stdout)
    assert seen["argv"] == ["issue", "create", "--title=fail", "--body-file=-"]
    assert seen["stdin"] == "body text"
    assert done.stderr == b"fake stderr\n"


@needs_node
def test_stand_in_does_not_read_stdin_unless_asked(relay):
    port, _ = relay
    done = stand_in(["issue", "list"], port, stdin=b"ignored")
    assert done.returncode == 0 and json.loads(done.stdout)["stdin"] == ""


@needs_node
def test_stand_in_adds_head_for_pr_create(relay, tmp_path):
    port, _ = relay
    checkout = tmp_path / "checkout"
    subprocess.run(["git", "init", "-q", "-b", "feat/x", str(checkout)], check=True)
    done = stand_in(["pr", "create", "-t", "T", "-b", "B"], port, cwd=checkout)
    assert json.loads(done.stdout)["argv"][-1] == "--head=feat/x"
    done = stand_in(["pr", "create", "-t", "T", "-H", "other"], port, cwd=checkout)
    assert json.loads(done.stdout)["argv"][-1] == "--head=other"


@pytest.mark.parametrize(
    ("args", "sent"),
    [
        (["pr", "view"], ["pr", "view", "feat/x"]),
        (["pr", "view", "--json", "state", "-c"], ["pr", "view", "feat/x", "--json=state", "--comments"]),
        (["pr", "checks", "-q", ".x", "--required"], ["pr", "checks", "feat/x", "--jq=.x", "--required"]),
        (["pr", "diff", "--name-only"], ["pr", "diff", "feat/x", "--name-only"]),
        (["pr", "comment", "-b", "hi"], ["pr", "comment", "feat/x", "--body=hi"]),
        (["pr", "edit", "--title=T"], ["pr", "edit", "feat/x", "--title=T"]),
        (["pr", "ready", "--undo"], ["pr", "ready", "feat/x", "--undo"]),
        (["pr", "view", "7", "-c"], ["pr", "view", "7", "--comments"]),
        (["pr", "view", "-c", "other"], ["pr", "view", "other", "--comments"]),
        (["pr", "list"], ["pr", "list"]),
    ],
)
@needs_node
def test_stand_in_names_the_current_branch(relay, tmp_path, args, sent):
    port, _ = relay
    checkout = tmp_path / "checkout"
    subprocess.run(["git", "init", "-q", "-b", "feat/x", str(checkout)], check=True)
    done = stand_in(args, port, cwd=checkout)
    assert json.loads(done.stdout)["argv"] == sent


@needs_node
def test_stand_in_does_not_pass_an_all_digit_branch_as_a_pr_number(relay, tmp_path):
    port, _ = relay
    checkout = tmp_path / "checkout"
    subprocess.run(["git", "init", "-q", "-b", "123", str(checkout)], check=True)
    done = stand_in(["pr", "view"], port, cwd=checkout)
    assert json.loads(done.stdout)["argv"] == ["pr", "view"]


@needs_node
def test_stand_in_leaves_detached_head_alone(relay, tmp_path):
    port, _ = relay
    checkout = tmp_path / "checkout"
    git = ["git", "-C", str(checkout), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "init", "-q", str(checkout)], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "--no-gpg-sign", "-m", "x"], check=True)
    subprocess.run([*git, "checkout", "-q", "--detach"], check=True)
    done = stand_in(["pr", "view"], port, cwd=checkout)
    assert json.loads(done.stdout)["argv"] == ["pr", "view"]


@needs_node
def test_stand_in_refusal(relay):
    port, _ = relay
    done = stand_in(["api", "user"], port)
    assert done.returncode == 1 and b"refused" in done.stderr


@needs_node
def test_stand_in_wrong_secret(relay):
    port, _ = relay
    done = stand_in(["issue", "list"], port, secret="nope")
    assert done.returncode == 1 and b"rejected" in done.stderr


@needs_node
def test_stand_in_without_github():
    done = stand_in(["issue", "list"])
    assert done.returncode == 1 and b"without --github" in done.stderr


@needs_node
def test_stand_in_relay_unreachable():
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    done = stand_in(["issue", "list"], port)
    assert done.returncode == 1 and b"cannot reach the springform relay" in done.stderr
