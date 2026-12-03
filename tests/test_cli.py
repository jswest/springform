import pytest

from springform import cli, github
from springform.engine import EngineError
from tests.test_state import add


@pytest.fixture(autouse=True)
def engine(fake_engine, monkeypatch):
    monkeypatch.setattr(cli, "make_engine", lambda: fake_engine)
    monkeypatch.setattr(github, "stop_relay", lambda i: None)
    monkeypatch.setattr(github, "relay_status", lambda i: None)
    return fake_engine


def test_exec_exit_code_through_main(engine):
    add(engine, up=True)
    engine.exec_codes[("sh", "-c", "exit 7")] = 7
    assert cli.main(["exec", "jswest-bartleby", "--", "sh", "-c", "exit 7"]) == 7


def test_exec_keeps_dashed_args(engine):
    add(engine, up=True)
    cli.main(["exec", "jswest-bartleby", "--", "ls", "-la"])
    assert engine.calls[-1][2] == ["ls", "-la"]


def test_ps(engine, capsys):
    add(engine, up=True)
    assert cli.main(["ps"]) == 0
    assert "jswest-bartleby" in capsys.readouterr().out


def test_down_rm_and_rm(engine):
    add(engine, "a")
    add(engine, "b", up=True)
    assert cli.main(["rm", "a"]) == 0
    assert cli.main(["down", "--rm", "b"]) == 0
    assert engine.containers == {}


def test_down_all(engine):
    add(engine, "a", up=True)
    assert cli.main(["down", "--all"]) == 0
    assert not engine.running


def test_shell_and_logs(engine, capsys):
    add(engine, up=True)
    engine.log_lines = ["hi\n"]
    assert cli.main(["shell", "jswest-bartleby"]) == 0
    assert cli.main(["logs", "-f", "jswest-bartleby"]) == 0
    assert capsys.readouterr().out == "hi\n"
    assert ("logs", "jswest-bartleby", True) in engine.calls


def test_unknown_id_is_one_line_error(capsys):
    assert cli.main(["down", "nope"]) == 1
    err = capsys.readouterr().err
    assert err == "springform: no such container: nope\n"


def test_engine_error_is_not_a_traceback(engine, capsys):
    def boom():
        raise EngineError("colima is down")

    engine.list_containers = boom
    assert cli.main(["ps"]) == 1
    assert capsys.readouterr().err == "springform: colima is down\n"


@pytest.mark.parametrize("argv", [["down"], ["rm"], ["down", "x", "--all"]])
def test_id_xor_all(argv):
    with pytest.raises(SystemExit) as e:
        cli.main(argv)
    assert e.value.code == 2


@pytest.mark.parametrize("verb", ["up", "prebake"])
def test_up_and_prebake_still_stubs(engine, capsys, verb):
    assert cli.main([verb, "x/y"] if verb == "up" else [verb]) == 0
    assert "not yet wired" in capsys.readouterr().out
    assert engine.calls == []
