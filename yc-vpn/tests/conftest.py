"""Fixtures that keep every test away from the real home directory and tools.

HOME and PATH point into the test's temporary directory for every test, and
XDG_CONFIG_HOME is unset, so a config, a secret store or the yc runner that a
test does not replace finds nothing real to read, run or change.
"""

from collections.abc import Callable
from pathlib import Path

import pytest

_OPENBAO_VARIABLES = ("ADDR", "TOKEN", "TOKEN_PATH", "CACERT")


@pytest.fixture(autouse=True)
def home_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    for name in _OPENBAO_VARIABLES:
        monkeypatch.delenv(f"BAO_{name}", raising=False)
        monkeypatch.delenv(f"VAULT_{name}", raising=False)
    return home


@pytest.fixture(autouse=True)
def bin_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "bin"
    directory.mkdir()
    monkeypatch.setenv("PATH", str(directory))
    return directory


@pytest.fixture
def install(bin_dir: Path) -> Callable[[str, str], Path]:
    def install_script(name: str, body: str) -> Path:
        path = bin_dir / name
        _ = path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
        path.chmod(0o755)
        return path

    return install_script
