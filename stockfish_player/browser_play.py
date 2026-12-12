"""Run Stockfish on a chess board in Chrome (Chess.com bots/live or Lichess live)."""
import argparse
import io
import json
import math
import random
import re
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen

import chess
import chess.engine
import chess.pgn
from playwright.sync_api import Error, sync_playwright

from stockfish_player.brilliant import choose_brilliant
from stockfish_player.human import (
    TimeManager,
    analyze_candidates,
    analyze_complexity,
    elo_search_depth,
    human_elo,
    in_opening_book,
    parse_clock_text,
    parse_time_control,
    prepare_reply,
    select_human_move,
)
from stockfish_player.play import positive_seconds
from stockfish_player.runtime import ENGINE, PROJECT, chrome_port_file, lock_session, stockfish_path

# ---------------------------------------------------------------------------
# Shared constants
# ---------------------------------------------------------------------------
GAME_RESULTS = {"1-0", "0-1", "1/2-1/2", "½-½", "*"}
UCI_RE = re.compile(r"[a-h][1-8][a-h][1-8][qrbn]?")
AUTO_ELO = object()
REPEAT_WIN_TARGET_PERCENT = 75
REPEAT_OPPONENT_ELO_GAP = round(400 * math.log10(
    REPEAT_WIN_TARGET_PERCENT / (100 - REPEAT_WIN_TARGET_PERCENT)
))
CHESSCOM_LOW_STRENGTH_ELO = 900
ABORTED_ROUND = "aborted"
LICHESS_REPEAT_STATE = PROJECT / ".lichess-repeat"
CHESSCOM_REPEAT_STATE = PROJECT / ".chesscom-repeat"


# ---------------------------------------------------------------------------
# Chess.com constants
# ---------------------------------------------------------------------------
CHESSCOM_BOARD_SELECTORS = (
    "#board-play-computer:visible",
    "#board-single:visible",
    ".board-layout-chessboard wc-chess-board:visible",
    "wc-chess-board:visible",
    "chess-board:visible",
)
CHESSCOM_BOARD = ", ".join(CHESSCOM_BOARD_SELECTORS)
PIECE = re.compile(r"([wb])([pnbrqk])")
SQUARE = re.compile(r"square-([1-8])([1-8])")
RESULT = re.compile(
    r"^(?:Game Over|Game Aborted|Game Abandoned|You Won!?|You Lost!?|You Drew!?|"
    r"White Won!?|Black Won!?|Checkmate|Stalemate|"
    r"Draw by .+|.+ won (?:by|on) .+|.+ wins (?:by|on) .+)$",
    re.IGNORECASE,
)
CHESSCOM_MODAL_RESULT = re.compile(
    r"\b(?:Game Over|Game Aborted|Aborted|Game Abandoned|You Won|You Lost|"
    r"You Drew|White Won|Black Won|Draw|Checkmate|Stalemate|Time Forfeit|"
    r"Ran Out of Time|Timed Out)\b|1-0|0-1|1/2-1/2|½-½",
    re.IGNORECASE,
)

# ---------------------------------------------------------------------------
# Lichess constants
# ---------------------------------------------------------------------------
LICHESS_BOARD = "cg-board"
LICHESS_PIECE_ROLE = {
    "pawn": chess.PAWN,
    "knight": chess.KNIGHT,
    "bishop": chess.BISHOP,
    "rook": chess.ROOK,
    "queen": chess.QUEEN,
    "king": chess.KING,
}
LICHESS_NON_GAME_PATHS = {
    "analysis", "training", "practice", "streamer",
    "insights", "settings", "activity", "calendar", "features",
}


# =========================================================================
# URL helpers
# =========================================================================

def on_bot_page(url):
    """Return True when *url* is a Chess.com computer-bot route."""
    parsed = urlsplit(url)
    return (
        parsed.scheme == "https"
        and parsed.hostname in {"www.chess.com", "chess.com"}
        and re.fullmatch(r"/play/computer(?:/[^/]+)?/?", parsed.path) is not None
    )


def on_chesscom_player_game(url):
    """Return True when *url* is a Chess.com live/daily player-game route."""
    parsed = urlsplit(url)
    return (
        parsed.scheme == "https"
        and parsed.hostname in {"www.chess.com", "chess.com"}
        and (
            re.fullmatch(r"/game/(?:(?:live|daily)/)?\d+/?", parsed.path) is not None
            or re.fullmatch(r"/play/online(?:/[^/]+)?/?", parsed.path) is not None
        )
    )


def on_chesscom_game(url):
    """Return True when *url* is any supported Chess.com game route."""
    return on_bot_page(url) or on_chesscom_player_game(url)


def chesscom_game_id(url):
    """Extract the numeric Chess.com game ID from /game/<id>, or None."""
    parsed = urlsplit(url)
    match = re.fullmatch(r"/game/(?:(?:live|daily)/)?(\d+)/?", parsed.path)
    return match.group(1) if match else None


def on_lichess_game(url):
    """Return True when *url* is a Lichess live-game page."""
    parsed = urlsplit(url)
    return (
        parsed.scheme == "https"
        and parsed.hostname in {"lichess.org", "www.lichess.org"}
        and (
            re.fullmatch(r"/[A-Za-z0-9]{8}(?:/(?:white|black))?/?", parsed.path)
            is not None
            or re.fullmatch(r"/game/[A-Za-z0-9]{8}(?:[A-Za-z0-9]{4}|/(?:white|black))?/?", parsed.path)
            is not None
        )
        and parsed.path.strip("/").split("/")[0] not in LICHESS_NON_GAME_PATHS
    )


def lichess_game_id(url):
    """Extract the 8-character Lichess game ID from *url*, or None."""
    if not on_lichess_game(url):
        return None
    return urlsplit(url).path.removeprefix("/game/").lstrip("/").split("/")[0][:8]


def same_chesscom_game(url, expected_game_id):
    """Verify *url* is on Chess.com and hasn't switched to a different game ID."""
    if not on_chesscom_game(url):
        return False
    if expected_game_id is None:
        return True
    current_id = chesscom_game_id(url)
    return current_id == expected_game_id


def same_lichess_game(url, expected_game_id):
    """Verify *url* is still the same Lichess game."""
    if not on_lichess_game(url):
        return False
    return expected_game_id is None or lichess_game_id(url) == expected_game_id


# =========================================================================
# Shared legal-move, replay, and human-play helpers
# =========================================================================

def successors(board):
    """Map board_fen -> list of moves for every legal move."""
    positions = {}
    for move in board.legal_moves:
        board.push(move)
        key = board.board_fen()
        board.pop()
        positions.setdefault(key, []).append(move)
    return positions


def placement_key(pieces):
    """Build a board_fen string from a dict of {square: Piece}."""
    observed = chess.BaseBoard.empty()
    for square, piece in pieces.items():
        observed.set_piece_at(square, piece)
    return observed.board_fen()


def normalize_san(token):
    """Normalize a raw move token extracted from a DOM move list."""
    clean = token.strip()
    clean = re.sub(r"^\d+\.{1,3}", "", clean)
    clean = clean.rstrip("!?")
    if not clean or clean in GAME_RESULTS:
        return ""
    if clean.startswith("0-0-0"):
        clean = "O-O-O" + clean[5:]
    elif clean.startswith("0-0"):
        clean = "O-O" + clean[3:]
    return clean


def _parse_move(board, token):
    """Parse a SAN (or fallback UCI) move on *board*."""
    clean = normalize_san(token)
    if not clean:
        return None
    for candidate in (clean, clean.rstrip("+#")):
        if not candidate:
            continue
        try:
            return board.parse_san(candidate)
        except ValueError:
            pass
    if UCI_RE.fullmatch(clean):
        try:
            move = board.parse_uci(clean)
            if move in board.legal_moves:
                return move
        except ValueError:
            pass
    raise ValueError(f"Illegal move token: {token!r}")


def replay(tokens):
    """Replay *tokens* from the starting position. Return Board or None."""
    board = chess.Board()
    try:
        for token in tokens:
            clean = normalize_san(token)
            if not clean:
                continue
            if board.is_game_over():
                return None
            move = _parse_move(board, clean)
            if not move:
                return None
            board.push(move)
    except ValueError:
        return None
    return board


def replay_pgn(pgn_text):
    """Replay a PGN string to its final main-line board. Return Board or None."""
    if not pgn_text or not pgn_text.strip():
        return None
    try:
        game = chess.pgn.read_game(io.StringIO(pgn_text))
        if game is None:
            return None
        board = game.board()
        for move in game.mainline_moves():
            board.push(move)
        return board
    except Exception:
        return None


def _sleep_while_active(duration, is_active_fn):
    """Sleep up to *duration* seconds in small steps, stopping early if game ends."""
    if duration <= 0:
        return is_active_fn()
    deadline = time.monotonic() + duration
    while True:
        if not is_active_fn():
            return False
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return True
        time.sleep(min(0.10, remaining))


def player_result(result, player_color):
    """Translate a chess result into the playing side's outcome."""
    if result == "1/2-1/2":
        return "draw"
    if result in {"1-0", "0-1"}:
        return "win" if (result == "1-0") == player_color else "loss"
    return result


def timeout_result(board, player_color, clocks):
    """Resolve a finished game's timeout when exactly one visible clock expired."""
    mine, opponent = clocks
    if mine == 0 and opponent is not None and opponent > 0:
        winner = not player_color
    elif opponent == 0 and mine is not None and mine > 0:
        winner = player_color
    else:
        return None
    if board.has_insufficient_material(winner):
        return "1/2-1/2"
    return "1-0" if winner == chess.WHITE else "0-1"


def _format_clock(seconds):
    if seconds is None:
        return "untimed"
    if seconds < 10:
        return f"{seconds:.1f}s"
    mins, secs = divmod(int(seconds), 60)
    return f"{mins}:{secs:02d}"


def stockfish_strength_options(engine, elo):
    """Use the installed engine's calibrated rating range when available."""
    options = getattr(engine, "options", {})
    elo_option = options.get("UCI_Elo")
    if (
        isinstance(elo_option, chess.engine.Option)
        and "UCI_LimitStrength" in options
        and elo_option.min <= elo <= elo_option.max
    ):
        return {"UCI_LimitStrength": True, "UCI_Elo": elo}
    return None


def check_position_loss(engine, board, move, remaining_budget):
    """Compare the selected move with a stronger alternative from the same position."""
    if remaining_budget() < 0.26:
        return move
    limit = chess.engine.Limit(time=0.12)
    best = engine.analyse(board, limit)
    alternative = next(iter(best.get("pv", ())), None)
    best_score = best.get("score")
    if alternative is None or alternative == move or not isinstance(best_score, chess.engine.PovScore):
        return move
    if remaining_budget() < 0.14:
        return move
    candidate = engine.analyse(board, limit, root_moves=[move]).get("score")
    if not isinstance(candidate, chess.engine.PovScore):
        return move
    best_cp = best_score.pov(board.turn).score(mate_score=100_000)
    move_cp = candidate.pov(board.turn).score(mate_score=100_000)
    # Give up less ground in competitive positions. Keep more variety when
    # both moves preserve a clear advantage.
    tolerated_loss = 150 if move_cp >= 250 else 80
    if best_cp - move_cp >= tolerated_loss:
        return alternative
    return move


