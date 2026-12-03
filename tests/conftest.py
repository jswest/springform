import pytest

from tests.fakes import FakeEngine


@pytest.fixture
def fake_engine() -> FakeEngine:
    return FakeEngine()


@pytest.fixture(autouse=True)
def springform_home(tmp_path, monkeypatch):
    """Never let a test see the real ~/.springform."""
    home = tmp_path / "springform-home"
    monkeypatch.setenv("SPRINGFORM_HOME", str(home))
    return home
