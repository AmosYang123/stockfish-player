import hashlib
import io
import sys
import tarfile
import zipfile

import pytest

import setup


@pytest.mark.parametrize(("system", "cpu", "asset"), [
    ("darwin", "arm64", "stockfish-macos-universal.tar.gz"),
    ("darwin", "x86_64", "stockfish-macos-universal.tar.gz"),
    ("win32", "AMD64", "stockfish-windows-x86-64-universal.zip"),
    ("win32", "ARM64", "stockfish-windows-arm64-universal.zip"),
    ("linux", "aarch64", "stockfish-linux-arm64-universal.tar.gz"),
    ("linux", "x86_64", "stockfish-linux-x86-64-universal.tar.gz"),
])
def test_selects_pinned_asset(system, cpu, asset):
    assert setup.asset_for(system, cpu) == asset
    assert len(setup.ASSETS[asset]) == 64


@pytest.mark.parametrize("system", ["linux", "win32"])
def test_installs_only_expected_binary_after_verification(monkeypatch, tmp_path, system):
    asset = setup.asset_for(system, "x86_64")
    destination = tmp_path / "engine" / "stockfish"
    data = io.BytesIO()
    if system == "linux":
        with tarfile.open(fileobj=data, mode="w:gz") as package:
            member = tarfile.TarInfo(f"stockfish/{asset.removesuffix('.tar.gz')}")
            member.size = len(b"engine")
            package.addfile(member, io.BytesIO(b"engine"))
    else:
        with zipfile.ZipFile(data, mode="w") as package:
            package.writestr(f"stockfish/{asset.removesuffix('.zip')}.exe", b"engine")
            package.writestr("unrelated", b"ignore")
    archive = data.getvalue()
    monkeypatch.setitem(setup.ASSETS, asset, hashlib.sha256(archive).hexdigest())
    monkeypatch.setattr(setup, "urlopen", lambda *_args, **_kwargs: io.BytesIO(archive))

    def verify(path):
        assert path.read_bytes() == b"engine"
        assert not destination.exists()

    monkeypatch.setattr(setup, "verify_engine", verify)
    setup.install_engine(asset, destination)
    assert destination.read_bytes() == b"engine"
    assert list(destination.parent.iterdir()) == [destination]


@pytest.mark.parametrize("interrupted", [False, True])
def test_download_failure_leaves_existing_engine_and_cleans_staging(monkeypatch, tmp_path, interrupted):
    class BrokenDownload(io.BytesIO):
        def read(self, _size):
            raise ConnectionResetError("interrupted")

    asset = setup.asset_for("linux", "x86_64")
    destination = tmp_path / "stockfish"
    destination.write_bytes(b"existing")
    response = BrokenDownload(b"") if interrupted else io.BytesIO(b"checksum mismatch")
    monkeypatch.setattr(setup, "urlopen", lambda *_args, **_kwargs: response)
    error = ConnectionResetError if interrupted else RuntimeError
    with pytest.raises(error, match="interrupted|checksum"):
        setup.install_engine(asset, destination)
    assert destination.read_bytes() == b"existing"
    assert list(tmp_path.iterdir()) == [destination]


def test_setup_keeps_custom_engine(monkeypatch, tmp_path):
    engine = tmp_path / "my engine"
    python = tmp_path / "python"
    python.touch()
    verified = []
    monkeypatch.setattr(sys, "argv", ["setup.py"])
    monkeypatch.setattr(sys, "version_info", (3, 12))
    monkeypatch.setattr(setup, "PROJECT", tmp_path)
    monkeypatch.setattr(setup, "PYTHON", python)
    monkeypatch.setattr(setup, "dependencies_ready", lambda: True)
    monkeypatch.setattr(setup, "stockfish_path", lambda: str(engine))
    monkeypatch.setattr(setup, "verify_engine", verified.append)

    def unexpected_download(*_args):
        pytest.fail("Setup should reuse an existing engine")

    monkeypatch.setattr(setup, "install_engine", unexpected_download)
    assert setup.main() == 0
    assert verified == [str(engine)]
