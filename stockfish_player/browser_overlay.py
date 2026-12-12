"""Display local Stockfish analysis over the active chess board in Chrome."""
from __future__ import annotations

import argparse
import math
import signal
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event, Thread
from time import monotonic, sleep
from types import SimpleNamespace
from urllib.parse import urldefrag, urlsplit

import chess
import chess.engine
from playwright.sync_api import Error, Page, sync_playwright

from stockfish_player.browser_play import (
    ChesscomSyncError,
    LichessSyncError,
    MovePreflightMismatch,
    active_game_marker,
    active_lichess_board,
    center,
    CHESSCOM_BOARD,
    chesscom_game_id,
    lichess_center,
    lichess_game_id,
    lichess_send_move,
    on_chesscom_game,
    on_lichess_game,
    run_chesscom,
    run_lichess,
    _choose_move,
    _parse_move,
    chrome_endpoint,
    read_chesscom_time_control,
    read_lichess_time_control,
    recover_browser_game,
    extract_chesscom_dom_moves,
    find_chesscom_board,
    lichess_move_list,
    lichess_snapshot,
    placement_key,
    restore_position,
    snapshot,
    send_move,
    stockfish_strength_options,
)
from stockfish_player.human import TimeManager, human_elo, parse_clock_text
from stockfish_player.play import positive_seconds
from stockfish_player.runtime import stockfish_path

PAGE_SCRIPT = Path(__file__).with_name("overlay.js").read_text(encoding="utf-8")
PAGE_API = "globalThis.__stockfishPlayerOverlay"
PAGE_VERSION = sha256(PAGE_SCRIPT.encode()).hexdigest()


def site_for(url):
    parsed = urlsplit(url)
    if parsed.scheme != "https":
        return None
    return {"www.chess.com": "chesscom", "chess.com": "chesscom",
            "lichess.org": "lichess", "www.lichess.org": "lichess"}.get(parsed.hostname)


def active_page(browser):
    candidates = {"visible": [], "hidden": []}
    for context in browser.contexts:
        for page in context.pages:
            site = site_for(page.url)
            if site is None:
                continue
            selector = CHESSCOM_BOARD if site == "chesscom" else ".cg-wrap cg-board:visible"
            with suppress(Error):
                state = page.locator(selector).evaluate_all("""boards => {
                    if (!boards.length) return null;
                    if (document.hasFocus()) return 'focused';
                    return document.visibilityState;
                }
                """)
                if state == "focused":
                    return page
                if state in candidates:
                    candidates[state].append(page)
    for pages in candidates.values():
        if pages:
            return pages[0] if len(pages) == 1 else None
    return None


def board_from_fen(fen, placement):
    if not isinstance(fen, str) or len(fen.split()) != 6:
        return None
    try:
        board = chess.Board(fen)
    except ValueError:
        return None
    if board.is_valid() and board.board_fen() == placement:
        return board
    return None


def match_replay(tokens, placement, initial_fen=chess.STARTING_FEN, selected=None):
    """Recover a verified prefix, rejecting ambiguous positions without a cursor."""
    try:
        board = chess.Board(initial_fen)
    except ValueError:
        return None
    matches = []
    for index in range(len(tokens) + 1):
        if (selected is None or selected == index) and board.board_fen() == placement:
            if board.is_valid():
                matches.append(board.copy())
        if index == len(tokens) or index == selected:
            break
        try:
            move = _parse_move(board, tokens[index])
        except ValueError:
            break
        if not move or move not in board.legal_moves:
            break
        board.push(move)
    return matches[0] if len(matches) == 1 else None


@lru_cache(maxsize=64)
def cached_replay(scope, tokens, placement, initial_fen=chess.STARTING_FEN, selected=None):
    """Cache exact replays within a game and board generation."""
    return match_replay(tokens, placement, initial_fen, selected)


