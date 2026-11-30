"""Install Stockfish Player's local dependencies."""
import argparse
import hashlib
import http.client
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path
from urllib.request import urlopen

if __name__ == "__main__":
    sys.dont_write_bytecode = True

from stockfish_player.runtime import ENGINE, PROJECT, SETUP_COMMAND, chrome_port_file, lock_session, stockfish_path


RELEASE_URL = "https://github.com/official-stockfish/Stockfish/releases/download/sf_19"
ASSETS = {
    "stockfish-macos-universal.tar.gz": "a1f0e3bcc5a6927a11fe6fc8e54a779754645f3c2bae2cf13420fd1957adaa77",
    "stockfish-linux-arm64-universal.tar.gz": "fe26cfd1d9db4c8af3d21e24d9ff34cacb31c1f940085a7583da11796f2bac01",
    "stockfish-linux-x86-64-universal.tar.gz": "9defc0d4e55d49c65a6d042f3e571a39fcea499ade6dbe741b53b8c65e03611f",
    "stockfish-windows-arm64-universal.zip": "8372ad3f0d7276deb2c70f801f541ec7db463219fc6d9c7592864e542aa4f401",
    "stockfish-windows-x86-64-universal.zip": "3c8bf1f9ea66a09350a40df4f632288285ac206d99f33ab5842c408fc30b48a7",
}
VENV = PROJECT / ".venv"
PYTHON = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
REQUIREMENTS = PROJECT / "requirements.txt"
CHECK_DEPS = """
import sys
from importlib.metadata import version
from pathlib import Path

import chess.engine
from playwright.sync_api import sync_playwright

for line in Path(sys.argv[1]).read_text(encoding="utf-8").splitlines():
    name, expected = line.split("==")
    if version(name) != expected:
        raise SystemExit(1)
"""


def asset_for(system, machine):
    if system == "darwin":
        return "stockfish-macos-universal.tar.gz"
    architectures = {"arm64": "arm64", "aarch64": "arm64", "amd64": "x86-64", "x86_64": "x86-64"}
    cpu = architectures.get(machine.lower())
    if cpu and system == "win32":
        return f"stockfish-windows-{cpu}-universal.zip"
    if cpu and system == "linux":
        return f"stockfish-linux-{cpu}-universal.tar.gz"
    raise RuntimeError(f"No automatic Stockfish download for {system} / {machine}. See the manual install in README.md.")


def verify_engine(path):
    result = subprocess.run(
        [str(path)], input=b"uci\nquit\n", capture_output=True, timeout=15, check=True,
    )
    if b"uciok" not in result.stdout.splitlines():
        raise RuntimeError(f"Stockfish did not respond to UCI at {path}.")


def install_engine(asset, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".stockfish-", dir=destination.parent) as directory:
        archive = Path(directory) / asset
        digest = hashlib.sha256()
        with urlopen(f"{RELEASE_URL}/{asset}", timeout=30) as response, archive.open("wb") as output:
            while chunk := response.read(1024 * 1024):
                output.write(chunk)
                digest.update(chunk)
        if digest.hexdigest() != ASSETS[asset]:
            raise RuntimeError("The Stockfish download did not match its SHA-256 checksum.")

        executable = archive.parent / destination.name
        with executable.open("wb") as output:
            if asset.endswith(".zip"):
                with zipfile.ZipFile(archive) as package:
                    with package.open(f"stockfish/{asset.removesuffix('.zip')}.exe") as binary:
                        shutil.copyfileobj(binary, output)
            else:
                with tarfile.open(archive, "r:gz") as package:
                    member = package.getmember(f"stockfish/{asset.removesuffix('.tar.gz')}")
                    if not member.isfile():
                        raise RuntimeError("The Stockfish archive does not contain the expected executable.")
                    with package.extractfile(member) as binary:
                        shutil.copyfileobj(binary, output)
        if os.name != "nt":
            executable.chmod(executable.stat().st_mode | stat.S_IXUSR)
        verify_engine(executable)
        executable.replace(destination)


def dependencies_ready():
    if not PYTHON.is_file():
        return False
    probe = subprocess.run(
        [str(PYTHON), "-B", "-c", CHECK_DEPS, str(REQUIREMENTS)],
        capture_output=True, timeout=30,
    )
    return probe.returncode == 0


def check_setup():
    print(f"Python {platform.python_version()}")
    ready = dependencies_ready()
    print(f"Dependencies {'ready' if ready else 'missing or incomplete'}")
    try:
        engine = stockfish_path()
        verify_engine(engine)
        print(f"Stockfish ready at {engine}")
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"Stockfish check failed. {error}")
        ready = False

    try:
        port, target = chrome_port_file().read_text().split()[:2]
        if not (port.isascii() and port.isdigit() and 0 < int(port) < 65536
                and re.fullmatch(r"/devtools/browser/[a-zA-Z0-9-]+", target)):
            raise ValueError
        print("Chrome debugging endpoint found. Chrome may ask for permission when you connect.")
    except (OSError, ValueError):
        print("Chrome debugging endpoint unavailable. Optional for local play. See browser setup in README.md.")
    return 0 if ready else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Check readiness without installing anything.")
    args = parser.parse_args()
    if sys.version_info < (3, 12):
        print(f"Use Python 3.12 or newer. Run {SETUP_COMMAND}.", file=sys.stderr)
        return 1

    step = "Checking installation" if args.check else "Starting setup"
    try:
        if args.check:
            return check_setup()
        with (PROJECT / ".setup.lock").open("a") as lock:
            lock_session(lock)
            step = "Creating the virtual environment"
            if not PYTHON.is_file():
                subprocess.run([sys.executable, "-m", "venv", str(VENV)], check=True)
            step = "Installing Python dependencies"
            if dependencies_ready():
                print("Using existing Python dependencies.")
            else:
                subprocess.run(
                    [str(PYTHON), "-m", "pip", "install", "-r", str(REQUIREMENTS)], check=True,
                )
                if not dependencies_ready():
                    raise RuntimeError("The installed dependencies did not pass the readiness check.")

            step = "Checking Stockfish"
            try:
                engine = stockfish_path()
            except FileNotFoundError:
                step = "Installing Stockfish"
                asset = asset_for(sys.platform, platform.machine())
                print(f"Downloading {asset}…", flush=True)
                install_engine(asset, ENGINE)
                engine = str(ENGINE)
            else:
                verify_engine(engine)
                print(f"Using existing Stockfish at {engine}.")
    except KeyboardInterrupt:
        print(f"Setup interrupted. Run {SETUP_COMMAND} to retry.", file=sys.stderr)
        return 130
    except (OSError, RuntimeError, KeyError, subprocess.SubprocessError, tarfile.TarError,
            zipfile.BadZipFile, http.client.HTTPException) as error:
        print(f"{step} failed. {error}", file=sys.stderr)
        print(f"See README.md, then run {SETUP_COMMAND} again.", file=sys.stderr)
        return 1

    launcher = r".\play.cmd" if os.name == "nt" else "./play"
    print(f"Setup complete. Try {launcher} local --side black --seconds 1")
    return 0


if __name__ == "__main__":
    sys.exit(main())
