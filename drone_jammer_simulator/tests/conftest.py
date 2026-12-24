import os

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

import pytest


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """Keep preferences, logs and pictures out of the real home folder."""
    monkeypatch.setenv("DRONE_JAMMER_HOME", str(tmp_path / "home"))
    return tmp_path / "home"
