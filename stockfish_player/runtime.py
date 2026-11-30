"""Platform-specific paths and process locks."""
import os
import shutil
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
SETUP_COMMAND = "py -3.12 setup.py" if os.name == "nt" else "python3.12 setup.py"
ENGINE_NAMES = {
    "darwin": "stockfish-macos-universal",
    "win32": "stockfish.exe",
    "linux": "stockfish",
}
ENGINE = PROJECT / "engine" / "stockfish" / ENGINE_NAMES.get(sys.platform, "stockfish")


def stockfish_path(override=None):
    if override is not None:
        path = override.expanduser().resolve()
    elif ENGINE.is_file():
        path = ENGINE
    else:
        executable = shutil.which("stockfish")
        if executable:
            return str(Path(executable).resolve())
        raise FileNotFoundError(f"Stockfish was not found. Run {SETUP_COMMAND}, install it at {ENGINE}, or add it to PATH. See README.md.")
    if not path.is_file():
        raise FileNotFoundError(f"Stockfish was not found at {path}. See README.md.")
    return str(path)


def chrome_port_file():
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        directory = base / "Google" / "Chrome" / "User Data"
    elif sys.platform == "darwin":
        directory = Path.home() / "Library" / "Application Support" / "Google" / "Chrome"
    else:
        base = os.environ.get("CHROME_CONFIG_HOME") or os.environ.get("XDG_CONFIG_HOME")
        directory = (Path(base) if base else Path.home() / ".config") / "google-chrome"
    return directory / "DevToolsActivePort"


def lock_session(file):
    """Hold a nonblocking exclusive lock until the caller closes the file."""
    if sys.platform == "win32":
        import errno
        import msvcrt

        file.seek(0)
        try:
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            if error.errno in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                raise BlockingIOError from error
            raise
    else:
        import fcntl

        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
