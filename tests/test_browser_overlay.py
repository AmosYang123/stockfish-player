from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock

import chess
import chess.engine

from stockfish_player import browser_overlay as overlay


def test_active_page_finds_a_background_board_and_prefers_a_focused_board():
    unrelated = MagicMock(url="https://example.com/")
    home = MagicMock(url="https://www.chess.com/home")
    home.locator.return_value.evaluate_all.return_value = None
    lichess = MagicMock(url="https://lichess.org/analysis")
    lichess.locator.return_value.evaluate_all.return_value = "hidden"
    chesscom = MagicMock(url="https://www.chess.com/analysis")
    chesscom.locator.return_value.evaluate_all.return_value = "hidden"
    context = SimpleNamespace(pages=[unrelated, home, lichess])
    browser = SimpleNamespace(contexts=[context])

    assert overlay.active_page(browser) is lichess
    unrelated.locator.assert_not_called()
    context.pages.append(chesscom)
    assert overlay.active_page(browser) is None
    chesscom.locator.return_value.evaluate_all.return_value = "focused"
    assert overlay.active_page(browser) is chesscom


def test_replay_uses_selected_ply_when_piece_placement_repeats():
    moves = ["Nf3", "Nf6", "Ng1", "Ng8"]
    placement = chess.Board().board_fen()

    assert overlay.match_replay(moves, placement) is None
    assert overlay.match_replay(moves, placement, selected=0).ply() == 0
    assert overlay.match_replay(moves, placement, selected=4).ply() == 4


def test_replay_preserves_custom_start_and_turn():
    initial = "4k3/8/8/8/8/8/8/R3K3 b Q - 0 7"
    board = chess.Board(initial)
    board.push_san("Kf7")

    restored = overlay.match_replay(["Kf7"], board.board_fen(), initial, selected=1)
    assert restored.fen() == board.fen()
    assert overlay.board_from_fen(chess.STARTING_FEN, board.board_fen()) is None


def test_overlay_uses_full_strength_ranks_and_separate_elo_move(monkeypatch):
    board = chess.Board()
    best = chess.Move.from_uci("e2e4")
    second = chess.Move.from_uci("d2d4")
    engine = MagicMock()
    search = engine.analysis.return_value.__enter__.return_value
    search.would_block.return_value = False
    search.next.return_value = None
    search.multipv = [
        {"pv": [best], "score": chess.engine.PovScore(chess.engine.Cp(30), chess.WHITE)},
        {"pv": [second], "score": chess.engine.PovScore(chess.engine.Cp(20), chess.WHITE)},
    ]
    choose = MagicMock(return_value=(second, 0, None, ""))
    monkeypatch.setattr(overlay, "_choose_move", choose)

    result = overlay.analyze(engine, board, 0.1, 650, Event())

    assert [line["uci"] for line in result["lines"]] == ["e2e4", "d2d4"]
    assert result["target"] == {"uci": "d2d4", "san": "d4", "elo": 650}
    assert engine.analysis.call_args.kwargs["multipv"] == 3
    assert choose.call_args.kwargs["allow_low_strength"] is False
    assert choose.call_args.kwargs["pace"] is False


def test_overlay_discards_canceled_analysis():
    canceled = Event()
    canceled.set()
    engine = MagicMock()

    assert overlay.analyze(engine, chess.Board(), 0.1, 1600, canceled) is None
    engine.analysis.assert_not_called()


def test_overlay_uses_last_complete_depth_when_search_stops_mid_round():
    board = chess.Board()
    board.push_san("e4")
    engine = MagicMock()
    search = engine.analysis.return_value.__enter__.return_value
    search.would_block.return_value = False
    scores = [
        ("e7e5", 19, 1, 8), ("c7c5", 24, 2, 8), ("e7e6", 33, 3, 8),
        ("c7c5", 10, 1, 9),
    ]
    search.next.side_effect = [
        {"pv": [chess.Move.from_uci(uci)], "depth": depth, "multipv": rank,
         "score": chess.engine.PovScore(chess.engine.Cp(cp), chess.WHITE)}
        for uci, cp, rank, depth in scores
    ] + [None]

    result = overlay.analyze(engine, board, 0.1, None, Event())

    assert [line["uci"] for line in result["lines"]] == ["e7e5", "c7c5", "e7e6"]
    assert result["lines"][0]["score"] == "+0.19"


def test_mate_and_centipawns_are_formatted_from_whites_view():
    assert overlay.display_score(chess.engine.PovScore(chess.engine.Mate(2), chess.BLACK)) == "−M2"
    assert overlay.display_score(chess.engine.PovScore(chess.engine.Mate(0), chess.BLACK)) == "+M0"
    assert overlay.display_score(chess.engine.PovScore(chess.engine.Cp(-35), chess.BLACK)) == "+0.35"