def read_position(page, site):
    element = find_chesscom_board(page) if site == "chesscom" else None
    if site == "chesscom":
        if element is None:
            return None, None, {}
        pieces, view = snapshot(element)
        metadata = element.evaluate(f"board => {PAGE_API}.position(board)", timeout=2000)
    else:
        pieces, view = lichess_snapshot(page)
        if not view["bounds"][2]:
            return None, None, {}
        metadata = page.evaluate(f"() => {PAGE_API}.position()")

    if not pieces or metadata.get("busy") or metadata.get("variant") not in (
        None, "chess", "standard", "fromPosition",
    ):
        return None, view, metadata

    placement = placement_key(pieces)
    board = board_from_fen(metadata.get("fen"), placement)
    if board is None and not metadata.get("fen"):
        scope = (urldefrag(page.url).url, metadata.get("generation"))
        if site == "chesscom":
            board = restore_position(page, pieces, element)
            if board is None:
                board = cached_replay(scope, tuple(extract_chesscom_dom_moves(page)), placement)
        else:
            tokens = metadata.get("moves")
            if tokens is None:
                tokens = lichess_move_list(page)
            board = cached_replay(scope, tuple(tokens), placement,
                                  metadata.get("initialFen") or chess.STARTING_FEN,
                                  metadata.get("selected"))
        if board is not None:
            board = board.copy()
    return board, view, metadata


def display_score(score):
    white = score.white()
    mate = white.mate()
    if mate is not None:
        return ("−" if white < chess.engine.Cp(0) else "+") + f"M{abs(mate)}"
    cp = white.score()
    return "0.00" if cp == 0 else f"{cp / 100:+.2f}"


def analyze(engine, board, seconds, elo, canceled, publish=None, compact=False, opponent=None):
    if canceled.is_set():
        return None
    limit = chess.engine.Limit(time=seconds)
    count = min(6 if opponent else 1 if compact else 3, board.legal_moves.count())
    first_sent = False
    depth = None
    current = {}
    complete = None
    with engine.analysis(board, limit, multipv=count) as search:
        while not canceled.is_set():
            if search.would_block():
                canceled.wait(0.004)
                continue
            info = search.next()
            if info is None:
                break
            if not (info.get("pv") and info.get("score") is not None and "depth" in info):
                continue
            if publish and not first_sent and info["pv"][0] in board.legal_moves:
                publish(analysis_payload(board, [info], complete=False))
                first_sent = True
            if info["depth"] != depth:
                depth = info["depth"]
                current = {}
            current[info.get("multipv", 1)] = info
            # A time limit can stop Stockfish halfway through a MultiPV round.
            if len(current) == count:
                complete = [current[rank] for rank in range(1, count + 1)]
        if canceled.is_set():
            return None
        infos = complete or search.multipv

    result = analysis_payload(board, infos, complete=complete is not None)
    result["settled"] = True
    if publish:
        publish(result.copy())
    if canceled.is_set():
        return None
    if opponent:
        result["prediction"] = predict_opponent(board, infos, *opponent)
        return result
    if not compact and publish:
        result["threat"] = immediate_threat(board)
    if elo is not None and not compact and not canceled.is_set():
        strength = stockfish_strength_options(engine, elo)
        model_elo = elo if strength else min(3000, max(400, elo))
        move, _, _, _ = _choose_move(
            engine, board, min(seconds, 0.8), (model_elo, TimeManager(model_elo)),
            lambda: (None, None), lambda: not canceled.is_set(),
            strength_options=strength, allow_low_strength=False, pace=False,
        )
        if move is not None and move in board.legal_moves and not canceled.is_set():
            target = {"uci": move.uci(), "san": board.san(move), "elo": model_elo}
            result["target"] = target
    return result


def predict_opponent(board, infos, rating, clock_pressure):
    """Rank engine candidates using visible cues that make a move easier to spot."""
    values = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3,
              chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 0}
    rating = rating if rating is not None else 1600
    salience = 0.5 + max(0, min(1, (2400 - rating) / 1600)) + 0.5 * clock_pressure
    previous = board.peek() if board.move_stack else None
    candidates = []
    for info in infos:
        pv = info.get("pv", ())
        if not pv or pv[0] not in board.legal_moves or info.get("score") is None:
            continue
        move = pv[0]
        score = info["score"].pov(board.turn).score(mate_score=10000)
        cues = 12 if board.gives_check(move) else 0
        if board.is_castling(move):
            cues += 24
        if board.is_capture(move):
            victim = board.piece_type_at(move.to_square) or chess.PAWN
            after = board.copy(stack=False)
            after.push(move)
            recapturable = any(reply.to_square == move.to_square
                               for reply in after.generate_legal_captures())
            cost = values[board.piece_type_at(move.from_square)] if recapturable else 0
            cues += 15 + 9 * max(0, values[victim] - cost)
            if previous and previous.to_square == move.to_square:
                cues += 22
        candidates.append((score + cues * salience, pv))
    if not candidates:
        return None
    candidates.sort(key=lambda candidate: candidate[0], reverse=True)
    best, pv = candidates[0]
    confidence = "low"
    if board.legal_moves.count() == 1:
        confidence = "high"
    elif len(candidates) > 1:
        gap = best - candidates[1][0]
        if gap >= 90:
            confidence = "high"
        elif gap >= 35:
            confidence = "medium"
    after = board.copy(stack=False)
    after.push(pv[0])
    response = pv[1].uci() if len(pv) > 1 and pv[1] in after.legal_moves else None
    return {"move": pv[0].uci(), "response": response, "confidence": confidence}


