"""Select entertaining moves within a bounded loss of engine evaluation."""

import time
from dataclasses import dataclass

import chess
import chess.engine


MATERIAL = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3,
            chess.ROOK: 5, chess.QUEEN: 9}
MIN_SEARCH_DEPTH = 8
DECISIVE_SCORE = chess.engine.Cp(300)


@dataclass(frozen=True)
class Choice:
    move: chess.Move
    label: str = "best move"
    cost: float = 0.0
    piece: str = ""
    acceptance: str = ""

    def describe(self):
        if self.label == "best move":
            return self.label
        details = [self.label, f"{self.cost:.2f} pawns below best"]
        if self.piece:
            details.append(f"offers a {self.piece} ({self.acceptance})")
        return " · ".join(details)


def material_balance(board, side):
    return sum(value * (len(board.pieces(piece, side)) - len(board.pieces(piece, not side)))
               for piece, value in MATERIAL.items())


def offered_captures(board, move):
    """Find captures made available by this move, including discovered attacks."""
    before = board.copy(stack=False)
    before.push(chess.Move.null())
    after = board.copy()
    after.push(move)
    captures = []
    for reply in after.generate_legal_captures():
        piece = after.piece_type_at(reply.to_square)
        if piece is None or piece in (chess.KING, chess.PAWN):
            continue
        if reply.to_square == move.to_square or not before.is_legal(reply):
            captures.append((piece, reply))
    captures.sort(key=lambda offer: -MATERIAL[offer[0]])
    return after, captures


def sacrifice_line(after, pv, side, initial_material):
    """Check that accepting leaves a real deficit or leads directly to mate."""
    if not pv:
        return False
    line = after.copy(stack=False)
    line.push(pv[0])
    if initial_material - material_balance(line, side) < 2:
        return False
    for reply in pv[1:4]:
        line.push(reply)
    if line.is_checkmate() and line.turn != side:
        return True
    # Two moves by the sacrificing side give ordinary recaptures time to resolve.
    return len(pv) >= 4 and initial_material - material_balance(line, side) >= 2


def analysed_lines(engine, board, seconds, count, *, roots=None):
    if seconds < 0.02:
        return []
    options = {"root_moves": roots} if roots is not None else {}
    infos = engine.analyse(board, chess.engine.Limit(time=seconds), multipv=count, **options)
    return [info for info in infos
            if info.get("score") is not None and info.get("pv")
            and info["pv"][0] in board.legal_moves
            and not (info.get("upperbound") or info.get("lowerbound"))]


def score(info, side):
    return info["score"].pov(side)


def cost_in_pawns(best, candidate):
    if candidate >= best:
        return 0.0
    if best.is_mate() or candidate.is_mate():
        return float("inf")
    return (best.score() - candidate.score()) / 100


def has_tactical_payoff(after, info, side):
    if score(info, side) > chess.engine.Cp(0) and score(info, side).is_mate():
        return True
    line = after.copy(stack=False)
    before = material_balance(line, side)
    for move in info["pv"][:4]:
        line.push(move)
    return len(info["pv"]) >= 4 and material_balance(line, side) - before >= 2


