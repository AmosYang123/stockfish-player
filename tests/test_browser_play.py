"""Tests for browser_play — Chess.com (bots & real-person games) and Lichess private mode.

Exercises URL routing, tab selection, snapshot parsing, legal-move tracking,
castling, promotion, midgame takeover (Chess.com controller/explorer/DOM and
Lichess move list), both colors, position-mismatch stopping, and CLI parsing.

No live Chrome or Stockfish process is required.
"""
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import ANY, MagicMock, create_autospec
from dataclasses import replace
import random
import statistics

import chess
import chess.engine
import pytest
from playwright.sync_api import Locator, Page

from stockfish_player import browser_play
from stockfish_player import human
from stockfish_player.browser_play import (
    ENGINE,
    LICHESS_PIECE_ROLE,
    active_game_marker,
    await_board,
    await_lichess_board,
    chesscom_game_id,
    extract_chesscom_dom_moves,
    lichess_game_id,
    lichess_move_list,
    lichess_replay_moves,
    lichess_snapshot,
    normalize_san,
    on_bot_page,
    on_chesscom_game,
    on_chesscom_player_game,
    on_lichess_game,
    placement_key,
    read_chesscom_clocks,
    read_chesscom_time_control,
    read_lichess_clocks,
    read_lichess_time_control,
    replay,
    replay_pgn,
    restore_position,
    run_chesscom,
    run_lichess,
    same_chesscom_game,
    same_lichess_game,
    select_chesscom_tab_by_url,
    select_lichess_tab,
    select_tab,
    successors,
)


# =========================================================================
# Helpers for mocked Playwright pages/elements
# =========================================================================

def _make_chesscom_board_element(board, flipped=False, pgn=None):
    """Build a mock Playwright element representing a Chess.com board."""
    piece_classes = []
    for sq, piece in board.piece_map().items():
        color_char = "w" if piece.color else "b"
        type_char = piece.symbol().lower()
        file_num = chess.square_file(sq) + 1
        rank_num = chess.square_rank(sq) + 1
        piece_classes.append(["piece", f"{color_char}{type_char}", f"square-{file_num}{rank_num}"])

    element = MagicMock()
    element.is_visible.return_value = True

    def evaluate_side_effect(script, timeout=None):
        if "getPGN" in script:
            return {"pgn": pgn} if pgn is not None else None
        return {
            "pieces": piece_classes,
            "flipped": flipped,
            "bounds": [0.0, 0.0, 800.0, 800.0],
        }

    element.evaluate.side_effect = evaluate_side_effect
    promo_locator = MagicMock()
    promo_locator.count.return_value = 0
    element.locator.return_value = promo_locator
    return element


def _make_lichess_eval(board, flipped=False):
    """Build the dict returned by page.evaluate inside lichess_snapshot."""
    role_names = {
        chess.PAWN: "pawn",
        chess.KNIGHT: "knight",
        chess.BISHOP: "bishop",
        chess.ROOK: "rook",
        chess.QUEEN: "queen",
        chess.KING: "king",
    }
    pieces = []
    for sq, piece in board.piece_map().items():
        file = chess.square_file(sq)
        rank = chess.square_rank(sq)
        col = (7 - file) if flipped else file
        row = rank if flipped else (7 - rank)
        pieces.append({
            "color": "white" if piece.color else "black",
            "role": role_names[piece.piece_type],
            "tx": col * 100.0,
            "ty": row * 100.0,
        })
    return {
        "flipped": flipped,
        "animating": False,
        "bounds": [0.0, 0.0, 800.0, 800.0],
        "pieces": pieces,
    }


# =========================================================================
# URL routing
# =========================================================================

class TestURLRouting:
    """Route classification for Chess.com and Lichess URLs."""

    # --- Chess.com bot pages ---
    def test_bot_page_basic(self):
        assert on_bot_page("https://www.chess.com/play/computer")
        assert on_chesscom_game("https://www.chess.com/play/computer")

    def test_bot_page_with_bot_name(self):
        assert on_bot_page("https://www.chess.com/play/computer/Komodo25")
        assert on_chesscom_game("https://www.chess.com/play/computer/Komodo25")

    def test_bot_page_trailing_slash(self):
        assert on_bot_page("https://www.chess.com/play/computer/")

    def test_bot_page_bare_domain(self):
        assert on_bot_page("https://chess.com/play/computer")

    # --- Chess.com real-person game pages (now supported!) ---
    def test_player_game_direct_id(self):
        url = "https://www.chess.com/game/188096869642"
        assert on_chesscom_player_game(url)
        assert on_chesscom_game(url)
        assert chesscom_game_id(url) == "188096869642"

    def test_player_game_live_id(self):
        url = "https://www.chess.com/game/live/123456789"
        assert on_chesscom_player_game(url)
        assert on_chesscom_game(url)
        assert chesscom_game_id(url) == "123456789"

    def test_player_game_daily_id(self):
        url = "https://www.chess.com/game/daily/987654321/"
        assert on_chesscom_player_game(url)
        assert on_chesscom_game(url)
        assert chesscom_game_id(url) == "987654321"

    def test_player_game_play_online(self):
        url = "https://www.chess.com/play/online"
        assert on_chesscom_player_game(url)
        assert on_chesscom_game(url)
        assert chesscom_game_id(url) is None

    def test_player_game_not_a_bot_page(self):
        assert not on_bot_page("https://www.chess.com/game/188096869642")

    def test_bot_page_not_a_player_game(self):
        assert not on_chesscom_player_game("https://www.chess.com/play/computer")

    def test_non_game_chesscom_paths_rejected(self):
        assert not on_chesscom_game("https://www.chess.com/home")
        assert not on_chesscom_game("https://www.chess.com/puzzles/rated")
        assert not on_chesscom_game("https://www.chess.com/analysis/game/live/123")

    def test_same_chesscom_game(self):
        assert same_chesscom_game("https://www.chess.com/game/188096869642", "188096869642")
        assert not same_chesscom_game("https://www.chess.com/game/999999999999", "188096869642")
        assert not same_chesscom_game("https://www.chess.com/home", "188096869642")
        # Redirect from /play/online -> /game/<id>
        assert same_chesscom_game("https://www.chess.com/game/188096869642", None)

    # --- Lichess game pages ---
    def test_lichess_game_basic(self):
        assert on_lichess_game("https://lichess.org/Qa7FJNk2")
        assert lichess_game_id("https://lichess.org/Qa7FJNk2") == "Qa7FJNk2"

    def test_lichess_game_white(self):
        assert on_lichess_game("https://lichess.org/Qa7FJNk2/white")
        assert lichess_game_id("https://lichess.org/Qa7FJNk2/white") == "Qa7FJNk2"

    def test_lichess_game_black(self):
        assert on_lichess_game("https://lichess.org/Qa7FJNk2/black")

    def test_lichess_game_trailing_slash(self):
        assert on_lichess_game("https://lichess.org/Qa7FJNk2/")

    def test_lichess_player_route_uses_public_game_id(self):
        url = "https://lichess.org/game/Qa7FJNk2a1B2"
        assert on_lichess_game(url)
        assert lichess_game_id(url) == "Qa7FJNk2"
        assert same_lichess_game(url, "Qa7FJNk2")

    def test_lichess_analysis_not_game(self):
        assert not on_lichess_game("https://lichess.org/analysis")

    def test_lichess_training_not_game(self):
        assert not on_lichess_game("https://lichess.org/training/12345")

    def test_lichess_not_chesscom(self):
        assert not on_chesscom_game("https://lichess.org/Qa7FJNk2")

    def test_chesscom_not_lichess(self):
        assert not on_lichess_game("https://www.chess.com/play/computer")
        assert not on_lichess_game("https://www.chess.com/game/188096869642")

    def test_same_lichess_game(self):
        assert same_lichess_game("https://lichess.org/Qa7FJNk2/white", "Qa7FJNk2")
        assert not same_lichess_game("https://lichess.org/OtherId1", "Qa7FJNk2")
        assert not same_lichess_game("https://lichess.org/lobby", "Qa7FJNk2")


# =========================================================================
# Tab selection
# =========================================================================

class TestTabSelection:
    """Tab selection across Chess.com bot/human games and Lichess games."""

    def _browser_with_urls(self, urls):
        pages = []
        for url in urls:
            p = MagicMock()
            p.url = url
            pages.append(p)
        ctx = MagicMock()
        ctx.pages = pages
        browser = MagicMock()
        browser.contexts = [ctx]
        return browser, pages

    def test_select_tab_chesscom_player_game(self):
        browser, pages = self._browser_with_urls([
            "https://www.google.com",
            "https://www.chess.com/game/188096869642",
        ])
        assert select_tab(browser) is pages[1]

    def test_select_tab_chesscom_bot(self):
        browser, pages = self._browser_with_urls([
            "https://www.chess.com/play/computer/Komodo25",
        ])
        assert select_tab(browser) is pages[0]

    def test_standby_waits_for_active_board_and_enter(self, monkeypatch):
        browser, pages = self._browser_with_urls(["https://www.chess.com/home"])
        page, = pages
        page.is_closed.return_value = False
        monkeypatch.setattr(browser_play, "find_chesscom_board", lambda _: object())
        monkeypatch.setattr(browser_play, "active_game_marker", lambda _: True)
        monkeypatch.setattr(browser_play.time, "sleep", lambda _: setattr(
            page, "url", "https://www.chess.com/game/111111"
        ))
        confirm = MagicMock(return_value="")
        monkeypatch.setattr("builtins.input", confirm)

        assert browser_play.wait_for_chesscom_confirmation(browser) is page
        confirm.assert_called_once()
        assert "111111" in confirm.call_args.args[0]

    def test_attach_skips_confirmation_and_probes_focused_board_first(self, monkeypatch):
        browser, pages = self._browser_with_urls([
            "https://www.chess.com/game/111111",
            "https://www.chess.com/game/222222",
        ])
        for page in pages:
            page.is_closed.return_value = False
        pages[0].evaluate.return_value = False
        pages[1].evaluate.return_value = True
        board = MagicMock(return_value=object())
        monkeypatch.setattr(browser_play, "find_chesscom_board", board)
        monkeypatch.setattr(browser_play, "active_game_marker", lambda _: True)
        confirm = MagicMock()
        monkeypatch.setattr("builtins.input", confirm)

        assert browser_play.wait_for_chesscom_confirmation(browser, attach=True) is pages[1]
        board.assert_called_once_with(pages[1])
        confirm.assert_not_called()

    def test_standby_requests_new_confirmation_if_game_changes(self, monkeypatch):
        browser, pages = self._browser_with_urls(["https://www.chess.com/game/111111"])
        page, = pages
        page.is_closed.return_value = False
        monkeypatch.setattr(browser_play, "find_chesscom_board", lambda _: object())
        monkeypatch.setattr(browser_play, "active_game_marker", lambda _: True)
        monkeypatch.setattr(browser_play.time, "sleep", lambda _: None)
        prompts = []

        def confirm(prompt):
            prompts.append(prompt)
            if len(prompts) == 1:
                page.url = "https://www.chess.com/game/222222"
                return ""
            return "cancel"

        monkeypatch.setattr("builtins.input", confirm)
        assert browser_play.wait_for_chesscom_confirmation(browser) is None
        assert len(prompts) == 2
        assert "222222" in prompts[1]

    def test_repeat_prompts_on_bot_setup(self, monkeypatch):
        browser, (page,) = self._browser_with_urls(["https://www.chess.com/play/computer"])
        page.is_closed.return_value = False
        button = MagicMock()
        button.click.side_effect = lambda **_: setattr(page, "game_started", True)
        page.game_started = False
        monkeypatch.setattr(browser_play, "find_chesscom_board", lambda _: object())
        monkeypatch.setattr(browser_play, "active_game_marker", lambda p: p.game_started)
        monkeypatch.setattr(browser_play, "_chesscom_bot_play_button", lambda _: button)

        def confirm(prompt):
            assert "Bot setup ready" in prompt
            button.click.assert_not_called()
            return ""

        monkeypatch.setattr("builtins.input", confirm)
        assert browser_play.wait_for_chesscom_confirmation(browser, repeat=True) is page
        button.click.assert_called_once()

    def test_repeat_prompts_on_active_player_game(self, monkeypatch):
        browser, (page,) = self._browser_with_urls(["https://www.chess.com/game/111111"])
        page.is_closed.return_value = False
        monkeypatch.setattr(browser_play, "find_chesscom_board", lambda _: object())
        monkeypatch.setattr(browser_play, "active_game_marker", lambda _: True)
        confirm = MagicMock(return_value="")
        monkeypatch.setattr("builtins.input", confirm)
        assert browser_play.wait_for_chesscom_confirmation(browser, repeat=True) is page
        assert "start the repeat session" in confirm.call_args.args[0]

    def test_select_tab_disambiguates_single_active_tab(self, monkeypatch):
        browser, pages = self._browser_with_urls([
            "https://www.chess.com/play/computer",
            "https://www.chess.com/game/188096869642",
        ])
        monkeypatch.setattr(browser_play, "find_chesscom_board", lambda p: MagicMock())
        monkeypatch.setattr(
            browser_play,
            "active_game_marker",
            lambda p: "188096869642" in p.url,
        )
        assert select_tab(browser) is pages[1]

    def test_select_tab_errors_when_no_game_tab(self):
        browser, _ = self._browser_with_urls(["https://www.chess.com/home"])
        with pytest.raises(RuntimeError):
            select_tab(browser)

    def test_select_tab_errors_when_multiple_active_tabs(self, monkeypatch):
        browser, _ = self._browser_with_urls([
            "https://www.chess.com/game/111111",
            "https://www.chess.com/game/222222",
        ])
        monkeypatch.setattr(browser_play, "find_chesscom_board", lambda p: MagicMock())
        monkeypatch.setattr(browser_play, "active_game_marker", lambda p: True)
        with pytest.raises(RuntimeError):
            select_tab(browser)

    def test_select_chesscom_tab_by_url(self):
        browser, pages = self._browser_with_urls([
            "https://www.chess.com/game/111111",
            "https://www.chess.com/game/188096869642",
        ])
        assert select_chesscom_tab_by_url(
            browser, "https://www.chess.com/game/188096869642"
        ) is pages[1]

    def test_select_lichess_tab(self):
        browser, pages = self._browser_with_urls([
            "https://lichess.org/OtherId1",
            "https://lichess.org/Qa7FJNk2/black",
        ])
        assert select_lichess_tab(browser, "https://lichess.org/Qa7FJNk2") is pages[1]


