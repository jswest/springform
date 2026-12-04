import json
from pathlib import Path

import pytest

from springform import form, paths
from springform.engine import EngineError

BASE = """\
[form]
node = "24.5.0"
pi = "1.7.0"
pi_subagents = "0.26.3"
uv = "0.13.12"
tools = ["git", "openssh-client", "curl", "ca-certificates"]

[upstream]
url = "http://host.docker.internal:11434/v1"
models = ["qwen2.5-coder:7b"]
"""

REPO_BASE_TOML = Path(__file__).parent.parent / "base.toml"


@pytest.fixture
def base_toml(tmp_path) -> Path:
    path = tmp_path / "base.toml"
    path.write_text(BASE)
    return path


def dockerfile(path: Path) -> str:
    return form.render_dockerfile(form.load_form(path))


def test_repo_base_toml_is_valid():
    assert form.current_tag(REPO_BASE_TOML).startswith("springform/form:")


def test_rendering_is_deterministic(base_toml):
    assert dockerfile(base_toml) == dockerfile(base_toml)
    assert form.current_tag(base_toml) == form.current_tag(base_toml)


def test_dockerfile_contents(base_toml):
    text = dockerfile(base_toml)
    assert "FROM node:24.5.0-bookworm-slim" in text
    assert "@earendil-works/pi-coding-agent@1.7.0" in text
    assert "pi install npm:@tintinweb/pi-subagents@0.26.3" in text
    assert "ghcr.io/astral-sh/uv:0.13.12" in text
    assert "git openssh-client curl ca-certificates" in text
    assert "COPY gh /usr/local/bin/gh" in text
    assert "USER node" in text
    assert "WORKDIR /workspace" in text
    assert '{"providers": {}}' in text
    for key in form.GITHUB_HOST_KEYS:
        assert key in text


def test_no_real_gh_installed(base_toml):
    for line in dockerfile(base_toml).splitlines():
        if "apt-get install" in line or "npm install" in line:
            assert "gh" not in line.replace("github", "").split()
    assert "cli.github.com" not in dockerfile(base_toml)
    assert "credential" not in dockerfile(base_toml)


def test_upstream_does_not_affect_form(base_toml):
    before = (dockerfile(base_toml), form.current_tag(base_toml))
    base_toml.write_text(
        BASE.replace("qwen2.5-coder:7b", "other:1b").replace("host.docker.internal", "elsewhere")
    )
    assert (dockerfile(base_toml), form.current_tag(base_toml)) == before


def test_form_change_changes_tag(base_toml):
    before = form.current_tag(base_toml)
    base_toml.write_text(BASE.replace('pi = "1.7.0"', 'pi = "1.6.1"'))
    assert form.current_tag(base_toml) != before


def test_tag_covers_gh_standin(base_toml, monkeypatch, tmp_path):
    before = form.current_tag(base_toml)
    other = tmp_path / "gh"
    other.write_text("#!/usr/bin/env node\n// different\n")
    monkeypatch.setattr(form, "GH_STANDIN", other)
    assert form.current_tag(base_toml) != before


@pytest.mark.parametrize(
    "key,value",
    [
        ("pi", "latest"),
        ("uv", "latest"),
        ("node", ""),
        ("pi_subagents", "^0.26.3"),
        ("pi", ">=1.0.0"),
        ("node", "24"),
    ],
)
def test_unpinned_versions_rejected(base_toml, key, value):
    lines = [
        f'{key} = "{value}"' if line.startswith(f"{key} =") else line
        for line in BASE.splitlines()
    ]
    base_toml.write_text("\n".join(lines))
    with pytest.raises(form.FormError, match=key):
        form.load_form(base_toml)


def test_missing_form_table_rejected(base_toml):
    base_toml.write_text("[upstream]\nmodels = []\n")
    with pytest.raises(form.FormError, match=r"\[form\]"):
        form.load_form(base_toml)


def test_bad_tools_rejected(base_toml):
    base_toml.write_text(BASE.replace('"curl"', '"curl; rm -rf /"'))
    with pytest.raises(form.FormError, match="tools"):
        form.load_form(base_toml)


def test_prebake_builds_and_writes_manifest(fake_engine, base_toml):
    tag = form.prebake(fake_engine, base_toml)

    assert tag == form.current_tag(base_toml)
    builds = [c for c in fake_engine.calls if c[0] == "build_form"]
    assert builds == [("build_form", paths.base_dir(), tag)]
    assert (paths.base_dir() / "Dockerfile").read_text() == dockerfile(base_toml)
    assert (paths.base_dir() / "gh").read_bytes() == form.GH_STANDIN.read_bytes()
    manifest = json.loads((paths.base_dir() / "base.json").read_text())
    assert manifest["tag"] == tag
    assert manifest["pi"] == "1.7.0"
    assert manifest["built_at"]


def test_failed_build_writes_no_manifest(fake_engine, base_toml):
    def boom(context, tag):
        raise EngineError("build failed")

    fake_engine.build_form = boom
    with pytest.raises(EngineError):
        form.prebake(fake_engine, base_toml)
    assert not (paths.base_dir() / "base.json").exists()


def test_fresh_after_prebake(fake_engine, base_toml):
    tag = form.prebake(fake_engine, base_toml)
    state = form.check(fake_engine, base_toml)
    assert state == form.FormState(tag, stale=False)


def test_stale_when_manifest_missing(fake_engine, base_toml):
    state = form.check(fake_engine, base_toml)
    assert state.stale and "manifest" in state.reason
    assert state.tag == form.current_tag(base_toml)


def test_stale_when_form_changed(fake_engine, base_toml):
    form.prebake(fake_engine, base_toml)
    base_toml.write_text(BASE.replace('pi = "1.7.0"', 'pi = "1.6.1"'))
    state = form.check(fake_engine, base_toml)
    assert state.stale and "changed" in state.reason


def test_stale_when_image_missing(fake_engine, base_toml):
    tag = form.prebake(fake_engine, base_toml)
    fake_engine.forms.discard(tag)
    state = form.check(fake_engine, base_toml)
    assert state.stale and "image store" in state.reason


def test_upstream_change_is_not_stale(fake_engine, base_toml):
    form.prebake(fake_engine, base_toml)
    base_toml.write_text(BASE.replace("qwen2.5-coder:7b", "other:1b"))
    assert not form.check(fake_engine, base_toml).stale


def test_corrupt_manifest_is_stale(fake_engine, base_toml):
    form.prebake(fake_engine, base_toml)
    (paths.base_dir() / "base.json").write_text("not json")
    assert form.check(fake_engine, base_toml).stale


def test_find_base_toml_prefers_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "base.toml").write_text("")
    assert form.find_base_toml() == tmp_path / "base.toml"


def test_find_base_toml_falls_back_to_source_tree(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert form.find_base_toml() == REPO_BASE_TOML
