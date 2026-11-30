import os
import subprocess
import sys
from pathlib import Path

import pytest

from stockfish_player import runtime


@pytest.mark.parametrize(("platform", "relative"), [
    ("darwin", "Library/Application Support/Google/Chrome/DevToolsActivePort"),
    ("linux", ".config/google-chrome/DevToolsActivePort"),
    ("win32", "AppData/Local/Google/Chrome/User Data/DevToolsActivePort"),
])
def test_default_chrome_port_file(monkeypatch, tmp_path, platform, relative):
    for variable in ("LOCALAPPDATA", "CHROME_CONFIG_HOME", "XDG_CONFIG_HOME"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setattr(runtime.sys, "platform", platform)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert runtime.chrome_port_file() == tmp_path / relative


def test_engine_resolution_order(monkeypatch, tmp_path):
    provided, project, installed = (tmp_path / name for name in ("custom", "project", "path"))
    provided.touch()
    project.touch()
    installed.touch()
    monkeypatch.setattr(runtime, "ENGINE", project)
    monkeypatch.setattr(runtime.shutil, "which", lambda _: str(installed))
    assert runtime.stockfish_path(provided) == str(provided)
    assert runtime.stockfish_path() == str(project)
    project.unlink()
    assert runtime.stockfish_path() == str(installed)


def test_session_lock_released_and_contends_across_processes(tmp_path):
    lock_path = tmp_path / "lock"
    child = """
import sys
from pathlib import Path
from stockfish_player.runtime import lock_session
with Path(sys.argv[1]).open("a") as file:
    try:
        lock_session(file)
    except BlockingIOError:
        raise SystemExit(17)
"""
    command = [sys.executable, "-c", child, str(lock_path)]
    with lock_path.open("a") as file:
        runtime.lock_session(file)
        assert subprocess.run(command, cwd=runtime.PROJECT).returncode == 17
    assert subprocess.run(command, cwd=runtime.PROJECT).returncode == 0


@pytest.mark.parametrize(("args", "expected"), [
    (["--help"], "usage:"),
    (["browser", "--help"], "usage:"),
    (["once", "--help"], "--lichess"),
    (["repeat", "--help"], "--games"),
    (["--repeat", "--help"], "--minutes"),
    (["continue", "--help"], "--seed-pgn"),
    (["perfect", "--help"], "--perfect"),
    (["local", "--help"], "--syzygy"),
    (["assist", "--help"], "--side"),
    (["demo", "--help"], "--pgn"),
    (["overlay", "--help"], "--elo-source"),
    (["extract", "--help"], "--out"),
])
def test_launcher_routes(args, expected):
    if os.name == "nt":
        launcher = ["cmd.exe", "/d", "/c", "play.cmd"]
    else:
        launcher = ["./play"]
    result = subprocess.run([*launcher, *args], cwd=runtime.PROJECT, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert expected in result.stdout


def test_existing_repeat_checkpoint_loads_without_rewrite(monkeypatch, tmp_path):
    from contextlib import ExitStack
    from stockfish_player import browser_play

    monkeypatch.setattr(browser_play, "CHESSCOM_REPEAT_STATE", tmp_path)
    checkpoint = tmp_path / "session.json"
    contents = (
        b'{"elo": 1680, "baseline": 1600, "games": 5, "seconds": 1.0, '
        b'"deadline": null, "results": ["1-0"], "game_id": "12345", '
        b'"between_games": false, "pending": false, "bot": false}'
    )
    checkpoint.write_bytes(contents)
    with ExitStack() as stack:
        session = browser_play.RepeatCheckpoint(stack, "chesscom")
        session.load()
        assert session.state["elo"] == 1680
        assert session.state["results"] == ["1-0"]
    assert checkpoint.read_bytes() == contents
