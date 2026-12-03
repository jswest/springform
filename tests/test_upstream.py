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


def test_url_precedence(tmp_path, base_toml):
    assert upstream.resolve_url("http://flag/v1", base_toml) == "http://flag/v1"
    assert upstream.resolve_url(None, base_toml) == "http://base:1/v1"
    empty = tmp_path / "empty.toml"
    empty.write_text("")
    assert upstream.resolve_url(None, empty) == upstream.DEFAULT_URL
    assert upstream.resolve_url() == upstream.DEFAULT_URL


def test_models_precedence(base_toml):
    assert upstream.resolve_models(["a", "b"], base_toml) == ["a", "b"]
    assert upstream.resolve_models([], base_toml) == ["m-base"]
    assert upstream.resolve_models(None, base_toml) == ["m-base"]
    assert upstream.resolve_models() == []


def test_repo_base_toml_matches_spec():
    p = Path(__file__).parent.parent / "base.toml"
    assert upstream.resolve_url(None, p) == upstream.DEFAULT_URL
    assert upstream.resolve_models(None, p) == ["qwen2.5-coder:7b"]


def test_render_shape():
    assert upstream.render_provider("http://x/v1", ["a", "b"]) == {
        "baseUrl": "http://x/v1",
        "api": "openai-completions",
        "apiKey": "springform",
        "models": [{"id": "a"}, {"id": "b"}],
    }


def test_merge_preserves_other_providers():
    existing = {
        "theme": "dark",
        "providers": {"other": {"baseUrl": "http://o"}, "upstream": {"old": 1}},
    }
    new = upstream.render_provider("http://x/v1", ["a"])
    merged = upstream.merge_provider(existing, new)
    assert merged["theme"] == "dark"
    assert merged["providers"]["other"] == {"baseUrl": "http://o"}
    assert merged["providers"]["upstream"] == new
    assert existing["providers"]["upstream"] == {"old": 1}  # input untouched


@pytest.mark.parametrize("existing", [None, {}, [], {"providers": []}])
def test_merge_tolerates_junk(existing):
    new = upstream.render_provider("http://x/v1", [])
    assert upstream.merge_provider(existing, new)["providers"] == {"upstream": new}


def test_apply_execs_node_with_provider_on_stdin(fake_engine, base_toml):
    upstream.apply_upstream(
        fake_engine, "c1", url="http://flag/v1", base_toml=base_toml
    )
    [(cid, argv, stdin)] = fake_engine.exec_inputs
    assert cid == "c1"
    assert argv == ["node", "-e", upstream.MERGE_SCRIPT]
    assert json.loads(stdin) == upstream.render_provider("http://flag/v1", ["m-base"])
    assert fake_engine.methods() == ["exec"]


def test_apply_failure_raises(fake_engine):
    fake_engine.exec_codes[("node", "-e", upstream.MERGE_SCRIPT)] = 1
    with pytest.raises(EngineError):
        upstream.apply_upstream(fake_engine, "c1")


def test_apply_makes_no_network_call(fake_engine, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("network touched")

    monkeypatch.setattr(socket, "socket", boom)
    monkeypatch.setattr(socket, "create_connection", boom)
    monkeypatch.setattr(socket, "getaddrinfo", boom)
    monkeypatch.setattr(urllib.request, "urlopen", boom)
    upstream.apply_upstream(
        fake_engine, "c1", url="http://127.0.0.1:1/v1", models=["m"]
    )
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

    def test_merges_and_matches_python(self, tmp_path):
        f = tmp_path / ".pi/agent/models.json"
        f.parent.mkdir(parents=True)
        existing = {
            "x": 1,
            "providers": {"other": {"baseUrl": "http://o"}, "upstream": {}},
        }
        f.write_text(json.dumps(existing))
        p = upstream.render_provider("http://x/v1", ["a", "b"])
        assert self.run(tmp_path, p) == upstream.merge_provider(existing, p)

    @pytest.mark.parametrize("content", ["", "not json", "[]", "null"])
    def test_bad_file_treated_as_empty(self, tmp_path, content):
        f = tmp_path / ".pi/agent/models.json"
        f.parent.mkdir(parents=True)
        f.write_text(content)
        p = upstream.render_provider("http://x/v1", ["a"])
        assert self.run(tmp_path, p) == {"providers": {"upstream": p}}