def analysis_payload(board, infos, complete):
    candidates = {}
    for info in infos:
        if info.get("pv") and info.get("score") is not None:
            move = info["pv"][0]
            if move in board.legal_moves:
                candidates.setdefault(move, info["score"])
    ranked = sorted(candidates, key=lambda move: candidates[move].pov(board.turn), reverse=True)
    lines = []
    for move in ranked:
        score = candidates[move]
        relative = score.pov(board.turn)
        lines.append({"uci": move.uci(), "san": board.san(move), "score": display_score(score),
                      "cp": relative.score(), "mate": relative.mate()})
    white_share = evaluation_share(candidates[ranked[0]].white()) if ranked else None
    return {"lines": lines, "target": None, "whiteShare": white_share,
            "complete": complete, "forced": board.legal_moves.count() == 1,
            "score": lines[0]["score"] if lines else None}


def immediate_threat(board):
    """Check what the opponent could immediately do if given a free turn."""
    if board.is_check():
        return None
    position = board.copy(stack=False)
    position.push(chess.Move.null())
    threat = None
    for move in list(position.legal_moves):
        victim = position.piece_type_at(move.to_square)
        attacker = position.piece_type_at(move.from_square)
        position.push(move)
        square = chess.square_name(move.to_square)
        if position.is_checkmate():
            return {"square": square, "label": f"Mate threat on {square}"}
        if victim in (chess.ROOK, chess.QUEEN) and (
            attacker < victim or not any(reply.to_square == move.to_square for reply in position.legal_moves)
        ):
            threat = threat or {"square": square, "label": f"{chess.piece_name(victim).title()} at risk on {square}"}
        position.pop()
    return threat


def evaluation_share(score):
    """Map a Stockfish evaluation to the white portion of the bar."""
    if score.is_mate():
        return 100 if score > chess.engine.Cp(0) else 0
    return 50 + 48 * math.tanh(score.score() / 400)


def remove_overlay(page):
    if page is not None:
        with suppress(Error):
            page.evaluate(f"() => {PAGE_API}?.remove()")


def read_overlay_controls(page, taking_over):
    controls = page.evaluate(
        f"([version, active]) => {PAGE_API}?.version === version"
        f" ? {PAGE_API}.takeControls(active) : null",
        [PAGE_VERSION, taking_over],
    )
    if controls is not None:
        return controls
    remove_overlay(page)
    page.evaluate(PAGE_SCRIPT)
    page.evaluate(f"version => {{ {PAGE_API}.version = version; }}", PAGE_VERSION)
    return {}


class TakeoverStopped(Exception):
    pass


class TakeoverStrengthChanged(Exception):
    pass


@dataclass
class Takeover:
    page: Page
    site: str
    player: bool
    elo: int | None


def clear_overlay_premove(page, site, original, response):
    """Cancel a controller-owned premove while its original position is still displayed."""
    if original is None or page.is_closed():
        return
    element = find_chesscom_board(page) if site == "chesscom" else None
    if site == "chesscom" and element is None:
        return
    pieces, view = snapshot(element) if element else lichess_snapshot(page)
    if pieces != original.piece_map():
        return
    if element is not None and element.evaluate("""board => {
        const game = board.game ?? board._game;
        const cancel = game?.cancelPremove ?? game?.clearPremove;
        if (typeof cancel !== 'function') return false;
        cancel.call(game);
        return true;
    }"""):
        return
    # Clicking an empty square clears a pending selection without making a move.
    square = next((sq for sq in chess.SQUARES if sq != response.to_square and sq not in pieces), None)
    if square is not None:
        geometry = center if element else lichess_center
        page.mouse.click(*geometry(view, square))


