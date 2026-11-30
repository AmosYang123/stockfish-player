"""Human-like chess move selection, complexity analysis, and time management."""
import argparse
import math
import random
import re
from dataclasses import dataclass

import chess
import chess.engine

# ---------------------------------------------------------------------------
# Standard opening main lines (SAN sequences) for faster opening pacing.
# Leaving these lines marks a transition out of familiar theory.
# ---------------------------------------------------------------------------
_OPENING_SAN_LINES = (
    # Open games (1. e4 e5)
    "e4 e5 Nf3 Nc6 Bc4 Bc5 c3 Nf6 d3 d6 O-O",
    "e4 e5 Nf3 Nc6 Bc4 Bc5 b4 Bxb4 c3 Ba5 d4",
    "e4 e5 Nf3 Nc6 Bc4 Nf6 d3 Bc5 c3 d6 O-O",
    "e4 e5 Nf3 Nc6 Bc4 Nf6 Ng5 d5 exd5 Na5 Bb5+ c6 dxc6 bxc6 Be2",
    "e4 e5 Nf3 Nc6 Bb5 a6 Ba4 Nf6 O-O Be7 Re1 b5 Bb3 d6 c3 O-O",
    "e4 e5 Nf3 Nc6 Bb5 a6 Ba4 Nf6 O-O Nxe4 d4 b5 Bb3 d5 dxe5 Be6",
    "e4 e5 Nf3 Nc6 Bb5 Nf6 O-O Nxe4 d4 Nd6 Bxc6 dxc6 dxe5 Nf5",
    "e4 e5 Nf3 Nc6 d4 exd4 Nxd4 Bc5 Be3 Qf6 c3 Nge7",
    "e4 e5 Nf3 Nc6 d4 exd4 Nxd4 Nf6 Nxc6 bxc6 e5 Qe7 Qe2 Nd5",
    "e4 e5 Nf3 Nf6 Nxe5 d6 Nf3 Nxe4 d4 d5 Bd3 Be7 O-O Nc6",
    "e4 e5 Nf3 Nf6 d4 Nxe4 Bd3 d5 Nxe5 Nd7 Nxd7 Bxd7 O-O Bd6",
    "e4 e5 Nf3 d6 d4 exd4 Nxd4 Nf6 Nc3 Be7",
    "e4 e5 Nc3 Nf6 Bc4 Nc6 d3 Bb4",
    "e4 e5 f4 exf4 Nf3 g5 h4 g4 Ne5",
    # Sicilian (1. e4 c5)
    "e4 c5 Nf3 d6 d4 cxd4 Nxd4 Nf6 Nc3 a6 Be3 e5 Nb3 Be6",
    "e4 c5 Nf3 d6 d4 cxd4 Nxd4 Nf6 Nc3 a6 Bg5 e6 f4 Be7 Qf3",
    "e4 c5 Nf3 d6 d4 cxd4 Nxd4 Nf6 Nc3 Nc6 Bg5 e6 Qd2 a6 O-O-O",
    "e4 c5 Nf3 d6 d4 cxd4 Nxd4 Nf6 Nc3 g6 Be3 Bg7 f3 O-O Qd2 Nc6",
    "e4 c5 Nf3 Nc6 d4 cxd4 Nxd4 Nf6 Nc3 e5 Ndb5 d6 Bg5 a6 Na3 b5",
    "e4 c5 Nf3 Nc6 d4 cxd4 Nxd4 g6 c4 Bg7 Be3 Nf6 Nc3 O-O",
    "e4 c5 Nf3 e6 d4 cxd4 Nxd4 a6 Bd3 Bc5 Nb3 Ba7",
    "e4 c5 Nf3 e6 d4 cxd4 Nxd4 Nc6 Nc3 Qc7 Be3 a6",
    "e4 c5 c3 d5 exd5 Qxd5 d4 Nf6 Nf3 Bg4 Be2 e6",
    "e4 c5 c3 Nf6 e5 Nd5 d4 cxd4 Nf3 Nc6 Bc4",
    "e4 c5 Nc3 Nc6 g3 g6 Bg2 Bg7 d3 d6",
    # French (1. e4 e6)
    "e4 e6 d4 d5 Nc3 Bb4 e5 c5 a3 Bxc3+ bxc3 Ne7",
    "e4 e6 d4 d5 Nc3 Nf6 Bg5 Be7 e5 Nfd7 Bxe7 Qxe7",
    "e4 e6 d4 d5 Nc3 dxe4 Nxe4 Nd7 Nf3 Ngf6",
    "e4 e6 d4 d5 Nd2 c5 exd5 exd5 Ngf3 Nc6 Bb5 Bd6",
    "e4 e6 d4 d5 e5 c5 c3 Nc6 Nf3 Qb6 a3",
    "e4 e6 d4 d5 exd5 exd5 Bd3 Bd6 Nf3 Nf6 O-O O-O",
    # Caro-Kann (1. e4 c6)
    "e4 c6 d4 d5 Nc3 dxe4 Nxe4 Bf5 Ng3 Bg6 h4 h6 Nf3 Nd7",
    "e4 c6 d4 d5 Nc3 dxe4 Nxe4 Nf6 Nxf6+ exf6 c3 Bd6 Bd3 O-O",
    "e4 c6 d4 d5 e5 Bf5 Nf3 e6 Be2 c5 Be3",
    "e4 c6 d4 d5 exd5 cxd5 c4 Nf6 Nc3 Nc6 Nf3 Bg4",
    # Scandinavian, Pirc, Modern, Alekhine
    "e4 d5 exd5 Qxd5 Nc3 Qa5 d4 Nf6 Nf3 Bg4 h3 Bh5",
    "e4 d5 exd5 Nf6 d4 Nxd5 Nf3 g6 Be2 Bg7 O-O O-O",
    "e4 d6 d4 Nf6 Nc3 g6 Nf3 Bg7 Be2 O-O O-O",
    "e4 g6 d4 Bg7 Nc3 d6 Nf3",
    "e4 Nf6 e5 Nd5 d4 d6 Nf3 Bg4 Be2",
    # Queen's Gambit & Slav (1. d4 d5)
    "d4 d5 c4 e6 Nc3 Nf6 Bg5 Be7 e3 O-O Nf3 h6 Bh4 b6",
    "d4 d5 c4 e6 Nc3 Nf6 cxd5 exd5 Bg5 Be7 e3 c6 Bd3",
    "d4 d5 c4 e6 Nf3 Nf6 g3 Be7 Bg2 O-O O-O dxc4",
    "d4 d5 c4 c6 Nf3 Nf6 Nc3 dxc4 a4 Bf5 e3 e6 Bxc4 Bb4",
    "d4 d5 c4 c6 Nf3 Nf6 Nc3 e6 Bg5 h6 Bh4 dxc4 e4 g5 Bg3",
    "d4 d5 c4 c6 Nf3 Nf6 e3 Bf5 Nc3 e6 Nh4",
    "d4 d5 c4 dxc4 Nf3 Nf6 e3 e6 Bxc4 c5 O-O a6",
    "d4 d5 Bf4 Nf6 e3 c5 c3 Nc6 Nd2",
    "d4 d5 Nf3 Nf6 Bf4 e6 e3 c5 c3 Nc6 Nbd2",
    # Indian Defenses (1. d4 Nf6)
    "d4 Nf6 c4 e6 Nc3 Bb4 Qc2 O-O a3 Bxc3+ Qxc3",
    "d4 Nf6 c4 e6 Nc3 Bb4 e3 O-O Bd3 d5 Nf3 c5 O-O",
    "d4 Nf6 c4 e6 Nf3 b6 g3 Ba6 b3 Bb4+ Bd2 Be7 Bg2",
    "d4 Nf6 c4 e6 g3 d5 Bg2 Be7 Nf3 O-O O-O dxc4",
    "d4 Nf6 c4 g6 Nc3 Bg7 e4 d6 Nf3 O-O Be2 e5 O-O Nc6",
    "d4 Nf6 c4 g6 Nc3 Bg7 e4 d6 f3 O-O Be3 e5",
    "d4 Nf6 c4 g6 Nc3 d5 cxd5 Nxd5 e4 Nxc3 bxc3 Bg7 Nf3 c5",
    "d4 Nf6 c4 c5 d5 e6 Nc3 exd5 cxd5 d6 e4 g6",
    "d4 Nf6 c4 e6 Nf3 c5 d5 b5",
    "d4 f5 g3 Nf6 Bg2 g6 Nf3 Bg7 O-O O-O",
    # English & Reti
    "c4 e5 Nc3 Nf6 Nf3 Nc6 g3 d5 cxd5 Nxd5 Bg2",
    "c4 c5 Nc3 Nc6 g3 g6 Bg2 Bg7 Nf3 Nf6 O-O O-O",
    "c4 Nf6 Nc3 e6 Nf3 d5 d4 Be7 Bf4 O-O",
    "Nf3 d5 d4 Nf6 c4 e6 g3 Be7 Bg2 O-O O-O",
    "Nf3 d5 c4 d4 e3 Nc6 exd4 Nxd4 Nxd4 Qxd4",
)