def choose_brilliant(engine, board, seconds):
    """Use the same selector for local and browser games."""
    legal = list(board.legal_moves)
    if not legal:
        return None
    if len(legal) == 1 or seconds < 0.02:
        return Choice(legal[0])
    if seconds < 0.20:
        move = engine.play(board, chess.engine.Limit(time=seconds)).move
        return Choice(move if move in board.legal_moves else legal[0])

    deadline = time.monotonic() + seconds
    side = board.turn
    initial_material = material_balance(board, side)
    initial = analysed_lines(engine, board, seconds * 0.60, min(8, len(legal)))
    if not initial:
        remaining = deadline - time.monotonic()
        if remaining >= 0.02:
            move = engine.play(board, chess.engine.Limit(time=remaining)).move
            if move in board.legal_moves:
                return Choice(move)
        return Choice(legal[0])
    initial.sort(key=lambda info: score(info, side), reverse=True)
    fallback = Choice(initial[0]["pv"][0])
    best_score = score(initial[0], side)
    if best_score < chess.engine.Cp(-75):
        return fallback

    prospects = []
    for info in initial:
        move = info["pv"][0]
        value = score(info, side)
        if value < chess.engine.Cp(-75) or cost_in_pawns(best_score, value) > 0.65:
            continue
        after, captures = offered_captures(board, move)
        if move != fallback.move or captures:
            prospects.append((move, after, captures))
    prospects.sort(key=lambda prospect: bool(prospect[2]), reverse=True)
    prospects = prospects[:2]
    if not prospects:
        return fallback
    roots = list(dict.fromkeys([fallback.move, *(move for move, _, _ in prospects)]))
    verified = analysed_lines(engine, board, (deadline - time.monotonic()) / 2,
                              len(roots), roots=roots)
    verified = {info["pv"][0]: info for info in verified if info.get("depth", 0) >= MIN_SEARCH_DEPTH}
    if verified.keys() != set(roots):
        return fallback
    best = max(verified.values(), key=lambda info: score(info, side))
    best_score = score(best, side)
    fallback = Choice(best["pv"][0])

    sacrifices = []
    gambles = []
    for index, (move, after, captures) in enumerate(prospects):
        value = score(verified[move], side)
        cost = cost_in_pawns(best_score, value)
        if cost > 0.65 or value < chess.engine.Cp(-75) or after.is_game_over():
            continue
        other_winning = any(info["pv"][0] != move and score(info, side) >= DECISIVE_SCORE
                            for info in [*initial, *verified.values()])
        remaining = (deadline - time.monotonic()) / (len(prospects) - index)
        probe_deadline = time.monotonic() + remaining
        sound = value >= chess.engine.Cp(-50) and cost <= 0.35 and not other_winning
        gamble = move != fallback.move and best_score < DECISIVE_SCORE
        offer = None
        if captures and (sound or gamble):
            # Verify up to two ways of accepting. Restrict the reply search so an
            # opponent declining the offer does not hide the material sacrifice.
            offers = {reply: piece for piece, reply in captures[:2]}
            lines = analysed_lines(engine, after, remaining * 0.65, len(offers), roots=list(offers))
            for info in lines:
                pv = info["pv"]
                piece = offers.get(pv[0])
                if (piece is not None and info.get("depth", 0) >= MIN_SEARCH_DEPTH
                    and cost_in_pawns(value, score(info, side)) <= 0.25
                    and sacrifice_line(after, pv, side, initial_material)):
                    material = MATERIAL[piece]
                    if offer is None or material > offer[0]:
                        offer = material, chess.piece_name(piece), after.variation_san(pv[:4])
        if sound and offer:
            material, piece_name, line = offer
            choice = Choice(move, "Brilliant candidate", cost, piece_name, line)
            sacrifices.append((material, value, choice))
        if sacrifices or not gamble:
            continue
        if after.legal_moves.count() < 3:
            continue
        defenses = analysed_lines(engine, after, probe_deadline - time.monotonic(), 3)
        defenses.sort(key=lambda info: score(info, side))
        if len(defenses) == 3 and all(info.get("depth", 0) >= MIN_SEARCH_DEPTH for info in defenses):
            # Both alternatives to the best defense must allow a concrete payoff.
            defense_value = score(defenses[0], side)
            verified_cost = max(cost, cost_in_pawns(best_score, defense_value))
            if (defense_value >= chess.engine.Cp(-75)
                and verified_cost <= 0.65
                and all(cost_in_pawns(score(info, side), defense_value) >= 1.50
                        and has_tactical_payoff(after, info, side) for info in defenses[1:])):
                details = offer[1:] if offer else ()
                gambles.append((min(value, defense_value),
                                Choice(move, "practical gamble", verified_cost, *details)))
    if sacrifices:
        return max(sacrifices, key=lambda item: item[:2])[2]
    if gambles:
        return max(gambles, key=lambda item: item[0])[1]
    return fallback
