from types import SimpleNamespace
from unittest.mock import MagicMock

import chess
import pytest

from stockfish_player import lichess_bot


def test_regular_account_cannot_start_bot_session(monkeypatch):
    monkeypatch.setenv("LICHESS_BOT_TOKEN", "test-token")
    api = MagicMock()
    api.read.return_value = {"id": "regularuser"}
    monkeypatch.setattr(lichess_bot, "BotAPI", lambda token: api)
    with pytest.raises(RuntimeError, match="labeled BOT"):
        lichess_bot.run(None, None, None, None, None)
    api.read.assert_called_once_with("/api/account")


def test_outgoing_challenge_uses_matching_game_id():
    api = MagicMock()
    api.read.return_value = {"id": "accepted", "status": "created"}
    api.events.return_value = iter([
        {"type": "gameStart", "game": {"gameId": "other"}},
        {"type": "gameStart", "game": {"gameId": "accepted"}},
    ])
    assert lichess_bot.next_game(api, "mybot", "opponent", (180, 2), lambda: True) == "accepted"
    api.read.assert_called_once_with("/api/challenge/opponent", {
        "clock.limit": 180, "clock.increment": 2, "rated": "false", "variant": "standard",
    })


def test_game_uses_server_clocks_and_does_not_submit_move_twice():
    api = MagicMock()
    state = {"moves": "", "wtime": 180000, "btime": 180000, "status": "started"}
    api.events.return_value = iter([
        {"type": "gameFull", "white": {"id": "mybot"}, "black": {"id": "opponent"},
         "rated": False, "variant": {"key": "standard"}, "initialFen": "startpos",
         "clock": {"initial": 180000, "increment": 2000}, "state": state},
        {"type": "gameState", **state},
        {"type": "gameState", "moves": "e2e4", "status": "resign", "winner": "white"},
    ])

    def choose(engine, board, seconds, human_cfg, clocks, active):
        assert human_cfg[0] == 1600
        assert human_cfg[1].increment_seconds == 2
        assert clocks() == (180, 180)
        return chess.Move.from_uci("e2e4"), 3, 180, ""

    assert lichess_bot.play_game(api, "game1", "mybot", None, 1600, choose) == "win"
    api.read.assert_called_once_with("/api/bot/game/game1/move/e2e4", {})


def test_session_stops_after_games_limit(monkeypatch):
    monkeypatch.setenv("LICHESS_BOT_TOKEN", "test-token")
    monkeypatch.setattr("builtins.input", lambda prompt: "")
    api = MagicMock()
    api.read.return_value = {"title": "BOT", "id": "mybot"}
    monkeypatch.setattr(lichess_bot, "BotAPI", lambda token: api)
    next_game = MagicMock(side_effect=["game1", "game2"])
    monkeypatch.setattr(lichess_bot, "next_game", next_game)
    monkeypatch.setattr(lichess_bot, "play_game", MagicMock(return_value="win"))
    args = SimpleNamespace(human=1600, minutes=None, games=2, opponent=None, clock=(180, 2))
    lichess_bot.run(args, MagicMock(), None, object(), lambda results, elo: elo)
    assert next_game.call_count == 2
