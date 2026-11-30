"""Export completed Lichess or Chess.com games and their per-move clock data."""

import argparse
import csv
import http.client
import io
import json
import re
import sys
import tempfile
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import chess
import chess.pgn


def fetch_lichess_pgn(username, count):
    query = urlencode({
        "max": count, "clocks": "true", "ongoing": "false",
        "finished": "true", "sort": "dateDesc",
    })
    request = Request(
        f"https://lichess.org/api/games/user/{username}?{query}",
        headers={"Accept": "application/x-chess-pgn", "User-Agent": "stockfish-player-export/1.0"},
    )
    with urlopen(request, timeout=30) as response:
        if response.headers.get_content_type() not in {"application/x-chess-pgn", "text/plain"}:
            raise ValueError("Lichess returned an unexpected response format.")
        return response.read().decode("utf-8-sig")


def chesscom_json(url):
    request = Request(url, headers={
        "Accept": "application/json", "User-Agent": "stockfish-player-export/1.0",
    })
    with urlopen(request, timeout=30) as response:
        return json.load(response)


def fetch_chesscom_pgn(username, count):
    base = f"https://api.chess.com/pub/player/{username}/games"
    archives = chesscom_json(f"{base}/archives")["archives"]
    months = {url.removeprefix(f"{base}/") for url in archives}
    games = []
    seen = set()
    for month in sorted(months, reverse=True):
        if not re.fullmatch(r"[0-9]{4}/(?:0[1-9]|1[0-2])", month):
            raise ValueError(f"Invalid Chess.com archive month: {month}")
        entries = chesscom_json(f"{base}/{month}")["games"]
        for entry in sorted(entries, key=lambda entry: entry["end_time"], reverse=True):
            pgn = entry.get("pgn", "")
            if entry["url"] in seen or not re.search(
                r'^\[Result "(?:1-0|0-1|1/2-1/2)"\]', pgn or "", re.MULTILINE
            ):
                continue
            seen.add(entry["url"])
            games.append(pgn.strip())
            if len(games) == count:
                break
        if len(games) == count:
            break
    return "\n\n".join(games)


def move_rows(game, game_number):
    board = game.board()
    control = re.fullmatch(r"[0-9]+(?:\+([0-9]+))?", game.headers.get("TimeControl", ""))
    increment = int(control[1] or 0) if control else None
    previous_clock = {chess.WHITE: None, chess.BLACK: None}
    site = game.headers.get("Link", game.headers.get("Site", ""))
    for ply, node in enumerate(game.mainline(), start=1):
        color = board.turn
        clock = node.clock()
        elapsed = node.emt()
        previous = previous_clock[color]
        if elapsed is None and None not in (clock, previous, increment):
            difference = round(previous + increment - clock, 3)
            if difference >= 0:
                elapsed = difference
        previous_clock[color] = clock
        yield (
            game_number, site, ply, board.fullmove_number, chess.COLOR_NAMES[color],
            board.san(node.move), clock, elapsed,
        )
        board.push(node.move)


def export(pgn, count, output):
    source = io.StringIO(pgn)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as staging:
        pgn_path = Path(staging) / "games.pgn"
        csv_path = Path(staging) / "move_times.csv"
        games = moves = timed_moves = 0
        with pgn_path.open("w", encoding="utf-8") as pgn_file, csv_path.open(
            "w", encoding="utf-8", newline=""
        ) as csv_file:
            writer = csv.writer(csv_file)
            writer.writerow((
                "game_number", "game_url", "ply", "move_number", "side", "san",
                "clock_remaining_seconds", "seconds_spent",
            ))
            while games < count:
                start = source.tell()
                game = chess.pgn.read_game(source)
                if game is None:
                    break
                if game.errors:
                    raise ValueError(f"Could not parse a game from the PGN: {game.errors[0]}")
                if game.headers.get("Result") not in {"1-0", "0-1", "1/2-1/2"}:
                    continue
                games += 1
                pgn_file.write(pgn[start:source.tell()].strip() + "\n\n")
                for row in move_rows(game, games):
                    writer.writerow(row)
                    moves += 1
                    timed_moves += row[-1] is not None
        if not games:
            raise ValueError("No completed games found.")
        output.mkdir(exist_ok=True)
        for path in (output / pgn_path.name, output / csv_path.name):
            if path.is_dir():
                raise ValueError(f"Output path is a directory: {path}")
        pgn_path.replace(output / pgn_path.name)
        csv_path.replace(output / csv_path.name)
    return games, moves, timed_moves


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, prog="./play extract",
        epilog="Shorthand: ./play extract {lichess,chesscom} USERNAME COUNT [--out DIR]",
    )
    sites = ("lichess", "chesscom")
    parser.add_argument("--site", choices=sites, default="lichess")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--user", help="Username on the selected site")
    source.add_argument("--pgn", type=Path, help="Import a newest-first PGN file")
    parser.add_argument("--games", type=int, required=True, help="Maximum number of games")
    parser.add_argument("--out", type=Path, default=Path("exports"), help="Output directory")
    argv = sys.argv[1:]
    if argv and argv[0] in sites:
        if len(argv) < 3 or argv[1].startswith("-") or argv[2].startswith("--"):
            parser.error("shorthand requires a site, username, and game count")
        site, username, count, *options = argv
        argv = ["--site", site, "--user", username, "--games", count, *options]
    args = parser.parse_args(argv)
    if args.games < 1:
        parser.error("--games must be a positive integer")
    if args.user and not re.fullmatch(r"[A-Za-z0-9_-]+", args.user):
        parser.error("--user must be a username")
    site_name = "Chess.com" if args.site == "chesscom" else "Lichess"
    fetch = fetch_chesscom_pgn if args.site == "chesscom" else fetch_lichess_pgn
    try:
        pgn = (
            args.pgn.read_text(encoding="utf-8-sig")
            if args.pgn is not None else fetch(args.user.lower(), args.games)
        )
        games, moves, timed_moves = export(pgn, args.games, args.out)
    except HTTPError as exc:
        message = f"{site_name} game export returned HTTP {exc.code}"
        if exc.code == 429:
            message += ". Wait at least one minute before retrying."
        elif exc.code == 404:
            message += f" for {args.user}. Check the username or import a download with --pgn."
        elif exc.code == 403 and args.site == "chesscom":
            message += ". Download a clock-enabled PGN from Game History and import it with --pgn."
        parser.exit(1, message + "\n")
    except (KeyError, TypeError):
        parser.exit(1, f"{site_name} returned an unexpected archive format.\n")
    except (URLError, OSError, ValueError, http.client.HTTPException) as exc:
        parser.exit(1, f"Export failed: {exc}\n")
    print(f"Exported {games} of {args.games} requested games to {args.out.resolve()}")
    print(f"Saved games.pgn and move_times.csv ({timed_moves}/{moves} moves with elapsed times).")


if __name__ == "__main__":
    main()