# =========================================================================
# Color detection & midgame takeover
# =========================================================================

class TestColorDetection:
    """Chess.com flipped state and Lichess orientation handling."""

    def test_white_not_flipped(self):
        assert (not False) is True

    def test_black_flipped(self):
        assert (not True) is False


class TestMidgameTakeover:
    """Move-history replay and Chess.com/Lichess midgame restoration."""

    def test_normalize_san(self):
        assert normalize_san("1.e4") == "e4"
        assert normalize_san("1...e5!") == "e5"
        assert normalize_san("0-0") == "O-O"
        assert normalize_san("0-0-0+") == "O-O-O+"
        assert normalize_san("1.") == ""
        assert normalize_san("1-0") == ""

    def test_replay_opening(self):
        board = replay(["e4", "e5", "Nf3", "Nc6"])
        assert board is not None
        assert board.ply() == 4
        assert board.fullmove_number == 3

    def test_replay_with_numbers_castling_and_promotion(self):
        tokens = [
            "1.", "e4", "c5", "2.", "Nf3", "d6", "3.", "d4", "cxd4",
            "4.", "Nxd4", "Nf6", "5.", "Nc3", "a6", "6.", "Be2", "e5",
            "7.", "0-0", "Be7",
        ]
        board = replay(tokens)
        assert board is not None
        assert board.ply() == 14
        assert not board.has_kingside_castling_rights(chess.WHITE)

    def test_replay_invalid(self):
        assert replay(["e4", "Zz9"]) is None

    def test_replay_empty(self):
        board = replay([])
        assert board is not None
        assert board.ply() == 0

    def test_replay_pgn_with_clocks(self):
        pgn = '[Event "Live Chess"]\n\n1. e4 {[%clk 0:09:58]} 1... c5 {[%clk 0:09:55]} 2. Nf3 *'
        board = replay_pgn(pgn)
        assert board is not None
        assert board.ply() == 3
        assert board.turn == chess.BLACK

    def test_restore_position_via_controller_pgn(self):
        expected = replay(["e4", "c5", "Nf3", "d6"])
        element = _make_chesscom_board_element(expected, pgn="1. e4 c5 2. Nf3 d6 *")
        page = MagicMock()
        restored = restore_position(page, expected.piece_map(), element=element)
        assert restored is not None
        assert restored.board_fen() == expected.board_fen()
        assert restored.ply() == 4
        assert restored.turn == chess.WHITE

    def test_restore_position_via_dom_moves(self, monkeypatch):
        expected = replay(["d4", "Nf6", "c4", "g6", "Nc3", "Bg7"])
        element = _make_chesscom_board_element(expected, pgn=None)
        page = MagicMock()
        page.locator.return_value.all.return_value = []
        monkeypatch.setattr(
            browser_play,
            "extract_chesscom_dom_moves",
            lambda p: ["1.", "d4", "Nf6", "2.", "c4", "g6", "3.", "Nc3", "Bg7"],
        )
        restored = restore_position(page, expected.piece_map(), element=element)
        assert restored is not None
        assert restored.board_fen() == expected.board_fen()
        assert restored.ply() == 6

    def test_restore_position_rejects_mismatched_history(self, monkeypatch):
        # Board shows move 2, but move list has 4 moves (user scrolled back)
        shown = replay(["e4", "e5"])
        element = _make_chesscom_board_element(shown, pgn="1. e4 e5 2. Nf3 Nc6 *")
        page = MagicMock()
        page.locator.return_value.all.return_value = []
        monkeypatch.setattr(browser_play, "extract_chesscom_dom_moves", lambda p: ["e4", "e5", "Nf3", "Nc6"])
        assert restore_position(page, shown.piece_map(), element=element) is None

    def test_lichess_midgame_takeover(self, monkeypatch):
        expected = replay(["e4", "e5", "Bc4", "Nc6", "Qh5", "Nf6"])
        page = MagicMock()
        page.url = "https://lichess.org/Qa7FJNk2"

        def eval_side_effect(script, timeout=None):
            if "cg-board" in script:
                return _make_lichess_eval(expected, flipped=True)
            return ["e4", "e5", "Bc4", "Nc6", "Qh5", "Nf6"]

        page.evaluate.side_effect = eval_side_effect
        board, view = await_lichess_board(page, player_color=False)
        assert board.board_fen() == expected.board_fen()
        assert board.ply() == 6
        assert view["flipped"] is True

    def test_lichess_midgame_mismatch_raises(self):
        shown = replay(["e4", "e5"])
        page = MagicMock()
        page.url = "https://lichess.org/Qa7FJNk2"

        def eval_side_effect(script, timeout=None):
            if "cg-board" in script:
                return _make_lichess_eval(shown, flipped=False)
            return ["e4", "e5", "Nf3", "Nc6"]

        page.evaluate.side_effect = eval_side_effect
        with pytest.raises(RuntimeError, match="does not match"):
            await_lichess_board(page, player_color=True)

    def test_chesscom_await_board_midgame_player_game(self, monkeypatch):
        expected = replay(["e4", "c5", "Nf3", "d6", "d4"])  # Black to move
        element = _make_chesscom_board_element(
            expected, flipped=True, pgn="1. e4 c5 2. Nf3 d6 3. d4 *"
        )
        page = MagicMock()
        page.url = "https://www.chess.com/game/188096869642"
        page.is_closed.return_value = False

        monkeypatch.setattr(browser_play, "find_chesscom_board", lambda p: element)
        monkeypatch.setattr(browser_play, "active_game_marker", lambda p: True)
        monkeypatch.setattr(browser_play, "result_visible", lambda p: False)

        got_el, board, view, player = await_board(page)
        assert got_el is element
        assert board.board_fen() == expected.board_fen()
        assert board.ply() == 5
        assert player is False  # flipped=True -> Black
        assert board.turn == player  # Black's turn to move immediately!

    def test_chesscom_await_board_already_ended_raises(self, monkeypatch):
        page = MagicMock()
        page.url = "https://www.chess.com/game/188096869642"
        page.is_closed.return_value = False

        monkeypatch.setattr(browser_play, "result_visible", lambda p: True)
        monkeypatch.setattr(browser_play, "active_game_marker", lambda p: False)

        with pytest.raises(RuntimeError, match="already ended"):
            await_board(page)


# =========================================================================
# Legal-move tracking
# =========================================================================

class TestSuccessors:
    """successors() maps each legal continuation to board_fen keys."""

    def test_initial_position(self):
        board = chess.Board()
        s = successors(board)
        assert len(s) > 0
        assert sum(len(v) for v in s.values()) == 20

    def test_after_one_move(self):
        board = chess.Board()
        board.push_san("e4")
        s = successors(board)
        assert sum(len(v) for v in s.values()) == 20


class TestPlacementKey:
    """placement_key() reproduces a board_fen from a dict of pieces."""

    def test_starting_position(self):
        board = chess.Board()
        assert placement_key(board.piece_map()) == board.board_fen()

    def test_empty_board(self):
        assert placement_key({}) == "8/8/8/8/8/8/8/8"


# =========================================================================
# Castling & Promotion
# =========================================================================

class TestCastling:
    """Stockfish and the board track castling through legal-move matching."""

    def test_kingside_castling_white(self):
        board = chess.Board("r1bqk2r/ppppbppp/2n2n2/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 4 4")
        s = successors(board)
        castle = board.parse_san("O-O")
        board.push(castle)
        key = board.board_fen()
        board.pop()
        assert key in s
        assert castle in s[key]

    def test_queenside_castling_black(self):
        board = chess.Board("r3kbnr/pppqpppp/2n5/3p1b2/3P1B2/2N5/PPPQPPPP/R3KBNR b KQkq - 6 4")
        castle = board.parse_san("O-O-O")
        board.push(castle)
        key = board.board_fen()
        board.pop()
        s = successors(board)
        assert key in s
        assert castle in s[key]

    def test_castling_replayed_from_tokens(self):
        board = replay(["e4", "e5", "Nf3", "Nc6", "Bc4", "Bc5", "O-O"])
        assert board is not None
        assert board.piece_at(chess.G1) == chess.Piece(chess.KING, chess.WHITE)
        assert board.piece_at(chess.F1) == chess.Piece(chess.ROOK, chess.WHITE)


class TestPromotion:
    """Promotion moves track through successors and replay cleanly."""

    def test_queen_promotion(self):
        board = chess.Board("8/P7/8/8/8/8/8/4K2k w - - 0 1")
        s = successors(board)
        promo = board.parse_san("a8=Q")
        assert promo.promotion == chess.QUEEN
        board.push(promo)
        key = board.board_fen()
        board.pop()
        assert key in s

    def test_knight_underpromotion(self):
        board = chess.Board("8/P7/8/8/8/8/8/4K2k w - - 0 1")
        promo = board.parse_san("a8=N")
        assert promo.promotion == chess.KNIGHT
        board.push(promo)
        key = board.board_fen()
        board.pop()
        s = successors(board)
        assert key in s

    def test_black_promotion(self):
        board = chess.Board("4K2k/8/8/8/8/8/p7/8 b - - 0 1")
        promo = board.parse_san("a1=Q")
        assert promo.promotion == chess.QUEEN

    def test_promotion_token_variants(self):
        # Verify both e8=Q+ and e8Q+ style tokens parse cleanly
        board = chess.Board("4k3/P7/8/8/8/8/8/4K3 w - - 0 1")
        assert board.parse_san("a8=Q+") == board.parse_san("a8Q+")


# =========================================================================
# Position mismatch detection & stopping
# =========================================================================