def _choose_move(engine, board, seconds, human_cfg, read_clocks_fn, is_active_fn,
                 prepared=None, *, clock_expected=False, strength_options=None,
                 opponent_think_seconds=None, allow_low_strength=False,
                 clock_increment=0.0, search_cap=None, pace=True, brilliant=False):
    """Choose a move within a turn budget that leaves time for submission."""
    t0 = time.monotonic()
    my_clock, opp_clock = read_clocks_fn()
    if seconds is None:
        # None selects native Stockfish time management for full-strength play.
        moves = list(board.legal_moves)
        if not moves or my_clock == 0 or not is_active_fn():
            return None, 2, my_clock, ""
        if len(moves) == 1:
            return moves[0], 2, my_clock, ""
        if my_clock is None:
            budget = 0.35 if clock_expected else 5.0
            limit = chess.engine.Limit(time=min(budget, search_cap or budget))
        else:
            remaining = max(0.001, my_clock - (time.monotonic() - t0))
            # Reserve time for board verification and browser submission.
            reserve = min(0.45, remaining * 0.5)
            available = remaining - reserve
            white, black = (
                (available, opp_clock) if board.turn == chess.WHITE else (opp_clock, available)
            )
            cap = min(available, search_cap or available)
            if remaining <= 5:
                cap = min(cap, 0.08)
            limit = chess.engine.Limit(
                time=cap,
                white_clock=white, black_clock=black,
                white_inc=clock_increment, black_inc=clock_increment,
            )
        move = engine.play(board, limit).move
        return move if is_active_fn() else None, 2, my_clock, ""
    if my_clock is None:
        turn_budget = 0.35 if clock_expected else float("inf")
    else:
        # Keep a fixed UI/network reserve and spread the remaining clock across
        # future turns. Count increment only once the move has been submitted.
        increment = (human_cfg[1].increment_seconds or 0.0) if human_cfg else (
            clock_increment if brilliant else 0.0
        )
        reserve = 0.45
        turn_budget = max(0.0, min(
            my_clock - reserve, my_clock / 20 + min(increment * 0.5, my_clock / 20),
        ))

    def remaining_budget():
        return max(0.0, turn_budget - (time.monotonic() - t0))

    def quick_move(search_limit):
        remaining = remaining_budget()
        if remaining >= 0.02:
            options = {"options": strength_options} if strength_options else {}
            move = engine.play(board, chess.engine.Limit(time=min(search_limit, remaining)),
                               **options).move
            if move is not None:
                return move
        return next(iter(board.legal_moves), None)

    if brilliant:
        if my_clock == 0 or not is_active_fn():
            return None, 2, my_clock, ""
        choice = choose_brilliant(engine, board, min(seconds, remaining_budget()))
        if choice is None or not is_active_fn():
            return None, 2, my_clock, ""
        return choice.move, 2, my_clock, f" [{choice.describe()}]"

    if human_cfg is None:
        move = quick_move(seconds)
        return move if is_active_fn() else None, 3, my_clock, ""

    elo, tm = human_cfg
    tm.observe_pre_think(board.ply(), my_clock, opp_clock)
    if board.legal_moves.count() == 1:
        move = next(iter(board.legal_moves))
        if not pace:
            return move if is_active_fn() else None, 3, my_clock, ""
        tm.prev_in_book = in_opening_book(board)
        target = min(turn_budget, random.triangular(0.10, 0.32, 0.16))
        if my_clock is not None and my_clock <= 5.0:
            target = 0.0
        if _sleep_while_active(target - (time.monotonic() - t0), is_active_fn):
            elapsed = time.monotonic() - t0
            return move, 3, my_clock, f" [{elapsed:.2f}s | forced move]"
        return None, 6, my_clock, ""

    random_move_chance = 1 - elo / CHESSCOM_LOW_STRENGTH_ELO if allow_low_strength else 0
    if random_move_chance > 0 and random.random() < random_move_chance:
        move = random.choice(list(board.legal_moves))
        tm.prev_in_book = in_opening_book(board)
        return move if is_active_fn() else None, 3, my_clock, " [low-strength move]"

    if prepared is not None and board.move_stack:
        expected, response = prepared
        if board.peek() == expected and response in board.legal_moves:
            tm.prev_in_book = in_opening_book(board)
            reaction = min(turn_budget, random.triangular(0.14, 0.45, 0.22))
            if my_clock is not None and my_clock <= 5.0:
                reaction = 0.0
            if _sleep_while_active(reaction - (time.monotonic() - t0), is_active_fn):
                elapsed = time.monotonic() - t0
                return response, 3, my_clock, f" [{elapsed:.2f}s | prepared reply]"
            return None, 6, my_clock, ""

    if my_clock is not None and my_clock <= 5.0:
        move = quick_move(0.08)
        if not is_active_fn():
            move = None
        return move, 2, my_clock, f" [time scramble | {_format_clock(my_clock)}]"

    position_correction = False
    if strength_options:
        profile = analyze_complexity(board, [], prev_in_book=tm.prev_in_book)
        search_limit = 0.35 if profile.in_book else 0.8
        move = quick_move(min(seconds, search_limit))
        if elo >= 2200 and move is not None:
            checked = check_position_loss(engine, board, move, remaining_budget)
            position_correction = checked != move
            move = checked
    else:
        depth = elo_search_depth(elo, my_clock)
        book_now = in_opening_book(board)
        shallow = None
        if not book_now and turn_budget >= 1.0:
            shallow = analyze_candidates(engine, board, depth=3, multipv=1, time_cap=0.06)
        time_cap = min(0.6, remaining_budget())
        multipv = 3 if turn_budget < 0.75 else 6
        candidates = (
            analyze_candidates(engine, board, depth=depth, multipv=multipv, time_cap=time_cap)
            if time_cap >= 0.02 else []
        )
        profile = analyze_complexity(
            board, candidates, shallow_candidates=shallow, prev_in_book=tm.prev_in_book
        )
        move = select_human_move(candidates, profile, elo, my_clock=my_clock)
        if move is None:
            move = quick_move(0.2)
    tm.prev_in_book = profile.in_book
    if move is None:
        return None, 6, my_clock, ""
    if not pace:
        return move if is_active_fn() else None, 3, my_clock, ""

    target_think = tm.compute_think_time(board, profile, my_clock, opp_clock)
    if clock_expected:
        if opponent_think_seconds is not None:
            relative_pace = (
                (opponent_think_seconds - target_think)
                / (opponent_think_seconds + target_think + 0.5)
            )
            target_think *= 1.0 + random.uniform(0.0, 0.30) * relative_pace
        knee = 0.35 * turn_budget
        if target_think > knee:
            excess = target_think - knee
            headroom = turn_budget - knee
            target_think = knee + headroom * excess / (headroom + excess)

        board.push(move)
        try:
            if board.is_checkmate():
                target_think = 0.0
        finally:
            board.pop()
    target_think = min(turn_budget, target_think)
    elapsed = time.monotonic() - t0
    if not _sleep_while_active(target_think - elapsed, is_active_fn):
        return None, 6, my_clock, ""

    total_think = time.monotonic() - t0
    if turn_budget < 1.0 or target_think < 0.65:
        steps = random.randint(3, 4)
    else:
        steps = random.randint(5, 9)

    tag_parts = [f"{total_think:.1f}s"]
    if profile.in_book:
        tag_parts.append("book")
    else:
        tag_parts.append(f"{profile.phase} c={profile.complexity:.2f}")
    if position_correction:
        tag_parts.append("position correction")
    if my_clock is not None:
        tag_parts.append(_format_clock(my_clock))
    elif clock_expected:
        tag_parts.append("clock unreadable")
    return move, steps, my_clock, f" [{' | '.join(tag_parts)}]"


# =========================================================================
# Chess.com board helpers
# =========================================================================

def find_chesscom_board(page):
    """Locate the main visible Chess.com board element."""
    locator = page.locator(CHESSCOM_BOARD)
    try:
        index = locator.evaluate_all(
            """(boards, selectors) => {
              for (const selector of selectors) {
                const index = boards.findIndex(board => board.matches(selector));
                if (index !== -1) return index;
              }
              return -1;
            }""",
            [selector.removesuffix(":visible") for selector in CHESSCOM_BOARD_SELECTORS],
        )
        if index >= 0:
            return locator.nth(index)
    except Error:
        pass
    return None


def snapshot(element):
    """Read piece placement from a Chess.com board element."""
    view = element.evaluate("""board => {
      const root = board.shadowRoot || board;
      const direct = [...board.querySelectorAll('.piece:not(.ghost):not(.dragging)')];
      const nodes = direct.length
        ? direct
        : [...root.querySelectorAll('.piece:not(.ghost):not(.dragging)')];
      const bounds = board.getBoundingClientRect();
      return {
        pieces: nodes
          .filter(piece => piece.getClientRects().length)
          .map(piece => [...piece.classList]),
        flipped: board.classList.contains('flipped') || !!root.querySelector('.board.flipped'),
        bounds: [bounds.x, bounds.y, bounds.width, bounds.height]
      };
    }""", timeout=2000)
    pieces = {}
    for classes in view["pieces"]:
        piece = next((match for c in classes if (match := PIECE.fullmatch(c))), None)
        square = next((match for c in classes if (match := SQUARE.fullmatch(c))), None)
        if not piece or not square:
            continue
        index = chess.square(int(square[1]) - 1, int(square[2]) - 1)
        if index in pieces:
            return None, view
        symbol = piece[2].upper() if piece[1] == "w" else piece[2]
        pieces[index] = chess.Piece.from_symbol(symbol)
    return pieces, view


def center(view, square):
    """Pixel centre of *square* on a Chess.com board."""
    x, y, width, height = view["bounds"]
    file = chess.square_file(square)
    rank = chess.square_rank(square)
    column, row = (7 - file, rank) if view["flipped"] else (file, 7 - rank)
    return x + (column + 0.5) * width / 8, y + (row + 0.5) * height / 8


def read_chesscom_clocks(page):
    """Read ``(my_seconds, opp_seconds)`` from Chess.com clock elements."""
    try:
        raw = page.evaluate("""() => {
          const textOf = el => el ? (el.innerText || el.textContent || '').trim() : null;
          let bottom = document.querySelector('#board-layout-player-bottom .clock-component, .clock-bottom');
          let top = document.querySelector('#board-layout-player-top .clock-component, .clock-top');
          if (!bottom || !top) {
            const all = [...document.querySelectorAll('.clock-component, [class*="clock-player"]')].filter(
              el => el.getClientRects().length && /\\d/.test(el.textContent || '')
            );
            all.sort((a, b) => a.getBoundingClientRect().top - b.getBoundingClientRect().top);
            if (all.length >= 2) {
              top = top || all[0];
              bottom = bottom || all[all.length - 1];
            }
          }
          return {my: textOf(bottom), opp: textOf(top)};
        }""")
    except Error:
        return None, None
    if not raw:
        return None, None
    return parse_clock_text(raw.get("my")), parse_clock_text(raw.get("opp"))


def read_chesscom_time_control(page, element=None):
    """Detect ``(base_seconds, increment_seconds)`` from Chess.com UI metadata."""
    if element is not None:
        try:
            header = element.evaluate("(board) => board.game?.getHeaders?.()?.TimeControl ?? null")
        except Error:
            header = None
        if isinstance(header, str) and (match := re.fullmatch(r"([1-9]\d*)(?:\+(\d+))?", header)):
            return float(match[1]), float(match[2] or 0)

    try:
        text = page.evaluate("""() => {
          const selectors = [
            '[data-cy*="time-control"]',
            '[class*="time-control"]',
            '.game-info-component',
            '.header-title-component',
            '[class*="game-details"]'
          ];
          const parts = [];
          for (const sel of selectors) {
            for (const el of document.querySelectorAll(sel)) {
              const t = (el.innerText || el.textContent || '').trim();
              if (t) parts.push(t);
            }
          }
          return parts.join(' | ');
        }""")
    except Error:
        return None
    return parse_time_control(text)


def read_chesscom_player_rating(page, element=None, player=None):
    """Read the local player's game rating, with a bot-game profile fallback."""
    bot_game = on_bot_page(page.url)
    header_username = None
    if element is not None and player is not None:
        # Game headers can carry the local rating or username when the panel omits it.
        side = "White" if player == chess.WHITE else "Black"
        try:
            value = element.evaluate(
                "(board, tag) => board.game?.getHeaders?.()?.[tag] ?? null",
                side if bot_game else f"{side}Elo",
            )
        except Error:
            value = None
        if bot_game and isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_-]{3,25}", value):
            if value.lower() not in {"null", "guest", "you"}:
                header_username = value.lower()
        elif not bot_game and re.fullmatch(r"[1-9][0-9]{0,3}", str(value)):
            return int(value), "game rating"

    try:
        panel = page.evaluate(r"""() => {
          const visible = el => el.getClientRects().length > 0;
          const panels = document.querySelectorAll(
            '#board-layout-player-bottom, .board-layout-player-bottom, .player-component.player-bottom, ' +
            '[data-cy="player-bottom"], [data-cy="bottom-player"]'
          );
          const ratings = new Set();
          const usernames = new Set();
          for (const panel of panels) {
            if (!visible(panel)) continue;
            for (const el of panel.querySelectorAll(
              '.user-tagline-rating, .player-rating, [data-cy="player-rating"], ' +
              '[data-cy="user-rating"]'
            )) {
              if (visible(el)) ratings.add(el.textContent.trim());
            }
            for (const link of panel.querySelectorAll('a[href*="/member/"]')) {
              const match = new URL(link.href).pathname.match(/^\/member\/([a-z0-9_-]+)\/?$/i);
              if (visible(link) && match) usernames.add(match[1].toLowerCase());
            }
            for (const el of panel.querySelectorAll('.user-username-component')) {
              const name = el.textContent.trim().toLowerCase();
              if (visible(el) && /^[a-z0-9_-]{3,25}$/.test(name) && name !== 'you') {
                usernames.add(name);
              }
            }
          }
          return {ratings: [...ratings], usernames: [...usernames]};
        }""")
    except Error:
        panel = {"ratings": [], "usernames": []}

    ratings = set()
    for raw in panel["ratings"]:
        match = re.fullmatch(r"\(?\s*(\d{1,4}|\d,\d{3})\??\s*\)?", raw)
        if match:
            ratings.add(int(match[1].replace(",", "")))
    if len(ratings) == 1 and next(iter(ratings)) > 0:
        return ratings.pop(), "game panel"

    usernames = set(panel["usernames"])
    if header_username:
        usernames.add(header_username)
    if not bot_game or len(usernames) != 1:
        return None
    username, = usernames
    request = Request(
        f"https://api.chess.com/pub/player/{username}/stats",
        headers={"User-Agent": "stockfish-player/1.0"},
    )
    try:
        with urlopen(request, timeout=4) as response:
            stats = json.load(response)
    except (OSError, ValueError):
        return None
    for category in ("rapid", "blitz", "bullet", "daily"):
        rating = stats.get(f"chess_{category}", {}).get("last", {}).get("rating")
        if type(rating) is int and rating > 0:
            return rating, f"{category} profile rating"
    return None


def result_visible(page):
    """Return True when Chess.com displays a game-over header or modal."""
    try:
        if any(item.is_visible() for item in page.get_by_text(RESULT).all()):
            return True
    except Error:
        pass
    try:
        modal = page.locator(
            ".game-over-modal-content, .game-over-dialog-content, "
            "[data-cy='game-over-modal'], .game-over-header-component"
        )
        for item in modal.all():
            if item.is_visible():
                text = item.inner_text(timeout=500)
                if CHESSCOM_MODAL_RESULT.search(text):
                    return True
    except Error:
        pass
    return False


def chesscom_banner_result(page, player):
    """Read explicit outcomes when the board controller has no result header."""
    outcomes = {
        "game aborted": ABORTED_ROUND,
        "white won": "1-0",
        "black won": "0-1",
        "you won": "1-0" if player else "0-1",
        "you lost": "0-1" if player else "1-0",
        "you drew": "1/2-1/2",
        "stalemate": "1/2-1/2",
    }
    banners = page.get_by_text(RESULT).all()
    for banner in banners:
        if banner.is_visible():
            text = banner.inner_text(timeout=250).strip().lower().rstrip("!")
            result = outcomes.get(text)
            if result is not None:
                return result
    return None


def bot_marker(page):
    """Return True when the Chess.com computer-bot marker is visible."""
    try:
        return page.get_by_text("Play Bots", exact=True).first.is_visible()
    except Error:
        return False


def active_game_marker(page):
    """Return True when an active Chess.com game (bot or live human) is running."""
    if result_visible(page):
        return False
    try:
        found = bool(page.evaluate("""() => {
          const buttons = document.querySelectorAll('button, [role="button"]');
          for (const btn of buttons) {
            if (!btn.offsetParent && btn.getClientRects().length === 0) continue;
            const text = (btn.innerText || btn.textContent || '').trim();
            const aria = btn.getAttribute('aria-label') || '';
            const title = btn.getAttribute('title') || '';
            const tooltip = btn.getAttribute('data-tooltip') || btn.getAttribute('tooltip') || '';
            const cy = btn.getAttribute('data-cy') || '';
            const cls = typeof btn.className === 'string' ? btn.className : '';
            if (
              /^(?:resign|abort|draw|offer draw|½)$/i.test(text) ||
              /^(?:resign|abort|offer draw|draw game)/i.test(aria) ||
              /^(?:resign|abort|offer draw|draw game)/i.test(title) ||
              /^(?:resign|abort|offer draw|draw game)/i.test(tooltip) ||
              /game-actions-(?:resign|abort|draw)|(?:resign|abort)-button/i.test(cy) ||
              /\\b(?:resign|abort)-button\\b/i.test(cls)
            ) {
              return true;
            }
          }
          return !!document.querySelector('.clock-player-turn');
        }"""))
        if found:
            return True
    except Error:
        pass
    try:
        fallback = page.locator(
            'button[aria-label*="Resign" i], button[aria-label*="Abort" i], '
            '[data-cy*="resign" i], [data-cy*="abort" i]'
        )
        return fallback.count() >= 1 and fallback.first.is_visible()
    except Error:
        return False


