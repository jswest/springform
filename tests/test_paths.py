from pathlib import Path

from springform import paths


def test_home_defaults_to_dot_springform(monkeypatch):
    monkeypatch.delenv("SPRINGFORM_HOME", raising=False)
    assert paths.home() == Path.home() / ".springform"


def test_home_honours_override(monkeypatch, tmp_path):
    monkeypatch.setenv("SPRINGFORM_HOME", str(tmp_path))
    assert paths.home() == tmp_path
    assert paths.clone_dir("a-b") == tmp_path / "clone" / "a-b"
    assert paths.keys_dir("a-b") == tmp_path / "keys" / "a-b"
    assert paths.relay_file("a-b") == tmp_path / "relay" / "a-b.json"
    assert paths.base_dir() == tmp_path / "base"
