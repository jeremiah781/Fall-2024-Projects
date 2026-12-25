"""Check the app that PyInstaller built, without a screen: ``python check_app.py``.

The app must still be running after ten seconds, and it must make a GIF of a flight by
starting itself once more, as the window does for Ctrl+G.  On Linux and macOS it is then
asked to close and must leave its preferences behind.  Windows has no such request, so
there the app is only stopped.
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from drone_jammer import Flight, Simulation

NAME = "Drone and jammer"
PROGRAMS = {"win32": f"{NAME}/{NAME}.exe", "darwin": f"{NAME}.app/Contents/MacOS/{NAME}"}
STAY_UP = 10        # s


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
    with tempfile.TemporaryDirectory() as folder:
        home, gif = Path(folder, "home"), Path(folder, "check.gif")
        quiet = {**os.environ, "SDL_VIDEODRIVER": "dummy", "SDL_AUDIODRIVER": "dummy", "DRONE_JAMMER_HOME": str(home)}
        window = subprocess.Popen([program], env=quiet)
        try:
            try:
                window.wait(timeout=STAY_UP)
            except subprocess.TimeoutExpired:
                print(f"The app is still running after {STAY_UP} s.")
            else:
                sys.exit(f"The app stopped by itself, with exit code {window.returncode}.")
            made = subprocess.run([program, "-m", "drone_jammer", short_flight(Path(folder)), "--gif", gif],
                                  env=quiet, stdout=subprocess.DEVNULL, timeout=120, check=False)
            size = gif.stat().st_size if gif.exists() else 0
            if made.returncode or not size:
                sys.exit(f"The app made no GIF: exit code {made.returncode}.")
            print(f"It made a GIF of {size / 1e3:.0f} kB by starting itself.")
        finally:
            window.terminate()
            window.wait(timeout=30)
        if sys.platform != "win32":
            if window.returncode or not (home / "preferences.json").is_file():
                sys.exit(f"The app did not close as asked: exit code {window.returncode}, "
                         f"preferences {'saved' if (home / 'preferences.json').is_file() else 'missing'}.")
            print("It closed when asked and saved its preferences.")


if __name__ == "__main__":
    main()
