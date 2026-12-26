"""Check the app that PyInstaller built, without a screen: ``python check_app.py``.

The app must stay up and fly: within half a minute it has to keep the flight in the air
safe on disk, which only a window whose loop is running does.  It must also make a GIF of
a flight by starting itself once more, as the window does for Ctrl+G.  On Linux and macOS
it is then asked to close and must leave its preferences behind.  Windows has no such
request, so there the app is only stopped.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from drone_jammer import Flight, Simulation

NAME = "Drone and jammer"
PROGRAMS = {"win32": f"{NAME}/{NAME}.exe", "darwin": f"{NAME}.app/Contents/MacOS/{NAME}"}
PATIENCE = 30       # s for the first flight to be kept safe; it takes about six


def short_flight(folder: Path) -> Path:
    """Two seconds of the autopilot, saved."""
    sim = Simulation(seed=5)
    readings = [sim.reading()]
    for _ in range(20):
        sim.advance(0.1, sim.autopilot_heading())
        readings.append(sim.reading())
    return Flight.of(sim, readings, "Autopilot").save(folder / "check")


def main() -> None:
    program = Path(__file__).resolve().parent / "dist" / PROGRAMS.get(sys.platform, f"{NAME}/{NAME}")
    # On Windows a dying app or a virus scanner may still hold a file when the folder goes.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        home, gif = Path(folder, "home"), Path(folder, "check.gif")
        home.mkdir()
        # A first start begins with the guided first hunt, in which the user flies; this one should fly at once.
        (home / "preferences.json").write_text(json.dumps({"tips_seen": True}), encoding="utf-8")
        quiet = {**os.environ, "SDL_VIDEODRIVER": "dummy", "SDL_AUDIODRIVER": "dummy", "DRONE_JAMMER_HOME": str(home)}
        window = subprocess.Popen([program], env=quiet)
        try:
            started = time.monotonic()
            while not any((home / "autosave").glob("*")):
                if window.poll() is not None:
                    sys.exit(f"The app stopped by itself, with exit code {window.returncode}.")
                if time.monotonic() - started > PATIENCE:
                    sys.exit(f"The app is up but kept no flight safe in {PATIENCE} s: its window is not running.")
                time.sleep(0.25)
            print(f"The app is flying: it kept its flight safe after {time.monotonic() - started:.0f} s.")
            made = subprocess.run([program, "-m", "drone_jammer", short_flight(Path(folder)), "--gif", gif],
                                  env=quiet, stdout=subprocess.DEVNULL, timeout=120, check=False)
            size = gif.stat().st_size if gif.exists() else 0
            if made.returncode or not size:
                sys.exit(f"The app made no GIF: exit code {made.returncode}.")
            print(f"It made a GIF of {size / 1e3:.0f} kB by starting itself.")
        finally:
            window.terminate()
            try:
                window.wait(timeout=30)
            except subprocess.TimeoutExpired:       # never leave an app without a window behind
                window.kill()
                window.wait()
        if sys.platform != "win32":
            if window.returncode or not (home / "preferences.json").is_file():
                sys.exit(f"The app did not close as asked: exit code {window.returncode}, "
                         f"preferences {'saved' if (home / 'preferences.json').is_file() else 'missing'}.")
            print("It closed when asked and saved its preferences.")


if __name__ == "__main__":
    main()