def take_over(session, engine, stop, update_overlay=lambda: None, *, terminal_action=lambda: None):
    page, site, player = session.page, session.site, session.player
    pinned_url = urldefrag(page.url).url
    queued = (None, None)
    next_update = 0.0
    target = session.elo

    def on_premove(board, move):
        nonlocal queued
        queued = board, move

    def check_cancel():
        if stop.is_set() or terminal_action() == "stop" or page.is_closed():
            raise TakeoverStopped
        try:
            stopped = page.evaluate(f"() => {PAGE_API}?.takeoverStopped()")
        except Error:
            return None
        if stopped is True:
            raise TakeoverStopped
        return stopped

    def check_session():
        nonlocal next_update
        stopped = check_cancel()
        if urldefrag(page.url).url != pinned_url:
            raise MovePreflightMismatch("Chrome left the selected game.")
        now = monotonic()
        if stopped is None or now >= next_update:
            next_update = now + 0.10
            update_overlay()
        if session.elo != target:
            raise TakeoverStrengthChanged

    def clear_premove():
        nonlocal queued
        if queued[0] is not None and not page.is_closed() and urldefrag(page.url).url == pinned_url:
            with suppress(Error):
                clear_overlay_premove(page, site, *queued)
        queued = (None, None)

    try:
        while True:
            target = session.elo
            seconds = None if target is None else 1.0
            options = dict(human_elo_target=target, check_session=check_session,
                           premove=target is not None, on_premove=on_premove)
            def play():
                check_session()
                if site == "chesscom":
                    return run_chesscom(page, engine, seconds, expected_player=player, **options)
                return run_lichess(page, engine, seconds, player_color=player, **options)

            try:
                recover_browser_game(page, play, before_retry=clear_premove,
                                     check_cancel=check_cancel)
                return "Takeover ended", False
            except TakeoverStrengthChanged:
                clear_premove()
    except TakeoverStopped:
        return "Manual control", False
    except (Error, RuntimeError, chess.engine.EngineError) as error:
        return str(error), True
    finally:
        clear_premove()