def test_evaluation_bar_centers_equal_positions_and_fills_for_mate():
    assert overlay.evaluation_share(chess.engine.Cp(0)) == 50
    assert 50 < overlay.evaluation_share(chess.engine.Cp(200)) < 100
    assert 0 < overlay.evaluation_share(chess.engine.Cp(-200)) < 50
    assert overlay.evaluation_share(chess.engine.Mate(3)) == 100
    assert overlay.evaluation_share(chess.engine.Mate(-3)) == 0


def test_first_suggestion_is_published_before_complete_analysis():
    board = chess.Board()
    engine = MagicMock()
    search = engine.analysis.return_value.__enter__.return_value
    search.would_block.return_value = False
    reply = [chess.Move.from_uci(uci) for uci in ("e2e4", "e7e5", "g1f3")]
    search.next.side_effect = [
        {"pv": reply, "score": chess.engine.PovScore(chess.engine.Cp(25), chess.WHITE),
         "depth": 2, "multipv": 1}, None,
    ]
    published = []

    result = overlay.analyze(engine, board, 0.06, 1600, Event(), published.append, compact=True)

    assert published[0]["lines"][0]["uci"] == "e2e4"
    assert not published[0]["complete"]
    assert not published[0].get("settled")
    assert published[1]["settled"] and published[1]["score"] == "+0.25"
    assert result["complete"] and result["target"] is None
    assert engine.analysis.call_args.kwargs["multipv"] == 1
    engine.play.assert_not_called()


def test_takeover_survives_tab_switch_and_clears_owned_premove_on_stop(monkeypatch):
    page, engine = MagicMock(), MagicMock()
    page.url = "https://www.chess.com/play/computer"
    page.is_closed.return_value = False
    page.evaluate.side_effect = [False, False, True]
    active_page = MagicMock(return_value=page)
    monkeypatch.setattr(overlay, "active_page", active_page)
    clear = MagicMock()
    monkeypatch.setattr(overlay, "clear_overlay_premove", clear)
    original = chess.Board()
    move = chess.Move.from_uci("e7e5")

    def controller(tab, active_engine, seconds, **options):
        assert (tab, active_engine, seconds) == (page, engine, 1.0)
        assert options["premove"] is True
        assert options["human_elo_target"] == 908
        assert options["expected_player"] == chess.WHITE
        active_page.return_value = MagicMock()
        options["check_session"]()
        options["on_premove"](original, move)
        options["check_session"]()

    monkeypatch.setattr(overlay, "run_chesscom", controller)

    session = overlay.Takeover(page, "chesscom", chess.WHITE, 908)
    assert overlay.take_over(session, engine, Event()) == (
        "Manual control", False,
    )
    clear.assert_called_once_with(page, "chesscom", original, move)


def test_overlay_updates_position_and_analysis_on_pinned_takeover_tab(monkeypatch):
    browser, page, engine, worker = (MagicMock() for _ in range(4))
    page.url = "https://www.chess.com/play/computer"
    start, moved = chess.Board(), chess.Board()
    moved.push_san("e4")
    view = {"flipped": False}
    active_page = MagicMock(return_value=page)
    monkeypatch.setattr(overlay, "active_page", active_page)
    monkeypatch.setattr(overlay, "read_overlay_controls",
                        lambda _page, active: {} if active else {"action": "start"})
    monkeypatch.setattr(overlay, "active_game_marker", lambda _: True)
    monkeypatch.setattr(overlay, "read_position", MagicMock(side_effect=[
        (start, view, {}), (moved, view, {}), (moved, view, {}),
    ]))
    rendered = []

    def evaluate(script, payload=None):
        if ".render(" in script:
            rendered.append(payload)

    page.evaluate.side_effect = evaluate
    analysis = {"lines": [{"uci": "e7e5"}], "score": "0.1"}
    worker.submit.return_value.result.return_value = analysis
    args = SimpleNamespace(elo_source="off", elo=None, seconds=0.6)
    updates = overlay.overlay_updates(browser, engine, worker, args, Event())
    try:
        assert next(updates) is None
        assert next(updates) == overlay.Takeover(page, "chesscom", chess.WHITE, None)
        active_page.return_value = MagicMock()
        assert next(updates) is None
        assert next(updates) is None
        assert rendered[-1]["positionKey"] == [page.url, None, moved.fen()]
        assert rendered[-1]["result"] == analysis
        assert worker.submit.call_args.args[2] == moved
        assert active_page.call_count == 1
    finally:
        updates.close()