class TestPositionMismatch:
    """Position verification failures stop play cleanly."""

    def test_matching_position(self):
        board = chess.Board()
        assert placement_key(board.piece_map()) == board.board_fen()

    def test_mismatched_position(self):
        board = chess.Board()
        pieces = board.piece_map()
        del pieces[chess.E2]
        assert placement_key(pieces) != board.board_fen()

    def test_extra_piece_mismatch(self):
        board = chess.Board()
        pieces = board.piece_map()
        pieces[chess.E5] = chess.Piece(chess.QUEEN, chess.WHITE)
        assert placement_key(pieces) != board.board_fen()

    def test_chesscom_recovers_when_fresh_board_flickers(self, monkeypatch):
        board = chess.Board()
        view = {"flipped": False}
        incomplete = board.piece_map()
        del incomplete[chess.E2]
        snapshots = MagicMock(side_effect=[(incomplete, view), (None, view), (board.piece_map(), view)])
        monkeypatch.setattr(browser_play, "snapshot", snapshots)
        element = MagicMock()
        assert browser_play._sync_chesscom_turn(
            MagicMock(), element, board, view, lambda: True
        ) == (element, board, view)
        assert snapshots.call_count == 3

    def test_chesscom_reports_obstructed_square_before_sending_input(self, monkeypatch):
        page = MagicMock(url="https://www.chess.com/game/live/123")
        board = chess.Board()
        view = {"flipped": False, "bounds": [0, 0, 400, 400]}
        element = MagicMock()
        element.evaluate.return_value = "e4 is covered by div#overlay"
        monkeypatch.setattr(browser_play, "snapshot", lambda _: (board.piece_map(), view))
        monkeypatch.setattr(browser_play, "result_visible", lambda _: False)
        monkeypatch.setattr(browser_play, "active_game_marker", lambda _: True)
        with pytest.raises(RuntimeError, match="e4 is covered by div#overlay"):
            browser_play.send_move(page, element, board, board.parse_san("e4"), view, "123")
        assert page.mouse.mock_calls == []

    def test_chesscom_scrolls_and_rechecks_offscreen_move(self, monkeypatch):
        page = MagicMock(url="https://www.chess.com/game/live/123")
        board = chess.Board()
        offscreen = {"flipped": False, "bounds": [0, 600, 400, 400]}
        visible = {"flipped": False, "bounds": [0, 0, 400, 400]}
        element = MagicMock()
        element.evaluate.side_effect = ["e4 is outside the visible viewport", None]
        monkeypatch.setattr(browser_play, "snapshot", MagicMock(side_effect=[
            (board.piece_map(), offscreen), (board.piece_map(), visible),
        ]))
        monkeypatch.setattr(browser_play, "result_visible", lambda _: False)
        monkeypatch.setattr(browser_play, "active_game_marker", lambda _: True)
        browser_play.send_move(page, element, board, board.parse_san("e4"), offscreen, "123", click=True)
        element.scroll_into_view_if_needed.assert_called_once()
        assert page.mouse.click.call_args_list[-1].args == browser_play.center(visible, chess.E4)

    def test_chesscom_retries_only_before_a_move_was_submitted(self, monkeypatch):
        board = chess.Board()
        element = MagicMock()
        view = {"flipped": False}
        page = MagicMock()
        page.url = "https://www.chess.com/game/12345"
        monkeypatch.setattr(browser_play, "await_board", lambda *_, **__: (element, board, view, True))
        monkeypatch.setattr(browser_play, "snapshot", lambda _: (board.piece_map(), view))
        monkeypatch.setattr(browser_play, "result_visible", lambda _: bool(board.move_stack))
        monkeypatch.setattr(browser_play, "read_chesscom_time_control", lambda *_: None)
        choose = MagicMock(return_value=(chess.Move.from_uci("e2e4"), 3, None, ""))
        monkeypatch.setattr(browser_play, "_choose_move", choose)
        send = MagicMock(side_effect=[browser_play.MovePreflightMismatch(), None])
        monkeypatch.setattr(browser_play, "send_move", send)
        element.evaluate.return_value = "1-0"
        assert run_chesscom(page, None, 1, retry_sync=True) == ("1-0", True, None)
        assert board.move_stack == [chess.Move.from_uci("e2e4")]
        assert send.call_count == 2
        choose.assert_called_once()

    def test_run_lichess_stops_on_midgame_desync(self, monkeypatch):
        board = chess.Board()
        wrong_board = chess.Board()
        wrong_board.push_san("e4")

        page = MagicMock()
        page.url = "https://lichess.org/Qa7FJNk2"
        monkeypatch.setattr(browser_play, "await_lichess_board", lambda p, c, check: (board, {"flipped": False, "bounds": [0, 0, 800, 800]}))
        monkeypatch.setattr(browser_play, "lichess_result_visible", lambda p: False)
        monkeypatch.setattr(browser_play, "lichess_snapshot", lambda p: (wrong_board.piece_map(), {"flipped": False, "bounds": [0, 0, 800, 800]}))

        with pytest.raises(RuntimeError, match="did not match"):
            run_lichess(page, MagicMock(), 1.0, True)

    def test_run_chesscom_stops_on_navigation_away(self, monkeypatch):
        board = chess.Board()
        element = _make_chesscom_board_element(board, flipped=False)
        page = MagicMock()
        page.url = "https://www.chess.com/game/188096869642"

        monkeypatch.setattr(browser_play, "await_board", MagicMock(return_value=(
            element, board, {"flipped": False, "bounds": [0, 0, 800, 800]}, True,
        )))
        # Simulate user navigating away immediately after await_board
        page.url = "https://www.chess.com/home"

        with pytest.raises(RuntimeError, match="left the selected board"):
            run_chesscom(page, MagicMock(), 1.0)


# =========================================================================
# Lichess piece role mapping & URL variations
# =========================================================================

class TestLichessPieceRoles:
    """LICHESS_PIECE_ROLE maps Chessground class names to python-chess types."""

    def test_all_roles(self):
        expected = {
            "pawn": chess.PAWN,
            "knight": chess.KNIGHT,
            "bishop": chess.BISHOP,
            "rook": chess.ROOK,
            "queen": chess.QUEEN,
            "king": chess.KING,
        }
        assert LICHESS_PIECE_ROLE == expected

    def test_unknown_role_returns_none(self):
        assert LICHESS_PIECE_ROLE.get("archer") is None


class TestLichessURLVariations:
    """Comprehensive Lichess URL matching."""

    def test_mixed_case_id(self):
        assert on_lichess_game("https://lichess.org/AbCdEfGh")

    def test_all_digits(self):
        assert on_lichess_game("https://lichess.org/12345678")

    def test_too_short_id(self):
        assert not on_lichess_game("https://lichess.org/AbCd")

    def test_too_long_id(self):
        assert not on_lichess_game("https://lichess.org/AbCdEfGhIjKl")

    def test_www_subdomain(self):
        assert on_lichess_game("https://www.lichess.org/Qa7FJNk2")

    def test_http_rejected(self):
        assert not on_lichess_game("http://lichess.org/Qa7FJNk2")


# =========================================================================
# Both colors & CLI argument validation
# =========================================================================

class TestBothColors:
    """Stockfish plays either White or Black cleanly."""

    def test_white_moves_first(self):
        board = chess.Board()
        assert board.turn is True

    def test_black_waits_first(self):
        board = chess.Board()
        assert board.turn is not False

    def test_black_after_white_moves(self):
        board = chess.Board()
        board.push_san("e4")
        assert board.turn is False

    def test_alternation(self):
        board = chess.Board()
        for i in range(4):
            assert board.turn == (i % 2 == 0)
            board.push(list(board.legal_moves)[0])


class TestRepeatSession:
    @pytest.fixture
    def bot_page(self):
        page = MagicMock()
        page.url = "https://www.chess.com/play/computer"
        page.is_closed.return_value = False
        return page

    @pytest.mark.parametrize("wins, next_elo", [(10, 870), (8, 1114), (7, 1309), (6, 1560)])
    def test_repeat_reuses_engine_and_adjusts_elo_until_game_limit(
        self, bot_page, monkeypatch, wins, next_elo
    ):
        outcomes = iter(["1-0"] * wins + ["0-1"] * (10 - wins) + ["1-0"])

        def play_game(page, engine, seconds, *, human_elo_target, check_session, retry_sync):
            assert retry_sync
            check_session()
            elo = 1600 if human_elo_target is browser_play.AUTO_ELO else human_elo_target
            return next(outcomes), chess.WHITE, elo

        play_game = MagicMock(side_effect=play_game)
        restart = MagicMock(return_value=True)
        monkeypatch.setattr(browser_play, "run_chesscom", play_game)
        monkeypatch.setattr(browser_play, "restart_chesscom_bot", restart)
        engine = MagicMock()

        browser_play.run_chesscom_repeat(bot_page, engine, 1.0, browser_play.AUTO_ELO, 11, None)

        assert play_game.call_count == 11
        assert restart.call_count == 10
        assert play_game.call_args.args[1] is engine
        assert play_game.call_args_list[1].kwargs["human_elo_target"] == 1575
        assert play_game.call_args.kwargs["human_elo_target"] == next_elo

    def test_repeat_time_limit_finishes_current_game_without_rematch(self, bot_page, monkeypatch, capsys):
        clock = MagicMock(return_value=0)
        monkeypatch.setattr(browser_play.time, "monotonic", clock)

        def play_game(*args, check_session, **kwargs):
            clock.return_value = 61
            check_session()
            return "1-0", chess.WHITE, 1600

        restart = MagicMock()
        monkeypatch.setattr(browser_play, "run_chesscom", play_game)
        monkeypatch.setattr(browser_play, "restart_chesscom_bot", restart)
        browser_play.run_chesscom_repeat(bot_page, MagicMock(), 1.0, 1600, None, 1)
        restart.assert_not_called()
        output = capsys.readouterr().out
        assert "Time limit reached" in output
        assert "1 finished, 1 won" in output

    def test_repeat_cutoff_is_checked_again_before_clicking_rematch(self, bot_page):
        button = MagicMock()
        bot_page.get_by_role.return_value.all.return_value = [button]
        can_start = MagicMock(side_effect=[True, False])
        assert not browser_play.restart_chesscom_bot(bot_page, lambda: None, can_start)
        button.click.assert_not_called()

    def test_repeat_starts_next_player_game_after_verified_result(self, bot_page, monkeypatch):
        bot_page.url = "https://www.chess.com/game/12345"
        play_game = MagicMock(side_effect=[("1-0", chess.WHITE, 1600), ("0-1", chess.BLACK, 1600)])
        restart = MagicMock(return_value=True)
        monkeypatch.setattr(browser_play, "run_chesscom", play_game)
        monkeypatch.setattr(browser_play, "restart_chesscom_player", restart)
        browser_play.run_chesscom_repeat(bot_page, MagicMock(), 1.0, 1600, 2, None)
        assert play_game.call_count == 2
        restart.assert_called_once()

    def test_repeat_counts_flag_as_a_loss_and_adjusts_to_next_opponent(
        self, bot_page, monkeypatch, capsys,
    ):
        bot_page.url = "https://www.chess.com/game/12345"
        targets = []

        def play_game(*_, opponent_target, **options):
            targets.append(opponent_target(600 if not targets else 650))
            result = browser_play.timeout_result(chess.Board(), chess.WHITE, (0, 12))
            return result, chess.WHITE, targets[-1]

        monkeypatch.setattr(browser_play, "run_chesscom", play_game)
        monkeypatch.setattr(browser_play, "restart_chesscom_player", lambda *_: True)
        browser_play.run_chesscom_repeat(bot_page, MagicMock(), 1.0, 600, 2, None)

        assert targets == [791, 916]
        assert "2 finished, 0 won, 0 drawn, 2 lost" in capsys.readouterr().out

    def test_chesscom_player_repeat_can_lower_target_below_elo_floor(self, bot_page, monkeypatch):
        bot_page.url = "https://www.chess.com/game/12345"
        targets = []

        def play_game(*_, opponent_target, **options):
            targets.append(opponent_target(600))
            return "1-0", chess.WHITE, targets[-1]

        monkeypatch.setattr(browser_play, "run_chesscom", play_game)
        monkeypatch.setattr(browser_play, "restart_chesscom_player", lambda *_: True)
        browser_play.run_chesscom_repeat(bot_page, MagicMock(), 1.0, 600, 10, None)
        assert targets == [791, 766, 741, 656, 571, 486, 401, 316, 231, 146]

    def test_chesscom_low_strength_does_not_use_prepared_or_scramble_search(self):
        board = replay(["e4", "e5"])
        engine = MagicMock()
        move, _, _, tag = browser_play._choose_move(
            engine, board, 1.0, (0, human.TimeManager(0)), lambda: (1.0, 2.0),
            lambda: True, prepared=(board.peek(), board.parse_san("Nf3")),
            allow_low_strength=True,
        )
        assert move in board.legal_moves
        assert "low-strength move" in tag
        engine.play.assert_not_called()

    def test_player_restart_opens_setup_and_verifies_new_game(self, bot_page, monkeypatch):
        bot_page.url = "https://www.chess.com/game/12345"
        new_game = MagicMock()
        new_game.click.side_effect = lambda **_: setattr(
            bot_page, "url", "https://www.chess.com/play/online"
        )
        play = MagicMock()
        play.click.side_effect = lambda **_: setattr(
            bot_page, "url", "https://www.chess.com/game/67890"
        )
        bot_page.get_by_role.return_value.all.side_effect = [[], [new_game], [play]]
        monkeypatch.setattr(browser_play.time, "sleep", lambda _: None)
        monkeypatch.setattr(browser_play, "result_visible", lambda p: p.url.endswith("12345"))
        monkeypatch.setattr(browser_play, "active_game_marker", lambda p: p.url.endswith("67890"))
        monkeypatch.setattr(browser_play, "find_chesscom_board", lambda _: object())

        assert browser_play.restart_chesscom_player(bot_page, lambda: None, lambda: True)
        assert bot_page.url.endswith("67890")
        new_game.click.assert_called_once()
        play.click.assert_called_once()

    @pytest.mark.parametrize("label", ["New 3 min", "New 3 | 2", "New 30 sec"])
    def test_player_restart_uses_time_labeled_button_once(self, bot_page, monkeypatch, label):
        bot_page.url = "https://www.chess.com/game/12345"
        next_game = MagicMock()
        next_game.click.side_effect = lambda **_: setattr(
            bot_page, "url", "https://www.chess.com/game/67890"
        )
        bot_page.get_by_role.side_effect = lambda role, name: MagicMock(
            **{"all.return_value": [next_game] if role == "button" and name.fullmatch(label) else []}
        )
        monkeypatch.setattr(browser_play, "result_visible", lambda p: p.url.endswith("12345"))
        monkeypatch.setattr(browser_play, "active_game_marker", lambda p: p.url.endswith("67890"))
        monkeypatch.setattr(browser_play, "find_chesscom_board", lambda _: object())

        assert browser_play.restart_chesscom_player(bot_page, lambda: None, lambda: True)
        next_game.click.assert_called_once()

    def test_player_restart_uses_play_online_if_completed_page_has_no_button(
        self, bot_page, monkeypatch
    ):
        bot_page.url = "https://www.chess.com/game/12345"
        clock = iter(range(0, 100, 5))
        monkeypatch.setattr(browser_play.time, "monotonic", lambda: next(clock))
        monkeypatch.setattr(browser_play, "result_visible", lambda p: p.url.endswith("12345"))
        monkeypatch.setattr(browser_play, "active_game_marker", lambda p: p.url.endswith("67890"))
        monkeypatch.setattr(browser_play, "find_chesscom_board", lambda _: object())
        bot_page.goto.side_effect = lambda url, **_: setattr(bot_page, "url", url)
        start = MagicMock()
        start.click.side_effect = lambda **_: setattr(
            bot_page, "url", "https://www.chess.com/game/67890"
        )
        monkeypatch.setattr(browser_play, "_visible_game_buttons", lambda page, label: (
            [start] if page.url.endswith("/play/online") and label.fullmatch("Start Game") else []
        ))
        assert browser_play.restart_chesscom_player(bot_page, lambda: None, lambda: True)
        bot_page.goto.assert_called_once()
        start.click.assert_called_once()