def extract_chesscom_controller_board(element, key):
    """Try reading move history directly from Chess.com's <wc-chess-board>.game."""
    try:
        data = element.evaluate("""board => {
          const game = board.game || board._game;
          if (!game) return null;
          try {
            if (typeof game.getPGN === 'function') {
              const pgn = game.getPGN();
              if (pgn && typeof pgn === 'string') return {pgn};
            }
          } catch (e) {}
          for (const fn of ['getHistory', 'getRawMoves', 'getMoveList']) {
            try {
              if (typeof game[fn] === 'function') {
                const raw = game[fn]();
                if (Array.isArray(raw)) {
                  const moves = raw.map(m => {
                    if (typeof m === 'string') return m;
                    if (!m) return '';
                    if (m.san) return m.san;
                    if (m.move) return m.move;
                    if (m.from && m.to) return m.from + m.to + (m.promotion || '');
                    return '';
                  }).filter(Boolean);
                  if (moves.length) return {moves};
                }
              }
            } catch (e) {}
          }
          return null;
        }""", timeout=1500)
    except Error:
        return None
    if not data:
        return None
    if "pgn" in data:
        board = replay_pgn(data["pgn"])
        if board is not None and board.board_fen() == key:
            return board
    if "moves" in data:
        board = replay(data["moves"])
        if board is not None and board.board_fen() == key:
            return board
    return None


def extract_chesscom_dom_moves(page):
    """Extract SAN move tokens from Chess.com's move list DOM (including figurines)."""
    try:
        tokens = page.evaluate("""() => {
          const hosts = document.querySelectorAll(
            'wc-simple-move-list, vertical-move-list, .vertical-move-list, ' +
            '.move-list-wrapper, [class*="move-list"]'
          );
          const roots = [];
          for (const h of hosts) {
            roots.push(h.shadowRoot || h);
          }
          if (!roots.length) roots.push(document);

          let nodes = [];
          const selectors = ['.main-line-ply', '[data-ply]', '[data-node]', '.node'];
          for (const root of roots) {
            for (const sel of selectors) {
              const found = [...root.querySelectorAll(sel)];
              if (found.length) {
                nodes = found;
                break;
              }
            }
            if (nodes.length) break;
          }
          if (!nodes.length) return [];

          const pieceMap = {
            king: 'K', queen: 'Q', rook: 'R', bishop: 'B', knight: 'N'
          };
          const skipClass = /(?:time|clock|eval|classification|move-number|timestamp)/i;

          function extractText(el) {
            if (el.nodeType === Node.TEXT_NODE) return el.textContent || '';
            if (el.nodeType !== Node.ELEMENT_NODE) return '';
            const cls = typeof el.className === 'string' ? el.className : '';
            if (el.tagName === 'TIME' || skipClass.test(cls)) return '';

            let inner = '';
            for (const child of el.childNodes) inner += extractText(child);

            const fig = el.getAttribute('data-figurine');
            if (fig) {
              return inner.includes(fig) ? inner : fig + inner;
            }
            if (!inner.trim() && cls.includes('icon-font-chess')) {
              for (const [role, letter] of Object.entries(pieceMap)) {
                if (cls.includes(role)) return letter;
              }
            }
            return inner;
          }

          const out = [];
          for (const node of nodes) {
            if (node.closest && node.closest('.variation')) continue;
            const target = node.querySelector('.node-highlight-content') || node;
            const text = extractText(target).replace(/\\s+/g, '');
            if (text) out.push(text);
          }
          return out;
        }""")
    except Error:
        return []
    return tokens or []


def restore_position(page, pieces, element=None):
    """Recover the full chess.Board for a midgame position on Chess.com."""
    key = placement_key(pieces)

    if element is not None:
        board = extract_chesscom_controller_board(element, key)
        if board is not None:
            return board

    matches = {}
    links = page.locator('a[href*="/analysis/explorer"][href*="moveList="]')
    for href in links.evaluate_all("links => links.map(link => link.getAttribute('href'))"):
        if not href:
            continue
        moves = parse_qs(urlsplit(href).query).get("moveList", [])
        if len(moves) == 1:
            board = replay(moves[0].split())
            if board is not None and board.board_fen() == key:
                matches[tuple(board.move_stack)] = board
    if len(matches) == 1:
        return next(iter(matches.values()))

    dom_moves = extract_chesscom_dom_moves(page)
    if dom_moves:
        board = replay(dom_moves)
        if board is not None and board.board_fen() == key:
            return board

    return None


class ChesscomSyncError(RuntimeError):
    """The current Chess.com position needs to be verified again."""


class LichessSyncError(RuntimeError):
    """A browser state that can be verified again in the same round."""


class MovePreflightMismatch(RuntimeError):
    """The browser board changed before any mouse input was sent."""


def recover_browser_game(page, play, *, before_retry=lambda: None, check_cancel=lambda: None):
    """Keep recovering the selected game until its result is known."""
    url = page.url
    initial_url = urlsplit(url)
    game_id = lichess_game_id(url) or chesscom_game_id(url)

    def same_game():
        if page.is_closed():
            return False
        url = page.url
        current_url = urlsplit(url)
        if (current_url.scheme, current_url.netloc) != (initial_url.scheme, initial_url.netloc):
            return False
        if game_id:
            return game_id == (lichess_game_id(url) or chesscom_game_id(url))
        return current_url.path == initial_url.path

    last_reason = None
    while True:
        try:
            result = play()
            if result[0] is not None:
                return result
            raise MovePreflightMismatch("The game result has not been verified.")
        except (Error, ChesscomSyncError, LichessSyncError, MovePreflightMismatch) as error:
            before_retry()
            reason = str(error).splitlines()[0] if str(error) else type(error).__name__
            if last_reason != reason:
                print(f"Rechecking the same game: {reason}", file=sys.stderr, flush=True)
                last_reason = reason
            time.sleep(0.10)
            if not same_game():
                print("Waiting for the selected game to return in its Chrome tab.",
                      file=sys.stderr, flush=True)
                while not same_game():
                    check_cancel()
                    if page.is_closed():
                        raise
                    # A browser call lets Playwright receive navigation events.
                    try:
                        page.evaluate("() => true")
                    except Error:
                        pass
                    time.sleep(0.25)
            check_cancel()


def drag_piece(page, origin, destination, steps):
    page.mouse.move(*origin)
    try:
        page.mouse.down()
        page.mouse.move(*destination, steps=steps)
    finally:
        page.mouse.up()


def send_move(page, element, board, move, view, expected_game_id=None, steps=6, *, click=False,
              scroll_if_needed=True):
    """Submit a move on a verified Chess.com board."""
    if not same_chesscom_game(page.url, expected_game_id) or result_visible(page):
        raise MovePreflightMismatch("The selected game is no longer active.")
    try:
        if not element.is_visible() or not active_game_marker(page):
            raise MovePreflightMismatch("The selected board is no longer ready.")
        pieces, latest = snapshot(element)
    except Error as error:
        raise MovePreflightMismatch("The selected board could not be read.") from error
    if pieces != board.piece_map() or latest["flipped"] != view["flipped"]:
        raise MovePreflightMismatch("The board changed while Stockfish was thinking.")
    view = latest
    destination = center(view, move.to_square)
    origin = center(view, move.from_square)
    obstruction = element.evaluate("""(board, points) => {
      for (const [square, x, y] of points) {
        const hit = board.ownerDocument.elementFromPoint(x, y);
        if (!hit) return square + ' is outside the visible viewport';
        if (hit !== board && !board.contains(hit)) {
          return square + ' is covered by ' + hit.tagName.toLowerCase()
            + (hit.id ? '#' + hit.id : '');
        }
      }
      return null;
    }""", [
        (chess.square_name(move.from_square), *origin),
        (chess.square_name(move.to_square), *destination),
    ], timeout=1000)
    if isinstance(obstruction, str):
        if scroll_if_needed and obstruction.endswith("is outside the visible viewport"):
            element.scroll_into_view_if_needed(timeout=1000)
            return send_move(page, element, board, move, view, expected_game_id, steps,
                             click=click, scroll_if_needed=False)
        raise MovePreflightMismatch(f"Chess.com input blocked: {obstruction}.")
    if not same_chesscom_game(page.url, expected_game_id):
        raise MovePreflightMismatch("Chrome left the selected Chess.com board.")
    if click:
        page.mouse.click(*origin)
        page.mouse.click(*destination)
    else:
        drag_piece(page, origin, destination, steps)
    if move.promotion:
        symbol = chess.piece_symbol(move.promotion)
        prefix = "w" if board.turn else "b"
        option = element.locator(f".promotion-piece.{prefix}{symbol}:visible")
        menu = element.locator(".promotion-window:visible, .promotion-piece:visible")

        expected_board = board.copy()
        expected_board.push(move)
        expected_pieces = expected_board.piece_map()

        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            if not same_chesscom_game(page.url, expected_game_id):
                raise MovePreflightMismatch("Chrome left the selected Chess.com board.")
            if option.count() == 1:
                option.click(timeout=2000)
                return
            if menu.count():
                column_x, target_y = destination
                direction = -1 if (view["flipped"] == board.turn) else 1
                offset = "qnrb".index(symbol) * view["bounds"][3] / 8
                page.mouse.click(column_x, target_y + direction * offset)
                return
            actual, _ = snapshot(element)
            if actual == expected_pieces:
                return
            time.sleep(0.05)
        raise ChesscomSyncError("Could not verify the promotion menu.")


def _verified_history_extension(board, recovered, pieces):
    """Require the same starting position, move prefix, and visible pieces."""
    return (
        recovered is not None and len(recovered.move_stack) > len(board.move_stack)
        and recovered.move_stack[:len(board.move_stack)] == board.move_stack
        and recovered.root().fen() == board.root().fen()
        and recovered.piece_map() == pieces
    )


def _recover_opponent_reply(board, recovered, pieces):
    """Return a single reply or the verified board after multiple moves."""
    if _verified_history_extension(board, recovered, pieces):
        if len(recovered.move_stack) == len(board.move_stack) + 1:
            return recovered.peek()
        return recovered
    return None


def play_verified_premove(page, board, view, plan, read_board, read_history, square_center,
                          game_active, on_premove=None):
    """Try a single premove and recover the board after it plays or is discarded."""
    if plan is None:
        return board
    expected, response = plan
    if response.promotion or board.piece_at(response.from_square) is None:
        return board
    if board.color_at(response.from_square) == board.turn or expected not in board.legal_moves:
        return board

    # A website can execute a premove after any reply. Only queue if it
    # cannot execute after a different move by the opponent.
    for reply in list(board.legal_moves):
        if reply == expected:
            continue
        board.push(reply)
        try:
            if response in board.legal_moves:
                return board
        finally:
            board.pop()
    after_reply = board.copy()
    after_reply.push(expected)
    if response not in after_reply.legal_moves or after_reply.is_castling(response):
        return board
    after_premove = after_reply.copy()
    san = after_reply.san(response)
    after_premove.push(response)

    original = board.piece_map()
    released = False
    try:
        if not game_active():
            return board
        pieces, latest = read_board()
        if pieces != original or not latest or latest["flipped"] != view["flipped"]:
            return board
        origin = square_center(latest, response.from_square)
        destination = square_center(latest, response.to_square)
        page.mouse.move(*origin)
        try:
            page.mouse.down()
            page.mouse.move(*destination, steps=3)
        finally:
            released = True
            page.mouse.up()
    except Error:
        if not released:
            return board

    if on_premove is not None:
        on_premove(board, response)
    updated = _wait_for_premove(board, view, read_board, read_history, game_active,
                                expected, after_premove, san)
    if on_premove is not None:
        on_premove(None, None)
    return updated


def _wait_for_premove(board, view, read_board, read_history, game_active,
                      expected, after_premove, san):
    original = board.piece_map()
    possible = successors(board)
    prefix = board.move_stack
    opponent_seen_at = None
    unsettled_since = None
    while game_active():
        now = time.monotonic()
        try:
            pieces, latest = read_board()
            if pieces == original and latest["flipped"] == view["flipped"]:
                unsettled_since = None
                time.sleep(0.05)
                continue
            if pieces and latest["flipped"] == view["flipped"]:
                if pieces == after_premove.piece_map():
                    print(f"Opponent: {board.san(expected)}\nPremove played: {san}", flush=True)
                    return after_premove
                matches = possible.get(placement_key(pieces), [])
                if len(matches) == 1:
                    reply = matches[0]
                    if reply != expected:
                        return board
                    if opponent_seen_at is None:
                        opponent_seen_at = now
                    elif now - opponent_seen_at >= 0.25:
                        return board
                else:
                    recovered = read_history(pieces)
                    if (
                        recovered is not None and recovered.piece_map() == pieces
                        and recovered.root().fen() == board.root().fen()
                        and recovered.move_stack[:len(prefix) + 2] == after_premove.move_stack
                    ):
                        print(f"Premove played: {san}. Recovered the current board.", flush=True)
                        return recovered
        except Error:
            pass
        if unsettled_since is None:
            unsettled_since = now
        elif now - unsettled_since >= 2:
            return board
        time.sleep(0.05)
    return board


def _sync_chesscom_turn(page, element, board, initial_view, game_active):
    """Wait for a stable board or verify a newer position from the same move history."""
    started = time.monotonic()
    reported = False
    while game_active():
        try:
            pieces, view = snapshot(element)
        except Error:
            pieces, view = None, initial_view
        if view["flipped"] == initial_view["flipped"] and pieces == board.piece_map():
            return element, board, view

        elapsed = time.monotonic() - started
        if elapsed >= 0.35:
            if pieces and view["flipped"] == initial_view["flipped"]:
                try:
                    recovered = restore_position(page, pieces, element)
                except Error:
                    recovered = None
                if _verified_history_extension(board, recovered, pieces):
                    print(f"Resynced with the browser on move {recovered.fullmove_number}.", flush=True)
                    return element, recovered, view
            current = find_chesscom_board(page)
            if current is not None:
                element = current
        if elapsed >= 1 and not reported:
            print("Waiting for the Chess.com board to settle. Rechecking the position.", flush=True)
            reported = True
        if elapsed >= 6:
            raise ChesscomSyncError("Could not verify the Chess.com board after retrying. "
                               "Check Chrome before resuming.")
        time.sleep(0.08)
    return None