def _build_opening_prefixes():
    prefixes = {()}
    for line in _OPENING_SAN_LINES:
        board = chess.Board()
        uci_seq = []
        for token in line.split():
            move = board.parse_san(token)
            board.push(move)
            uci_seq.append(move.uci())
            prefixes.add(tuple(uci_seq))
    return frozenset(prefixes)


OPENING_PREFIXES = _build_opening_prefixes()

PIECE_VALUES = {
    chess.PAWN: 1,
    chess.KNIGHT: 3,
    chess.BISHOP: 3,
    chess.ROOK: 5,
    chess.QUEEN: 9,
    chess.KING: 0,
}

_TC_PATTERNS = (
    # "3+2", "3 + 2", "3 | 2", "10|0", "1/2+0", "½+0", "0.5+0"
    re.compile(r"(?P<base>\d+(?:\.\d+)?|[½¼])\s*(?:min(?:utes?)?)?\s*[+|]\s*(?P<inc>\d+(?:\.\d+)?)"),
    # "30s+2" or "30 sec | 0"
    re.compile(r"(?P<base>\d+)\s*(?:s|sec|secs|seconds)\s*[+|]\s*(?P<inc>\d+)"),
    # "10 min" / "5 minutes"
    re.compile(r"(?P<base>\d+)\s*min(?:ute)?s?\b", re.IGNORECASE),
)