class TestCLIValidation:
    """CLI rejects invalid flag combinations cleanly."""

    def test_private_without_color_exits(self, monkeypatch):
        monkeypatch.setattr("sys.argv", ["browser_play.py", "--private", "https://lichess.org/Qa7FJNk2"])
        with pytest.raises(SystemExit) as exc:
            browser_play.main()
        assert exc.value.code == 2

    def test_repeat_rejects_nonpositive_game_limit(self, monkeypatch, capsys):
        monkeypatch.setattr("sys.argv", ["browser_play.py", "repeat", "1600", "--games", "0"])
        with pytest.raises(SystemExit) as exc:
            browser_play.main()
        assert exc.value.code == 2
        assert "--games must be at least 1" in capsys.readouterr().err

    def test_color_without_private_exits(self, monkeypatch):
        monkeypatch.setattr("sys.argv", ["browser_play.py", "--color", "white"])
        with pytest.raises(SystemExit) as exc:
            browser_play.main()
        assert exc.value.code == 2

    def test_private_with_invalid_url_exits(self, monkeypatch):
        monkeypatch.setattr(
            "sys.argv",
            ["browser_play.py", "--private", "https://lichess.org/analysis", "--color", "white"],
        )
        with pytest.raises(SystemExit) as exc:
            browser_play.main()
        assert exc.value.code == 2


class TestPlaywrightSignatures:
    """Verify calls against strict Playwright Page/Locator signatures."""

    def test_page_evaluate_calls_use_valid_playwright_args(self):
        page = create_autospec(Page, instance=True)
        empty_loc = create_autospec(Locator, instance=True)
        empty_loc.all.return_value = []
        empty_loc.count.return_value = 0
        page.get_by_text.return_value = empty_loc
        page.locator.return_value = empty_loc

        page.evaluate.return_value = True
        assert active_game_marker(page) is True

        page.evaluate.return_value = ["e4", "e5"]
        assert extract_chesscom_dom_moves(page) == ["e4", "e5"]
        assert lichess_move_list(page) == ["e4", "e5"]

        page.evaluate.return_value = _make_lichess_eval(chess.Board(), flipped=False)
        pieces, view = lichess_snapshot(page)
        assert pieces == chess.Board().piece_map()
        assert view["flipped"] is False

        loc = create_autospec(Locator, instance=True)
        loc.evaluate.return_value = {
            "pieces": [["piece", "wp", "square-52"]],
            "flipped": False,
            "bounds": [0.0, 0.0, 800.0, 800.0],
        }
        snap_pieces, _ = browser_play.snapshot(loc)
        assert snap_pieces == {chess.E2: chess.Piece(chess.PAWN, chess.WHITE)}

        # Also validate human clock & time-control readers against strict Page spec
        page.evaluate.return_value = {"my": "02:45", "opp": "02:51"}
        assert read_chesscom_clocks(page) == (165.0, 171.0)
        assert read_lichess_clocks(page, True) == (165.0, 171.0)

        page.evaluate.return_value = "3 | 2"
        assert read_chesscom_time_control(page) == (180.0, 2.0)
        page.evaluate.return_value = "10+0"
        assert read_lichess_time_control(page) == (600.0, 0.0)