def wait_for_reply(
    page, element, board, initial_view, previous=None, expected_game_id=None,
    check_session=lambda: None, retry_sync=False, retry_last_move=None, refresh_move=None,
):
    """Wait for the opponent's move on a Chess.com board."""
    if board.is_game_over():
        return None
    possible = successors(board)
    current = board.piece_map()
    unknown_since = None
    missing_since = None
    submitted = time.monotonic()
    reported = False
    retried = False
    refreshed = False
    while same_chesscom_game(page.url, expected_game_id):
        check_session()
        if result_visible(page):
            return None
        try:
            pieces, view = snapshot(element)
        except Error:
            if not retry_sync:
                raise
            pieces, view = None, initial_view
        if not pieces:
            replacement = find_chesscom_board(page)
            if replacement is not None:
                element = replacement
            now = time.monotonic()
            if missing_since is None:
                missing_since = now
            elif now - missing_since >= 4:
                raise ChesscomSyncError("The Chess.com board is temporarily unreadable.")
            time.sleep(0.10)
            continue
        missing_since = None
        if view["flipped"] != initial_view["flipped"]:
            if not retry_sync:
                raise RuntimeError("Board orientation changed during the game.")
            pieces = None
        if pieces == current:
            previous = None
            unknown_since = None
        elif pieces and pieces != previous:
            key = placement_key(pieces)
            matches = possible.get(key, [])
            if len(matches) == 1:
                return matches[0]
            try:
                recovered = restore_position(page, pieces, element)
            except Error:
                recovered = None
            reply = _recover_opponent_reply(board, recovered, pieces)
            if reply is not None:
                return reply
            now = time.monotonic()
            if previous is not None and retry_last_move is not None and now - submitted > 4:
                raise ChesscomSyncError(
                    "Chess.com changed the board but the last move could not be verified. "
                    "Check Chrome, then run ./play continue --site chesscom."
                )
            if unknown_since is None:
                unknown_since = now
            elif now - unknown_since > 2:
                if not retry_sync:
                    raise ChesscomSyncError("Could not verify the opponent's reply from the board or move history.")
                if not reported:
                    print("Waiting to verify the opponent's reply from the browser.", flush=True)
                    reported = True
                else:
                    raise ChesscomSyncError("Chess.com still has an unverified position.")
                unknown_since = now
        elif previous is not None:
            elapsed = time.monotonic() - submitted
            if pieces == previous and not retried and retry_last_move is not None and elapsed >= 0.3:
                retried = True
                try:
                    retry_last_move(view)
                except MovePreflightMismatch:
                    pass
            elif pieces == previous and retried and not refreshed and refresh_move is not None and elapsed >= 1:
                refreshed = True
                retried = False
                try:
                    replacement = refresh_move()
                    if replacement is not None:
                        element = replacement
                except Error:
                    pass
                submitted = time.monotonic()
            elif elapsed > 4:
                if retry_last_move is not None:
                    raise ChesscomSyncError(
                        "Chess.com still has not confirmed the move. Session paused. "
                        "Check the board in Chrome, then run ./play continue --site chesscom."
                    )
                if not retry_sync:
                    raise ChesscomSyncError("Chrome did not confirm Stockfish's move.")
                if not reported:
                    print("Waiting for Chrome to confirm the last move.", flush=True)
                    reported = True
        time.sleep(0.10)
    raise MovePreflightMismatch("The browser left the selected board page.")


def await_board(page, expected_player=None, check_session=lambda: None, *, allow_finished=False):
    """Wait for an active Chess.com game (bot or live player) and sync its state."""
    print("Waiting for an active Chess.com game.", flush=True)
    board = chess.Board()
    unreadable_since = None
    while not page.is_closed() and on_chesscom_game(page.url):
        check_session()
        finished = result_visible(page)
        if chesscom_game_id(page.url) and finished and not allow_finished and not active_game_marker(page):
            raise RuntimeError("This Chess.com game has already ended.")
        element = find_chesscom_board(page)
        if element is not None and (finished or active_game_marker(page)):
            pieces, view = snapshot(element)
            player = not view["flipped"]
            if expected_player is not None and player != expected_player:
                raise RuntimeError(
                    f"Board shows {'White' if player else 'Black'} at the bottom, "
                    f"which does not match --color {'white' if expected_player else 'black'}."
                )
            if pieces and len(pieces) >= 2:
                restored = restore_position(page, pieces, element)
                if restored is not None:
                    if restored.ply():
                        print(f"Resuming on move {restored.fullmove_number}, "
                              f"{'White' if restored.turn else 'Black'} to move.", flush=True)
                    return element, restored, view, player
                if pieces == board.piece_map():
                    return element, board, view, player
                if not player:
                    matches = successors(board).get(placement_key(pieces), [])
                    if len(matches) == 1:
                        board.push(matches[0])
                        return element, board, view, player
            if unreadable_since is None:
                unreadable_since = time.monotonic()
            elif time.monotonic() - unreadable_since > 3:
                raise ChesscomSyncError("Could not match the move history. Leave the board on the latest move.")
        else:
            unreadable_since = None
        time.sleep(0.05)
    raise MovePreflightMismatch("The Chess.com game tab was closed or navigated away.")


# =========================================================================
# Chess.com game loop (bots & real players)
# =========================================================================

def run_chesscom(
    page, engine, seconds, expected_player=None, human_elo_target=None,
    check_session=lambda: None, retry_sync=False, premove=False, opponent_target=None,
    search_cap=None, on_premove=None, brilliant=False,
):
    """Hands-free Stockfish play on Chess.com (/play/computer or /game/<id>)."""
    if brilliant:
        premove = False

    element, board, initial_view, player = await_board(
        page, expected_player=expected_player, check_session=check_session, allow_finished=True,
    )
    game_id = chesscom_game_id(page.url)
    print(f"Stockfish is {'White' if player else 'Black'}.", flush=True)

    if opponent_target is not None:
        try:
            opponent_elo = element.evaluate(
                "(board, tag) => board.game?.getHeaders?.()?.[tag] ?? null",
                "BlackElo" if player == chess.WHITE else "WhiteElo",
            )
        except Error:
            opponent_elo = None
        if re.fullmatch(r"[1-9][0-9]{0,3}", str(opponent_elo)):
            human_elo_target = opponent_target(int(opponent_elo))

    if human_elo_target is AUTO_ELO:
        detected = read_chesscom_player_rating(page, element, player)
        if detected is None:
            raise RuntimeError(
                "Could not read your Chess.com rating. Use an explicit Elo, "
                "for example ./play once 1600 or ./play repeat 1600."
            )
        rating, source = detected
        human_elo_target = max(400, min(3000, rating))
        print(f"Chess.com {source}: {rating} (target {human_elo_target}).", flush=True)

    human_cfg = None
    clock_increment = 0.0
    clock_expected = on_chesscom_player_game(page.url)
    if seconds is None or brilliant:
        tc = read_chesscom_time_control(page, element)
        if tc is not None:
            clock_increment = tc[1]
            clock_expected = clock_expected or tc[0] > 0
    if human_elo_target is not None:
        tm = TimeManager(human_elo_target)
        tm.prev_in_book = in_opening_book(board)
        tc = read_chesscom_time_control(page, element)
        if tc is not None:
            tm.set_time_control(*tc)
            tc_desc = f"{int(tc[0] // 60)}+{int(tc[1])}" if tc[0] >= 60 else f"{int(tc[0])}s+{int(tc[1])}"
        else:
            tc_desc = "auto/clock"
        print(f"Human mode: target ~{human_elo_target} Elo (time control: {tc_desc}).", flush=True)
        human_cfg = (human_elo_target, tm)

    def game_active():
        check_session()
        return same_chesscom_game(page.url, game_id) and not result_visible(page)

    search_options = {"brilliant": True} if brilliant else {}
    if brilliant:
        print("Brilliant mode attached to the Chess.com board.", flush=True)

    previous = None
    prepared = None
    while not board.is_game_over():
        check_session()
        if not same_chesscom_game(page.url, game_id):
            raise MovePreflightMismatch("The browser left the selected board page.")
        if game_id is None:
            game_id = chesscom_game_id(page.url)
        if result_visible(page):
            break

        if board.turn != player:
            def retry_last_move(view):
                before = board.copy()
                last_move = before.pop()
                send_move(page, element, before, last_move, view, expected_game_id=game_id, click=True)
                print(f"Chess.com board stayed unchanged after {before.san(last_move)}. Retried with clicks.",
                      flush=True)

            def refresh_move():
                nonlocal element
                if game_id is None or not same_chesscom_game(page.url, game_id):
                    return None
                print("Chess.com still shows the old position. Reloading the game once.", flush=True)
                try:
                    page.reload(wait_until="domcontentloaded", timeout=2500)
                except Error:
                    pass
                check_session()
                replacement = find_chesscom_board(page)
                if replacement is not None:
                    element = replacement
                return replacement

            reply = wait_for_reply(
                page, element, board, initial_view, previous,
                expected_game_id=game_id, check_session=check_session, retry_sync=retry_sync,
                retry_last_move=retry_last_move if previous is not None else None,
                refresh_move=refresh_move if previous is not None and game_id is not None else None,
            )
            if reply is None:
                break
            if isinstance(reply, chess.Board):
                board, previous, prepared = reply, None, None
                print(f"Resynced with the browser on move {board.fullmove_number}.", flush=True)
                continue
            print(f"Opponent: {board.san(reply)}", flush=True)
            board.push(reply)
            previous = None
            continue

        synced = _sync_chesscom_turn(page, element, board, initial_view, game_active)
        if synced is None:
            break
        element, synced_board, view = synced
        if synced_board is not board:
            board = synced_board
            previous = prepared = None
            continue
        pieces = board.piece_map()

        think_t0 = time.monotonic()
        move, steps, my_clock_before, info_tag = _choose_move(
            engine,
            board,
            seconds,
            human_cfg,
            lambda: read_chesscom_clocks(page),
            game_active,
            prepared=prepared, allow_low_strength=retry_sync,
            clock_expected=clock_expected, clock_increment=clock_increment, search_cap=search_cap,
            **search_options,
        )
        prepared = None
        if move is None:
            break

        san = board.san(move)
        check_session()
        preflight_deadline = time.monotonic() + 6
        while True:
            try:
                send_move(page, element, board, move, view, expected_game_id=game_id, steps=steps)
                break
            except MovePreflightMismatch:
                if time.monotonic() >= preflight_deadline:
                    raise
                time.sleep(0.08)
                synced = _sync_chesscom_turn(page, element, board, initial_view, game_active)
                if synced is None:
                    break
                element, synced_board, view = synced
                if synced_board is not board:
                    break
        if synced is None:
            break
        if synced_board is not board:
            board = synced_board
            previous = None
            continue
        move_elapsed = time.monotonic() - think_t0
        previous = pieces
        board.push(move)

        if board.is_game_over():
            deadline = time.monotonic() + 4
            while not result_visible(page):
                check_session()
                actual, _ = snapshot(element)
                if actual == board.piece_map():
                    break
                if time.monotonic() >= deadline:
                    raise ChesscomSyncError("Chrome did not confirm the final move.")
                time.sleep(0.10)

        label = f"Human ({human_elo_target})" if human_cfg else "Stockfish"
        print(f"{label}: {san}{info_tag}", flush=True)

        # Update the clock estimate and look ahead while the opponent is on move.
        if (human_cfg is not None or premove) and not board.is_game_over():
            time.sleep(0.15)
            actual_after, _ = snapshot(element)
            if actual_after == board.piece_map():
                my_clock_after, _ = read_chesscom_clocks(page)
                if human_cfg is not None:
                    human_cfg[1].observe_post_move(my_clock_before, my_clock_after, move_elapsed)
                prepared = prepare_reply(engine, board, move, my_clock_after) if (
                    not retry_sync or human_elo_target is None
                    or human_elo_target >= CHESSCOM_LOW_STRENGTH_ELO
                ) else None
                if premove:
                    updated = play_verified_premove(
                        page, board, initial_view, prepared, lambda: snapshot(element),
                        lambda pieces: restore_position(page, pieces, element), center, game_active,
                        on_premove,
                    )
                    if updated is not board:
                        board, previous, prepared = updated, None, None

    outcome = board.outcome()
    result = outcome.result() if outcome else None
    if result is None and same_chesscom_game(page.url, game_id):
        try:
            reported = element.evaluate("(board) => board.game?.getHeaders?.()?.Result ?? null")
        except Error:
            reported = None
        if reported in {"1-0", "0-1", "1/2-1/2"}:
            result = reported
        elif result_visible(page):
            result = chesscom_banner_result(page, player)
            if result is None:
                clocks = read_chesscom_clocks(page)
                if player == initial_view["flipped"]:
                    clocks = clocks[::-1]
                result = timeout_result(board, player, clocks)
    label = player_result(result, player)
    if label:
        print(f"Game ended: {label.capitalize()}.", flush=True)
    return result, player, human_elo_target


# =========================================================================
# Lichess board helpers
# =========================================================================

def lichess_snapshot(page):
    """Read piece placement from the Lichess Chessground board."""
    view = page.evaluate("""() => {
      const wrap = document.querySelector('.round__app .main-board .cg-wrap')
        || document.querySelector('.round__app .cg-wrap')
        || document.querySelector('main .main-board .cg-wrap, main .analyse__board .cg-wrap')
        || document.querySelector('main .cg-wrap, .cg-wrap');
      if (!wrap) return null;
      const board = wrap.querySelector('cg-board');
      if (!board) return null;
      const bounds = board.getBoundingClientRect();
      const sqW = bounds.width / 8;
      const sqH = bounds.height / 8;
      if (sqW < 1 || sqH < 1) return null;
      const flipped = wrap.classList.contains('orientation-black');
      const pieces = [];
      let animating = false;
      for (const p of board.querySelectorAll('piece')) {
        if (p.style.visibility === 'hidden') continue;
        const cl = p.classList;
        if (cl.contains('ghost') || cl.contains('fading')) continue;
        // An animated piece can pass through a different legal destination.
        if (p.cgAnimating || cl.contains('anim') || cl.contains('dragging')) {
          animating = true;
          continue;
        }
        const pRect = p.getBoundingClientRect();
        if (pRect.width <= 0 || pRect.height <= 0) continue;
        let color = null, role = null;
        for (const c of cl) {
          if (c === 'white' || c === 'black') color = c;
          else if (['pawn','knight','bishop','rook','queen','king'].includes(c)) role = c;
        }
        if (!color || !role) continue;
        const px = pRect.left - bounds.left;
        const py = pRect.top - bounds.top;
        const colF = px / sqW;
        const rowF = py / sqH;
        if (Math.abs(colF - Math.round(colF)) > 0.25 || Math.abs(rowF - Math.round(rowF)) > 0.25) {
          animating = true;
        }
        pieces.push({color, role, tx: px, ty: py});
      }
      return {
        flipped,
        animating,
        bounds: [bounds.x, bounds.y, bounds.width, bounds.height],
        pieces
      };
    }""")
    if view is None:
        return None, {"flipped": False, "bounds": [0, 0, 0, 0]}
    if view.get("animating"):
        return None, view

    bx, by, bw, bh = view["bounds"]
    sq_w = bw / 8
    sq_h = bh / 8
    if sq_w < 1 or sq_h < 1:
        return None, view

    pieces = {}
    for p in view["pieces"]:
        col = round(p["tx"] / sq_w)
        row = round(p["ty"] / sq_h)
        if not (0 <= col <= 7 and 0 <= row <= 7):
            continue
        if view["flipped"]:
            file = 7 - col
            rank = row
        else:
            file = col
            rank = 7 - row
        sq = chess.square(file, rank)
        role = LICHESS_PIECE_ROLE.get(p["role"])
        if role is None:
            continue
        color = p["color"] == "white"
        piece = chess.Piece(role, color)
        if sq in pieces:
            return None, view
        pieces[sq] = piece
    return pieces, view


