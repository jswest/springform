import json
import shutil
import socket
import subprocess
import urllib.request
from pathlib import Path

import pytest

from springform import upstream
from springform.engine import EngineError

BASE = """
[upstream]
url = "http://base:1/v1"
models = ["m-base"]
"""


@pytest.fixture
def base_toml(tmp_path):
    p = tmp_path / "base.toml"
    p.write_text(BASE)
    return p


def test_flags_win_over_base_toml(base_toml):
    assert upstream.resolve(base_toml, "http://flag/v1", ["a", "b"]) == ("http://flag/v1", ["a", "b"])


def test_base_toml_fills_unset_flags(base_toml):
    assert upstream.resolve(base_toml, None, []) == ("http://base:1/v1", ["m-base"])


def test_defaults_without_upstream_table(tmp_path):
    empty = tmp_path / "empty.toml"
    empty.write_text("")
    assert upstream.resolve(empty, None, []) == (upstream.DEFAULT_URL, [])


def test_repo_base_toml_matches_spec():
    p = Path(__file__).parent.parent / "base.toml"
    assert upstream.resolve(p, None, []) == (upstream.DEFAULT_URL, ["qwen2.5-coder:7b"])


def test_render_shape():
    assert upstream.render_provider("http://x/v1", ["a", "b"]) == {
        "baseUrl": "http://x/v1",
        "api": "openai-completions",
        "apiKey": "springform",
        "models": [{"id": "a"}, {"id": "b"}],
    }


def test_apply_execs_node_with_provider_on_stdin(fake_engine):
    upstream.apply_upstream(fake_engine, "c1", "http://flag/v1", ["m-base"])
    [(cid, argv, stdin)] = fake_engine.exec_inputs
    assert cid == "c1"
    assert argv == ["node", "-e", upstream.MERGE_SCRIPT]
    assert json.loads(stdin) == upstream.render_provider("http://flag/v1", ["m-base"])
    assert fake_engine.methods() == ["exec"]


def test_apply_failure_raises(fake_engine):
    fake_engine.exec_codes[("node", "-e", upstream.MERGE_SCRIPT)] = 1
    with pytest.raises(EngineError, match="models.json"):
        upstream.apply_upstream(fake_engine, "c1", upstream.DEFAULT_URL, [])


def test_apply_makes_no_network_call(fake_engine, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("network touched")

    monkeypatch.setattr(socket, "socket", boom)
    monkeypatch.setattr(socket, "create_connection", boom)
    monkeypatch.setattr(socket, "getaddrinfo", boom)
    monkeypatch.setattr(urllib.request, "urlopen", boom)
    upstream.apply_upstream(fake_engine, "c1", "http://127.0.0.1:1/v1", ["m"])
    assert fake_engine.methods() == ["exec"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not on PATH")
class TestNodeScript:
    def run(self, home, provider):
        subprocess.run(
            ["node", "-e", upstream.MERGE_SCRIPT],
            input=json.dumps(provider).encode(),
            env={"HOME": str(home), "PATH": shutil.which("node").rsplit("/", 1)[0]},
            check=True,
        )
        return json.loads((home / ".pi/agent/models.json").read_text())

    def test_creates_missing_file(self, tmp_path):
        p = upstream.render_provider("http://x/v1", ["a"])
        assert self.run(tmp_path, p) == {"providers": {"upstream": p}}

    def test_merge_keeps_other_providers_and_keys(self, tmp_path):
        f = tmp_path / ".pi/agent/models.json"
        f.parent.mkdir(parents=True)
        existing = {
            "x": 1,
            "providers": {"other": {"baseUrl": "http://o"}, "upstream": {"old": 1}},
        }
        f.write_text(json.dumps(existing))
        p = upstream.render_provider("http://x/v1", ["a", "b"])
        assert self.run(tmp_path, p) == {
            "x": 1,
            "providers": {"other": {"baseUrl": "http://o"}, "upstream": p},
        }

    @pytest.mark.parametrize("content", ["", "not json", "[]", "null", '{"providers": []}'])
    def test_bad_file_treated_as_empty(self, tmp_path, content):
        f = tmp_path / ".pi/agent/models.json"
        f.parent.mkdir(parents=True)
        f.write_text(content)
        p = upstream.render_provider("http://x/v1", ["a"])
        assert self.run(tmp_path, p) == {"providers": {"upstream": p}}