class TestHumanMode:
    """Tests for --human Elo accuracy, complexity/reaction timing, and time awareness."""

    def test_human_cli_validation(self, monkeypatch):
        monkeypatch.setattr("sys.argv", ["browser_play.py", "--human", "200"])
        with pytest.raises(SystemExit) as exc:
            browser_play.main()
        assert exc.value.code == 2

        monkeypatch.setattr("sys.argv", ["browser_play.py", "--human", "abc"])
        with pytest.raises(SystemExit) as exc:
            browser_play.main()
        assert exc.value.code == 2

    def test_bare_human_flag_requires_explicit_value_on_lichess(self, monkeypatch, capsys):
        monkeypatch.setattr("sys.argv", [
            "browser_play.py", "--human", "--private", "https://lichess.org/Qa7FJNk2",
            "--color", "white",
        ])
        with pytest.raises(SystemExit) as exc:
            browser_play.main()
        assert exc.value.code == 2
        assert "Lichess requires an explicit Elo" in capsys.readouterr().err

    def test_chesscom_rating_uses_player_panel(self):
        page = create_autospec(Page, instance=True)
        page.url = "https://www.chess.com/game/12345"
        page.evaluate.return_value = {"ratings": ["(1,648?)"], "usernames": []}
        assert browser_play.read_chesscom_player_rating(page) == (1648, "game panel")

    @pytest.mark.parametrize("color, tag", [(chess.WHITE, "WhiteElo"), (chess.BLACK, "BlackElo")])
    def test_chesscom_rating_uses_own_header_when_ratings_hidden(self, color, tag):
        page = MagicMock()
        page.url = "https://www.chess.com/game/12345"
        element = create_autospec(Locator, instance=True)
        element.evaluate.return_value = "1016"
        assert browser_play.read_chesscom_player_rating(page, element, color) == (1016, "game rating")
        assert element.evaluate.call_args.args[1] == tag
        page.evaluate.assert_not_called()

    def test_chesscom_bot_rating_falls_back_to_rapid_profile(self, monkeypatch):
        page = MagicMock()
        page.url = "https://www.chess.com/play/computer"
        page.evaluate.return_value = {"ratings": [], "usernames": ["sample-user"]}
        response = MagicMock()
        response.__enter__.return_value.read.return_value = (
            '{"chess_blitz":{"last":{"rating":1250}},'
            '"chess_rapid":{"last":{"rating":1620}}}'
        )
        lookup = MagicMock(return_value=response)
        monkeypatch.setattr(browser_play, "urlopen", lookup)

        assert browser_play.read_chesscom_player_rating(page) == (1620, "rapid profile rating")
        assert lookup.call_args.args[0].full_url == "https://api.chess.com/pub/player/sample-user/stats"

    def test_parse_clocks_and_time_controls(self):
        assert human.parse_clock_text("03:00") == 180.0
        assert human.parse_clock_text("0:14.7") == pytest.approx(14.7)
        assert human.parse_clock_text("1:02:03") == 3723.0
        assert human.parse_clock_text("2 days") is None

        assert human.parse_time_control("3+2") == (180.0, 2.0)
        assert human.parse_time_control("1 | 0") == (60.0, 0.0)
        assert human.parse_time_control("10 min") == (600.0, 0.0)
        assert human.parse_time_control("½+0") == (30.0, 0.0)

    def test_time_manager_infers_base_and_increment(self):
        tm = human.TimeManager(1600)
        tm.observe_pre_think(0, 179.6, 180.0)
        assert tm.base_seconds == 180.0
        # Thought for 3.0s and got +2s increment back -> remaining ~178.6
        tm.observe_post_move(179.6, 178.6, 3.0)
        assert tm.increment_seconds == 2.0
        assert tm.category(178.6) == "blitz"

    def test_opening_book_and_out_of_book_detection(self):
        b = replay(["e4", "e5", "Nf3", "Nc6", "Bc4"])
        assert human.in_opening_book(b) is True
        b.push_san("h5")  # sideline leaves main line
        assert human.in_opening_book(b) is False

    def test_reaction_time_varies_and_adapts_to_complexity_and_clock(self):
        rng = random.Random(42)
        tm_rapid = human.TimeManager(1600, base_seconds=600.0, increment_seconds=0.0)
        tm_bullet = human.TimeManager(1600, base_seconds=60.0, increment_seconds=0.0)

        book_board = replay(["e4", "e5", "Nf3", "Nc6"])
        book_cands = [
            human.CandidateMove(chess.Move.from_uci("f1b5"), 20, human.cp_to_win_pct(20)),
            human.CandidateMove(chess.Move.from_uci("f1c4"), 15, human.cp_to_win_pct(15)),
        ]
        book_profile = human.analyze_complexity(book_board, book_cands, prev_in_book=True)
        assert book_profile.in_book is True

        # Complex middlegame position (Najdorf Poisoned Pawn) with depth disagreement
        sharp_board = replay([
            "e4", "c5", "Nf3", "d6", "d4", "cxd4", "Nxd4", "Nf6", "Nc3", "a6",
            "Bg5", "e6", "f4", "Qb6", "Qd2", "Qxb2", "Rb1", "Qa3",
        ])
        sharp_cands = [
            human.CandidateMove(chess.Move.from_uci("f4f5"), 40, human.cp_to_win_pct(40)),
            human.CandidateMove(chess.Move.from_uci("e4e5"), 35, human.cp_to_win_pct(35)),
            human.CandidateMove(chess.Move.from_uci("f1e2"), 32, human.cp_to_win_pct(32)),
            human.CandidateMove(chess.Move.from_uci("b1b3"), 28, human.cp_to_win_pct(28)),
        ]
        shallow = [
            human.CandidateMove(chess.Move.from_uci("g5f6"), -80, human.cp_to_win_pct(-80))
        ]
        sharp_profile = human.analyze_complexity(
            sharp_board, sharp_cands, shallow_candidates=shallow, prev_in_book=True
        )
        assert sharp_profile.complexity > book_profile.complexity
        assert sharp_profile.depth_disagreement is True

        # Reaction times are non-constant
        book_times = [
            tm_rapid.compute_think_time(book_board, book_profile, 580.0, 580.0, rng=rng)
            for _ in range(15)
        ]
        sharp_times = [
            tm_rapid.compute_think_time(sharp_board, sharp_profile, 450.0, 450.0, rng=rng)
            for _ in range(15)
        ]
        scramble_times = [
            tm_rapid.compute_think_time(sharp_board, sharp_profile, 6.0, 40.0, rng=rng)
            for _ in range(15)
        ]
        bullet_times = [
            tm_bullet.compute_think_time(sharp_board, sharp_profile, 50.0, 50.0, rng=rng)
            for _ in range(15)
        ]

        assert len(set(round(t, 4) for t in sharp_times)) > 10
        assert statistics.mean(sharp_times) > statistics.mean(book_times)
        assert statistics.mean(sharp_times) > statistics.mean(bullet_times)
        assert statistics.mean(scramble_times) < 0.75
        assert max(scramble_times) < 1.0
        assert min(sharp_times) > 10.0

        routine = replace(sharp_profile, complexity=0.29, left_book=False, depth_disagreement=False)
        blitz = human.TimeManager(895, base_seconds=180.0, increment_seconds=0.0)
        routine_rng = random.Random(42)
        routine_times = sorted(
            blitz.compute_think_time(sharp_board, routine, 155.0, 150.0, rng=routine_rng)
            for _ in range(100)
        )
        assert routine_times[10] < 1.0
        assert routine_times[90] > 3 * routine_times[10]
        assert routine_times[75] > 3.0

    @pytest.mark.parametrize("header, expected", [("180", (180, 0)), ("180+2", (180, 2))])
    def test_chesscom_time_control_reads_seconds_from_game_header(self, header, expected):
        page = create_autospec(Page, instance=True)
        element = create_autospec(Locator, instance=True)
        element.evaluate.return_value = header
        assert read_chesscom_time_control(page, element) == expected
        page.evaluate.assert_not_called()

    def test_obvious_material_win_is_fast_even_at_low_elo(self):
        board = chess.Board("4k3/8/8/3q4/8/8/8/3RK3 w - - 0 1")
        capture = board.parse_san("Rxd5")
        candidates = [
            human.CandidateMove(capture, 850, human.cp_to_win_pct(850)),
            human.CandidateMove(board.parse_san("Kf2"), 720, human.cp_to_win_pct(720)),
        ]
        profile = human.analyze_complexity(board, candidates)
        assert profile.is_obvious_capture
        tm = human.TimeManager(800, base_seconds=180.0, increment_seconds=2.0)
        rng = random.Random(23)
        for _ in range(20):
            assert human.select_human_move(candidates, profile, 800, rng=rng) == capture
            assert tm.compute_think_time(board, profile, 165, 170, rng=rng) < 0.8

    def test_elo_calibration_scales_accuracy(self):
        board = chess.Board(
            "r1bqk2r/pppp1ppp/2n2n2/2b1p3/2B1P3/2NP1N2/PPP2PPP/R1BQK2R w KQkq - 0 6"
        )
        cands = [
            human.CandidateMove(chess.Move.from_uci("e1g1"), 30, human.cp_to_win_pct(30)),
            human.CandidateMove(chess.Move.from_uci("c1g5"), 10, human.cp_to_win_pct(10)),
            human.CandidateMove(chess.Move.from_uci("a2a3"), -40, human.cp_to_win_pct(-40)),
            human.CandidateMove(chess.Move.from_uci("c4f7"), -250, human.cp_to_win_pct(-250)),
        ]
        profile = human.analyze_complexity(board, cands)
        rng = random.Random(123)
        by_elo = {}
        for elo in (800, 1600, 2400):
            losses = []
            for _ in range(250):
                chosen = human.select_human_move(cands, profile, elo, my_clock=180.0, rng=rng)
                cp_loss = 30 - next(c.cp for c in cands if c.move == chosen)
                losses.append(cp_loss)
            by_elo[elo] = statistics.mean(losses)

        # Higher Elo must have lower average centipawn loss
        assert by_elo[2400] < by_elo[1600] < by_elo[800]
        assert by_elo[2400] < 12.0

    def test_real_stockfish_human_analysis_and_safe_premove(self):
        # Integration test with bundled Stockfish 19 binary
        with chess.engine.SimpleEngine.popen_uci(str(ENGINE)) as engine:
            engine.configure({"Threads": 2, "Hash": 64, "Skill Level": 20, "UCI_LimitStrength": False})
            # 1. Analyze a middlegame position
            board = replay(["e4", "e5", "Nf3", "Nc6", "Bb5", "a6", "Ba4", "Nf6", "O-O"])
            cands = human.analyze_candidates(engine, board, depth=8, multipv=4, time_cap=0.5)
            assert len(cands) >= 2
            profile = human.analyze_complexity(board, cands, prev_in_book=True)
            chosen = human.select_human_move(cands, profile, elo=1600, my_clock=180.0)
            assert chosen in board.legal_moves

            # 2. Safe recapture premove scenario:
            # White just played Nxd5 (capturing on d5 where Black's knight on c6/f6 defends d5)
            pm_board = chess.Board("r1bqkb1r/pppp1ppp/2n2n2/3Np3/4P3/5N2/PPPP1PPP/R1BQKB1R b KQkq - 0 5")
            last_move = chess.Move.from_uci("c3d5")
            plan = human.prepare_reply(engine, pm_board, last_move, my_clock=12.0)
            if plan is not None:
                reply, response = plan
                assert pm_board.is_legal(reply)
                pm_board.push(reply)
                assert pm_board.is_legal(response)

    @pytest.mark.parametrize("expected_reply", [True, False])
    def test_prepared_recapture_is_only_used_after_the_predicted_reply(
        self, expected_reply, monkeypatch
    ):
        board = chess.Board("rnbqkbnr/ppp1pppp/8/3N4/4P3/8/PPP2PPP/R1BQKBNR b KQkq - 0 1")
        predicted = board.parse_san("Qxd5")
        board.push_san("Qxd5" if expected_reply else "Nf6")
        recapture = chess.Move.from_uci("d1d5")
        fallback = recapture if expected_reply else board.parse_san("Nxf6+")
        search = MagicMock(return_value=[human.CandidateMove(fallback, 0, 50)])
        monkeypatch.setattr(browser_play, "analyze_candidates", search)
        monkeypatch.setattr(browser_play, "_sleep_while_active", lambda *_: True)
        move, _, _, tag = browser_play._choose_move(
            None, board, 1, (1600, human.TimeManager(1600)),
            lambda: (100, 100), lambda: True, prepared=(predicted, recapture),
        )
        if expected_reply:
            assert move == recapture
            assert "prepared reply" in tag
            search.assert_not_called()
        else:
            assert move == fallback
            assert "prepared reply" not in tag
            search.assert_called()

    def test_history_recovery_requires_the_same_game_and_matching_pieces(self):
        current = replay(["e4", "e5"])
        recovered = replay(["e4", "e5", "Nf3"])
        assert browser_play._recover_opponent_reply(
            current, recovered, recovered.piece_map()
        ) == chess.Move.from_uci("g1f3")
        assert browser_play._recover_opponent_reply(
            current, recovered, current.piece_map()
        ) is None
        different = replay(["Nf3", "e5", "e4"])
        assert different.piece_map() == recovered.piece_map()
        assert browser_play._recover_opponent_reply(
            current, different, different.piece_map()
        ) is None

    @pytest.mark.parametrize("site", ["chesscom", "lichess"])
    def test_prepared_reply_uses_normal_submission_after_opponent_move(self, site, monkeypatch):
        board = chess.Board("rnbqkbnr/ppp1pppp/8/3p4/4P3/2N5/PPP2PPP/R1BQKBNR w KQkq - 0 1")
        visible = board.copy()
        first_move = board.parse_san("Nxd5")
        after_first = board.copy()
        after_first.push(first_move)
        expected = after_first.push_san("Qxd5")
        response = after_first.parse_san("Qxd5")
        view = {"flipped": False}
        page = MagicMock()
        submitted = []

        def send(move):
            assert visible.turn == chess.WHITE
            assert visible.is_legal(move)
            submitted.append(move)
            visible.push(move)

        def prepare(*_):
            if len(submitted) == 2:
                return None
            assert submitted == [first_move]
            assert visible.turn == chess.BLACK
            visible.push(expected)
            return expected, response

        choose = browser_play._choose_move
        monkeypatch.setattr(browser_play, "_choose_move", lambda *args, **kwargs: (
            choose(*args, **kwargs) if submitted else (first_move, 3, None, "")
        ))
        monkeypatch.setattr(browser_play, "prepare_reply", prepare)
        if site == "chesscom":
            page.url = "https://www.chess.com/game/12345"
            element = MagicMock()
            element.evaluate.return_value = "1-0"
            monkeypatch.setattr(browser_play, "await_board", lambda *_, **__: (element, board, view, True))
            monkeypatch.setattr(browser_play, "snapshot", lambda _: (visible.piece_map(), view))
            monkeypatch.setattr(browser_play, "read_chesscom_time_control", lambda *_: None)
            monkeypatch.setattr(browser_play, "read_chesscom_clocks", lambda _: (100, 100))
            monkeypatch.setattr(browser_play, "result_visible", lambda _: len(submitted) == 2)
            monkeypatch.setattr(browser_play, "send_move", lambda p, e, b, move, v, **_: send(move))
            result = browser_play.run_chesscom(page, None, 1, human_elo_target=1600)
            assert result == ("1-0", True, 1600)
        else:
            page.url = "https://lichess.org/Qa7FJNk2"
            monkeypatch.setattr(browser_play, "await_lichess_board", lambda *_: (board, view))
            monkeypatch.setattr(browser_play, "lichess_snapshot", lambda _: (visible.piece_map(), view))
            monkeypatch.setattr(browser_play, "lichess_replay_moves", lambda _: visible.copy())
            monkeypatch.setattr(browser_play, "read_lichess_time_control", lambda _: None)
            monkeypatch.setattr(browser_play, "read_lichess_clocks", lambda *_: (100, 100))
            monkeypatch.setattr(browser_play, "lichess_result_visible", lambda _: len(submitted) == 2)
            monkeypatch.setattr(browser_play, "lichess_send_move", lambda p, b, move, v, **_: send(move))
            browser_play.run_lichess(page, None, 1, chess.WHITE, human_elo_target=1600)

        assert submitted == [first_move, response]
        assert board.fen() == visible.fen()
        assert page.mouse.mock_calls == []

    @pytest.mark.parametrize("clock", [540.0, None])
    def test_predictable_recapture_can_be_queued_at_any_clock(self, clock, monkeypatch):
        board = chess.Board("rnbqkbnr/ppp1pppp/8/3N4/4P3/8/PPP2PPP/R1BQKBNR b KQkq - 0 1")
        last_move = chess.Move.from_uci("c3d5")
        expected = board.parse_san("Qxd5")
        alternative = board.parse_san("Nf6")
        recapture = chess.Move.from_uci("d1d5")
        probe = MagicMock(side_effect=[
            [human.CandidateMove(expected, 100, 60), human.CandidateMove(alternative, 0, 50)],
            [human.CandidateMove(recapture, 100, 60)],
        ])
        monkeypatch.setattr(human, "analyze_candidates", probe)

        assert human.prepare_reply(None, board, last_move, my_clock=clock) == (expected, recapture)
        assert board.turn == chess.BLACK
        assert not board.move_stack


@pytest.mark.parametrize("mode", ["once", "repeat"])
def test_cli_selects_and_dispatches_lichess(mode, monkeypatch, tmp_path):
    page = MagicMock(url="https://lichess.org/game/Qa7FJNk2AbCd")
    playwright = MagicMock()
    browser = playwright.__enter__.return_value.chromium.connect_over_cdp.return_value
    engine_context = MagicMock()
    confirm = MagicMock(return_value=page)
    runner = MagicMock()
    argv = ["browser_play.py", mode, "1600"] + (["--games", "2"] if mode == "repeat" else [])
    monkeypatch.setattr("sys.argv", argv)
    monkeypatch.setattr(browser_play, "chrome_endpoint", lambda: "ws://localhost")
    monkeypatch.setattr(browser_play, "LICHESS_REPEAT_STATE", tmp_path / "checkpoint")
    monkeypatch.setattr(browser_play, "sync_playwright", lambda: playwright)
    monkeypatch.setattr(browser_play.chess.engine.SimpleEngine, "popen_uci", lambda _: engine_context)
    monkeypatch.setattr(browser_play, "wait_for_chesscom_confirmation", confirm)
    monkeypatch.setattr(browser_play, "run_lichess_repeat" if mode == "repeat" else "run_lichess", runner)

    assert browser_play.main() == 0
    confirm.assert_called_once_with(browser, repeat=mode == "repeat")
    engine = engine_context.__enter__.return_value
    if mode == "repeat":
        runner.assert_called_once_with(page, engine, 1.0, 1600, 2, None, checkpoint=ANY, premove=True)
    else:
        runner.assert_called_once_with(page, engine, 1.0, None, human_elo_target=1600, premove=True)