def overlay_updates(browser, engine, worker, args, stop, *, game_page=None,
                    terminal_action=None):
    """Render one overlay update per resume and yield any takeover request."""
    page = None
    key = None
    result = None
    future = None
    canceled = Event()
    updates = SimpleQueue()
    last_board = None
    scope = None
    cached = {}
    mode = None
    needs_search = False
    takeover_message = ""
    takeover_failed = False
    takeover_pending = None
    takeover = None
    request = None
    clock_control = None
    attached_page = None
    discovery_session = None
    eval_only = getattr(args, "eval_only", False)
    settings = {"source": args.elo_source, "manual": args.elo or 1600, "hidden": False,
                "showEval": True, "showMoves": True, "showThreats": True}
    if args.elo is not None:
        settings["source"] = "manual"

    try:
        while browser.is_connected() and not stop.is_set():
            outcome = yield request
            request = None
            if outcome is not None:
                takeover_message, takeover_failed = outcome
                takeover = None
                with suppress(Error):
                    page.evaluate(f"() => {PAGE_API}?.setTakeover(false)")
            if game_page is not None and game_page.is_closed():
                break
            active = takeover.page if takeover is not None else game_page
            if active is None:
                active = active_page(browser)
            if active != page:
                remove_overlay(page)
                page = active
                attached_page = None
                key = None
                last_board = None
                scope = None
                takeover_pending = None
                takeover_message = ""
                result = None
                canceled.set()
            if page is None:
                # Pump Playwright's tab events even when no page is selected.
                try:
                    if discovery_session is None:
                        discovery_session = browser.new_browser_cdp_session()
                    discovery_session.send("Browser.getVersion")
                except Error:
                    discovery_session = None
                stop.wait(0.05)
                continue

            try:
                site = site_for(page.url)
                if site is None:
                    stop.wait(0.12)
                    continue
                controls = read_overlay_controls(page, takeover is not None)
                if not eval_only and controls.get("settings"):
                    settings = controls["settings"]
                action = None if eval_only else controls.get("action")
                if terminal_action is not None and takeover is None:
                    action = terminal_action()
                if action == "start":
                    takeover_pending = (urldefrag(page.url).url, monotonic() + 1.5)
                    takeover_message = ""
                elif action == "stop":
                    takeover_pending = None
                    needs_search = result is None

                board, view, metadata = read_position(page, site)
                if view is not None and attached_page != page:
                    attached_page = page
                    name = "Chess.com" if site == "chesscom" else "Lichess"
                    print(f"Overlay attached to the {name} board.", flush=True)
                # Lichess Analysis changes the URL fragment when moving through plies.
                board_scope = (urldefrag(page.url).url, metadata.get("generation"))
                if board_scope != scope or view is None or metadata.get("variant") not in (
                    None, "chess", "standard", "fromPosition",
                ):
                    scope = board_scope
                    clock_control = None
                    last_board = None
                    page.evaluate(f"() => {PAGE_API}.resetDisplay()")
                verified = board is not None
                if verified:
                    last_board = board
                board = last_board
                ratings = metadata.get("ratings", {})
                source = settings["source"]
                elo = None if eval_only else (
                    settings["manual"] if source == "manual" else ratings.get(source)
                )
                if takeover is not None and (source == "off" or elo is not None):
                    takeover.elo = None if source == "off" else min(3000, max(400, elo))
                remaining = parse_clock_text(metadata.get("remaining"))
                opponent_time = parse_clock_text(metadata.get("opponent"))
                if remaining == opponent_time == 0 and not metadata.get("running"):
                    remaining = opponent_time = None
                color = metadata.get("localColor")
                player = color == "white" if color in ("white", "black") else (
                    not view["flipped"] if view is not None else None
                )
                if remaining is not None and clock_control is None:
                    reader = read_chesscom_time_control if site == "chesscom" else read_lichess_time_control
                    clock_control = reader(page) or ()
                live_route = on_chesscom_game(page.url) if site == "chesscom" else on_lichess_game(page.url)
                offered = bool((not eval_only or terminal_action is not None)
                               and live_route and view and board and board.legal_moves)
                if site == "lichess":
                    offered = offered and bool(metadata.get("playerControls"))
                position_key = [*scope, board.fen()] if board else None
                can_play = bool(not eval_only and verified and offered and color in ("white", "black")
                                and board.turn == player and takeover is None)
                choice = controls.get("move")
                if (choice and can_play and settings["showMoves"] and not settings["hidden"]
                        and choice["position"] == position_key and result):
                    shown = result["lines"] + ([result["target"]] if result["target"] else [])
                    if any(line["uci"] == choice["uci"] for line in shown):
                        move = chess.Move.from_uci(choice["uci"])
                        if move in board.legal_moves:
                            try:
                                if site == "chesscom":
                                    element = find_chesscom_board(page)
                                    if element is not None:
                                        send_move(page, element, board, move, view,
                                                  chesscom_game_id(page.url))
                                elif not lichess_send_move(page, board, move, view,
                                                           lichess_game_id(page.url)):
                                    raise MovePreflightMismatch("The selected board is no longer ready.")
                            except (Error, RuntimeError) as error:
                                takeover_message, takeover_failed = str(error), True
                            else:
                                takeover_message, takeover_failed = "", False
                                continue
                if takeover_pending is not None:
                    requested_url, deadline = takeover_pending
                    same_game = urldefrag(page.url).url == requested_url
                    eligible = same_game and verified and offered and (
                        active_game_marker(page) if site == "chesscom" else active_lichess_board(page)
                    )
                    if eligible and (source == "off" or elo is not None):
                        page.evaluate(f"() => {PAGE_API}.setTakeover(true)")
                        target = None if source == "off" else min(3000, max(400, elo))
                        takeover = request = Takeover(page, site, player, target)
                        takeover_pending = None
                        continue
                    if eligible or not same_game or monotonic() >= deadline:
                        takeover_message = ("Selected rating is unavailable" if eligible
                                            else "Open an active game at its latest move")
                        takeover_failed = True
                        page.evaluate(f"() => {PAGE_API}.setTakeover(false)")
                        key = None
                        if terminal_action is not None:
                            print(takeover_message, flush=True)
                        takeover_pending = None
                compact = remaining is not None and remaining <= 10
                opponent_turn = bool(not eval_only and offered and color in ("white", "black")
                                     and board.turn != player)
                opponent = None
                if opponent_turn:
                    opponent_color = chess.COLOR_NAMES[board.turn]
                    opponent = (ratings.get(opponent_color),
                                2 if opponent_time is not None and opponent_time <= 10
                                else 1 if opponent_time is not None and opponent_time <= 30 else 0)
                identity = (scope, board.fen(), elo, opponent) if board and not settings["hidden"] else None
                if identity != key or compact != mode:
                    canceled.set()
                    known = cached.get((identity, compact))
                    if identity != key or known is not None:
                        result = known
                    key = identity
                    mode = compact
                    updates = SimpleQueue()
                    needs_search = known is None

                while not updates.empty():
                    result = updates.get()

                if future is not None and future.done():
                    completed = future.result()
                    if not canceled.is_set():
                        result = completed
                        if completed and completed["lines"]:
                            if len(cached) >= 64:
                                cached.pop(next(iter(cached)))
                            cached[(key, mode)] = completed
                    future = None

                status = "Waiting for a verified position"
                if board is not None:
                    status = "No legal moves" if not board.legal_moves else "Analyzing…"
                    if result is not None:
                        status = "" if result["lines"] else "No analysis returned"

                terminal_share = None
                if verified and not board.legal_moves:
                    terminal_share = (0 if board.turn else 100) if board.is_checkmate() else 50
                bar_result = None
                if verified and identity is not None and result and result.get("settled"):
                    bar_result = {"share": result["whiteShare"], "score": result["score"]}
                page.evaluate(f"payload => {PAGE_API}.render(payload)", {
                    "settings": settings, "ratings": ratings, "elo": elo, "view": view,
                    "sample": metadata.get("sample"), "evalOnly": eval_only,
                    "terminalShare": terminal_share, "compact": compact,
                    "barGame": board_scope[0], "barResult": bar_result,
                    "clock": remaining, "opponentClock": opponent_time,
                    "increment": clock_control[1] if clock_control else None,
                    "running": metadata.get("running") or (
                        chess.COLOR_NAMES[board.turn] if board and remaining is not None else None
                    ),
                    "positionKey": position_key, "canPlay": can_play, "opponentTurn": opponent_turn,
                    "offerTakeover": offered, "takeoverMessage": takeover_message,
                    "takingOver": takeover is not None,
                    "takeoverFailed": takeover_failed,
                    "status": status, "result": result if identity is not None else None,
                })
                if (future is None and needs_search and identity is not None
                        and board.legal_moves):
                    canceled = Event()
                    if compact:
                        budget = min(args.seconds, 0.065)
                    elif remaining is not None:
                        increment = clock_control[1] if clock_control else 0
                        budget = min(args.seconds, remaining * 0.08 + increment * 0.5)
                    else:
                        budget = args.seconds
                    future = worker.submit(analyze, engine, board, budget, elo, canceled, updates.put,
                                           compact or eval_only, opponent)
                    needs_search = False

                if takeover is None:
                    waited = page.evaluate(f"""async () => {{
                        if (document.hidden) return false;
                        await {PAGE_API}.waitForChange(20);
                        return true;
                    }}""")
                    if not waited:
                        stop.wait(0.12)
            except Error:
                canceled.set()
                key = None
                result = None
                if takeover is None:
                    sleep(0.1)
    finally:
        canceled.set()
        if discovery_session is not None:
            with suppress(Error):
                discovery_session.detach()
        remove_overlay(page)