_CLOCK_HMS = re.compile(r"^\s*(\d+):(\d{1,2}):(\d{1,2})\s*$")
_CLOCK_MS = re.compile(r"^\s*(\d+):(\d{1,2}(?:\.\d+)?)\s*$")
_CLOCK_SEC = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*s?\s*$", re.IGNORECASE)


def human_elo(value):
    """Argparse type validator for target human Elo (400..3000)."""
    try:
        elo = int(value)
    except ValueError as err:
        raise argparse.ArgumentTypeError("Enter an integer Elo rating (400–3000).") from err
    if not 400 <= elo <= 3000:
        raise argparse.ArgumentTypeError("Elo must be between 400 and 3000.")
    return elo


# ---------------------------------------------------------------------------
# Score / Win-Probability helpers
# ---------------------------------------------------------------------------

def score_to_cp(score, pov_color):
    """Convert a python-chess PovScore to centipawns from *pov_color*'s POV."""
    relative = score.pov(pov_color)
    if relative.is_mate():
        mate = relative.mate()
        sign = 1 if (mate and mate > 0) else -1
        dist = abs(mate) if mate else 1
        return sign * (10000 - min(dist, 99) * 50)
    cp = relative.score()
    return 0 if cp is None else cp


def cp_to_win_pct(cp):
    """Convert centipawns to Lichess empirical Win% (0..100)."""
    clamped = max(-4000.0, min(4000.0, float(cp)))
    return 100.0 / (1.0 + math.exp(-0.00368208 * clamped))


def mate_distance(score, pov_color):
    """Return positive mate-in-N from *pov_color*'s POV, or None."""
    relative = score.pov(pov_color)
    if relative.is_mate():
        m = relative.mate()
        if m is not None and m > 0:
            return m
    return None


@dataclass(frozen=True)
class CandidateMove:
    move: chess.Move
    cp: int
    win_pct: float
    mate_in: int = None


@dataclass(frozen=True)
class PositionProfile:
    phase: str
    legal_count: int
    in_book: bool
    left_book: bool
    is_forced: bool
    is_obvious_recapture: bool
    is_mate_in_one: bool
    tension: float
    choice_entropy: float
    only_move_difficulty: float
    depth_disagreement: bool
    criticality: float
    complexity: float
    is_obvious_capture: bool = False
    shallow_move: chess.Move = None


# ---------------------------------------------------------------------------
# Opening & Position Complexity Analysis
# ---------------------------------------------------------------------------

