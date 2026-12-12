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

1. **Install Python 3.12.** On macOS or Linux, open Terminal and run `python3.12 --version`. On Windows, open PowerShell and run `py -3.12 --version`. You should see `Python 3.12.x`. [Download Python 3.12](https://www.python.org/downloads/)

2. **Download Stockfish Player and open its folder in the terminal.** On GitHub, click **Code → Download ZIP**, then extract the ZIP. In Terminal or PowerShell, type `cd ` (including the space), drag the extracted folder into the window, and press Enter. Use the folder that contains `setup.py`.

   If you have Git, you can run these two commands instead.

   ```sh
   git clone https://github.com/AmosYang123/stockfish-player.git
   cd stockfish-player
   ```

   **Optional macOS Terminal shortcut (zsh).** While you're in the folder containing `setup.py`, run these commands once to save its location in your zsh configuration.

   ```zsh
   printf 'alias stockfish=%q\n' "cd -- ${(q)PWD}" >> ~/.zshrc
   printf "%s\n" "alias play='./play'" >> ~/.zshrc
   source ~/.zshrc
   ```

   In any new Terminal window, type `stockfish` to jump to the project folder. Then run commands like `play --help` from inside that folder. The `play` shortcut also works for the `./play` examples below.

3. **Run setup.**

   macOS or Linux

   ```sh
   python3.12 setup.py
   ```

   Windows PowerShell

   ```powershell
   py -3.12 setup.py
   ```

   Wait for **Setup complete**. Setup prepares the Python environment and downloads Stockfish 19 if needed. If setup is interrupted, run the same command again.

4. **Start a local game to check the installation.**

   macOS or Linux

   ```sh
   ./play local --side black --seconds 1
   ```

   Windows PowerShell

   ```powershell
   .\play.cmd local --side black --seconds 1
   ```

   When the board appears, type `e4` and press Enter. Stockfish should reply as Black. Type `quit` and press Enter to exit.

For setup errors, see [Troubleshooting](#troubleshooting). Run `python3.12 setup.py --check` on macOS or Linux or `py -3.12 setup.py --check` on Windows to check readiness. For browser features, [install Google Chrome](https://support.google.com/chrome/answer/95346) and follow the steps below.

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

### Play for sacrifices

Open a game on Chess.com or Lichess in Chrome, then run `./play brilliant`. Chess.com computer-bot games also work. Use `--site chesscom` or `--site lichess` to limit tab selection. For terminal play run `./play brilliant --local` with optional `--side`, `--fen`, and `--pgn`. Both browser and terminal play accept `--seconds` to change the two-second search limit.

Brilliant mode looks for sound piece sacrifices and sometimes picks a harder-to-defend move at a small cost in evaluation. The terminal labels promising sacrifices **Brilliant candidate**. Check Chess.com Game Review, where available, for the site's classification.

### One game at a target rating

```sh
./play once
```

Omit the rating to use your detected account rating. If it cannot be read, or you want to choose a different target, run `./play once 1600`. Explicit targets range from 400 to 3000. The target influences move selection and pacing. The controller also considers the game phase, position complexity, remaining time, and increment when available. It speeds up under clock pressure. The target is approximate and does not guarantee a particular playing strength or result.

Use `./play once --attach` or `./play repeat --attach` to skip the terminal confirmation and start as soon as an active board is detected. Focus the game you want in Chrome when several games are open.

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
| `./play eval` | Shows the Stockfish evaluation bar while you play in Chrome. Type `bot` or `manual` in the same terminal to switch who plays. | `--seconds 0.6` |
| `./play continue` | Resumes the most recently saved browser repeat session. | `--site lichess` or `--site chesscom` if you have two sessions |
| `./play local` | Plays an interactive game in the terminal. Stockfish is White and searches for 30 seconds per move by default. | `--side black` to play White, `--seconds 1`, `--fen`, `--syzygy`, `--pgn` |
| `./play assist` | Prints a move for you to make manually, then asks for the reply. Default search time is five seconds. | `--side black`, `--seconds 5` |
| `./play demo` | Plays both sides in the terminal. The stronger engine searches for 0.15 seconds per move by default. | `--seconds 1`, `--pgn games.pgn` |
| `./play extract lichess USERNAME 20` | Exports up to 20 completed games and available clock data. Replace `lichess` with `chesscom` for Chess.com. | `--out exports/lichess`, or use `--pgn` and `--games` to import a file |

`local` and `assist` accept standard notation, such as `Nf3`, or coordinates, such as `g1f3`. Type `undo` or `quit` in either mode. In `local`, use `claim` to claim an available draw. Run `./play --help` or add `--help` to a subcommand for its full options.

## Overlay controls

After completing Chrome setup, run `./play overlay` from the project folder and approve the connection if prompted. Return to the chess tab to see the panel.

Add `--eval` to a browser play command, such as `./play perfect --eval` or `./play repeat --eval`, to show the evaluation bar on the bot's board while it plays. Both run from the same command and stop together when you press **Ctrl+C**.

To start in manual control, run `./play eval`. While the bar is visible, type `bot` and press **Enter** in the same terminal to let Stockfish take over the current game. Type `manual` and press **Enter** to take back control with the bar still visible.

![Stockfish Player overlay with green move arrows, an evaluation bar, and the Elo menu beside a sample board](docs/overlay.png)

In this example, the evaluation bar sits left of the board and the move list and Elo controls sit to the right. The bar shows the evaluation from White’s perspective and follows board orientation. The darkest green arrow marks the best move. Lighter greens mark the next choices. On the opponent’s turn, blue shows their predicted move and purple shows your recommended response if they play it. A thin, light purple arrow indicates low confidence in the opponent prediction. Medium confidence uses a mid-width arrow, and high confidence uses a thick, dark purple arrow. Confidence reflects how far the predicted move ranks ahead of the next candidate. The prediction weighs engine scores alongside captures, recaptures, checks, castling, rating, and time pressure. The overlay enters a compact view at 10 seconds on the clock.

- **Manual**, **White**, and **Black** choose the rating behind the yellow arrow. **Off** hides it. Start with `--elo 1600` or `--elo-source black` to select a source from the terminal.
- **Eval bar**, **Suggestions**, and **Threats** let you show or hide each independently.
- Select a suggested move to play it on your turn in the active game.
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
| Python or its virtual environment is missing | Check `python3.12 --version` or `py -3.12 --version` and rerun setup from the project folder. If the project was moved or Python was removed, rename the old `.venv` folder and rerun setup. |
| Stockfish is missing or fails to start | Run setup again or use the manual install below. If setup finds a broken engine, move it aside or correct your `PATH` first. Local commands also accept an explicit `--engine` path. |
| Chrome connection fails | Check the Chrome version, re-enable remote debugging in the Chrome instance with your board, and approve its connection dialog. |
| Multiple games or an unverified board | Open just one active game tab, choose `--site` when applicable, and return the board to its latest move. |
| Repeat stopped unexpectedly | Leave the game tab open and run `./play continue --site chesscom` or `./play continue --site lichess`. |

### Manual Stockfish install

If automatic download is unavailable, download and extract the matching CPU build from the [official Stockfish 19 release](https://github.com/official-stockfish/Stockfish/releases/tag/sf_19). Put its executable at the path below or make `stockfish` available on `PATH`. On macOS or Linux, use `chmod +x` on the installed executable if needed. Rerun setup to verify the engine.

| Platform | Project executable path |
| --- | --- |
| macOS | `engine/stockfish/stockfish-macos-universal` |
| Windows | `engine/stockfish/stockfish.exe` |
| Linux | `engine/stockfish/stockfish` |

## Repository layout

- `stockfish_player/` contains the application code and browser overlay.
- `tests/` contains the regression suite.
- `docs/` contains the README screenshot.
- Run setup and the `play` or `play.cmd` launcher from the project root.

## License

The project code is [MIT licensed](LICENSE). Stockfish is installed separately from the [official Stockfish 19 release](https://github.com/official-stockfish/Stockfish/releases/tag/sf_19) and is licensed under the [GNU GPLv3](https://github.com/official-stockfish/Stockfish/blob/master/Copying.txt).