def run_overlay(browser, engine, worker, args, stop=None, *, terminal_action=None):
    if stop is None:
        stop = Event()
    with closing(overlay_updates(browser, engine, worker, args, stop,
                                 terminal_action=terminal_action)) as updates:
        outcome = None
        while True:
            try:
                request = updates.send(outcome)
            except StopIteration:
                break
            outcome = None
            if request is None:
                continue
            try:
                with chess.engine.SimpleEngine.popen_uci(stockfish_path()) as playing_engine:
                    playing_engine.configure({"Threads": 4, "Hash": 256, "Skill Level": 20,
                                              "UCI_LimitStrength": False})
                    outcome = take_over(request, playing_engine, stop,
                                        update_overlay=lambda: next(updates, None),
                                        terminal_action=terminal_action or (lambda: None))
            except (OSError, chess.engine.EngineError) as error:
                outcome = str(error), True
            if terminal_action is not None:
                print(outcome[0], flush=True)


def read_terminal_actions():
    actions = SimpleQueue()

    def read():
        commands = {b"bot": "start", b"manual": "stop"}
        try:
            # Unbuffered input lets Ctrl+C exit even if the reader is waiting for Enter.
            with open(sys.stdin.fileno(), "rb", buffering=0, closefd=False) as stream:
                for line in stream:
                    command = commands.get(line.strip().lower())
                    if command:
                        actions.put(command)
                    elif line.strip():
                        print("Type bot to hand over control or manual to take it back.", flush=True)
        except (OSError, ValueError):
            pass

    def poll():
        action = None
        while True:
            try:
                action = actions.get_nowait()
            except Empty:
                return action

    Thread(target=read, name="evaluation-commands", daemon=True).start()
    return poll