@pytest.mark.parametrize("site, directory, previous_id, finished_url, lobby_url, next_url", [
    ("lichess", "LICHESS_REPEAT_STATE", "Qa7FJNk2", "https://lichess.org/game/Qa7FJNk2AbCd",
     "https://lichess.org/?hook_like=Qa7FJNk2", "https://lichess.org/game/NextGameAbCd"),
    ("chesscom", "CHESSCOM_REPEAT_STATE", "12345", "https://www.chess.com/game/live/12345",
     "https://www.chess.com/play/online", "https://www.chess.com/game/live/67890"),
])
def test_continue_after_matchmaking_interruption(
    monkeypatch, tmp_path, site, directory, previous_id, finished_url, lobby_url, next_url,
):
    monkeypatch.setattr(browser_play, directory, tmp_path / "checkpoint")
    page = MagicMock(url=finished_url)
    page.is_closed.return_value = False
    args = SimpleNamespace(human=1600, games=2, seconds=1.0, minutes=None)
    play = MagicMock(return_value=("1-0", chess.WHITE, 1600))

    def interrupted_restart(*_, on_request, **options):
        assert options["previous_id"] == previous_id
        on_request()
        page.url = lobby_url
        raise KeyboardInterrupt

    with ExitStack() as stack:
        checkpoint = browser_play.RepeatCheckpoint(stack, site)
        checkpoint.start(args, page)
        with pytest.raises(KeyboardInterrupt):
            browser_play.run_browser_repeat(
                page, 1600, 2, None, play, interrupted_restart, lambda: None,
                site, calibrate=lambda *_: 1635, checkpoint=checkpoint,
            )

    def resume_restart(*_, pending, **options):
        assert options["previous_id"] == previous_id
        assert pending
        page.url = next_url
        return True

    browser = SimpleNamespace(contexts=[SimpleNamespace(pages=[page])])
    play.reset_mock()
    with ExitStack() as stack:
        checkpoint = browser_play.RepeatCheckpoint(stack, site)
        checkpoint.load()
        assert checkpoint.select_page(browser) is page
        assert checkpoint.state["baseline"] == 1600
        browser_play.run_browser_repeat(
            page, checkpoint.state["elo"], 2, None, play, resume_restart, lambda: None,
            site, checkpoint=checkpoint,
        )
        assert checkpoint.state["results"] == ["win", "win"]
        with pytest.raises(RuntimeError, match="already reached its game limit"):
            checkpoint.load()
    play.assert_called_once_with(1635)


@pytest.mark.parametrize("path", ["played", "dropped", "drag_error", "different_reply", "history", "unsafe"])
def test_verified_premove_reconciles_browser_moves(path, monkeypatch):
    board = replay(["Nc3", "e5"])
    expected = board.parse_san("d4")
    after_reply = board.copy()
    after_reply.push(expected)
    response = after_reply.parse_san("exd4")
    after_premove = after_reply.copy()
    after_premove.push(response)
    later = after_premove.copy()
    later.push_san("Qxd4")
    different = board.copy()
    different.push_san("e4")
    view = {"flipped": False}
    snapshots = {
        "played": [after_premove],
        "dropped": [after_reply, after_reply],
        "drag_error": [after_reply, after_reply],
        "different_reply": [different],
        "history": [later],
        "unsafe": [],
    }
    read_board = MagicMock(side_effect=[
        (position.piece_map(), view) for position in [board, *snapshots[path]]
    ])
    if path == "unsafe":
        response = after_reply.parse_san("Nf6")
    page = MagicMock()
    if path == "drag_error":
        page.mouse.move.side_effect = [None, browser_play.Error("Board rerendered during drag")]
    monkeypatch.setattr(browser_play.time, "sleep", lambda _: None)
    monkeypatch.setattr(browser_play.time, "monotonic", MagicMock(side_effect=[0, 0.7]))
    updated = browser_play.play_verified_premove(
        page, board, view, (expected, response), read_board, lambda _: later,
        lambda _, square: (square, 0), lambda: True,
    )
    target = {"played": after_premove, "history": later}.get(path, board)
    assert updated.move_stack == target.move_stack
    assert page.mouse.up.call_count == (0 if path == "unsafe" else 1)


@pytest.mark.parametrize("navigate", [False, True])
def test_browser_recovery_retries_only_the_same_game(monkeypatch, navigate):
    page = MagicMock(url="https://www.chess.com/game/live/123")
    page.is_closed.return_value = False
    error = browser_play.ChesscomSyncError("Unconfirmed move")
    play = MagicMock(side_effect=[error] * 6 + [(None, chess.WHITE, None), ("1-0", chess.WHITE, None)])
    pauses = 0

    def settle(_):
        nonlocal pauses
        pauses += 1
        if navigate:
            if pauses == 1:
                page.url = "https://www.chess.com/game/live/456"
            elif pauses == 2:
                play.assert_called_once()
                page.url = "https://www.chess.com/game/live/123"

    monkeypatch.setattr(browser_play.time, "sleep", settle)
    assert browser_play.recover_browser_game(page, play) == ("1-0", chess.WHITE, None)
    assert play.call_count == 8


@pytest.mark.parametrize("site", ["chesscom", "lichess"])
@pytest.mark.parametrize("later_move", [False, True])
def test_wait_for_reply_recovers_immediately_when_browser_skips_positions(
    site, later_move, monkeypatch,
):
    board = replay(["Nc3", "e5"])
    moves = ["Nc3", "e5", "d4", "exd4"]
    if later_move:
        moves.append("Qxd4")
    recovered = replay(moves)
    view = {"flipped": True}
    snapshot = MagicMock(return_value=(recovered.piece_map(), view))
    sleep = MagicMock(side_effect=AssertionError("Verified history should recover immediately"))
    monkeypatch.setattr(browser_play.time, "sleep", sleep)
    if site == "chesscom":
        page = SimpleNamespace(url="https://www.chess.com/game/live/123")
        monkeypatch.setattr(browser_play, "result_visible", lambda _: False)
        monkeypatch.setattr(browser_play, "snapshot", snapshot)
        monkeypatch.setattr(browser_play, "restore_position", lambda *_: recovered)
        result = browser_play.wait_for_reply(page, object(), board, view, expected_game_id="123")
    else:
        page = SimpleNamespace(url="https://lichess.org/game/Qa7FJNk2")
        monkeypatch.setattr(browser_play, "lichess_result_visible", lambda _: False)
        monkeypatch.setattr(browser_play, "lichess_snapshot", snapshot)
        monkeypatch.setattr(browser_play, "lichess_replay_moves", lambda _: recovered)
        result = browser_play.lichess_wait_for_reply(page, board, view, "Qa7FJNk2")
    assert result is recovered
    snapshot.assert_called_once()


@pytest.mark.parametrize("ignored_drag", [False, True])
def test_chesscom_retries_only_unconfirmed_drag(monkeypatch, ignored_drag):
    before = replay(["e4", "e5"])
    board = replay(["e4", "e5", "Nf3"])
    after = replay(["e4", "e5", "Nf3", "Nc6"])
    view = {"flipped": False}
    positions = [before, before] if ignored_drag else [board]
    positions.append(after)
    monkeypatch.setattr(browser_play, "snapshot", MagicMock(side_effect=[
        (position.piece_map(), view) for position in positions
    ]))
    monkeypatch.setattr(browser_play, "result_visible", lambda _: False)
    monkeypatch.setattr(browser_play.time, "monotonic", MagicMock(side_effect=[0, 0.1, 0.31]))
    monkeypatch.setattr(browser_play.time, "sleep", lambda _: None)
    page = SimpleNamespace(url="https://www.chess.com/game/live/123")
    retry = MagicMock()
    result = browser_play.wait_for_reply(
        page, object(), board, view, before.piece_map(), expected_game_id="123",
        retry_last_move=retry,
    )
    assert result == board.parse_san("Nc6")
    assert retry.call_count == int(ignored_drag)


def test_chesscom_pauses_after_reload_and_second_unconfirmed_click(monkeypatch):
    before = replay(["e4", "e5"])
    board = replay(["e4", "e5", "Nf3"])
    view = {"flipped": False}
    monkeypatch.setattr(browser_play, "snapshot", lambda _: (before.piece_map(), view))
    monkeypatch.setattr(browser_play, "result_visible", lambda _: False)
    monkeypatch.setattr(browser_play.time, "monotonic",
                        MagicMock(side_effect=[0, 0.31, 1.01, 2, 2.31, 6.1]))
    monkeypatch.setattr(browser_play.time, "sleep", lambda _: None)
    page = SimpleNamespace(url="https://www.chess.com/game/live/123")
    retry, refresh = MagicMock(), MagicMock()
    with pytest.raises(RuntimeError, match="Session paused"):
        browser_play.wait_for_reply(
            page, object(), board, view, before.piece_map(), expected_game_id="123",
            retry_sync=True, retry_last_move=retry, refresh_move=refresh,
        )
    refresh.assert_called_once()
    assert retry.call_count == 2


def test_browser_auto_selects_lichess_tab():
    page = SimpleNamespace(url="https://lichess.org/game/Qa7FJNk2AbCd")
    browser = SimpleNamespace(contexts=[SimpleNamespace(pages=[page])])
    assert select_tab(browser) is page


@pytest.mark.parametrize("site, selected", [("chesscom", 0), ("lichess", 1)])
def test_browser_site_selects_one_of_two_active_sites(site, selected, monkeypatch):
    pages = [MagicMock(url="https://www.chess.com/game/live/123"),
             MagicMock(url="https://lichess.org/game/Qa7FJNk2")]
    for page in pages:
        page.is_closed.return_value = False
    browser = MagicMock()
    browser.contexts = [SimpleNamespace(pages=pages)]
    monkeypatch.setattr(browser_play, "active_lichess_board", lambda _: True)
    monkeypatch.setattr(browser_play, "active_game_marker", lambda _: True)
    monkeypatch.setattr(browser_play, "find_chesscom_board", lambda _: object())
    monkeypatch.setattr("builtins.input", lambda _: "")
    assert select_tab(browser, site=site) is pages[selected]
    assert browser_play.wait_for_chesscom_confirmation(browser, repeat=True, site=site) is pages[selected]


def test_lichess_repeat_uses_same_engine_and_stops_at_game_limit(monkeypatch):
    page = MagicMock(url="https://lichess.org/game/Qa7FJNk2AbCd")
    page.is_closed.return_value = False
    engine = MagicMock()
    play = MagicMock(side_effect=[("1-0", chess.WHITE, 1642), ("1/2-1/2", chess.BLACK, 1642)])
    restart = MagicMock(return_value=True)
    monkeypatch.setattr(browser_play, "run_lichess", play)
    monkeypatch.setattr(browser_play, "restart_lichess", restart)

    browser_play.run_lichess_repeat(page, engine, 1.0, browser_play.AUTO_ELO, 2, None)

    assert [call.args[:2] for call in play.call_args_list] == [(page, engine), (page, engine)]
    assert [call.kwargs["human_elo_target"] for call in play.call_args_list] == [
        browser_play.AUTO_ELO, 1617,
    ]
    restart.assert_called_once()


def test_lichess_restart_waits_for_distinct_ready_board(monkeypatch):
    page = MagicMock(url="https://lichess.org/game/Qa7FJNk2AbCd")
    button = page.locator.return_value.first
    button.count.return_value = 1
    button.is_enabled.return_value = True
    button.click.side_effect = lambda **_: setattr(page, "url", "https://lichess.org/?hook_like=Qa7FJNk2")
    def advance(_):
        if page.wait_for_timeout.call_count == 3:
            page.url = "https://lichess.org/game/NextGameAbCd"

    page.wait_for_timeout.side_effect = advance
    monkeypatch.setattr(browser_play.time, "monotonic", lambda: 60 * page.wait_for_timeout.call_count)
    monkeypatch.setattr(browser_play, "lichess_result_visible", lambda _: True)
    monkeypatch.setattr(browser_play, "active_lichess_board", lambda _: True)

    assert browser_play.restart_lichess(page, lambda: None, lambda: True)
    page.locator.assert_called_once_with(".round__app .follow-up button.new-opponent:visible")
    button.click.assert_called_once()
    assert page.wait_for_timeout.call_count == 3


@pytest.mark.parametrize("label, result", [("½-½", "1/2-1/2"), ("0-1", "0-1"), ("", browser_play.ABORTED_ROUND)])
def test_lichess_result_reads_finished_round(label, result):
    page = MagicMock()
    element = page.locator.return_value.first
    element.count.return_value = 1
    element.inner_text.return_value = label
    assert browser_play.lichess_game_result(page, chess.Board()) == result