def in_opening_book(board):
    """Return True if *board*'s move history lies on a known opening main line."""
    if not board.move_stack:
        return board.fen() == chess.STARTING_FEN
    key = tuple(m.uci() for m in board.move_stack)
    return key in OPENING_PREFIXES


def non_king_material(board):
    """Sum of piece values (both sides, excluding kings)."""
    total = 0
    for piece in board.piece_map().values():
        total += PIECE_VALUES.get(piece.piece_type, 0)
    return total


def game_phase(board):
    """Classify the current position as opening, middlegame, or endgame."""
    mat = non_king_material(board)
    if mat <= 22:
        return "endgame"
    if board.ply() <= 14 and mat >= 54:
        return "opening"
    return "middlegame"


def board_tension(board):
    """Estimate tactical tension [0..1] from hanging/attacked pieces and checks."""
    turn = board.turn
    opp = not turn
    hanging = 0.0
    captures = 0
    checks = 0
    advanced_pawns = 0

    for sq, piece in board.piece_map().items():
        if piece.piece_type == chess.KING:
            continue
        if piece.piece_type == chess.PAWN:
            rank = chess.square_rank(sq)
            if (piece.color and rank >= 5) or (not piece.color and rank <= 2):
                advanced_pawns += 1
            continue
        enemy = not piece.color
        attackers = board.attackers(enemy, sq)
        if not attackers:
            continue
        defenders = board.attackers(piece.color, sq)
        min_atk = min(PIECE_VALUES[board.piece_at(a).piece_type] for a in attackers)
        val = PIECE_VALUES[piece.piece_type]
        if not defenders:
            hanging += 1.2 if piece.color == turn else 0.9
        elif min_atk < val:
            hanging += 1.0
        else:
            hanging += 0.45

    for move in board.legal_moves:
        if board.is_capture(move):
            captures += 1
        if board.gives_check(move):
            checks += 1

    # King-zone attackers (squares around our king)
    our_king = board.king(turn)
    king_pressure = 0
    if our_king is not None:
        kf, kr = chess.square_file(our_king), chess.square_rank(our_king)
        for df in (-1, 0, 1):
            for dr in (-1, 0, 1):
                if 0 <= kf + df <= 7 and 0 <= kr + dr <= 7:
                    ksq = chess.square(kf + df, kr + dr)
                    if board.is_attacked_by(opp, ksq):
                        king_pressure += 1

    raw = (
        0.22 * min(hanging, 4.0)
        + 0.04 * min(captures, 6)
        + 0.08 * min(checks, 4)
        + 0.05 * min(king_pressure, 5)
        + 0.07 * min(advanced_pawns, 3)
        + (0.18 if board.is_check() else 0.0)
    )
    return max(0.0, min(1.0, raw))


