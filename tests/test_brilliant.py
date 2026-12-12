from types import SimpleNamespace
from unittest.mock import MagicMock

import chess
import chess.engine
import pytest

from stockfish_player import brilliant, browser_play


def legal_trap():
    board = chess.Board()
    for san in "e4 e5 Nf3 d6 Bc4 Bg4 Nc3 g6".split():
        board.push_san(san)
    return board


def engine_line(board, evaluation, moves, depth=12):
    line = board.copy()
    pv = [line.push_san(move) for move in moves.split()]
    return {"score": chess.engine.PovScore(evaluation, board.turn), "pv": pv, "depth": depth}


@pytest.mark.parametrize("mirror", [False, True])
def test_prefers_sacrifice_with_a_verified_mating_acceptance(mirror):
    board = legal_trap()
    offer = board.parse_san("Nxe5")
    accepted = board.copy()
    accepted.push(offer)
    mate = chess.engine.Mate(3)
    initial = [engine_line(board, mate, "Nxe5"), engine_line(board, chess.engine.Cp(45), "d3")]
    response = engine_line(accepted, chess.engine.Mate(-2), "Bxd1 Bxf7+ Ke7 Nd5#")
    assert brilliant.has_tactical_payoff(accepted, response, board.turn)
    if mirror:
        board = board.mirror()
        for info in [*initial, response]:
            pov = info["score"]
            info["score"] = chess.engine.PovScore(pov.relative, not pov.turn)
            info["pv"] = [chess.Move(chess.square_mirror(move.from_square),
                                    chess.square_mirror(move.to_square)) for move in info["pv"]]
        offer = initial[0]["pv"][0]
    # A mate score is intentionally offered on both searches for the root.
    engine = MagicMock()
    engine.analyse.side_effect = [initial, [initial[0]], [response]]
    choice = brilliant.choose_brilliant(engine, board, 2)
    assert choice.move == offer
    assert choice.label == "Brilliant candidate"
    assert choice.piece == "queen"
    assert "#" in choice.acceptance


def test_rejects_an_offer_refuted_by_deeper_analysis():
    board = legal_trap()
    quiet = engine_line(board, chess.engine.Cp(60), "d3")
    offer = engine_line(board, chess.engine.Cp(50), "Nxe5")
    refuted = engine_line(board, chess.engine.Cp(-190), "Nxe5")
    engine = MagicMock()
    engine.analyse.side_effect = [[quiet, offer], [quiet, refuted]]
    assert brilliant.choose_brilliant(engine, board, 2) == brilliant.Choice(quiet["pv"][0])


def test_accepts_a_sound_sacrifice_over_the_top_engine_move():
    board = legal_trap()
    quiet = engine_line(board, chess.engine.Cp(65), "d3")
    offer = engine_line(board, chess.engine.Cp(45), "Nxe5")
    after = board.copy()
    after.push(offer["pv"][0])
    accepted = engine_line(after, chess.engine.Mate(-2), "Bxd1 Bxf7+ Ke7 Nd5#")
    engine = MagicMock()
    engine.analyse.side_effect = [[quiet, offer], [quiet, offer], [accepted]]

    choice = brilliant.choose_brilliant(engine, board, 2)
    assert choice.move == offer["pv"][0]
    assert choice.label == "Brilliant candidate"
    assert choice.cost == 0.20


def test_checks_material_after_recaptures():
    board = chess.Board("4k3/8/8/3r4/8/8/2P5/3RK3 w - - 0 1")
    after, offers = brilliant.offered_captures(board, board.parse_san("Rd3"))
    assert offers == [(chess.ROOK, after.parse_san("Rxd3"))]
    exchange = engine_line(after, chess.engine.Cp(0), "Rxd3 cxd3 Kd7 Kd2")
    assert not brilliant.sacrifice_line(after, exchange["pv"], chess.WHITE, 1)


def test_practical_gamble_requires_a_concrete_payoff_after_weaker_defenses():
    board = legal_trap()
    best = engine_line(board, chess.engine.Cp(40), "d3")
    gamble = engine_line(board, chess.engine.Cp(10), "Nxe5")
    after = board.copy()
    after.push(gamble["pv"][0])
    defenses = [
        engine_line(after, chess.engine.Cp(-10), "dxe5"),
        engine_line(after, chess.engine.Mate(-2), "Bxd1 Bxf7+ Ke7 Nd5#"),
        engine_line(after, chess.engine.Cp(-300), "Be6 Bxe6 fxe6 Nxg6"),
    ]
    engine = MagicMock()
    engine.analyse.side_effect = [
        [best, gamble], [best, gamble],
        [engine_line(after, chess.engine.Cp(100), "Bxd1")], defenses,
    ]
    monkeypatch_payoff = MagicMock(return_value=True)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(brilliant, "has_tactical_payoff", monkeypatch_payoff)
        assert brilliant.choose_brilliant(engine, board, 2) == brilliant.Choice(
            gamble["pv"][0], "practical gamble", 0.30
        )
    assert monkeypatch_payoff.call_count == 2


def test_falls_back_when_verification_is_incomplete_or_clock_is_low():
    board = chess.Board()
    best = engine_line(board, chess.engine.Cp(40), "e4")
    alternative = engine_line(board, chess.engine.Cp(10), "d4", depth=6)
    engine = MagicMock()
    engine.analyse.side_effect = [[best, alternative], [best, alternative]]
    assert brilliant.choose_brilliant(engine, board, 2).move == best["pv"][0]

    engine.reset_mock()
    engine.play.return_value.move = best["pv"][0]
    assert brilliant.choose_brilliant(engine, board, 0.1).move == best["pv"][0]
    engine.analyse.assert_not_called()