def read_lichess_clocks(page, player_color):
    """Read ``(my_seconds, opp_seconds)`` from Lichess clocks."""
    try:
        raw = page.evaluate("""isWhite => {
          if (document.querySelector('.rclock-correspondence')) return null;
          const pick = sel => {
            const el = document.querySelector(sel);
            return el ? (el.textContent || '').replace(/\\s+/g, '') : null;
          };
          const myColor = isWhite ? 'white' : 'black';
          const oppColor = isWhite ? 'black' : 'white';
          let my = pick(`.rclock-${myColor} .time`) || pick('.rclock-bottom .time');
          let opp = pick(`.rclock-${oppColor} .time`) || pick('.rclock-top .time');
          if (!my || !opp) {
            const all = [...document.querySelectorAll('.rclock .time')].filter(
              el => el.getClientRects().length
            );
            all.sort((a, b) => a.getBoundingClientRect().top - b.getBoundingClientRect().top);
            if (all.length >= 2) {
              opp = opp || all[0].textContent.trim();
              my = my || all[all.length - 1].textContent.trim();
            }
          }
          return {my, opp};
        }""", player_color)
    except Error:
        return None, None
    if not raw:
        return None, None
    return parse_clock_text(raw.get("my")), parse_clock_text(raw.get("opp"))


def read_lichess_time_control(page):
    """Detect ``(base_seconds, increment_seconds)`` from Lichess metadata."""
    try:
        text = page.evaluate("""() => {
          const el = document.querySelector('.game__meta .setup, .round__app .game__meta');
          return el ? (el.innerText || el.textContent || '').trim() : '';
        }""")
    except Error:
        return None
    return parse_time_control(text)


def read_lichess_player_rating(page, panel="bottom", *, profile_fallback=True):
    """Read the game rating or fall back to the player's public profile."""
    raw = page.locator(f".ruser-{panel} rating").first
    if raw.count():
        text = raw.inner_text(timeout=500)
        match = re.fullmatch(r"(\d{1,4})\??", text.strip()) if isinstance(text, str) else None
        if match and int(match[1]) > 0:
            return int(match[1]), "Lichess game rating"
    if not profile_fallback:
        return None

    username = page.locator(f".ruser-{panel} a[href^='/@/']").first
    if not username.count():
        return None
    href = username.get_attribute("href", timeout=500)
    match = re.fullmatch(r"/@/([a-zA-Z0-9_-]+)", href or "")
    if not match:
        return None
    request = Request(f"https://lichess.org/api/user/{match[1]}",
                      headers={"User-Agent": "stockfish-player/1.0"})
    try:
        with urlopen(request, timeout=4) as response:
            perfs = json.load(response).get("perfs", {})
    except (OSError, ValueError):
        return None
    for category in ("rapid", "blitz", "bullet", "classical", "correspondence"):
        perf = perfs.get(category, {})
        rating = perf.get("rating")
        if type(rating) is int and rating > 0 and perf.get("games", 0) > 0:
            return rating, f"Lichess {category} profile rating"
    return None


def lichess_result_visible(page):
    """Return True when the Lichess round displays its finished-game panel."""
    return page.locator(".round__app .result-wrap:visible").count() > 0


def lichess_game_result(page, board):
    """Read the site's result, with an on-board outcome as a fallback."""
    result = page.locator(".round__app .result-wrap:visible .result").first
    if result.count():
        text = result.inner_text(timeout=500).strip()
        if text in {"1-0", "0-1", "1/2-1/2", "½-½"}:
            return "1/2-1/2" if text == "½-½" else text
        if text == "":
            return ABORTED_ROUND
    outcome = board.outcome()
    return outcome.result() if outcome else None


def active_lichess_board(page):
    """Identify a visible standard round with the player's move controls."""
    return (
        on_lichess_game(page.url)
        and page.locator(".round__app.variant-standard .rcontrols .ricons").count() > 0
        and not lichess_result_visible(page)
        and bool(lichess_snapshot(page)[0])
    )


def lichess_move_list(page):
    """Extract the SAN move list from Lichess's move notation panel."""
    sans = page.evaluate("""() => {
      let nodes = [...document.querySelectorAll('.tview2 move')].filter(
        n => !n.closest('.variation, lines')
      );
      if (!nodes.length) {
        nodes = [...document.querySelectorAll('.round__app z7yx, l4x kwdb, rm6 kwdb, kwdb')];
      }
      const result = [];
      for (const n of nodes) {
        const t = [...n.childNodes].filter(c => c.nodeType === Node.TEXT_NODE)
          .map(c => c.textContent).join('').trim();
        if (t && t !== '…' && !t.match(/^\\d+\\.{1,3}$/)) result.push(t);
      }
      return result;
    }""")
    return sans or []


def lichess_replay_moves(page):
    """Build a chess.Board from the visible Lichess move list."""
    tokens = lichess_move_list(page)
    return replay(tokens)


def lichess_center(view, square):
    """Pixel centre of *square* on a Lichess Chessground board."""
    bx, by, bw, bh = view["bounds"]
    file = chess.square_file(square)
    rank = chess.square_rank(square)
    if view["flipped"]:
        col = 7 - file
        row = rank
    else:
        col = file
        row = 7 - rank
    return bx + (col + 0.5) * bw / 8, by + (row + 0.5) * bh / 8


def verified_lichess_view(page, board, view, game_id):
    """Allow brief DOM changes to settle before trusting the board coordinates."""
    expected = board.piece_map()
    deadline = time.monotonic() + 0.8
    while True:
        if not same_lichess_game(page.url, game_id):
            raise MovePreflightMismatch("The browser left the Lichess game page.")
        if lichess_result_visible(page):
            return None
        pieces, latest = lichess_snapshot(page)
        if pieces is not None and latest["flipped"] != view["flipped"]:
            raise RuntimeError("Board orientation changed unexpectedly.")
        if pieces == expected:
            return latest
        if time.monotonic() >= deadline:
            observed = placement_key(pieces) if pieces is not None else "unreadable"
            raise LichessSyncError(
                f"Lichess board did not match after waiting for it to settle. "
                f"Expected {board.board_fen()}, saw {observed}."
            )
        time.sleep(0.05)


def lichess_send_move(page, board, move, view, expected_game_id=None, steps=6, *, click=False):
    """Drag-move a piece on a Lichess Chessground board."""
    view = verified_lichess_view(page, board, view, expected_game_id)
    if view is None:
        return False

    origin = lichess_center(view, move.from_square)
    destination = lichess_center(view, move.to_square)

    if click:
        page.mouse.click(*origin)
        page.mouse.click(*destination)
    else:
        drag_piece(page, origin, destination, steps)

    if move.promotion:
        role_name = chess.piece_name(move.promotion)
        expected_board = board.copy()
        expected_board.push(move)
        expected_pieces = expected_board.piece_map()

        color_name = chess.COLOR_NAMES[board.turn]
        promo_choice = page.locator(
            f"#promotion-choice square:has(> piece.{role_name}.{color_name}):visible"
        )
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            if not same_lichess_game(page.url, expected_game_id) or lichess_result_visible(page):
                return False
            if promo_choice.count() == 1:
                try:
                    promo_choice.click(timeout=250)
                    return True
                except Error:
                    # The overlay may still be animating or have just auto-promoted.
                    pass
            actual, _ = lichess_snapshot(page)
            if actual == expected_pieces:
                return True
            time.sleep(0.05)
        actual, _ = lichess_snapshot(page)
        if actual != board.piece_map():
            raise LichessSyncError(f"Lichess did not accept promotion to {role_name}.")
    return True


def submit_lichess_move(page, board, move, view, game_id, steps, check_session):
    """Confirm a move and retry once with clicks if the drag had no effect."""
    before = board.piece_map()
    after = board.copy()
    after.push(move)
    expected = after.piece_map()
    replies = successors(after)
    san = board.san(move)
    if lichess_send_move(page, board, move, view, expected_game_id=game_id, steps=steps) is False:
        return False
    sent_at = time.monotonic()
    deadline = sent_at + 4
    retried = False
    saw_change = False
    confirmed_prompt = False
    prompt = page.locator(".round__app .rcontrols .question").filter(
        has_text=re.compile(r"^\s*Confirm move[.!?]?\s*$", re.IGNORECASE)
    ).locator("a.yes:visible")
    while time.monotonic() < deadline:
        check_session()
        if not same_lichess_game(page.url, game_id):
            raise MovePreflightMismatch("The browser left the Lichess game page.")
        ended = lichess_result_visible(page)
        actual, latest = lichess_snapshot(page)
        if ended:
            return actual == expected
        if actual is not None:
            if latest["flipped"] != view["flipped"]:
                raise RuntimeError("Board orientation changed during move confirmation.")
            saw_change = saw_change or actual != before
            if actual == expected:
                if not confirmed_prompt and prompt.count() == 1:
                    prompt.click(timeout=500)
                    confirmed_prompt = True
                if not confirmed_prompt:
                    return True
                replayed = lichess_replay_moves(page)
                if replayed is not None and replayed.move_stack == after.move_stack:
                    return True
            elif len(replies.get(placement_key(actual), [])) == 1:
                return True
            elif actual == before and not saw_change and not retried and time.monotonic() - sent_at >= 0.4:
                print(f"Lichess board stayed unchanged after {san}. Retrying with clicks.", flush=True)
                sent = lichess_send_move(page, board, move, view, expected_game_id=game_id,
                                         steps=steps, click=True)
                if sent is False:
                    return False
                retried = True
        time.sleep(0.05)
    raise LichessSyncError(f"Chrome did not confirm {san} ({move.uci()}) on Lichess.")


def lichess_wait_for_reply(page, board, initial_view, expected_game_id=None, check_session=lambda: None):
    """Wait for the opponent's move on a Lichess board."""
    if board.is_game_over():
        return None
    current = board.piece_map()
    unknown_since = None
    while same_lichess_game(page.url, expected_game_id):
        check_session()
        if lichess_result_visible(page):
            return None
        pieces, view = lichess_snapshot(page)
        if pieces is not None and view["flipped"] != initial_view["flipped"]:
            raise RuntimeError("Board orientation changed during the game.")
        if pieces == current:
            unknown_since = None
        else:
            if pieces:
                reply = _recover_opponent_reply(board, lichess_replay_moves(page), pieces)
                if reply is not None:
                    return reply
            now = time.monotonic()
            if unknown_since is None:
                unknown_since = now
            elif now - unknown_since > 5:
                raise LichessSyncError(
                    "Lichess move history and the visible board did not agree on the opponent's reply."
                )
        time.sleep(0.05)
    raise MovePreflightMismatch("The browser left the Lichess game page.")


# =========================================================================
# Lichess game loop
# =========================================================================

def await_lichess_board(page, player_color=None, check_session=lambda: None):
    """Wait for a Lichess board, replay the move history, and verify position."""
    print("Waiting for the Lichess board to load.", flush=True)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        check_session()
        if not on_lichess_game(page.url):
            raise MovePreflightMismatch("The browser is not on a Lichess game page.")
        pieces, view = lichess_snapshot(page)
        if pieces is not None and len(pieces) >= 2:
            break
        time.sleep(0.05)
    else:
        raise LichessSyncError("Could not find a Lichess board within 15 seconds.")

    expected_flipped = not player_color
    if player_color is not None and view["flipped"] != expected_flipped:
        print(f"Note: board orientation ({'black' if view['flipped'] else 'white'} at bottom) "
              f"differs from declared color ({'white' if player_color else 'black'}). "
              f"Trusting your declared color.", flush=True)

    board = lichess_replay_moves(page)
    if board is None:
        board = chess.Board()
        if pieces != board.piece_map():
            raise LichessSyncError(
                "Could not replay the move history. "
                "Make sure the board shows the latest position."
            )

    if pieces != board.piece_map():
        raise LichessSyncError(
            "Replayed move history does not match the visible board.\n"
            f"  Expected {board.board_fen()}\n"
            f"  Saw      {placement_key(pieces)}"
        )

    if board.ply():
        print(f"Replayed {board.ply()} half-move(s) to reach move "
              f"{board.fullmove_number}, "
              f"{'White' if board.turn else 'Black'} to move.", flush=True)
    return board, view