def analyze_complexity(
    board,
    candidates,
    shallow_candidates=None,
    prev_in_book=False,
):
    """Compute a PositionProfile describing cognitive load & tactical complexity."""
    legal_count = board.legal_moves.count()
    phase = game_phase(board)
    book_now = in_opening_book(board)
    left_book = prev_in_book and not book_now
    is_forced = legal_count == 1

    tension = board_tension(board)

    if not candidates:
        return PositionProfile(
            phase=phase,
            legal_count=legal_count,
            in_book=book_now,
            left_book=left_book,
            is_forced=is_forced,
            is_obvious_recapture=False,
            is_mate_in_one=False,
            tension=tension,
            choice_entropy=0.0,
            only_move_difficulty=0.0,
            depth_disagreement=False,
            criticality=0.5,
            complexity=tension,
        )

    best = candidates[0]
    is_mate_in_one = best.mate_in == 1

    last_move = board.move_stack[-1] if board.move_stack else None
    second_gap = (best.win_pct - candidates[1].win_pct) if len(candidates) >= 2 else 100.0
    is_obvious_recapture = bool(
        last_move is not None
        and best.move.to_square == last_move.to_square
        and board.is_capture(best.move)
        and second_gap >= 10.0
    )
    is_obvious_capture = False
    if board.is_capture(best.move) and best.move.promotion is None:
        victim = board.piece_type_at(best.move.to_square) or chess.PAWN
        attacker = board.piece_type_at(best.move.from_square)
        after_capture = board.copy(stack=False)
        after_capture.push(best.move)
        can_recapture = any(
            reply.to_square == best.move.to_square
            for reply in after_capture.generate_legal_captures()
        )
        gain = PIECE_VALUES[victim] - (PIECE_VALUES[attacker] if can_recapture else 0)
        is_obvious_capture = gain >= 2 or (gain > 0 and second_gap >= 10.0)

    # Choice ambiguity: how many reasonable alternatives sit within 4% Win% of best?
    close_moves = sum(1 for c in candidates[1:] if best.win_pct - c.win_pct <= 4.0)
    choice_entropy = min(1.0, close_moves / 3.5)

    # Shallow vs deep disagreement (horizon tactic detector)
    depth_disagreement = False
    if shallow_candidates:
        sh = shallow_candidates[0]
        if sh.move != best.move and abs(sh.win_pct - best.win_pct) >= 4.0:
            depth_disagreement = True
        elif abs(sh.win_pct - best.win_pct) >= 8.0:
            depth_disagreement = True

    # A capture that only works after seeing deeper tactics still deserves a think.
    if depth_disagreement and shallow_candidates[0].move != best.move:
        is_obvious_capture = False
        is_obvious_recapture = False

    # Non-obvious "only move": a substantial drop to the next-best move.
    only_move_difficulty = 0.0
    if (
        len(candidates) >= 2
        and best.win_pct >= 35.0
        and second_gap >= 8.0
        and not (is_obvious_capture or is_obvious_recapture or is_mate_in_one or is_forced)
    ):
        only_move_difficulty = min(1.0, (second_gap - 5.0) / 22.0)

    # Game criticality: peaks around equal/unclear positions (~50% win)
    dist_from_equal = abs(best.win_pct - 50.0) / 50.0  # 0 at equal, 1 at +/-inf
    criticality = max(0.25, 1.0 - 0.72 * (dist_from_equal ** 1.4))

    if is_forced or is_mate_in_one:
        complexity = 0.05
    elif is_obvious_capture or is_obvious_recapture:
        complexity = min(0.30, 0.15 + 0.25 * tension)
    elif book_now and abs(best.cp) < 120:
        complexity = 0.15 + 0.15 * choice_entropy
    else:
        complexity = (
            0.34 * tension
            + 0.26 * choice_entropy
            + 0.24 * only_move_difficulty
            + (0.24 if depth_disagreement else 0.0)
            + (0.14 if left_book else 0.0)
        )
        complexity = max(0.10, min(1.0, complexity * (0.55 + 0.45 * criticality)))

    return PositionProfile(
        phase=phase,
        legal_count=legal_count,
        in_book=book_now,
        left_book=left_book,
        is_forced=is_forced,
        is_obvious_recapture=is_obvious_recapture,
        is_mate_in_one=is_mate_in_one,
        tension=tension,
        choice_entropy=choice_entropy,
        only_move_difficulty=only_move_difficulty,
        depth_disagreement=depth_disagreement,
        criticality=criticality,
        complexity=complexity,
        is_obvious_capture=is_obvious_capture,
        shallow_move=shallow_candidates[0].move if shallow_candidates else None,
    )


# ---------------------------------------------------------------------------
# Elo-Calibrated Move Selection
# ---------------------------------------------------------------------------

def elo_search_depth(elo, my_clock=None):
    """Target Stockfish analysis depth scaled by the requested Elo."""
    # Maps 400 -> 4, 1200 -> 8, 1600 -> 10, 2000 -> 13, 2400 -> 15, 2800 -> 17
    depth = round(4 + (elo - 400) * 13 / 2400)
    depth = max(4, min(18, depth))
    if my_clock is not None:
        if my_clock < 5.0:
            depth = min(depth, 5)
        elif my_clock < 12.0:
            depth = min(depth, 7)
        elif my_clock < 25.0:
            depth = min(depth, 10)
    return depth


def elo_error_params(elo):
    """Return ``(temperature_wpl, max_wpl)`` scaled by the requested Elo."""
    # Heuristic win-probability loss targets. These are move-selection inputs,
    # not measured ratings:
    #   800  -> temp ~ 7.5%, max_wpl ~ 30% (ACPL ~75-95)
    #   1200 -> temp ~ 4.2%, max_wpl ~ 20% (ACPL ~50-70)
    #   1600 -> temp ~ 2.1%, max_wpl ~ 12% (ACPL ~30-48)
    #   2000 -> temp ~ 0.95%, max_wpl ~ 6.5% (ACPL ~18-30)
    #   2400 -> temp ~ 0.42%, max_wpl ~ 3.2% (ACPL ~9-18)
    #   2800 -> temp ~ 0.16%, max_wpl ~ 1.5%
    norm = (elo - 400) / 400.0  # 0 at 400 .. 6 at 2800
    temperature = 12.5 * math.exp(-0.71 * norm)
    max_wpl = 42.0 * math.exp(-0.54 * norm)
    return max(0.10, temperature), max(1.0, max_wpl)


