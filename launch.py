"""Dispatch the same commands from either platform launcher."""
import runpy
import sys

from stockfish_player.runtime import PROJECT


def main():
    args = sys.argv[1:]
    command = args[0] if args else None
    routes = {
        "extract": ("extract_games", []),
        "browser": ("browser_play", []),
        "overlay": ("browser_overlay", []),
        "eval": ("browser_overlay", ["--eval-only"]),
        "perfect": ("browser_play", ["--perfect"]),
        "local": ("play", ["perfect"]),
    }
    if command == "brilliant":
        if "--local" in args:
            routes["brilliant"] = ("play", ["brilliant"])
            args.remove("--local")
        else:
            routes["brilliant"] = ("browser_play", ["brilliant"])
    if command in routes:
        module, prefix = routes[command]
        args = prefix + args[1:]
    else:
        module = "play" if command in {"assist", "demo"} else "browser_play"
    script = PROJECT / "stockfish_player" / f"{module}.py"
    sys.argv = [str(script), *args]
    runpy.run_path(str(script), run_name="__main__")


if __name__ == "__main__":
    main()