def run_lichess(page, engine, seconds, player_color=None, human_elo_target=None,
                check_session=lambda: None, *, premove=False, search_cap=None, on_premove=None,
                brilliant=False):
    """Hands-free Stockfish play on a Lichess live game."""
    if lichess_result_visible(page) and lichess_game_result(page, chess.Board()) == ABORTED_ROUND:
        return ABORTED_ROUND, player_color, human_elo_target
    board, initial_view = await_lichess_board(page, player_color, check_session)
    if player_color is None:
        player_color = not initial_view["flipped"]
    game_id = lichess_game_id(page.url)
    print(f"Stockfish is {'White' if player_color else 'Black'}.", flush=True)
    if brilliant:
        premove = False
        print("Brilliant mode attached to the Lichess board.", flush=True)

    if human_elo_target is AUTO_ELO:
        panel = "bottom" if player_color != initial_view["flipped"] else "top"
        detected = read_lichess_player_rating(page, panel)
        if detected is None:
            raise RuntimeError(
                "Could not read your Lichess rating. Use an explicit Elo, "
                "for example ./play once 1600 or ./play repeat 1600."
            )
        rating, source = detected
        human_elo_target = max(400, min(3000, rating))
        print(f"{source}: {rating} (target {human_elo_target}).", flush=True)

    human_cfg = None
    clock_increment = 0.0
    if seconds is None or brilliant:
        tc = read_lichess_time_control(page)
        if tc is not None:
            clock_increment = tc[1]
    if human_elo_target is not None:
        tm = TimeManager(human_elo_target)
        tm.prev_in_book = in_opening_book(board)
        tc = read_lichess_time_control(page)
        if tc is not None:
            tm.set_time_control(*tc)
            tc_desc = f"{int(tc[0] // 60)}+{int(tc[1])}" if tc[0] >= 60 else f"{int(tc[0])}s+{int(tc[1])}"
        else:
            tc_desc = "auto/clock"
        print(f"Human mode: target ~{human_elo_target} Elo (time control: {tc_desc}).", flush=True)
        human_cfg = (human_elo_target, tm)

    strength_options = (
        stockfish_strength_options(engine, human_elo_target)
        if human_elo_target is not None else None
    )
    if strength_options:
        print(f"Stockfish strength target: {human_elo_target} on the CCRL scale.", flush=True)

    prepared = None
    opponent_started = None
    opponent_think_seconds = None
    search_options = {"brilliant": True} if brilliant else {}
    while not board.is_game_over():
        check_session()
        if not same_lichess_game(page.url, game_id):
            raise MovePreflightMismatch("The browser left the Lichess game page.")
        if lichess_result_visible(page):
            break

        if board.turn != player_color:
            reply = lichess_wait_for_reply(
                page, board, initial_view, expected_game_id=game_id, check_session=check_session
            )
            if reply is None:
                break
            if isinstance(reply, chess.Board):
                board, prepared = reply, None
                opponent_started = opponent_think_seconds = None
                print(f"Resynced with the browser on move {board.fullmove_number}.", flush=True)
                continue
            if opponent_started is not None:
                opponent_think_seconds = time.monotonic() - opponent_started
            print(f"Opponent: {board.san(reply)}", flush=True)
            board.push(reply)
            continue

        view = verified_lichess_view(page, board, initial_view, game_id)
        if view is None:
            break

        def game_active():
            check_session()
            return same_lichess_game(page.url, game_id) and not lichess_result_visible(page)

        think_t0 = time.monotonic()
        move, steps, my_clock_before, info_tag = _choose_move(
            engine,
            board,
            seconds,
            human_cfg,
            lambda: read_lichess_clocks(page, player_color),
            game_active,
            prepared=prepared, clock_expected=True, strength_options=strength_options,
            opponent_think_seconds=opponent_think_seconds,
            clock_increment=clock_increment, search_cap=search_cap,
            **search_options,
        )
        prepared = None
        if move is None:
            break

        san = board.san(move)
        if not submit_lichess_move(page, board, move, view, game_id, steps, check_session):
            break
        opponent_started = time.monotonic()
        move_elapsed = opponent_started - think_t0
        board.push(move)

        label = f"Human ({human_elo_target})" if human_cfg else "Stockfish"
        print(f"{label}: {san}{info_tag}", flush=True)

        if (human_cfg is not None or premove) and not board.is_game_over():
            actual_after, _ = lichess_snapshot(page)
            if actual_after == board.piece_map():
                my_clock_after, _ = read_lichess_clocks(page, player_color)
                if human_cfg is not None:
                    human_cfg[1].observe_post_move(my_clock_before, my_clock_after, move_elapsed)
                if premove or (not strength_options and my_clock_after is not None and my_clock_after > 25):
                    prepared = prepare_reply(engine, board, move, my_clock_after)
                if premove:
                    updated = play_verified_premove(
                        page, board, initial_view, prepared, lambda: lichess_snapshot(page),
                        lambda _: lichess_replay_moves(page), lichess_center, game_active, on_premove,
                    )
                    if updated is not board:
                        board, prepared = updated, None
                        opponent_started = time.monotonic()

    result = lichess_game_result(page, board)
    if result is None and lichess_result_visible(page):
        result = timeout_result(board, player_color, read_lichess_clocks(page, player_color))
    label = player_result(result, player_color)
    if label:
        print(f"Game ended: {label.capitalize()}.", flush=True)
    return result, player_color, human_elo_target


# =========================================================================
# Chrome connection and tab selection
# =========================================================================

def chrome_endpoint(port_file=None):
    if port_file is None:
        port_file = chrome_port_file()
    try:
        port, target = port_file.read_text().split()[:2]
    except (OSError, ValueError) as error:
        raise RuntimeError(
            "In your existing Chrome window, open chrome://inspect/#remote-debugging "
            "and enable remote debugging, then run this command again."
        ) from error
    if not port.isascii() or not port.isdigit() or not 1 <= int(port) <= 65535:
        raise RuntimeError("Chrome's local debugging port is invalid.")
    if not re.fullmatch(r"/devtools/browser/[a-zA-Z0-9-]+", target):
        raise RuntimeError("Chrome's local debugging endpoint is invalid.")
    return f"ws://127.0.0.1:{port}{target}"


def matches_browser_site(url, site):
    if site == "lichess":
        return on_lichess_game(url)
    if site == "chesscom":
        return on_chesscom_game(url)
    return on_chesscom_game(url) or on_lichess_game(url)


def focused_game_tab(pages):
    for page in pages:
        try:
            if page.evaluate("() => document.hasFocus() && !document.hidden") is True:
                return page
        except Error:
            continue
    return None


def select_tab(browser, *, site=None):
    """Select an open game tab on either supported site."""
    pages = [
        page for context in browser.contexts for page in context.pages
        if matches_browser_site(page.url, site)
    ]
    if len(pages) == 1:
        return pages[0]
    if not pages:
        raise RuntimeError(
            "Open a Chess.com or Lichess game in your existing Chrome."
        )
    focused = focused_game_tab(pages)
    if focused is not None and (
        active_lichess_board(focused) if on_lichess_game(focused.url)
        else find_chesscom_board(focused) is not None and active_game_marker(focused)
    ):
        return focused
    active = [
        page for page in pages
        if page is not focused and (active_lichess_board(page) if on_lichess_game(page.url)
            else find_chesscom_board(page) is not None and active_game_marker(page))
    ]
    if len(active) == 1:
        return active[0]
    raise RuntimeError("Leave exactly one active Chess.com or Lichess game tab open and try again.")


def _chesscom_bot_play_button(page):
    """Find the enabled Play button on Chess.com's bot setup screen."""
    if page.locator("#first-time-modal dialog[open]").count():
        return None
    button = page.locator("button.bot-selection-cta-button-button:visible")
    if button.count() == 1 and button.is_enabled(timeout=500):
        return button
    return None


def wait_for_chesscom_confirmation(browser, repeat=False, *, site=None, attach=False):
    """Wait for one eligible Chess.com or Lichess board and confirm it in the terminal."""
    site_name = {"lichess": "Lichess", "chesscom": "Chess.com"}.get(site, "Chess.com or Lichess")
    print(f"Standby. Open a game on {site_name} in Chrome. Press Ctrl-C to stop.", flush=True)
    session = browser.new_browser_cdp_session()
    last_notice = None
    try:
        while browser.is_connected():
            # A browser-level call also delivers tab events when no game tab exists yet.
            session.send("Browser.getVersion")
            pages = [page for context in browser.contexts for page in context.pages
                     if not page.is_closed() and matches_browser_site(page.url, site)]
            focused = focused_game_tab(pages) if len(pages) > 1 else None
            if focused is not None:
                pages.remove(focused)
                pages.insert(0, focused)
            active = []
            for page in pages:
                if on_lichess_game(page.url):
                    if active_lichess_board(page):
                        active.append((page, False))
                        if page is focused:
                            break
                    continue
                if not on_chesscom_game(page.url) or find_chesscom_board(page) is None:
                    continue
                if active_game_marker(page):
                    active.append((page, False))
                    if page is focused:
                        break
                elif repeat and not attach and on_bot_page(page.url) and _chesscom_bot_play_button(page) is not None:
                    active.append((page, True))
            if len(active) == 1:
                (page, ready_to_start), = active
                if attach:
                    return page
                url = page.url
                try:
                    action = "start the repeat session" if repeat else "play"
                    state = "Bot setup ready" if ready_to_start else "Playable board detected"
                    game_id = lichess_game_id(url)
                    display_url = f"https://lichess.org/{game_id}" if game_id else url
                    answer = input(f"{state} at {display_url}. Press Enter to {action}, or type anything to cancel: ")
                except EOFError:
                    return None
                if answer:
                    return None
                session.send("Browser.getVersion")
                if not page.is_closed() and page.url == url:
                    if on_lichess_game(url):
                        if active_lichess_board(page):
                            return page
                    elif find_chesscom_board(page) is not None:
                        if active_game_marker(page):
                            return page
                        if ready_to_start:
                            button = _chesscom_bot_play_button(page)
                            if button is not None:
                                button.click(timeout=1500)
                                deadline = time.monotonic() + 8
                                while time.monotonic() < deadline and on_bot_page(page.url):
                                    if active_game_marker(page):
                                        return page
                                    time.sleep(0.05)
                                print("The bot game did not start. Returning to standby.", flush=True)
                                continue
                print("That board is no longer ready. Returning to standby.", flush=True)
            notice = None
            if len(active) > 1:
                notice = "Multiple playable boards detected. Leave one ready tab open."
            elif repeat and any(on_bot_page(page.url) for page in pages):
                notice = "Bot tab found. Finish the setup or start a game in Chrome."
            elif repeat and any(on_chesscom_player_game(page.url) for page in pages):
                notice = "Chess.com tab found. Start a player game to confirm the repeat session."
            elif repeat and any(on_lichess_game(page.url) for page in pages):
                notice = "Lichess tab found. Start a game to confirm the repeat session."
            if notice and notice != last_notice:
                print(notice, flush=True)
            last_notice = notice
            time.sleep(0.10)
    finally:
        if browser.is_connected():
            session.detach()
    raise RuntimeError("Chrome disconnected while waiting for a board.")


def restart_chesscom_bot(page, check_session, can_start=lambda: True, *,
                         previous_id=None, pending=False, on_request=lambda: None):
    """Return whether a fresh bot game started before the session cutoff."""
    deadline = time.monotonic() + 12
    clicked_rematch = pending and not result_visible(page)
    clicked_play = False
    while time.monotonic() < deadline:
        check_session()
        if not clicked_rematch and not can_start():
            return False
        if clicked_rematch and active_game_marker(page):
            element = find_chesscom_board(page)
            if element is not None:
                pieces, _ = snapshot(element)
                if pieces:
                    board = restore_position(page, pieces, element)
                    if board is not None and board.ply() <= 1:
                        return True
                    if pieces == chess.Board().piece_map() and not result_visible(page):
                        return True

        if not clicked_rematch:
            label = re.compile(r"^(?:Rematch|Play Again|New Game)$", re.IGNORECASE)
        elif not clicked_play and not active_game_marker(page) and not result_visible(page):
            label = re.compile(r"^Play$", re.IGNORECASE)
        else:
            time.sleep(0.2)
            continue
        buttons = [button for button in page.get_by_role("button", name=label).all()
                   if button.is_visible() and button.is_enabled()]
        if len(buttons) == 1:
            check_session()
            if not can_start():
                return False
            buttons[0].click(timeout=1000)
            if clicked_rematch:
                clicked_play = True
            else:
                clicked_rematch = True
                on_request()
        time.sleep(0.2)
    raise RuntimeError("Could not verify a fresh Chess.com bot game after the rematch.")


def _visible_game_buttons(page, label):
    """Find a game action even if its visible text and accessibility name differ."""
    buttons = page.get_by_role("button", name=label).all()
    visible = [button for button in buttons if button.is_visible() and button.is_enabled()]
    if visible:
        return visible
    controls = page.locator("button, a, [role='button']").filter(has_text=label).all()
    return [control for control in controls if control.is_visible() and control.is_enabled()]


def restart_chesscom_player(page, check_session, can_start, *,
                            previous_id=None, pending=False, on_request=lambda: None):
    """Use Chess.com's New Game flow and wait for a distinct active match."""
    if previous_id is None and not pending:
        previous_id = chesscom_game_id(page.url)
    deadline = time.monotonic() + 90
    fallback_at = time.monotonic() + 8
    opened_setup = False
    submitted = pending
    quick_game = re.compile(
        r"^New\s+(?:\d+\s*(?:sec(?:ond)?s?|min(?:ute)?s?)|\d+\s*[+|]\s*\d+)$",
        re.IGNORECASE,
    )
    print("Looking for the next-game button on Chess.com.", flush=True)
    while time.monotonic() < deadline:
        check_session()
        current_id = chesscom_game_id(page.url)
        if current_id is not None and current_id != previous_id:
            if find_chesscom_board(page) is not None and active_game_marker(page):
                return True
            page.wait_for_timeout(250)
            continue
        if not can_start():
            return False

        online_setup = urlsplit(page.url).path.startswith("/play/online")
        if not submitted:
            if opened_setup or online_setup:
                label = re.compile(r"^(?:Start Game|Play)$" if online_setup else r"^Start Game$",
                                   re.IGNORECASE)
                buttons = _visible_game_buttons(page, label) if not result_visible(page) else []
                starts_search = True
            else:
                buttons = _visible_game_buttons(page, quick_game)
                starts_search = bool(buttons)
                if not buttons:
                    buttons = _visible_game_buttons(page, re.compile(
                        r"^(?:New Game|Play Again)$", re.IGNORECASE
                    ))
            for button in buttons:
                check_session()
                if not can_start():
                    return False
                try:
                    button.click(timeout=750)
                except Error:
                    if chesscom_game_id(page.url) != previous_id:
                        opened_setup = True
                        break
                    continue
                opened_setup = True
                if starts_search:
                    submitted = True
                    on_request()
                    print("Next game requested. Waiting for Chess.com to show the new board.", flush=True)
                break
            if (
                not opened_setup and time.monotonic() >= fallback_at
                and chesscom_game_id(page.url) == previous_id and result_visible(page)
            ):
                check_session()
                if not can_start():
                    return False
                print("Opening Play Online to use Chess.com's selected time control.", flush=True)
                page.goto("https://www.chess.com/play/online", wait_until="domcontentloaded", timeout=12000)
                opened_setup = True
        page.wait_for_timeout(250)
    if submitted:
        raise RuntimeError("The next-game button was clicked, but Chess.com never showed a new active board.")
    raise RuntimeError("Could not find a usable next-game control on Chess.com.")


def restart_lichess(page, check_session, can_start, *, previous_id=None, pending=False,
                    on_request=lambda: None):
    """Request a new opponent or a rematch through the finished round."""
    if previous_id is None:
        previous_id = lichess_game_id(page.url)
    control_deadline = time.monotonic() + 90
    next_status_at = time.monotonic() + 60 if pending else None
    retry_at = 0.0
    print("Looking for the next-game button on Lichess.", flush=True)
    while True:
        check_session()
        try:
            current_id = lichess_game_id(page.url)
            if current_id and current_id != previous_id:
                if active_lichess_board(page) or lichess_result_visible(page):
                    return True
            if not can_start():
                return False
            now = time.monotonic()
            if next_status_at is None and now >= control_deadline:
                raise RuntimeError("Could not find a usable next-game control on Lichess.")
            if next_status_at is not None and now >= next_status_at:
                print("Still waiting for Lichess to show the next game.", flush=True)
                next_status_at = now + 60
            if (next_status_at is None and now >= retry_at
                    and current_id == previous_id and lichess_result_visible(page)):
                for selector in ("button.new-opponent", "button.rematch:not(.me)"):
                    button = page.locator(f".round__app .follow-up {selector}:visible").first
                    if button.count() and button.is_enabled(timeout=500):
                        if not can_start():
                            return False
                        button.click(timeout=1500)
                        next_status_at = time.monotonic() + 60
                        on_request()
                        print("Next game requested. Waiting for Lichess to show the new board.",
                              flush=True)
                        break
            page.wait_for_timeout(250)
        except Error as error:
            if time.monotonic() >= retry_at:
                reason = str(error).splitlines()[0]
                print(f"\aNext-game browser check interrupted: {reason} Retrying.",
                      file=sys.stderr, flush=True)
                retry_at = time.monotonic() + 2
            time.sleep(0.25)