def select_human_move(candidates, profile, elo, my_clock=None, rng=None):
    """Pick a human-like move from MultiPV *candidates* scaled by the requested Elo."""
    if not candidates:
        return None
    if len(candidates) == 1 or profile.is_forced:
        return candidates[0].move

    rng = rng or random
    best = candidates[0]

    # Humans above 750 almost always spot Mate in 1 immediately.
    if profile.is_mate_in_one and elo >= 750:
        return best.move
    if profile.is_obvious_capture or profile.is_obvious_recapture:
        return best.move

    base_temp, base_max_wpl = elo_error_params(elo)

    # Adjust temperature realistically by position traits & clock pressure
    temp_scale = 1.0
    if profile.in_book and elo >= 1100:
        temp_scale *= 0.45
    else:
        temp_scale *= 0.65 + 0.95 * profile.complexity
        if profile.depth_disagreement and elo < 2300:
            temp_scale *= 1.25

    time_pressure = 0.0
    if my_clock is not None:
        if my_clock < 5.0:
            time_pressure = 1.0
        elif my_clock < 12.0:
            time_pressure = 0.6
        elif my_clock < 25.0:
            time_pressure = 0.25
    temp_scale *= 1.0 + 0.85 * time_pressure

    temp = max(0.08, base_temp * temp_scale)
    max_wpl = base_max_wpl * (1.0 + 0.45 * profile.complexity + 0.6 * time_pressure)
    # Win probability saturates in winning positions. Keep a centipawn guard
    # so a large material giveaway does not look free when far ahead.
    max_cp_loss = max(60, 280 - (elo - 400) / 10) + 35 * time_pressure

    # Filter to humanly plausible candidates (keep best move always)
    eligible = [best]
    for cand in candidates[1:]:
        wpl = max(0.0, best.win_pct - cand.win_pct)
        if wpl <= max_wpl and (best.mate_in or best.cp - cand.cp <= max_cp_loss):
            eligible.append(cand)

    if len(eligible) == 1:
        return best.move

    weights = []
    for cand in eligible:
        wpl = max(0.0, best.win_pct - cand.win_pct)
        weight = math.exp(-wpl / temp)
        # Favor the move spotted by the quick search when it holds up reasonably well.
        if profile.depth_disagreement and cand.move == profile.shallow_move:
            weight *= 1.0 + 3.0 * max(0.0, min(1.0, (2300 - elo) / 1500))
        weights.append(weight)

    return rng.choices([c.move for c in eligible], weights=weights, k=1)[0]


def analyze_candidates(engine, board, depth, multipv=6, time_cap=0.8):
    """Run Stockfish MultiPV analysis and return sorted CandidateMove list."""
    k = min(multipv, board.legal_moves.count())
    if k == 0:
        return []
    limit = chess.engine.Limit(depth=depth, time=time_cap)
    infos = engine.analyse(board, limit, multipv=k)
    if isinstance(infos, dict):
        infos = [infos]
    turn = board.turn
    candidates = []
    seen = set()
    for info in infos:
        pv = info.get("pv")
        score = info.get("score")
        if not pv or score is None:
            continue
        move = pv[0]
        if move in seen:
            continue
        seen.add(move)
        cp = score_to_cp(score, turn)
        candidates.append(
            CandidateMove(
                move=move,
                cp=cp,
                win_pct=cp_to_win_pct(cp),
                mate_in=mate_distance(score, turn),
            )
        )
    candidates.sort(key=lambda c: c.cp, reverse=True)
    return candidates


# ---------------------------------------------------------------------------
# Clock Parsing & Time Management
# ---------------------------------------------------------------------------