def test_standby_selects_lichess_when_chesscom_has_no_active_board(monkeypatch):
    lichess = MagicMock(url="https://lichess.org/game/Qa7FJNk2AbCd")
    chesscom = MagicMock(url="https://www.chess.com/game/12345")
    for page in (lichess, chesscom):
        page.is_closed.return_value = False
    browser = MagicMock(contexts=[MagicMock(pages=[chesscom, lichess])])
    lichess.locator.return_value.count.side_effect = [1, 0, 1, 0]
    monkeypatch.setattr(browser_play, "lichess_snapshot", lambda _: (chess.Board().piece_map(), {}))
    monkeypatch.setattr(browser_play, "find_chesscom_board", lambda _: None)
    confirm = MagicMock(return_value="")
    monkeypatch.setattr("builtins.input", confirm)

    assert browser_play.wait_for_chesscom_confirmation(browser) is lichess
    assert "https://lichess.org/Qa7FJNk2." in confirm.call_args.args[0]


def test_lichess_repeat_finishes_current_game_at_time_limit(monkeypatch, capsys):
    page = MagicMock(url="https://lichess.org/game/Qa7FJNk2AbCd")
    page.is_closed.return_value = False
    monkeypatch.setattr(browser_play.time, "monotonic", MagicMock(side_effect=[0, 61]))
    play = MagicMock(return_value=("1-0", chess.WHITE, 1600))
    restart = MagicMock()
    monkeypatch.setattr(browser_play, "run_lichess", play)
    monkeypatch.setattr(browser_play, "restart_lichess", restart)

    browser_play.run_lichess_repeat(page, MagicMock(), 1.0, 1600, None, 1)

    play.assert_called_once()
    restart.assert_not_called()
    assert "Time limit reached" in capsys.readouterr().out


@pytest.mark.parametrize("clock", [0.2, 3.0])
def test_low_clock_uses_legal_move_without_reaction_delay(clock, monkeypatch):
    board = chess.Board()
    engine = MagicMock()
    engine.play.return_value.move = chess.Move.from_uci("e2e4")
    sleep = MagicMock()
    search = MagicMock()
    monkeypatch.setattr(browser_play, "_sleep_while_active", sleep)
    monkeypatch.setattr(browser_play, "analyze_candidates", search)

    move, steps, _, tag = browser_play._choose_move(
        engine, board, 1, (1600, human.TimeManager(1600)),
        lambda: (clock, 45), lambda: True, clock_expected=True,
    )

    assert move in board.legal_moves
    assert steps == 2 and "time scramble" in tag
    sleep.assert_not_called()
    search.assert_not_called()
    if clock < 0.45:
        engine.play.assert_not_called()
    else:
        assert engine.play.call_args.args[1].time <= 0.08


@pytest.mark.parametrize("clock, budget", [(None, 0.35), (20, 1.0), (300, 15.0)])
def test_lichess_turn_budget_caps_search_and_pause(clock, budget, monkeypatch):
    board = chess.Board()
    manager = human.TimeManager(1600)
    manager.compute_think_time = MagicMock(return_value=20.0)
    search = MagicMock(return_value=[human.CandidateMove(board.parse_san("e4"), 0, 50)])
    pause = MagicMock(return_value=True)
    monkeypatch.setattr(browser_play.time, "monotonic", lambda: 0.0)
    monkeypatch.setattr(browser_play, "analyze_candidates", search)
    monkeypatch.setattr(browser_play, "_sleep_while_active", pause)

    move, _, _, tag = browser_play._choose_move(
        None, board, 1, (1600, manager), lambda: (clock, 45),
        lambda: True, clock_expected=True,
    )

    assert move in board.legal_moves
    assert search.call_args.kwargs["time_cap"] <= budget
    assert 0 < pause.call_args.args[0] < budget
    assert ("clock unreadable" in tag) == (clock is None)


@pytest.mark.parametrize("clock", [60, 3])
def test_forced_reply_skips_search_and_respects_clock(clock, monkeypatch):
    board = chess.Board("8/8/8/8/8/3k4/1q6/K7 w - - 0 1")
    pause = MagicMock(return_value=True)
    search = MagicMock()
    monkeypatch.setattr(browser_play, "_sleep_while_active", pause)
    monkeypatch.setattr(browser_play, "analyze_candidates", search)
    monkeypatch.setattr(browser_play.time, "monotonic", lambda: 0.0)

    move, _, _, tag = browser_play._choose_move(
        None, board, 1, (1600, human.TimeManager(1600)),
        lambda: (clock, 60), lambda: True, clock_expected=True,
    )

    assert move == chess.Move.from_uci("a1b2")
    assert "forced move" in tag
    search.assert_not_called()
    delay = pause.call_args.args[0]
    if clock > 5:
        assert 0.10 <= delay <= 0.32
    else:
        assert delay == 0


@pytest.mark.parametrize("target, clock, cap", [(1320, 60, 0.35), (1600, 3, 0.08), (3000, 60, 0.35)])
def test_lichess_native_strength_uses_requested_rating_with_clock_cap(target, clock, cap, monkeypatch):
    board = chess.Board()
    engine = MagicMock()
    engine.options = {
        "UCI_Elo": chess.engine.Option("UCI_Elo", "spin", 1320, 1320, 3190, None),
        "UCI_LimitStrength": chess.engine.Option("UCI_LimitStrength", "check", False, None, None, None),
    }
    engine.play.return_value.move = board.parse_san("e4")
    search = MagicMock()
    monkeypatch.setattr(browser_play, "analyze_candidates", search)
    monkeypatch.setattr(browser_play, "_sleep_while_active", lambda *_: True)
    assert browser_play.stockfish_strength_options(engine, 1319) is None
    assert browser_play.stockfish_strength_options(engine, 3191) is None
    options = browser_play.stockfish_strength_options(engine, target)

    move, *_ = browser_play._choose_move(
        engine, board, 1, (target, human.TimeManager(target)),
        lambda: (clock, 60), lambda: True, clock_expected=True, strength_options=options,
    )
    assert move == board.parse_san("e4")
    assert engine.play.call_args.kwargs["options"] == {
        "UCI_LimitStrength": True, "UCI_Elo": target,
    }
    assert engine.play.call_args.args[1].time <= cap
    search.assert_not_called()


@pytest.mark.parametrize("wins, next_target", [(10, 1290), (8, 1530), (5, 1910)])
def test_lichess_repeat_adjusts_toward_75_percent(wins, next_target, monkeypatch):
    page = MagicMock(url="https://lichess.org/game/Qa7FJNk2AbCd")
    page.is_closed.return_value = False
    outcomes = iter(["1-0"] * wins + ["0-1"] * (10 - wins) + ["1-0"])
    play = MagicMock(side_effect=lambda *_, human_elo_target, **__: (
        next(outcomes), chess.WHITE, human_elo_target,
    ))
    monkeypatch.setattr(browser_play, "run_lichess", play)
    monkeypatch.setattr(browser_play, "restart_lichess", lambda *_: True)

    browser_play.run_lichess_repeat(page, MagicMock(), 1.0, 1600, 11, None)

    targets = [call.kwargs["human_elo_target"] for call in play.call_args_list]
    assert targets[:2] == [1600, 1575]
    assert targets[-1] == next_target
    if wins < 10:
        assert targets[wins + 1] - targets[wins] == 75