def test_eval_session_hands_off_control_and_keeps_rendering_the_bar(monkeypatch):
    browser, page, engine, worker = (MagicMock() for _ in range(4))
    page.url = "https://www.chess.com/play/computer"
    monkeypatch.setattr(overlay, "active_page", lambda _: page)
    monkeypatch.setattr(overlay, "read_overlay_controls", lambda *_: {})
    monkeypatch.setattr(overlay, "active_game_marker", lambda _: True)
    monkeypatch.setattr(overlay, "read_position", lambda *_: (
        chess.Board(), {"flipped": False}, {"localColor": "white"},
    ))
    args = SimpleNamespace(elo_source="off", elo=None, seconds=0.6, eval_only=True)
    commands = MagicMock(side_effect=[None, "start", None])
    updates = overlay.overlay_updates(browser, engine, worker, args, Event(),
                                      terminal_action=commands)
    try:
        assert next(updates) is None
        assert next(updates) is None
        assert next(updates) == overlay.Takeover(page, "chesscom", chess.WHITE, None)
        assert updates.send(("Manual control", False)) is None
        frames = [call.args[1] for call in page.evaluate.call_args_list
                  if ".render(" in call.args[0]]
        assert len(frames) == 2
        assert all(frame["evalOnly"] and not frame["canPlay"] for frame in frames)
    finally:
        updates.close()


def test_takeover_resyncs_and_applies_live_elo_changes(monkeypatch):
    page, engine = MagicMock(), MagicMock()
    page.url = "https://www.chess.com/game/live/12345"
    page.is_closed.return_value = False
    page.evaluate.return_value = None  # Overlay must be remounted after a reload.
    session = overlay.Takeover(page, "chesscom", chess.WHITE, None)
    runs = []

    def controller(tab, active_engine, seconds, **options):
        assert (tab, active_engine) == (page, engine)
        runs.append((seconds, options["human_elo_target"], options["premove"]))
        if len(runs) == 1:
            raise overlay.ChesscomSyncError("Board rerendered")
        if len(runs) == 2:
            session.elo = 1250
            options["check_session"]()
        return "1-0", chess.WHITE, 1250

    monkeypatch.setattr(overlay, "run_chesscom", controller)
    refresh = MagicMock()
    assert overlay.take_over(session, engine, Event(), refresh) == ("Takeover ended", False)
    assert runs == [(None, None, False), (None, None, False), (1.0, 1250, True)]
    assert refresh.call_count == 4


def test_position_replay_cache_respects_history_and_returns_independent_boards(monkeypatch):
    page = MagicMock(url="https://lichess.org/analysis")
    start = chess.Board()
    view = {"bounds": [0, 0, 560, 560]}
    monkeypatch.setattr(overlay, "lichess_snapshot", lambda _: (start.piece_map(), view))
    metadata = {"moves": [], "selected": 0, "generation": 1}
    page.evaluate.return_value = metadata
    replay = MagicMock(wraps=overlay.match_replay)
    monkeypatch.setattr(overlay, "match_replay", replay)
    overlay.cached_replay.cache_clear()
    try:
        first, _, _ = overlay.read_position(page, "lichess")
        first.push_san("e4")
        second, _, _ = overlay.read_position(page, "lichess")
        assert second.fen() == start.fen()
        assert replay.call_count == 1
        metadata.update(moves=["Nf3", "Nf6", "Ng1", "Ng8"], selected=4)
        third, _, _ = overlay.read_position(page, "lichess")
        assert third.ply() == 4
        assert replay.call_count == 2
    finally:
        overlay.cached_replay.cache_clear()


def test_opponent_prediction_favors_obvious_recapture_when_engine_scores_are_close():
    board = chess.Board()
    for san in ("e4", "d5", "exd5"):
        board.push_san(san)

    def line(moves, cp):
        return {"pv": [chess.Move.from_uci(move) for move in moves],
                "score": chess.engine.PovScore(chess.engine.Cp(cp), chess.BLACK)}

    capture = line(("d8d5", "b1c3"), 0)
    quiet = line(("g8f6", "g1f3"), 30)
    assert overlay.predict_opponent(board, [quiet, capture], 1100, 1) == {
        "move": "d8d5", "response": "b1c3", "confidence": "medium",
    }
    clearly_better = line(("g8f6", "g1f3"), 300)
    prediction = overlay.predict_opponent(board, [clearly_better, capture], 1100, 1)
    assert prediction["move"] == "g8f6"
    assert prediction["confidence"] == "high"
    assert overlay.predict_opponent(board, [capture], 1100, 1)["confidence"] == "low"