def test_single_legal_move_needs_no_engine_search():
    board = chess.Board("k7/1Q6/3K4/8/8/8/8/8 b - - 0 1")
    engine = MagicMock()
    assert brilliant.choose_brilliant(engine, board, 2).move == board.parse_san("Kxb7")
    assert engine.mock_calls == []


def test_keeps_a_forced_mate_ahead_of_a_flashy_offer():
    board = chess.Board("4kb1r/p2n1ppp/4q3/4p1B1/4P3/1Q6/PPP2PPP/2KR4 w k - 0 16")
    mate = engine_line(board, chess.engine.Mate(2), "Qb8+ Nxb8 Rd8#")
    slower = engine_line(board, chess.engine.Cp(350), "Qxe6+")
    engine = MagicMock()
    after = board.copy()
    after.push(mate["pv"][0])
    engine.analyse.side_effect = [
        [mate, slower], [mate],
        [engine_line(after, chess.engine.Mate(-1), "Nxb8 Rd8#")],
    ]
    assert brilliant.choose_brilliant(engine, board, 2) == brilliant.Choice(mate["pv"][0])


def test_brilliant_respects_browser_clock_and_turn_changes(monkeypatch):
    board = chess.Board()
    select = MagicMock(return_value=brilliant.Choice(board.parse_san("e4")))
    monkeypatch.setattr(browser_play, "choose_brilliant", select)
    active = MagicMock(side_effect=[True, False])
    move, _, _, _ = browser_play._choose_move(
        None, board, 2, None, lambda: (8, 20), active, brilliant=True,
    )
    assert move is None
    assert 0 < select.call_args.args[2] <= 0.4


def test_browser_selects_live_or_bot_tabs_and_supports_site_filtering():
    live = MagicMock(url="https://www.chess.com/game/live/123")
    bot = MagicMock(url="https://www.chess.com/play/computer")
    lichess = MagicMock(url="https://lichess.org/Qa7FJNk2")
    context = SimpleNamespace(pages=[live, bot, lichess])
    browser = SimpleNamespace(contexts=[context])
    live.locator.return_value.evaluate_all.return_value = "hidden"
    lichess.locator.return_value.evaluate_all.return_value = "hidden"
    bot.locator.return_value.evaluate_all.return_value = "focused"
    assert browser_play.select_brilliant_tab(browser) is bot
    bot.locator.return_value.evaluate_all.return_value = "hidden"
    live.locator.return_value.evaluate_all.return_value = "focused"
    assert browser_play.select_brilliant_tab(browser) is live
    assert browser_play.select_brilliant_tab(browser, site="lichess") is lichess
    live.locator.return_value.evaluate_all.return_value = "hidden"
    lichess.locator.return_value.evaluate_all.return_value = "visible"
    assert browser_play.select_brilliant_tab(browser) is lichess
    lichess.locator.return_value.evaluate_all.return_value = "hidden"
    with pytest.raises(RuntimeError, match="Several"):
        browser_play.select_brilliant_tab(browser)
    context.pages = [live]
    with pytest.raises(RuntimeError, match="Lichess game"):
        browser_play.select_brilliant_tab(browser, site="lichess")


def test_browser_checks_game_id_again_immediately_before_input(monkeypatch):
    page = MagicMock(url="https://www.chess.com/game/live/123")
    element = MagicMock()
    board = chess.Board()
    view = {"flipped": False, "bounds": [0, 0, 400, 400]}

    def navigate(*args, **kwargs):
        page.url = "https://www.chess.com/game/live/456"

    element.evaluate.side_effect = navigate
    monkeypatch.setattr(browser_play, "result_visible", lambda _: False)
    monkeypatch.setattr(browser_play, "active_game_marker", lambda _: True)
    monkeypatch.setattr(browser_play, "snapshot", lambda _: (board.piece_map(), view))
    with pytest.raises(browser_play.MovePreflightMismatch, match="selected Chess.com board"):
        browser_play.send_move(page, element, board, board.parse_san("e4"), view, "123")
    assert page.mouse.mock_calls == []


@pytest.mark.parametrize(("url", "runner_name"), [
    ("https://www.chess.com/game/live/123", "run_chesscom"),
    ("https://lichess.org/Qa7FJNk2", "run_lichess"),
])
def test_browser_command_dispatches_live_games_to_existing_runner(monkeypatch, url, runner_name):
    page = MagicMock(url=url)
    browser = SimpleNamespace(contexts=[SimpleNamespace(pages=[page])])
    playwright = MagicMock()
    playwright.__enter__.return_value.chromium.connect_over_cdp.return_value = browser
    engine_context = MagicMock()
    engine = engine_context.__enter__.return_value
    runner = MagicMock()
    monkeypatch.setattr(browser_play, "chrome_endpoint", lambda: "ws://localhost/test")
    monkeypatch.setattr(browser_play, "sync_playwright", lambda: playwright)
    monkeypatch.setattr(browser_play, "stockfish_path", lambda: "stockfish")
    monkeypatch.setattr(chess.engine.SimpleEngine, "popen_uci", lambda _: engine_context)
    monkeypatch.setattr(browser_play, runner_name, runner)
    assert browser_play.brilliant_browser_main(["--seconds", "1"]) == 0
    runner.assert_called_once_with(page, engine, 1, brilliant=True)
