"""Play standard chess locally using the bundled Stockfish UCI engine."""
import argparse
import math
import os
import sys
from pathlib import Path

import chess
import chess.engine
import chess.pgn

from stockfish_player.brilliant import choose_brilliant
from stockfish_player.runtime import PROJECT, stockfish_path


def positive_seconds(value):
    seconds = float(value)
    if not math.isfinite(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError("Enter a positive time in seconds.")
    return seconds


def run_game(args, engine, opponent):
    brilliant = args.mode == "brilliant"
    local = brilliant or args.mode == "perfect"
    board = chess.Board(args.fen or chess.STARTING_FEN) if local else chess.Board()
    side = args.side == "white"
    pending = None
    outcome = None

    while not board.is_game_over(claim_draw=opponent is not None):
        if local:
            print(f"\n{board}\n", flush=True)
        if board.turn == side and pending is None:
            if local:
                print("Stockfish is thinking…", flush=True)
            if brilliant:
                choice = choose_brilliant(engine, board, args.seconds)
                pending = choice.move
                print(f"Stockfish: {board.san(pending)} [{choice.describe()}]", flush=True)
            else:
                result = engine.play(
                    board, chess.engine.Limit(time=args.seconds), ponder=local,
                    info=chess.engine.INFO_SCORE if local else chess.engine.INFO_NONE,
                )
                if local:
                    score = result.info.get("score")
                    if score is not None and score.pov(side) <= chess.engine.Cp(0):
                        outcome = board.outcome(claim_draw=True)
                        if outcome is not None:
                            break
                pending = result.move

        if opponent is not None:
            move = pending if board.turn == side else opponent.play(
                board, chess.engine.Limit(nodes=500)
            ).move
        elif local and pending is not None:
            move = pending
        else:
            if pending is not None:
                coordinates = pending.uci()
                print(f"Stockfish: {board.san(pending)} ({coordinates})", flush=True)
                if pending.promotion:
                    print(f"Promote to {chess.piece_name(pending.promotion)}.")
                prompt = "Play it on the bot board, then press Enter > "
            else:
                prompt = ("Your move (e.g. Nf6 or g8f6) > " if local else
                          "Enter the bot's move (e.g. Nf6 or g8f6) > ")

            entry = input(prompt).strip()
            if entry.lower() == "quit":
                return
            if local and entry.lower() == "claim":
                outcome = board.outcome(claim_draw=True)
                if outcome is not None:
                    break
                print("No draw claim is available in this position.")
                continue
            if entry.lower() == "undo":
                if board.move_stack:
                    board.pop()
                    pending = None
                    if not local:
                        print("Undid one half-move. Keep both boards in sync.")
                    elif board.move_stack and board.turn == side:
                        board.pop()
                continue
            if pending is not None:
                if entry:
                    print("Press Enter to confirm, or type undo or quit.")
                    continue
                move = pending
            else:
                try:
                    move = board.parse_san(entry)
                    if not move:
                        raise ValueError()
                except ValueError:
                    print("That move is illegal in the current position. Try again.")
                    continue

        pending = None
        print(f"{board.fullmove_number}{'.' if board.turn else '...'} {board.san(move)}",
              flush=True)
        board.push(move)

    outcome = outcome or board.outcome(claim_draw=opponent is not None)
    print(f"Result {outcome.result()} ({outcome.termination.name.lower().replace('_', ' ')})")
    game = chess.pgn.Game.from_board(board)
    game.headers["Result"] = outcome.result()
    print(f"\n{game}")
    if args.pgn:
        with args.pgn.open("a", encoding="utf-8") as output:
            print(game, end="\n\n", file=output)
        print(f"Saved PGN to {args.pgn}")


def main():
    argv = sys.argv[1:]
    brilliant = argv[:1] == ["brilliant"]
    parser = argparse.ArgumentParser(
        prog="./play brilliant --local" if brilliant else None,
        description="Play for sound sacrifices against Stockfish." if brilliant else __doc__,
    )
    if brilliant:
        parser.set_defaults(mode="brilliant", syzygy=None)
        argv = argv[1:]
    else:
        parser.add_argument("mode", choices=["assist", "demo", "perfect"])
    parser.add_argument("--side", choices=["white", "black"], default="white")
    parser.add_argument("--seconds", type=positive_seconds,
                        help="Search time per move in seconds (default: 2)" if brilliant else
                        "Search time per move in seconds (assist 5, demo 0.15, perfect 30)")
    parser.add_argument("--fen", help="Starting position for local play.")
    if not brilliant:
        parser.add_argument("--syzygy", type=Path,
                            help="Directory of local Syzygy tablebase files for perfect mode.")
    parser.add_argument("--pgn", type=Path, help="Append completed games to this PGN file.")
    parser.add_argument("--engine", type=Path)
    args = parser.parse_args(argv)
    if args.mode not in {"perfect", "brilliant"} and args.fen is not None:
        parser.error("--fen requires local play.")
    if args.mode != "perfect" and args.syzygy is not None:
        parser.error("--syzygy is only available in perfect mode.")
    if args.fen is not None:
        try:
            valid = chess.Board(args.fen).is_valid()
        except ValueError:
            valid = False
        if not valid:
            parser.error("--fen must describe a valid standard chess position.")
    if args.syzygy is not None and not args.syzygy.is_dir():
        parser.error("--syzygy must point to an existing directory.")
    if args.seconds is None:
        args.seconds = {"demo": 0.15, "assist": 5, "perfect": 30, "brilliant": 2}[args.mode]

    try:
        engine_path = stockfish_path(args.engine)
        with chess.engine.SimpleEngine.popen_uci(engine_path) as engine:
            print(engine.id["name"], flush=True)
            options = {"Threads": 4, "Hash": 256, "Skill Level": 20,
                       "UCI_LimitStrength": False}
            if args.mode == "perfect":
                options["Threads"] = os.cpu_count() or 4
                options["Hash"] = 512
                if args.syzygy is not None:
                    options["SyzygyPath"] = str(args.syzygy.resolve())
            engine.configure(options)
            if args.mode == "demo":
                with chess.engine.SimpleEngine.popen_uci(engine_path) as opponent:
                    opponent.configure({"Skill Level": 0})
                    run_game(args, engine, opponent)
            elif args.mode in {"perfect", "brilliant"}:
                print("Local game. Type claim for a draw, undo to take back, or quit to exit.")
                run_game(args, engine, None)
            else:
                print("Start a standard game against a computer bot. Type undo or quit any time.")
                run_game(args, engine, None)
    except (KeyboardInterrupt, EOFError):
        print("\nStopped.")
    except (OSError, chess.engine.EngineError, TimeoutError) as error:
        print(f"Stockfish error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