def calibrate_repeat_elo(results, elo):
    calibration_games = 10
    if not results or len(results) % calibration_games:
        return elo
    batch_wins = results[-calibration_games:].count("win")
    target_wins = REPEAT_WIN_TARGET_PERCENT * calibration_games / 100
    adjustment = max(-250, min(250, round(100 * (target_wins - batch_wins))))
    target = max(400, min(3000, elo + adjustment))
    if target != elo:
        print(f"Won {batch_wins} of the last {calibration_games}. "
              f"Next target Elo {target} (was {elo}).", flush=True)
    elif adjustment:
        print(f"Target Elo is at the supported limit ({elo}).", flush=True)
    return target


def adjust_lichess_repeat_elo(results, elo, *, minimum=400, trend_after=10):
    """Adjust between games so even short sessions can respond to results."""
    # At the target win rate, the adjustments sum to zero. Draws count as
    # non-wins because the displayed target measures wins per completed game.
    adjustment = REPEAT_WIN_TARGET_PERCENT - (100 if results[-1] == "win" else 0)
    recent = results[-20:]
    if len(recent) >= trend_after:
        win_rate = 100 * recent.count("win") / len(recent)
        trend_adjustment = round(4 * (REPEAT_WIN_TARGET_PERCENT - win_rate))
        adjustment += max(-60, min(60, trend_adjustment))
    target = max(minimum, min(3000, elo + adjustment))
    if target != elo:
        print(f"Session Elo adjustment changed by {target - elo:+d} for the next game.", flush=True)
    elif adjustment:
        print(f"Target Elo is at the supported limit ({elo}).", flush=True)
    return target


def opponent_adjusted_target(rating, baseline, current_elo, *, minimum=400):
    """Translate the session adjustment to a target for this opponent."""
    adjustment = current_elo - baseline
    target = max(minimum, min(3000, rating + REPEAT_OPPONENT_ELO_GAP + adjustment))
    print(f"Opponent Elo {rating}. Target Elo {target} "
          f"(session adjustment {adjustment:+d}).", flush=True)
    return target


def run_chesscom_repeat(page, engine, seconds, elo, games, minutes, *, checkpoint=None,
                        premove=False):
    """Reuse one browser tab and engine across an opted-in Chess.com session."""
    bot_session = on_bot_page(page.url)
    eligible = on_bot_page if bot_session else on_chesscom_player_game
    restart = restart_chesscom_bot if bot_session else restart_chesscom_player
    starting_baseline = elo
    if checkpoint is not None and checkpoint.state["baseline"] is not None:
        starting_baseline = checkpoint.state["baseline"]

    def check_session():
        if page.is_closed() or not eligible(page.url):
            raise MovePreflightMismatch("The repeat session left the selected type of Chess.com game.")

    def play_game(current_elo):
        nonlocal starting_baseline
        def target_for_opponent(rating):
            nonlocal starting_baseline, current_elo
            if starting_baseline is AUTO_ELO:
                starting_baseline = 1600
            if current_elo is AUTO_ELO:
                current_elo = starting_baseline
            return opponent_adjusted_target(rating, starting_baseline, current_elo, minimum=0)

        options = {"premove": True} if premove else {}
        if not bot_session:
            options["opponent_target"] = target_for_opponent
        fallback = current_elo if current_elo is AUTO_ELO else max(0, current_elo)
        result, player, resolved = recover_browser_game(page, lambda: run_chesscom(
            page, engine, seconds, human_elo_target=fallback, check_session=check_session,
            retry_sync=True, **options,
        ))
        if starting_baseline is AUTO_ELO:
            starting_baseline = resolved
        if checkpoint is not None:
            checkpoint.state["baseline"] = None if starting_baseline is AUTO_ELO else starting_baseline
        return result, player, current_elo if current_elo is not AUTO_ELO else resolved

    if checkpoint is not None and bot_session and checkpoint.state["between_games"]:
        if not result_visible(page) and active_game_marker(page):
            checkpoint.save(between_games=False, pending=False)
    def calibrate(results, current_elo):
        minimum = 0 if bot_session else starting_baseline - 3000 - REPEAT_OPPONENT_ELO_GAP
        return adjust_lichess_repeat_elo(results, current_elo, minimum=minimum, trend_after=3)

    return run_browser_repeat(page, elo, games, minutes, play_game, restart, check_session,
                              "Chess.com", calibrate=calibrate, checkpoint=checkpoint)


def resume_lichess_round(page, play_game):
    """Re-enter the same round through the normal board verification path."""
    return recover_browser_game(page, play_game)


def on_lichess_lobby(url):
    parsed = urlsplit(url)
    return (parsed.scheme == "https" and parsed.hostname in {"lichess.org", "www.lichess.org"}
            and parsed.path in {"", "/"})


def repeat_state_directory(site):
    return LICHESS_REPEAT_STATE if site == "lichess" else CHESSCOM_REPEAT_STATE


class RepeatCheckpoint:
    """Persist one repeat session in the project directory."""

    def __init__(self, stack, site="lichess"):
        self.site = site
        self.site_name = "Lichess" if site == "lichess" else "Chess.com"
        self.game_id = lichess_game_id if site == "lichess" else chesscom_game_id
        directory = repeat_state_directory(site)
        directory.mkdir(exist_ok=True)
        lock = stack.enter_context((directory / "lock").open("a"))
        try:
            lock_session(lock)
        except BlockingIOError as error:
            raise RuntimeError(f"A {self.site_name} repeat session is already running.") from error
        self.path = directory / "session.json"
        self.state = {}

    def start(self, args, page):
        elo = None if args.human is AUTO_ELO else args.human
        self.save(
            elo=elo, baseline=elo, games=args.games, seconds=args.seconds,
            deadline=None if args.minutes is None else time.time() + args.minutes * 60,
            results=[], game_id=self.game_id(page.url), between_games=False, pending=False,
            bot=on_bot_page(page.url),
        )

    def load(self):
        try:
            self.state = json.loads(self.path.read_text())
        except FileNotFoundError as error:
            raise RuntimeError(f"No saved {self.site_name} repeat session. Start one with ./play repeat.") from error
        except ValueError as error:
            raise RuntimeError(f"Could not read the saved {self.site_name} repeat session.") from error
        games = self.state["games"]
        if games is not None and len(self.state["results"]) >= games:
            raise RuntimeError("The saved session already reached its game limit.")

    def save(self, **updates):
        self.state.update(updates)
        with tempfile.TemporaryDirectory(dir=self.path.parent) as directory:
            draft = Path(directory) / self.path.name
            draft.write_text(json.dumps(self.state), encoding="utf-8")
            draft.replace(self.path)

    def select_page(self, browser):
        game_id = self.state["game_id"]
        if self.site == "lichess":
            eligible = on_lichess_game
        else:
            eligible = on_bot_page if self.state.get("bot") else on_chesscom_player_game
        pages = [page for context in browser.contexts for page in context.pages if not page.is_closed()]
        matching = [page for page in pages if eligible(page.url) and self.game_id(page.url) == game_id]
        if len(matching) == 1:
            return matching[0]
        if not matching and self.state["between_games"]:
            candidates = [page for page in pages
                          if eligible(page.url) or (self.site == "lichess" and on_lichess_lobby(page.url))]
            if len(candidates) == 1:
                return candidates[0]
        raise RuntimeError(f"Leave one {self.site_name} session tab open to continue.")


def seed_lichess_checkpoint(checkpoint, args):
    """Rebuild a between-games checkpoint from a newest-first Lichess PGN."""
    game_id = lichess_game_id(args.last_game)
    if game_id is None:
        raise RuntimeError("--last-game must be the Lichess URL of the last counted game.")
    if not re.fullmatch(r"\d+-\d+-\d+", args.record):
        raise RuntimeError("--record must be wins-draws-losses, for example 40-2-15.")
    expected = [int(count) for count in args.record.split("-")]
    total = sum(expected)
    if total < 1 or (args.games is not None and args.games <= total):
        raise RuntimeError("Set a game limit greater than the recovered count, or omit it.")
    elo = args.baseline + args.adjustment
    if not 400 <= elo <= 3000:
        raise RuntimeError("The baseline plus adjustment must be between 400 and 3000.")

    results = []
    found = False
    with args.seed_pgn.open(encoding="utf-8-sig") as source:
        while len(results) < total:
            headers = chess.pgn.read_headers(source)
            if headers is None:
                break
            if not found:
                found = lichess_game_id(headers.get("Site", "")) == game_id
                if not found:
                    continue
            result = headers.get("Result")
            if result not in {"1-0", "0-1", "1/2-1/2"}:
                continue
            player = args.user.casefold()
            if headers.get("White", "").casefold() == player:
                color = chess.WHITE
            elif headers.get("Black", "").casefold() == player:
                color = chess.BLACK
            else:
                raise RuntimeError("A game in the recovery PGN does not include the specified username.")
            results.append(player_result(result, color))

    if not found:
        raise RuntimeError("The last counted game was not found in the recovery PGN.")
    actual = [results.count(result) for result in ("win", "draw", "loss")]
    if actual != expected:
        raise RuntimeError(f"Recovery PGN record is {'-'.join(map(str, actual))}, expected {args.record}. "
                           "Check that the file contains the session games in newest-first order.")
    if checkpoint.path.exists() and not args.replace:
        raise RuntimeError("A checkpoint already exists. Pass --replace to overwrite it.")
    checkpoint.save(
        elo=elo, baseline=args.baseline, games=args.games, seconds=1.0,
        deadline=None if args.minutes is None else time.time() + args.minutes * 60,
        results=list(reversed(results)), game_id=game_id, between_games=True, pending=False,
    )
    print(f"Saved {total} completed games ({args.record} W-D-L). Run ./play continue.", flush=True)


def continue_options(argv):
    parser = argparse.ArgumentParser(
        prog="./play continue", description="Resume a Chess.com or Lichess browser repeat session."
    )
    parser.add_argument("--site", choices=("chesscom", "lichess"), help="Choose which saved session to resume")
    parser.add_argument("--eval", action="store_true", help="Show the evaluation bar while the bot plays")
    parser.add_argument("--premove", action=argparse.BooleanOptionalAction, default=True,
                        help="Toggle automatic premoves (enabled by default)")
    parser.add_argument("--seed-pgn", type=Path, help="Rebuild a checkpoint from a newest-first PGN")
    parser.add_argument("--user", help="Lichess username for recovery")
    parser.add_argument("--last-game", help="URL of the last game counted in the old session")
    parser.add_argument("--record", help="Old session record as wins-draws-losses")
    parser.add_argument("--baseline", type=human_elo, help="Old session's starting Elo baseline")
    parser.add_argument("--adjustment", type=int, help="Total Elo adjustment after the last game")
    parser.add_argument("--games", type=int, help="Total game limit, including recovered games")
    parser.add_argument("--minutes", type=positive_seconds, help="Time budget remaining at recovery")
    parser.add_argument("--replace", action="store_true", help="Overwrite an existing checkpoint")
    args = parser.parse_args(argv)
    required = (args.user, args.last_game, args.record, args.baseline, args.adjustment)
    if args.seed_pgn is not None and any(value is None for value in required):
        parser.error("--seed-pgn requires --user, --last-game, --record, --baseline, and --adjustment.")
    if args.seed_pgn is not None and args.site == "chesscom":
        parser.error("--seed-pgn is for recovering older Lichess sessions.")
    if args.seed_pgn is None and (
        any(value is not None for value in (*required, args.games, args.minutes)) or args.replace
    ):
        parser.error("Recovery options require --seed-pgn.")
    return args


def run_lichess_repeat(page, engine, seconds, elo, games, minutes, *, checkpoint=None,
                       premove=False):
    """Reuse the authenticated tab and engine across Lichess rounds."""
    def check_session():
        if page.is_closed() or not (
            on_lichess_game(page.url)
            or on_lichess_lobby(page.url)
        ):
            raise MovePreflightMismatch("The repeat session left the Lichess game or lobby.")

    starting_baseline = elo
    if checkpoint is not None and checkpoint.state["baseline"] is not None:
        starting_baseline = checkpoint.state["baseline"]
    options = {"premove": True} if premove else {}

    def play_game(baseline):
        def play_verified_round():
            nonlocal starting_baseline
            opponent = read_lichess_player_rating(page, "top", profile_fallback=False)
            if opponent is None:
                result, player, resolved = run_lichess(
                    page, engine, seconds, human_elo_target=baseline, check_session=check_session,
                    **options,
                )
                if starting_baseline is AUTO_ELO and resolved is not AUTO_ELO:
                    starting_baseline = resolved
                return result, player, resolved

            if starting_baseline is AUTO_ELO:
                starting_baseline = 1600
            current_baseline = starting_baseline if baseline is AUTO_ELO else baseline
            rating, _ = opponent
            target = opponent_adjusted_target(rating, starting_baseline, current_baseline)
            result, player, _ = run_lichess(
                page, engine, seconds, human_elo_target=target, check_session=check_session,
                **options,
            )
            return result, player, current_baseline

        result = resume_lichess_round(page, play_verified_round)
        if checkpoint is not None:
            checkpoint.state["baseline"] = None if starting_baseline is AUTO_ELO else starting_baseline
        return result

    return run_browser_repeat(page, elo, games, minutes, play_game, restart_lichess,
                              check_session, "Lichess", calibrate=adjust_lichess_repeat_elo,
                              checkpoint=checkpoint)


