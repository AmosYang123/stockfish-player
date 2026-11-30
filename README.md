# Stockfish Player

Play against Stockfish in your terminal, display engine analysis over a Chess.com or Lichess board in Chrome, or export games with move-by-move clock data. Stockfish runs locally.

- [Install](#install)
- [Browser play with a regular account](#browser-play-with-a-regular-account)
- [Other commands](#other-commands)
- [Overlay controls](#overlay-controls)
- [Repeat and recover a session](#repeat-and-recover-a-session)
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

## Browser play with a regular account

These commands connect to the standard Chess.com or Lichess game already open in Chrome. They also work when you join a game in progress. Start in the project folder whenever you open a new terminal.

```sh
cd /path/to/stockfish-player
```

On Windows PowerShell, run `cd "C:\path\to\stockfish-player"` and replace `./play` with `.\play.cmd` in the examples below.

1. Open Chrome 144 or newer. Visit `chrome://inspect/#remote-debugging` and enable remote debugging.
2. Open your game in that Chrome instance. Leave one active game tab open and keep the board on the latest move.
3. Run one of the commands below. Click **Allow** if Chrome asks for permission. Press **Enter** in the terminal when `once` or `repeat` asks you to confirm.
4. Press **Ctrl+C** to stop the command. Chrome stays open.

Stockfish Player detects which site the game is on and which side you are playing. When joining midgame, it rebuilds the position from the move history and checks it against the visible board. Use `--site chesscom` or `--site lichess` only when you want to limit tab selection to that site. If several eligible games remain open, leave just the one you intend to use.

### Full strength with clock management

```sh
./play perfect
```

**No Elo or seconds argument is required.** Stockfish uses both players’ remaining time and your increment when it can read them. It allocates search time based on the position and clock, while leaving time to submit the move. If the clock is unavailable, it uses a fallback search budget. Premoves are off by default.

`./play perfect --seconds 3` is optional and caps each search at three seconds. Stockfish can still move sooner. To enable premoves explicitly, add `--premove` and enable them in the site’s settings.

### One game at a target rating

```sh
./play once
```

Omit the rating to use your detected account rating. If it cannot be read, or you want to choose a different target, run `./play once 1600`. Explicit targets range from 400 to 3000. The target influences move selection and pacing. The controller also considers the game phase, position complexity, remaining time, and increment when available. It speeds up under clock pressure. The target is approximate and does not guarantee a particular playing strength or result.

### Repeat games

```sh
./play repeat
./play repeat --games 10
./play repeat 1600 --minutes 30
```

The Elo, game limit, and time limit are all optional. Without an Elo, the app attempts to detect your rating. In browser repeat, the opponent’s rating takes precedence when available, and the selected or detected rating is the fallback. Results feed into an adjustment toward a 75% win rate. See [Repeat and recover a session](#repeat-and-recover-a-session) for when it stops and how to resume.

### Full strength with a fixed search time

```sh
./play
```

This uses full-strength Stockfish with a one-second search budget per move. `./play browser` does the same thing. Add `--seconds 3` to set a different fixed search budget, or use `perfect` for clock-managed search. Add `--human 1600` to select a rating instead. Using `--human` by itself requests rating detection, except when explicitly pinning a Lichess game.

### Pin an exact game

```sh
./play --private "GAME_URL" --color black
```

Replace `GAME_URL` with the URL of the game already open in Chrome. In this mode, `--color white` or `--color black` is required. For a pinned Lichess game, provide a number if you use `--human`, such as `--human 1600`.

Regular browser play uses premoves by default when the site supports them and they are enabled. Add `--no-premove` to disable them for that run. The controller only queues a premove if it can verify that it would be legal exclusively after the predicted reply.

## Other commands

| Command | What it does | Optional settings |
| --- | --- | --- |
| `./play overlay` | Shows analysis without taking control until you click **Take Over**. | `--elo 1600`, `--elo-source white` or `black`, `--seconds 0.6` |
| `./play continue` | Resumes the most recently saved browser repeat session. | `--site lichess` or `--site chesscom` if you have two sessions |
| `./play local` | Plays an interactive game in the terminal. Stockfish is White and searches for 30 seconds per move by default. | `--side black` to play White, `--seconds 1`, `--fen`, `--syzygy`, `--pgn` |
| `./play assist` | Prints a move for you to make manually, then asks for the reply. Default search time is five seconds. | `--side black`, `--seconds 5` |
| `./play demo` | Plays both sides in the terminal. The stronger engine searches for 0.15 seconds per move by default. | `--seconds 1`, `--pgn games.pgn` |
| `./play extract lichess USERNAME 20` | Exports up to 20 completed games and available clock data. Replace `lichess` with `chesscom` for Chess.com. | `--out exports/lichess`, or use `--pgn` and `--games` to import a file |

`local` and `assist` accept standard notation, such as `Nf3`, or coordinates, such as `g1f3`. Type `undo` or `quit` in either mode. In `local`, use `claim` to claim an available draw. Run `./play --help` or add `--help` to a subcommand for its full options.

## Overlay controls

After completing Chrome setup, run `./play overlay` from the project folder and approve the connection if prompted. Return to the chess tab to see the panel.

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