def parse_clock_text(text):
    """Parse a digital chess clock string into seconds, or None if unreadable."""
    if not text:
        return None
    cleaned = text.strip()
    if any(word in cleaned.lower() for word in ("day", "hour", "week", "∞")):
        return None
    if m := _CLOCK_HMS.match(cleaned):
        return int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3])
    if m := _CLOCK_MS.match(cleaned):
        return int(m[1]) * 60 + float(m[2])
    if m := _CLOCK_SEC.match(cleaned):
        return float(m[1])
    return None


def parse_time_control(text):
    """Extract ``(base_seconds, increment_seconds)`` from a UI string, or None."""
    if not text:
        return None
    for pat in _TC_PATTERNS:
        m = pat.search(text)
        if not m:
            continue
        raw_base = m.group("base")
        if raw_base == "½":
            base = 30.0
        elif raw_base == "¼":
            base = 15.0
        elif "s" in pat.pattern and "min" not in pat.pattern:
            base = float(raw_base)
        else:
            base = float(raw_base) * 60.0
        inc = float(m.group("inc")) if "inc" in m.groupdict() and m.group("inc") else 0.0
        if base > 0:
            return base, inc
    return None


class TimeManager:
    """Tracks time control, clocks, and human pacing across a live game."""

    COMMON_BASES = (30, 60, 120, 180, 300, 600, 900, 1200, 1800, 2700, 3600)
    COMMON_INCS = (0, 1, 2, 3, 5, 10, 15, 30)

    def __init__(self, elo, base_seconds=None, increment_seconds=None):
        self.elo = elo
        self.base_seconds = base_seconds
        self.increment_seconds = increment_seconds
        self.prev_in_book = True
        self.last_my_clock = None
        self.last_opp_clock = None

    def set_time_control(self, base_seconds, increment_seconds):
        """Record an explicitly detected time control."""
        if base_seconds and base_seconds > 0:
            self.base_seconds = float(base_seconds)
            self.increment_seconds = float(increment_seconds or 0.0)

    def _snap_base(self, observed):
        for preset in self.COMMON_BASES:
            if abs(observed - preset) <= max(2.0, 0.03 * preset):
                return float(preset)
        return float(observed)

    def _snap_inc(self, observed_delta):
        for inc in self.COMMON_INCS:
            if abs(observed_delta - inc) <= 0.65:
                return float(inc)
        return max(0.0, round(observed_delta))

    def observe_pre_think(self, ply, my_clock, opp_clock):
        """Update inferred base time when observing clocks before thinking."""
        if my_clock is not None:
            if self.base_seconds is None and ply <= 2:
                self.base_seconds = self._snap_base(my_clock)
            self.last_my_clock = my_clock
        if opp_clock is not None:
            self.last_opp_clock = opp_clock

    def observe_post_move(self, my_clock_before, my_clock_after, elapsed):
        """Infer increment from clock delta across our own move."""
        if (
            self.increment_seconds is None
            and my_clock_before is not None
            and my_clock_after is not None
        ):
            # After move, remaining ≈ before - elapsed + inc
            delta = my_clock_after - (my_clock_before - elapsed)
            if -0.4 <= delta <= 32.0:
                inferred = self._snap_inc(max(0.0, delta))
                self.increment_seconds = inferred

    def category(self, my_clock=None):
        """Classify game speed as bullet, blitz, rapid, or classical."""
        base = self.base_seconds or (my_clock if my_clock is not None else 600.0)
        inc = self.increment_seconds or 0.0
        total = base + 40.0 * inc
        if total < 180:
            return "bullet"
        if total < 600:
            return "blitz"
        if total < 1800:
            return "rapid"
        return "classical"

    def compute_think_time(self, board, profile, my_clock=None, opp_clock=None, rng=None):
        """Return target human reaction time in seconds for the current move."""
        rng = rng or random

        obvious = (
            profile.is_forced or profile.is_mate_in_one
            or profile.is_obvious_capture or profile.is_obvious_recapture
        )

        base = self.base_seconds or (max(120.0, my_clock) if my_clock is not None else 600.0)
        inc = self.increment_seconds or 0.0

        # Estimate remaining moves to allocate budget smoothly across phases
        if profile.phase == "opening":
            est_moves = max(30, 48 - board.fullmove_number)
        elif profile.phase == "middlegame":
            est_moves = max(22, 42 - board.fullmove_number)
        else:
            est_moves = max(14, 28 - max(0, board.fullmove_number - 30))

        if my_clock is not None:
            reserve = min(max(2.5, 0.06 * base), 20.0)
            usable = max(0.4, my_clock - reserve)
            avg_move = min(usable / est_moves + 0.70 * inc, 0.024 * base + 0.85 * inc)
        else:
            # Untimed game (e.g. No Timer bot): natural ~2.6s baseline
            avg_move = 2.6

        if obvious:
            mult = 0.0
        elif profile.in_book:
            if board.ply() < 4:
                mult = rng.uniform(0.18, 0.34)
            else:
                mult = rng.uniform(0.28, 0.52)
        else:
            mult = 0.18 + 4.6 * profile.complexity ** 2
            if profile.left_book:
                mult += 0.30
            if profile.depth_disagreement:
                mult += 0.60

        # Elo slightly shapes patience in complex spots
        if self.elo < 1200:
            mult *= 0.85
        elif self.elo >= 1900 and profile.complexity > 0.5:
            mult *= 1.12

        # Nudge faster if trailing opponent noticeably on clock with no increment
        if (
            my_clock is not None
            and opp_clock is not None
            and inc <= 0.5
            and my_clock < opp_clock * 0.65
        ):
            mult *= 0.75

        if obvious:
            if profile.is_forced:
                target = rng.triangular(0.10, 0.32, 0.16)
            elif profile.is_obvious_recapture:
                target = rng.triangular(0.18, 0.55, 0.28)
            else:
                target = rng.triangular(0.25, 0.72, 0.38)
        else:
            # Ordinary decisions range from a quick instinct to a second look.
            # Difficult positions keep a higher minimum so they still feel deliberate.
            if profile.in_book:
                pace = rng.uniform(0.24, 2.1)
            elif profile.complexity >= 0.55:
                pace = rng.uniform(0.75, 2.0)
            else:
                pace = rng.uniform(0.24, 2.85)
            target = avg_move * mult * pace

        # Hard clock safety bounds & last-seconds rush (leave buffer for network/UI lag)
        if my_clock is not None:
            if my_clock <= 4.0:
                max_t = max(0.08, min(0.35, 0.09 * my_clock + 0.10 * inc))
                return max(0.08, min(target, max_t * rng.uniform(0.65, 1.0)))
            if my_clock <= 10.0:
                max_t = max(0.22, min(0.95, 0.08 * my_clock + 0.18 * inc))
                return max(0.14, min(target, max_t * rng.uniform(0.75, 1.0)))
            if my_clock <= 22.0 and inc <= 1.0:
                max_t = max(0.45, 0.12 * my_clock)
                return max(0.22, min(target, max_t * rng.uniform(0.70, 1.0)))
            hard_cap = min(0.14 * my_clock, max(3.5, avg_move * 5.5), 36.0)
        else:
            hard_cap = 18.0

        # Compress the upper tail smoothly so hard positions do not all hit the same delay.
        knee = 0.65 * hard_cap
        if target > knee:
            headroom = hard_cap - knee
            target = knee - headroom * math.expm1(-(target - knee) / headroom)
        return max(0.18, target)