def run_browser_repeat(page, elo, games, minutes, play_game, restart, check_session, site,
                       *, calibrate=None, checkpoint=None):
    deadline = None if minutes is None else time.monotonic() + minutes * 60
    results = []
    between_games = False
    if checkpoint is not None:
        state = checkpoint.state
        results = state["results"]
        between_games = state["between_games"]
        if state["deadline"] is not None:
            deadline = time.monotonic() + (state["deadline"] - time.time())

    def can_start():
        return deadline is None or time.monotonic() < deadline

    def next_game():
        if checkpoint is None:
            return restart(page, check_session, can_start)
        previous_id = state["game_id"]
        current_id = checkpoint.game_id(page.url)
        return restart(
            page, check_session, can_start, previous_id=previous_id,
            pending=state["pending"] or (
                current_id != previous_id and (current_id is not None or checkpoint.site == "lichess")
            ),
            on_request=lambda: checkpoint.save(pending=True),
        )

    try:
        if between_games:
            if not next_game():
                print("Time limit reached while waiting for the next game.", flush=True)
                return
        while True:
            check_session()
            if checkpoint is not None:
                checkpoint.save(game_id=checkpoint.game_id(page.url), between_games=False, pending=False)
            print(f"Game {len(results) + 1}" + (f" of {games}" if games else ""), flush=True)
            result, player, elo = play_game(elo)
            if result is None:
                raise RuntimeError(f"Could not verify the result of the last {site} game.")
            if result == ABORTED_ROUND:
                print("Round aborted. It does not count toward the game limit or win rate.",
                      flush=True)
            else:
                results.append(player_result(result, player))
                wins = results.count("win")
                rate = f"{wins / len(results):.0%}"
                goal = f", target {REPEAT_WIN_TARGET_PERCENT}%" if calibrate else ""
                print(f"Session win rate: {wins}/{len(results)} ({rate}{goal}).", flush=True)
            reached_game_limit = games is not None and len(results) >= games
            has_time = not reached_game_limit and can_start()
            if calibrate and result != ABORTED_ROUND and has_time:
                elo = calibrate(results, elo)
            if checkpoint is not None:
                checkpoint.save(elo=None if elo is AUTO_ELO else elo, between_games=True)
            if reached_game_limit:
                print("Game limit reached.", flush=True)
                return
            if not has_time:
                break
            if not next_game():
                break
        print("Time limit reached. Finished the current game and stopped.", flush=True)
    finally:
        print(
            f"Session complete. {len(results)} finished, {results.count('win')} won, "
            f"{results.count('draw')} drawn, {results.count('loss')} lost.",
            flush=True,
        )


def select_chesscom_tab_by_url(browser, match_url):
    """Select the Chess.com tab matching *match_url*."""
    target_id = chesscom_game_id(match_url)
    target_path = urlsplit(match_url).path.rstrip("/")
    pages = []
    for context in browser.contexts:
        for page in context.pages:
            if not on_chesscom_game(page.url):
                continue
            if target_id is not None:
                if chesscom_game_id(page.url) == target_id:
                    pages.append(page)
            elif urlsplit(page.url).path.rstrip("/") == target_path:
                pages.append(page)
    if len(pages) == 1:
        return pages[0]
    if not pages:
        raise RuntimeError(f"Open the Chess.com game at {match_url} in your existing Chrome.")
    raise RuntimeError("Found multiple matching Chess.com game tabs. Leave exactly one open.")


def select_lichess_tab(browser, match_url):
    """Select the Lichess tab whose URL matches *match_url*."""
    target_id = lichess_game_id(match_url)
    pages = [
        page for context in browser.contexts for page in context.pages
        if on_lichess_game(page.url) and lichess_game_id(page.url) == target_id
    ]
    if len(pages) == 1:
        return pages[0]
    if not pages:
        raise RuntimeError(
            f"Open the Lichess game at {match_url} in your existing Chrome."
        )
    raise RuntimeError("Found multiple matching Lichess game tabs. Leave exactly one open.")


# =========================================================================
# Entry points
# =========================================================================

def select_brilliant_tab(browser, *, site=None):
    """Prefer the focused game, including when another Chrome window has a board."""
    pages = [page for context in browser.contexts for page in context.pages
             if matches_browser_site(page.url, site)]
    if not pages:
        name = {"chesscom": "Chess.com", "lichess": "Lichess"}.get(site, "Chess.com or Lichess")
        raise RuntimeError(f"Open a {name} game in the connected Chrome window.")
    if len(pages) == 1:
        return pages[0]

    boards = {"visible": [], "hidden": []}
    for page in pages:
        selector = ".cg-wrap cg-board:visible" if on_lichess_game(page.url) else CHESSCOM_BOARD
        try:
            state = page.locator(selector).evaluate_all(
                """boards => !boards.length ? null
                    : document.hasFocus() && !document.hidden ? 'focused' : document.visibilityState"""
            )
        except Error:
            continue
        if state == "focused":
            return page
        if state in boards:
            boards[state].append(page)
    for candidates in boards.values():
        if candidates:
            if len(candidates) == 1:
                return candidates[0]
            break
    raise RuntimeError("Several chess game tabs are open. Focus the board you want or use --site.")


def brilliant_browser_main(argv):
    parser = argparse.ArgumentParser(
        prog="./play brilliant",
        description="Play for sound sacrifices in a Chess.com or Lichess game.",
        epilog="For terminal play and local options, run ./play brilliant --local --help.",
    )
    parser.add_argument("--seconds", type=positive_seconds, default=2.0,
                        help="Maximum search time per move (default: 2 seconds)")
    parser.add_argument("--site", choices=("chesscom", "lichess"),
                        help="Use only game tabs on the selected site")
    parser.add_argument("--eval", action="store_true", help="Show the evaluation bar while the bot plays")
    args = parser.parse_args(argv)
    try:
        endpoint = chrome_endpoint()
        with ExitStack() as stack:
            playwright = stack.enter_context(sync_playwright())
            print("Connecting to Chrome. If Chrome asks to allow debugging, click Allow.", flush=True)
            browser = playwright.chromium.connect_over_cdp(endpoint, timeout=60_000, no_defaults=True)
            print("Chrome connected. Looking for a Chess.com or Lichess board.", flush=True)
            page = select_brilliant_tab(browser, site=args.site)
            if args.eval:
                from stockfish_player.browser_overlay import alongside_game
                stack.enter_context(alongside_game(endpoint, page))
            run_game = run_lichess if on_lichess_game(page.url) else run_chesscom
            with chess.engine.SimpleEngine.popen_uci(stockfish_path()) as engine:
                engine.configure({"Threads": 4, "Hash": 256, "Skill Level": 20,
                                  "UCI_LimitStrength": False})
                recover_browser_game(page, lambda: run_game(page, engine, args.seconds, brilliant=True))
    except KeyboardInterrupt:
        print("\nStopped.", flush=True)
    except (Error, OSError, RuntimeError, chess.engine.EngineError) as error:
        print(f"Stopped: {error}", file=sys.stderr)
        return 1
    return 0


def main():
    argv = sys.argv[1:]
    if argv and argv[0] == "brilliant":
        return brilliant_browser_main(argv[1:])
    continuing = bool(argv and argv[0] == "continue")
    if continuing:
        recovery = continue_options(argv[1:])
        argv = ["repeat"]
    mode = argv.pop(0).lstrip("-") if argv and argv[0] in {"once", "repeat", "--repeat"} else None
    parser = argparse.ArgumentParser(
        prog=f"./play {mode}" if mode else "./play",
        description=__doc__,
        epilog=("Commands: perfect, brilliant, local, assist, demo, once, repeat, continue, overlay, eval, extract."
                if not mode else None),
    )
    parser.add_argument("--premove", action=argparse.BooleanOptionalAction, default=None,
                        help="Toggle automatic browser premoves (enabled by default)")
    parser.add_argument("--site", choices=("chesscom", "lichess"),
                        help="Use only game tabs on the selected site")
    parser.add_argument("--eval", action="store_true", help="Show the evaluation bar while the bot plays")
    if mode:
        parser.set_defaults(seconds=1.0)
        parser.add_argument("--attach", action="store_true",
                            help="Start immediately when an active browser game is detected")
        parser.add_argument("human", nargs="?", default=AUTO_ELO, type=human_elo,
                            metavar="ELO", help="Target Elo. Defaults to the detected account rating.")
        parser.add_argument("--lichess", action="store_true", help="Use a labeled Lichess BOT account")
        parser.add_argument("--opponent", metavar="USERNAME", help="Lichess user to challenge")
        parser.add_argument("--clock", metavar="MIN+INC", help="Time control for Lichess challenges")
    else:
        parser.add_argument("--seconds", type=positive_seconds,
                            help="Search-time cap with --perfect. Otherwise defaults to 1 second.")
        style = parser.add_mutually_exclusive_group()
        style.add_argument("--human", nargs="?", const=AUTO_ELO, type=human_elo, metavar="ELO",
                           help="Human-like play at target Elo (400–3000). "
                                "Omit ELO to read your Chess.com rating.")
        style.add_argument("--perfect", action="store_true",
                           help="Full-strength Stockfish with live-clock time management")
    if mode == "repeat":
        parser.set_defaults(private=None, color=None)
        parser.add_argument("--games", type=int, help="Stop after this many completed games")
        parser.add_argument("--minutes", type=positive_seconds,
                            help="Finish the current game and stop after this many minutes")
    else:
        parser.add_argument("--private", metavar="URL",
                            help="Match URL for private live play (Lichess or Chess.com)")
        parser.add_argument("--color", choices=["white", "black"],
                            help="Your color in --private mode (required with --private)")
    args = parser.parse_args(argv)
    show_eval = recovery.eval if continuing else args.eval
    search_options = {}
    if not mode:
        if args.perfect:
            if args.seconds is not None:
                search_options["search_cap"] = args.seconds
            args.seconds = None
            if args.premove is None:
                args.premove = False
        else:
            args.seconds = args.seconds or 1.0

    if mode and args.lichess:
        if args.attach:
            parser.error("--attach requires browser play.")
        if args.eval:
            parser.error("--eval requires browser play.")
        if args.site:
            parser.error("--site selects browser tabs. Use --lichess by itself for the BOT API.")
        if args.premove is not None:
            parser.error("--premove requires browser play.")
        if args.private or args.color:
            parser.error("--lichess uses the Bot API. Leave out --private and --color.")
        if args.opponent and not re.fullmatch(r"[a-zA-Z0-9_-]{2,30}", args.opponent):
            parser.error("--opponent must be a Lichess username")
        clock = re.fullmatch(r"(\d{1,3})\+(\d{1,2})", args.clock or "3+2")
        if clock is None or not 1 <= int(clock[1]) <= 180 or int(clock[2]) > 60:
            parser.error("--clock must be minutes+increment, e.g. 3+2")
        if args.clock and not args.opponent:
            parser.error("--clock is used with --opponent")
        args.clock = (int(clock[1]) * 60, int(clock[2]))
        if mode == "once":
            args.games, args.minutes = 1, None
    elif mode and (args.opponent or args.clock):
        parser.error("--opponent and --clock require --lichess")

    if mode == "repeat" and args.games is not None and args.games < 1:
        parser.error("--games must be at least 1")

    if args.private and not args.color:
        parser.error("--color is required when using --private")
    if args.color and not args.private:
        parser.error("--color is only used with --private")
    if not mode and args.private and on_lichess_game(args.private) and args.human is AUTO_ELO:
        parser.error("Lichess requires an explicit Elo, e.g. --human 1600.")
    if args.private and not (on_lichess_game(args.private) or on_chesscom_game(args.private)):
        parser.error(
            "The --private URL must be a Lichess or Chess.com game page "
            f"(e.g. https://lichess.org/AbCdEfGh). Got: {args.private}"
        )
    if args.private and args.site and not matches_browser_site(args.private, args.site):
        parser.error("--private URL must match --site")

    try:
        if mode and args.lichess:
            from stockfish_player import lichess_bot
            lichess_bot.run(
                args, lambda: chess.engine.SimpleEngine.popen_uci(stockfish_path()),
                _choose_move, AUTO_ELO, calibrate_repeat_elo,
            )
            return 0
        with ExitStack() as stack:
            checkpoint = None
            if continuing:
                site = recovery.site or "lichess"
                if recovery.site is None and recovery.seed_pgn is None:
                    candidates = [
                        (path.stat().st_mtime_ns, candidate)
                        for candidate in ("lichess", "chesscom")
                        if (path := repeat_state_directory(candidate) / "session.json").exists()
                    ]
                    if candidates:
                        site = max(candidates)[1]
                checkpoint = RepeatCheckpoint(stack, site)
                if recovery.seed_pgn is not None:
                    seed_lichess_checkpoint(checkpoint, recovery)
                    return 0
                checkpoint.load()
            endpoint = chrome_endpoint()
            playwright = stack.enter_context(sync_playwright())
            print("Connecting to Chrome. If Chrome asks to allow debugging, click Allow.",
                  flush=True)
            browser = playwright.chromium.connect_over_cdp(endpoint, timeout=60_000, no_defaults=True)
            if continuing:
                page = checkpoint.select_page(browser)
            elif args.private:
                select = select_lichess_tab if on_lichess_game(args.private) else select_chesscom_tab_by_url
                page = select(browser, args.private)
            elif mode:
                selection = {"site": args.site} if args.site else {}
                if args.attach:
                    selection["attach"] = True
                page = wait_for_chesscom_confirmation(browser, repeat=mode == "repeat", **selection)
                if page is None:
                    return 0
            else:
                page = select_tab(browser, site=args.site)
            if show_eval:
                from stockfish_player.browser_overlay import alongside_game
                stack.enter_context(alongside_game(endpoint, page))
            lichess = checkpoint.site == "lichess" if continuing else on_lichess_game(page.url)
            player_color = (args.color == "white") if args.private else None
            with chess.engine.SimpleEngine.popen_uci(stockfish_path()) as engine:
                engine.configure({"Threads": 4, "Hash": 256, "Skill Level": 20,
                                  "UCI_LimitStrength": False})
                print(engine.id["name"], flush=True)
                if mode == "repeat":
                    if checkpoint is None:
                        checkpoint = RepeatCheckpoint(stack, "lichess" if lichess else "chesscom")
                        checkpoint.start(args, page)
                    else:
                        count = len(checkpoint.state["results"])
                        print(f"Resuming {checkpoint.site_name} repeat with {count} completed games.", flush=True)
                    saved = checkpoint.state
                    elo = AUTO_ELO if saved["elo"] is None else saved["elo"]
                    repeat = run_lichess_repeat if lichess else run_chesscom_repeat
                    premove = recovery.premove if continuing else args.premove is not False
                    repeat(page, engine, saved["seconds"], elo, saved["games"], None,
                           checkpoint=checkpoint, premove=premove)
                elif lichess:
                    recover_browser_game(page, lambda: run_lichess(
                        page, engine, args.seconds, player_color,
                        human_elo_target=args.human,
                        premove=args.premove is not False,
                        **search_options,
                    ))
                else:
                    recover_browser_game(page, lambda: run_chesscom(
                        page, engine, args.seconds,
                        expected_player=player_color if args.private else None,
                        human_elo_target=args.human,
                        premove=args.premove is not False,
                        **search_options,
                    ))
    except KeyboardInterrupt:
        print("\nStopped.", flush=True)
    except (Error, OSError, RuntimeError, chess.engine.EngineError) as error:
        print(f"Stopped: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