def page_target_id(page):
    session = page.context.new_cdp_session(page)
    try:
        return session.send("Target.getTargetInfo")["targetInfo"]["targetId"]
    finally:
        with suppress(Error):
            session.detach()


@contextmanager
def alongside_game(endpoint, page):
    """Run a read-only bar on the bot's tab using a separate Playwright connection."""
    try:
        target_id = page_target_id(page)
    except Error as error:
        print(f"Evaluation bar: {error}", file=sys.stderr)
        yield
        return
    stop = Event()

    def show_bar():
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.connect_over_cdp(
                    endpoint, timeout=5000, no_defaults=True,
                )
                for context in browser.contexts:
                    for candidate in context.pages:
                        if stop.is_set():
                            return
                        try:
                            candidate_id = page_target_id(candidate)
                        except Error:
                            continue
                        if candidate_id == target_id:
                            display(browser, candidate)
                            return
                if not stop.is_set():
                    print("Evaluation bar: could not find the bot's tab.", file=sys.stderr)
        except (Error, OSError, RuntimeError, chess.engine.EngineError) as error:
            if not stop.is_set():
                print(f"Evaluation bar: {error}", file=sys.stderr)

    def display(browser, game_page):
        args = SimpleNamespace(elo_source="off", elo=None, seconds=0.6, eval_only=True)
        with chess.engine.SimpleEngine.popen_uci(stockfish_path()) as engine:
            engine.configure({"Threads": 1, "Hash": 32})
            with ThreadPoolExecutor(max_workers=1) as worker:
                with closing(overlay_updates(browser, engine, worker, args, stop,
                                             game_page=game_page)) as updates:
                    for _ in updates:
                        pass

    thread = Thread(target=show_bar, name="evaluation-bar")
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


def main():
    eval_only = "--eval-only" in sys.argv[1:]
    parser = argparse.ArgumentParser(
        prog="./play eval" if eval_only else "./play overlay",
        description="Show the evaluation bar. Type bot or manual to switch who plays."
        if eval_only else __doc__,
    )
    parser.add_argument("--eval-only", action="store_true", help=argparse.SUPPRESS)
    if eval_only:
        parser.set_defaults(elo=None, elo_source="off")
    else:
        elo = parser.add_mutually_exclusive_group()
        elo.add_argument("--elo", type=human_elo, help="Target Elo for the yellow arrow (400–3000)")
        elo.add_argument("--elo-source", choices=("white", "black", "off"), default="off",
                         help="Read a player's displayed rating, or start with yellow hidden")
    parser.add_argument("--seconds", type=positive_seconds, default=0.6,
                        help="Full-strength search time per position (default: 0.6)")
    args = parser.parse_args()
    stop = Event()
    handlers = {
        sig: signal.signal(sig, lambda *_: stop.set())
        for sig in (signal.SIGINT, signal.SIGTERM)
    }
    try:
        endpoint = chrome_endpoint()
        with sync_playwright() as playwright:
            print("Connecting to Chrome. If Chrome asks to allow debugging, click Allow.", flush=True)
            browser = playwright.chromium.connect_over_cdp(
                endpoint, timeout=60_000, no_defaults=True,
            )
            with chess.engine.SimpleEngine.popen_uci(stockfish_path()) as engine:
                engine.configure({"Threads": 1, "Hash": 64, "Skill Level": 20,
                                  "UCI_LimitStrength": False})
                with ThreadPoolExecutor(max_workers=1) as worker:
                    print("Chrome connected. Looking for a Chess.com or Lichess board. "
                          "If several are open, focus the one you want. Press Ctrl-C to stop.",
                          flush=True)
                    terminal_action = None
                    if eval_only:
                        print("Play manually, or type bot and press Enter to hand over control. "
                              "Type manual to take it back.", flush=True)
                        terminal_action = read_terminal_actions()
                    run_overlay(browser, engine, worker, args, stop, terminal_action=terminal_action)
    except (Error, RuntimeError, OSError, chess.engine.EngineError) as error:
        print(f"Overlay: {error}", file=sys.stderr)
        return 1
    finally:
        for sig, handler in handlers.items():
            signal.signal(sig, handler)
    return 0


if __name__ == "__main__":
    sys.exit(main())