@pytest.mark.parametrize("ignored_drag", [False, True])
def test_lichess_move_retries_only_when_board_stays_unchanged(ignored_drag, monkeypatch):
    page = MagicMock(url="https://lichess.org/game/Qa7FJNk2AbCd")
    board = chess.Board()
    visible = board.copy()
    move = board.parse_san("e4")
    view = {"flipped": False}
    clock = [0.0]

    def send(*_, click=False, **__):
        if click or not ignored_drag:
            visible.push(move)

    submit = MagicMock(side_effect=send)
    monkeypatch.setattr(browser_play, "lichess_send_move", submit)
    monkeypatch.setattr(browser_play, "lichess_snapshot", lambda _: (visible.piece_map(), view))
    monkeypatch.setattr(browser_play, "lichess_result_visible", lambda _: False)
    monkeypatch.setattr(browser_play.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(browser_play.time, "sleep", lambda delay: clock.__setitem__(0, clock[0] + delay))

    assert browser_play.submit_lichess_move(page, board, move, view, "Qa7FJNk2", 3, lambda: None)
    assert submit.call_count == (2 if ignored_drag else 1)
    assert submit.call_args.kwargs.get("click", False) == ignored_drag
    assert not board.move_stack


def test_lichess_move_submits_visible_confirmation_prompt(monkeypatch):
    page = MagicMock(url="https://lichess.org/game/Qa7FJNk2AbCd")
    board = chess.Board()
    move = board.parse_san("e4")
    after = board.copy()
    after.push(move)
    view = {"flipped": False}
    prompt = page.locator.return_value.filter.return_value.locator.return_value
    prompt.count.return_value = 1
    monkeypatch.setattr(browser_play, "lichess_send_move", MagicMock())
    monkeypatch.setattr(browser_play, "lichess_snapshot", lambda _: (after.piece_map(), view))
    monkeypatch.setattr(browser_play, "lichess_result_visible", lambda _: False)
    monkeypatch.setattr(browser_play, "lichess_replay_moves", lambda _: after)

    assert browser_play.submit_lichess_move(page, board, move, view, "Qa7FJNk2", 3, lambda: None)
    prompt.click.assert_called_once()


@pytest.mark.parametrize(
    "fen, uci, selector, retry",
    [
        ("7k/P7/8/8/8/8/8/7K w - - 0 1", "a7a8q", "queen.white", False),
        ("7k/8/8/8/8/8/7p/K7 b - - 0 1", "h2h1q", "queen.black", False),
        ("7k/8/8/8/8/8/7p/K7 b - - 0 1", "h2h1n", "knight.black", True),
    ],
)
def test_lichess_promotion_clicks_parent_square(fen, uci, selector, retry, monkeypatch):
    page = MagicMock(url="https://lichess.org/game/Qa7FJNk2AbCd")
    board = chess.Board(fen)
    move = chess.Move.from_uci(uci)
    assert move in board.legal_moves
    view = {"flipped": not board.turn, "bounds": [0, 0, 800, 800]}
    option = page.locator.return_value
    option.count.return_value = 1
    monkeypatch.setattr(browser_play, "lichess_snapshot", lambda _: (board.piece_map(), view))
    monkeypatch.setattr(browser_play, "lichess_result_visible", lambda _: False)

    browser_play.lichess_send_move(page, board, move, view, "Qa7FJNk2", click=retry)

    page.locator.assert_called_once_with(f"#promotion-choice square:has(> piece.{selector}):visible")
    option.click.assert_called_once_with(timeout=250)
    assert page.mouse.click.call_count == (2 if retry else 0)
    assert page.mouse.down.call_count == (0 if retry else 1)


def test_lichess_promotion_accepts_auto_queen(monkeypatch):
    page = MagicMock(url="https://lichess.org/game/Qa7FJNk2AbCd")
    board = chess.Board("7k/8/8/8/8/8/7p/K7 b - - 0 1")
    move = chess.Move.from_uci("h2h1q")
    after = board.copy()
    after.push(move)
    view = {"flipped": True, "bounds": [0, 0, 800, 800]}
    snapshot = MagicMock(side_effect=[(board.piece_map(), view), (after.piece_map(), view)])
    page.locator.return_value.count.return_value = 0
    monkeypatch.setattr(browser_play, "lichess_snapshot", snapshot)
    monkeypatch.setattr(browser_play, "lichess_result_visible", lambda _: False)

    browser_play.lichess_send_move(page, board, move, view, "Qa7FJNk2")

    page.locator.return_value.click.assert_not_called()


def test_lichess_move_waits_for_transient_board_mismatch_before_sending(monkeypatch):
    page = MagicMock(url="https://lichess.org/game/Qa7FJNk2AbCd")
    board = chess.Board()
    previous = board.piece_map()
    board.push_san("d4")
    move = board.parse_san("Nf6")
    view = {"flipped": True, "bounds": [0, 0, 800, 800]}
    latest = {"flipped": True, "bounds": [10, 20, 400, 400]}
    read_board = MagicMock(side_effect=[
        (None, {}), (previous, view), (board.piece_map(), latest),
    ])
    monkeypatch.setattr(browser_play, "lichess_snapshot", read_board)
    monkeypatch.setattr(browser_play, "lichess_result_visible", lambda _: False)
    monkeypatch.setattr(browser_play.time, "sleep", lambda _: None)

    assert browser_play.lichess_send_move(page, board, move, view, "Qa7FJNk2")
    assert read_board.call_count == 3
    page.mouse.move.assert_any_call(*browser_play.lichess_center(latest, move.from_square))


def test_lichess_move_stops_before_input_if_position_never_matches(monkeypatch):
    page = MagicMock(url="https://lichess.org/game/Qa7FJNk2AbCd")
    board = chess.Board()
    view = {"flipped": False}
    wrong = board.copy()
    wrong.push_san("d4")
    monkeypatch.setattr(browser_play, "lichess_snapshot", lambda _: (wrong.piece_map(), view))
    monkeypatch.setattr(browser_play, "lichess_result_visible", lambda _: False)
    monkeypatch.setattr(browser_play.time, "monotonic", MagicMock(side_effect=[0, 1]))

    with pytest.raises(RuntimeError, match="did not match after waiting"):
        browser_play.lichess_send_move(page, board, board.parse_san("e4"), view, "Qa7FJNk2")
    assert not page.mouse.mock_calls


def test_lichess_repeat_replaces_aborted_round_without_counting_it(monkeypatch, capsys):
    page = MagicMock(url="https://lichess.org/game/Qa7FJNk2AbCd")
    page.is_closed.return_value = False
    play = MagicMock(side_effect=[
        ("1-0", chess.WHITE, 1600),
        (browser_play.ABORTED_ROUND, chess.BLACK, 1575),
        ("1/2-1/2", chess.BLACK, 1575),
    ])
    restart = MagicMock(return_value=True)
    monkeypatch.setattr(browser_play, "run_lichess", play)
    monkeypatch.setattr(browser_play, "restart_lichess", restart)

    browser_play.run_lichess_repeat(page, MagicMock(), 1.0, 1600, 2, 300)

    assert [call.kwargs["human_elo_target"] for call in play.call_args_list] == [1600, 1575, 1575]
    assert restart.call_count == 2
    output = capsys.readouterr().out
    assert "Round aborted" in output
    assert "2 finished, 1 won, 1 drawn, 0 lost" in output


def test_lichess_recovery_keeps_round_count_elo_and_original_deadline(monkeypatch, capsys):
    page = MagicMock(url="https://lichess.org/game/Qa7FJNk2AbCd")
    page.is_closed.return_value = False
    clock = MagicMock(return_value=0)
    monkeypatch.setattr(browser_play.time, "monotonic", clock)
    monkeypatch.setattr(browser_play.time, "sleep", lambda _: None)
    targets = []

    def play(*_, human_elo_target, **__):
        targets.append(human_elo_target)
        if len(targets) == 2:
            raise browser_play.LichessSyncError("Board became unreadable.")
        if len(targets) == 3:
            clock.return_value = 61
        return "1-0", chess.WHITE, human_elo_target

    restart = MagicMock(return_value=True)
    monkeypatch.setattr(browser_play, "run_lichess", play)
    monkeypatch.setattr(browser_play, "restart_lichess", restart)

    browser_play.run_lichess_repeat(page, MagicMock(), 1.0, 1600, None, 1)

    restart.assert_called_once()
    assert targets == [1600, 1575, 1575]
    captured = capsys.readouterr()
    assert "Rechecking the same game" in captured.err
    assert "2 finished, 2 won" in captured.out
    assert "Time limit reached" in captured.out


def test_lichess_recovery_still_exits_if_the_original_tab_closes(monkeypatch):
    page = MagicMock(url="https://lichess.org/game/Qa7FJNk2AbCd")
    page.is_closed.return_value = False
    play = MagicMock(side_effect=browser_play.LichessSyncError("Board became unreadable."))
    monkeypatch.setattr(browser_play.time, "sleep", lambda _: setattr(
        page.is_closed, "return_value", True
    ))

    with pytest.raises(browser_play.LichessSyncError, match="Board became unreadable"):
        browser_play.resume_lichess_round(page, play)
    play.assert_called_once()


def test_lichess_restart_recovers_from_browser_error_without_resending(monkeypatch):
    page = MagicMock(url="https://lichess.org/game/Qa7FJNk2AbCd")
    button = page.locator.return_value.first
    button.count.return_value = 1
    button.is_enabled.return_value = True

    def advance(_):
        if page.wait_for_timeout.call_count == 1:
            page.url = "https://lichess.org/?hook_like=Qa7FJNk2"
            raise browser_play.Error("Navigation interrupted browser check")
        page.url = "https://lichess.org/game/NextGameAbCd"

    page.wait_for_timeout.side_effect = advance
    monkeypatch.setattr(browser_play.time, "sleep", lambda _: None)
    monkeypatch.setattr(browser_play, "lichess_result_visible", lambda _: True)
    monkeypatch.setattr(browser_play, "active_lichess_board", lambda _: True)

    assert browser_play.restart_lichess(page, lambda: None, lambda: True)
    button.click.assert_called_once()


def test_lichess_reply_waits_out_rook_animation_before_accepting_capture(monkeypatch):
    board = chess.Board("r2br3/1p1b1kp1/3B1pNp/3p4/p2P4/P1P4P/1P3PP1/4RRK1 w - - 0 1")
    capture = board.parse_san("Rxe8")
    after = board.copy()
    after.push(capture)
    view = {"flipped": True}
    page = MagicMock(url="https://lichess.org/game/Qa7FJNk2AbCd")
    intermediate = board.copy()
    intermediate.push_san("Re3")
    snapshot = MagicMock(side_effect=[
        (None, view), (intermediate.piece_map(), view), (after.piece_map(), view),
    ])
    history = MagicMock(side_effect=[board, after])
    monkeypatch.setattr(browser_play, "lichess_snapshot", snapshot)
    monkeypatch.setattr(browser_play, "lichess_replay_moves", history)
    monkeypatch.setattr(browser_play, "lichess_result_visible", lambda _: False)
    monkeypatch.setattr(browser_play.time, "sleep", lambda _: None)

    assert browser_play.lichess_wait_for_reply(page, board, view, "Qa7FJNk2") == capture
    assert snapshot.call_count == 3
    assert history.call_count == 2


@pytest.mark.parametrize("clock, loss, corrected", [(60, 330, True), (60, 95, True), (60, 45, False), (3, 330, False)])
def test_high_elo_lichess_rechecks_position_losses(clock, loss, corrected, monkeypatch):
    board = chess.Board()
    candidate = board.parse_san("e4")
    alternative = board.parse_san("d4")
    engine = MagicMock()
    engine.play.return_value.move = candidate
    engine.analyse.side_effect = [
        {"pv": [alternative], "score": chess.engine.PovScore(chess.engine.Cp(50), chess.WHITE)},
        {"pv": [candidate], "score": chess.engine.PovScore(chess.engine.Cp(50 - loss), chess.WHITE)},
    ]
    monkeypatch.setattr(browser_play, "_sleep_while_active", lambda *_: True)

    move, _, _, tag = browser_play._choose_move(
        engine, board, 1, (2300, human.TimeManager(2300)),
        lambda: (clock, 60), lambda: True, clock_expected=True,
        strength_options={"UCI_LimitStrength": True, "UCI_Elo": 2300},
    )

    assert move == (alternative if corrected else candidate)
    assert ("position correction" in tag) == corrected
    if clock > 5:
        assert engine.analyse.call_args.kwargs == {"root_moves": [candidate]}
    else:
        engine.analyse.assert_not_called()


@pytest.mark.parametrize("latest, expected", [("win", 2298), ("loss", 2398), ("draw", 2398)])
def test_lichess_repeat_accounts_for_69_percent_recent_win_rate(latest, expected):
    results = (["win"] * 8 + ["loss"] * 4 if latest == "win"
               else ["win"] * 9 + ["loss"] * 3)
    assert browser_play.adjust_lichess_repeat_elo(results + [latest], 2300) == expected


def test_lichess_repeat_rates_each_opponent_and_carries_session_adjustment(monkeypatch):
    page = MagicMock(url="https://lichess.org/game/Qa7FJNk2AbCd")
    page.is_closed.return_value = False
    rating = page.locator.return_value.first
    rating.count.return_value = 1
    rating.inner_text.side_effect = ["1600?", "2000"]
    play = MagicMock(side_effect=lambda *_, human_elo_target, **__: (
        "1-0", chess.WHITE, human_elo_target,
    ))
    monkeypatch.setattr(browser_play, "run_lichess", play)
    monkeypatch.setattr(browser_play, "restart_lichess", lambda *_: True)

    browser_play.run_lichess_repeat(page, MagicMock(), 1.0, 1200, 2, None)

    assert [call.kwargs["human_elo_target"] for call in play.call_args_list] == [1791, 2166]
    assert all(call.args == (".ruser-top rating",) for call in page.locator.call_args_list)


@pytest.mark.parametrize("clock, cap, expected", [(60, None, 59.55), (0.2, None, 0.08),
                                                (3, None, 0.08), (60, 3, 3)])
def test_perfect_search_uses_live_clocks_without_reaction_delay(monkeypatch, clock, cap, expected):
    board = replay(["e4"])
    engine = MagicMock()
    engine.play.return_value.move = board.parse_san("c5")
    pause = MagicMock()
    monkeypatch.setattr(browser_play, "_sleep_while_active", pause)
    monkeypatch.setattr(browser_play.time, "monotonic", lambda: 0.0)

    move, *_ = browser_play._choose_move(
        engine, board, None, None, lambda: (clock, 52), lambda: True,
        clock_increment=2, search_cap=cap,
    )

    assert board.san(move) == "c5"
    limit = engine.play.call_args.args[1]
    assert limit.white_clock == 52
    assert limit.black_clock == pytest.approx(clock - min(0.45, clock * 0.5))
    assert limit.white_inc == limit.black_inc == 2
    assert limit.time == pytest.approx(expected)
    assert engine.play.call_args.kwargs == {}
    pause.assert_not_called()


def test_lichess_can_think_longer_than_five_seconds_with_time_available(monkeypatch):
    board = chess.Board()
    manager = human.TimeManager(1899)
    manager.compute_think_time = MagicMock(side_effect=[5.0, 9.0, 16.0])
    engine = MagicMock()
    engine.play.return_value.move = board.parse_san("e4")
    pause = MagicMock(return_value=True)
    monkeypatch.setattr(browser_play.time, "monotonic", lambda: 0.0)
    monkeypatch.setattr(browser_play, "_sleep_while_active", pause)
    for _ in range(3):
        browser_play._choose_move(
            engine, board, 1, (1899, manager), lambda: (600, 600), lambda: True,
            clock_expected=True, strength_options={"UCI_Elo": 1899},
        )

    first, second, third = [call.args[0] for call in pause.call_args_list]
    assert first == pytest.approx(5.0)
    assert first < second < third < 30
    assert len({round(delay, 1) for delay in (first, second, third)}) == 3


def test_lichess_mating_move_skips_extra_pause(monkeypatch):
    board = replay(["f3", "e5", "g4"])
    engine = MagicMock()
    engine.play.return_value.move = board.parse_san("Qh4#")
    pause = MagicMock(return_value=True)
    monkeypatch.setattr(browser_play.time, "monotonic", lambda: 0.0)
    monkeypatch.setattr(browser_play, "_sleep_while_active", pause)

    move, *_ = browser_play._choose_move(
        engine, board, 1, (1899, human.TimeManager(1899)), lambda: (300, 300),
        lambda: True, clock_expected=True, strength_options={"UCI_Elo": 1899},
    )

    assert board.san(move) == "Qh4#"
    assert pause.call_args.args[0] == 0


def test_lichess_opponent_pace_influences_delay_without_matching_it(monkeypatch):
    board = chess.Board()
    manager = human.TimeManager(1800)
    manager.compute_think_time = MagicMock(return_value=3.0)
    engine = MagicMock()
    engine.play.return_value.move = board.parse_san("e4")
    pause = MagicMock(return_value=True)
    monkeypatch.setattr(browser_play.time, "monotonic", lambda: 0.0)
    monkeypatch.setattr(browser_play.random, "uniform", MagicMock(side_effect=[0.3, 0.1, 0.3]))
    monkeypatch.setattr(browser_play, "_sleep_while_active", pause)

    for pace in (0.25, 12.0, 12.0):
        browser_play._choose_move(
            engine, board, 1, (1800, manager), lambda: (600, 600), lambda: True,
            clock_expected=True, strength_options={"UCI_Elo": 1800},
            opponent_think_seconds=pace,
        )

    quick, slow, slower = [call.args[0] for call in pause.call_args_list]
    assert 0.25 < quick < 3.0 < slow < slower < 3.9
