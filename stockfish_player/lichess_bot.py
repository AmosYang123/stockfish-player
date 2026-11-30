"""Play as a labeled Lichess BOT through the official API."""
import json
import os
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import chess

from stockfish_player.human import TimeManager


class BotAPI:
    def __init__(self, token):
        self.token = token

    def request(self, path, data=None):
        request = Request(
            "https://lichess.org" + path,
            data=None if data is None else urlencode(data).encode(),
            headers={"Authorization": f"Bearer {self.token}"},
        )
        try:
            return urlopen(request, timeout=30)
        except HTTPError as error:
            error.close()
            if error.code == 429:
                raise RuntimeError("Lichess rate limit reached. Wait at least one minute before retrying.") from None
            raise RuntimeError(f"Lichess API returned HTTP {error.code} for {path}.") from None

    def read(self, path, data=None):
        with self.request(path, data) as response:
            return json.load(response)

    def events(self, path):
        with self.request(path) as response:
            for line in response:
                yield json.loads(line) if line.strip() else {}


def next_game(api, username, opponent, clock, can_start):
    """Accept an eligible challenge or send one to the explicitly named opponent."""
    challenge_id = None
    challenge_deadline = None
    if not can_start():
        return None
    if opponent:
        limit, increment = clock
        created = api.read(f"/api/challenge/{opponent}", {
            "clock.limit": limit, "clock.increment": increment, "rated": "false",
            "variant": "standard",
        })
        challenge_id = created.get("challenge", created)["id"]
        challenge_deadline = time.monotonic() + 30
        print(f"Waiting for {opponent} to accept the Lichess challenge.", flush=True)
    else:
        print("Waiting for a casual, timed standard challenge to the BOT account.", flush=True)

    for event in api.events("/api/stream/event"):
        kind = event.get("type")
        if kind == "gameStart":
            game = event["game"]
            game_id = game.get("gameId") or game["id"]
            if game_id == challenge_id:
                return game_id
        if kind in {"challengeDeclined", "challengeCanceled"} and (
            challenge_id and event["challenge"]["id"] == challenge_id
        ):
            raise RuntimeError("The Lichess challenge was declined, canceled, or expired.")
        if challenge_id is not None:
            if challenge_deadline is not None and time.monotonic() >= challenge_deadline:
                raise RuntimeError("The accepted Lichess game did not start before the challenge timed out."
                                   if not opponent else "The Lichess opponent did not accept in time.")
            continue
        if not can_start():
            return None
        if kind != "challenge":
            continue
        challenge = event["challenge"]
        if (
            challenge.get("destUser", {}).get("id") == username
            and challenge.get("status") == "created"
            and challenge.get("rated") is False
            and challenge.get("variant", {}).get("key") == "standard"
            and challenge.get("timeControl", {}).get("type") == "clock"
            and event.get("compat", {}).get("bot") is not False
        ):
            challenge_id = challenge["id"]
            api.read(f"/api/challenge/{challenge_id}/accept", {})
            challenge_deadline = time.monotonic() + 30
    raise RuntimeError("The Lichess event stream closed before a game started.")


def play_game(api, game_id, username, engine, elo, choose_move):
    """Drive one game using the server's authoritative move list and clocks."""
    path = f"/api/bot/game/{game_id}"
    tm = TimeManager(elo)
    color = None
    submitted = None
    for event in api.events(f"/api/bot/game/stream/{game_id}"):
        kind = event.get("type")
        if kind == "gameFull":
            if event["rated"] or event["variant"]["key"] != "standard" or event["initialFen"] != "startpos":
                raise RuntimeError("This command supports casual standard games from the starting position.")
            if event["white"].get("id") == username:
                color = chess.WHITE
            elif event["black"].get("id") == username:
                color = chess.BLACK
            else:
                raise RuntimeError("The BOT account is not a player in this game.")
            clock = event.get("clock")
            if clock:
                tm.set_time_control(clock["initial"] / 1000, clock["increment"] / 1000)
            state = event["state"]
        elif kind == "gameState" and color is not None:
            state = event
        else:
            continue
        status = state["status"]
        if status not in {"created", "started"}:
            if status in {"aborted", "noStart", "unknownFinish"}:
                return None
            winner = state.get("winner")
            return "draw" if winner is None else (
                "win" if winner == chess.COLOR_NAMES[color] else "loss"
            )
        moves = state["moves"]
        if moves == submitted:
            continue
        board = chess.Board()
        for uci in moves.split():
            board.push_uci(uci)
        if board.turn != color or board.is_game_over():
            continue
        white, black = state["wtime"] / 1000, state["btime"] / 1000
        clocks = (white, black) if color == chess.WHITE else (black, white)
        move, _, _, tag = choose_move(engine, board, 1.0, (elo, tm), lambda: clocks, lambda: True)
        if move is None:
            raise RuntimeError("Stockfish did not return a move for the Lichess game.")
        api.read(f"{path}/move/{move.uci()}", {})
        submitted = moves
        print(f"BOT ({elo}): {board.san(move)}{tag}", flush=True)
    raise RuntimeError("The Lichess game stream closed before reporting a result.")


def run(args, engine_factory, choose_move, auto_elo, calibrate):
    token = os.environ.get("LICHESS_BOT_TOKEN")
    if not token:
        raise RuntimeError("Set LICHESS_BOT_TOKEN to a Lichess BOT account token with bot:play scope.")
    api = BotAPI(token)
    profile = api.read("/api/account")
    if profile.get("title") != "BOT":
        raise RuntimeError("The Lichess token must belong to a labeled BOT account.")
    username = profile["id"]
    elo = args.human
    if elo is auto_elo:
        rating = profile.get("perfs", {}).get("blitz", {}).get("rating", 1500)
        elo = max(400, min(3000, rating))
    try:
        answer = input(f"Lichess BOT {username}, starting Elo {elo}. Press Enter to start or type anything to cancel: ")
    except EOFError:
        return
    if answer:
        return

    deadline = None if args.minutes is None else time.monotonic() + args.minutes * 60

    def can_start():
        return deadline is None or time.monotonic() < deadline

    results = []
    with engine_factory() as engine:
        while can_start() and (args.games is None or len(results) < args.games):
            game_id = next_game(api, username, args.opponent, args.clock, can_start)
            if game_id is None:
                break
            print(f"Lichess game {len(results) + 1}: https://lichess.org/{game_id}", flush=True)
            result = play_game(api, game_id, username, engine, elo, choose_move)
            if result is None:
                print("The game ended without a result.", flush=True)
                continue
            results.append(result)
            wins = results.count("win")
            print(f"Session win rate: {wins}/{len(results)} ({wins / len(results):.0%}).", flush=True)
            if args.games is None or len(results) < args.games:
                elo = calibrate(results, elo)
    print(f"Lichess session complete. {len(results)} games finished.", flush=True)