# ---------------------------------------------------------------------------
# Preparing a Reply While the Opponent Thinks
# ---------------------------------------------------------------------------

def prepare_reply(engine, board, our_last_move, my_clock):
    """Return a likely opponent move and our prepared reply, if there is one."""
    if board.is_game_over():
        return None
    count = board.legal_moves.count()
    candidates = analyze_candidates(engine, board, depth=6, multipv=min(2, count), time_cap=0.10)
    if not candidates or (count > 1 and len(candidates) < 2):
        return None

    expected = candidates[0].move
    recapture_square = our_last_move.to_square
    capturing_our_piece = expected.to_square == recapture_square and board.is_capture(expected)
    clear_favorite = count == 1 or candidates[0].win_pct - candidates[1].win_pct >= 8.0
    if not (capturing_our_piece or clear_favorite):
        return None

    board.push(expected)
    try:
        if board.is_game_over():
            return None
        time_cap = 0.05 if my_clock is not None and my_clock < 5 else 0.08
        replies = analyze_candidates(engine, board, depth=6, multipv=2, time_cap=time_cap)
        if not replies:
            return None
        response = replies[0].move
        clear_recapture = response.to_square == recapture_square and (
            len(replies) == 1 or replies[0].win_pct - replies[1].win_pct >= 4.0
        )
        if clear_favorite or clear_recapture:
            return expected, response
    finally:
        board.pop()
    return None
