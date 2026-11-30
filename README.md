# Stockfish Player

Play against Stockfish in your terminal, display engine analysis over a Chess.com or Lichess board in Chrome, or export games with move-by-move clock data. Stockfish runs locally.

- [Install](#install)
- [Connect Chrome](#connect-chrome)
- [Command reference](#command-reference)
- [Overlay controls](#overlay-controls)
- [Repeat and recover a session](#repeat-and-recover-a-session)
- [Lichess BOT account](#lichess-bot-account)
- [Export games](#export-games)
- [Troubleshooting](#troubleshooting)

## Install

Install [Python 3.12](https://www.python.org/downloads/) and [Git](https://git-scm.com/install/). Then clone this repository using GitHub’s **Code** button to copy its HTTPS URL. In the commands below, replace `REPOSITORY_URL` with that URL. Stockfish 19 is downloaded separately. For browser features, install [Google Chrome](https://support.google.com/chrome/answer/95346).

### macOS

In Terminal, run the following. The Stockfish download works on Apple silicon and Intel Macs.

```sh
git clone REPOSITORY_URL stockfish-player
cd stockfish-player
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
mkdir -p .engine-download engine/stockfish
curl -fL https://github.com/official-stockfish/Stockfish/releases/download/sf_19/stockfish-macos-universal.tar.gz -o .engine-download/stockfish.tar.gz
tar -xzf .engine-download/stockfish.tar.gz -C .engine-download
cp .engine-download/stockfish/stockfish-macos-universal engine/stockfish/
chmod +x engine/stockfish/stockfish-macos-universal
./play local --side black --seconds 1
```

### Windows

In PowerShell, run the following. Set `$cpu` to `arm64` on Windows on ARM. Leave it as `x86-64` for 64-bit Intel or AMD.

```powershell
git clone REPOSITORY_URL stockfish-player
cd stockfish-player
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$cpu = 'x86-64'
$asset = "stockfish-windows-$cpu-universal"
New-Item -ItemType Directory -Force .engine-download, engine/stockfish | Out-Null
Invoke-WebRequest "https://github.com/official-stockfish/Stockfish/releases/download/sf_19/$asset.zip" -OutFile .engine-download/stockfish.zip
Expand-Archive .engine-download/stockfish.zip .engine-download -Force
Copy-Item ".engine-download/stockfish/$asset.exe" engine/stockfish/stockfish.exe
.\play.cmd local --side black --seconds 1
```

### Linux

Run the following in a shell. Install your distribution’s Python 3.12 virtual environment package if `venv` is unavailable. The script selects a Stockfish build for x86-64 or ARM64.

```sh
git clone REPOSITORY_URL stockfish-player
cd stockfish-player
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
mkdir -p .engine-download engine/stockfish
case "$(uname -m)" in
  x86_64) cpu=x86-64 ;;
  aarch64|arm64) cpu=arm64 ;;
  *) echo "Select an engine for your CPU from the Stockfish release page." >&2; exit 1 ;;
esac
asset="stockfish-linux-$cpu-universal"
curl -fL "https://github.com/official-stockfish/Stockfish/releases/download/sf_19/$asset.tar.gz" -o .engine-download/stockfish.tar.gz
tar -xzf .engine-download/stockfish.tar.gz -C .engine-download
cp ".engine-download/stockfish/$asset" engine/stockfish/stockfish
chmod +x engine/stockfish/stockfish
./play local --side black --seconds 1
```

When the test opens a local board, enter `e4`. Stockfish should reply as Black. Type `quit` to exit. The rest of this guide uses `./play`. On Windows use `.\play.cmd` with the same arguments.

## Connect Chrome

1. Open Google Chrome 144 or newer. Go to `chrome://inspect/#remote-debugging` and enable remote debugging.
2. Open a standard chess board in the same Chrome instance, such as a Chess.com computer game or a Lichess analysis board.
3. Run `./play overlay` and click **Allow** if prompted in Chrome.
4. Return to the chess tab. The analysis panel, arrows, and evaluation bar confirm the connection. Press **Ctrl+C** in the terminal to end the session. Chrome stays open.

For hands-free browser commands, leave one active game tab open and keep the board on the latest move to allow midgame position recovery. `once`, `repeat`, and `perfect` accept `--site chesscom` or `--site lichess` to select between sites. Use `--private GAME_URL --color white` or `--color black` to pin a specific game and side.

## Command reference

| Goal | Example |
| --- | --- |
| Play against Stockfish in the terminal | `./play local --side black` |
| Watch Stockfish play both sides | `./play demo --pgn games.pgn` |
| Enter moves yourself against a computer bot | `./play assist --side white` |
| Play an open browser game at full strength | `./play` or `./play browser` |
| Play one game at a target rating | `./play once 1600` |
| Use the detected account rating | `./play once` or `./play --human` |
| Play successive games | `./play repeat 1600 --games 10` |
| Resume a saved browser session | `./play continue --site lichess` |
| Let Stockfish manage the game clock | `./play perfect --seconds 3` |
| Connect to a specific browser game | `./play --private GAME_URL --color black` |
| Start the analysis overlay | `./play overlay --elo 1600` |
| Play with a Lichess BOT account | `./play once 1600 --lichess` |
| Export recent games | `./play extract chesscom USERNAME 20` |

Run `./play --help` or add `--help` to a command to list its options.

- **Local play** accepts SAN such as `Nf3` or coordinates such as `g1f3`. Type `undo`, `claim`, or `quit`. `--side` chooses Stockfish’s color. Use `--fen` for a starting position, `--syzygy` for installed tablebases, and `--pgn` to append completed games. Default search time is 30 seconds per move.
- **Assist** prints a move for you to play manually. Press Enter after playing it, then type the reply. Use `undo` to correct input or `quit` to exit. Default search time is five seconds.
- **Demo** uses full-strength Stockfish for the chosen side and a low-strength engine for the other. The full-strength side defaults to 0.15 seconds per move.
- **Browser play** defaults to one second of full-strength search per move. `--seconds` changes the search duration. In `perfect` mode it sets a ceiling on clock-managed search. `once` and `repeat` ask for confirmation. Omitting their Elo target uses the detected rating where available. Set an explicit target from 400–3000 if detection fails.
- **Premoves** are on by default in browser play and off by default in `perfect`. Enable them in the site settings, or pass `--no-premove` to disable them for the run.

## Overlay controls

![Stockfish Player overlay with green move arrows, an evaluation bar, and the Elo menu beside a sample board](docs/overlay.png)

In this example, the evaluation bar sits left of the board and the move list and Elo controls sit to the right. The bar shows the evaluation from White’s perspective and follows board orientation. The darkest green arrow marks the best move. Lighter greens mark the next choices. Hover or focus a move row to preview the reply. The overlay enters a compact view at 10 seconds on the clock.

- **Manual**, **White**, and **Black** choose the rating behind the yellow arrow. **Off** hides it. Start with `--elo 1600` or `--elo-source black` to select a source from the terminal.
- **Hide** hides the analysis. Press **Ctrl+C** to close the overlay.
- **Take Over** plays on the game tab using the selected Elo. **Off** uses full strength. The bar, suggestions, and clock can still update, and the controller stays pinned to the game tab when you switch tabs. Select **Stop** to return to manual control.

## Repeat and recover a session

`--games` counts completed games. `--minutes` starts at confirmation and lets the current game finish. With both, the first limit reached ends the session. When neither is set, use **Ctrl+C**. Browser repeat uses the opponent’s rating when available and adjusts strength toward a 75% win rate. The selected or detected rating is the fallback.

To resume an interrupted session, leave its tab open and run `./play continue`. This restores the limits, results, and Elo. Time spent stopped still counts toward the original deadline. Use `--site` if both platforms have a checkpoint.

To recover an older Lichess session without a checkpoint, export a newest-first PGN covering the session and seed it with the URL and cumulative record of the last counted game.

```sh
./play continue --seed-pgn exports/games.pgn --user USERNAME --last-game GAME_URL --record 12-1-3 --baseline 1600 --adjustment 80
./play continue --site lichess
```

Supply the total adjustment as of the last counted game. Add `--games` for the original total game limit or `--minutes` for the time budget remaining when seeding. `--replace` overwrites an existing checkpoint.

## Lichess BOT account

Use a dedicated [Lichess BOT account](https://lichess.org/api#operation/botAccountUpgrade) and a token with `bot:play` scope. Set the token locally as `LICHESS_BOT_TOKEN` in the same terminal. Keep the token out of scripts, logs, and Git commits.

```sh
./play once 1600 --lichess
./play repeat 1600 --lichess --games 30
./play repeat 1600 --lichess --games 30 --opponent USERNAME --clock 3+2
```

Set the token with `export LICHESS_BOT_TOKEN="YOUR_TOKEN"` in macOS or Linux, or `$env:LICHESS_BOT_TOKEN = "YOUR_TOKEN"` in PowerShell.

Omit `--opponent` to wait for incoming casual timed standard challenges. With it, the BOT sends challenges that the opponent accepts.

## Export games

```sh
./play extract lichess USERNAME 20
./play extract chesscom USERNAME 20
./play extract --site chesscom --pgn PATH_TO_FILE.pgn --games 20 --out exports/chesscom
```

Exports write `games.pgn` and `move_times.csv`. An existing pair in the output directory is replaced. The CSV has one row per move. Elapsed time is recorded or estimated when the PGN includes enough clock data. Missing elapsed times stay blank. File imports keep the order in the PGN. For archived games omitted from an API export, download a PGN from the site with clock annotations enabled and import it.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| Python or its virtual environment is missing | Check `python3.12 --version` or `py -3.12 --version` and rerun the install block from the project folder. |
| Stockfish is missing or fails to start | Check the filename, CPU architecture, and executable permissions. The launcher uses the documented project path or Stockfish on `PATH`. Local commands also accept an explicit `--engine` path. |
| Chrome connection fails | Check the Chrome version, re-enable remote debugging in the Chrome instance with your board, and approve its connection dialog. |
| Multiple games or an unverified board | Open just one active game tab, choose `--site` when applicable, and return the board to its latest move. |
| Repeat stopped unexpectedly | Leave the game tab open and run `./play continue --site chesscom` or `./play continue --site lichess`. |

## License

The project code is [MIT licensed](LICENSE). Stockfish is installed separately from the [official Stockfish 19 release](https://github.com/official-stockfish/Stockfish/releases/tag/sf_19) and is licensed under the [GNU GPLv3](https://github.com/official-stockfish/Stockfish/blob/master/Copying.txt).
