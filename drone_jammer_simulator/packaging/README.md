# The app

This folder turns the window into an app that opens with a double click and needs no Python. PyInstaller builds for the system it runs on, so Linux, Windows and macOS each build their own.

## Build it

In this folder, in a new virtual environment, so that the app carries only what it needs:

```bash
pip install -e .. pyinstaller
pyinstaller drone_and_jammer.spec
python check_app.py
```

The app is then in `dist`:

| System | What comes out | To start it |
| --- | --- | --- |
| Linux | the folder `Drone and jammer` | run the file `Drone and jammer` in it |
| Windows | the folder `Drone and jammer` | open `Drone and jammer.exe` in it |
| macOS | `Drone and jammer.app` | open it |

On Linux and Windows the program needs the `_internal` folder beside it, so move and pack the folder as a whole.

`check_app.py` starts the app without a screen. The app must fly, which it shows by keeping its flight safe on disk within half a minute, and it must make a GIF by starting itself, as the window does for `Ctrl+G`. On Linux and macOS it must also close when asked and leave its preferences behind.

## What to expect

Built on Linux with Python 3.13, the folder is 196 MB, or 73 MB as a `.tar.gz`. SciPy and NumPy are more than half of it. The app starts in about a second, as fast as `python -m drone_jammer`.

The Linux app needs a system at least as new as the one it was built on; GitHub builds it on Ubuntu 22.04. The apps are not signed, so Windows and macOS warn before they open one for the first time.

GitHub builds the three apps and runs `check_app.py` on each. Nobody has yet opened the Windows or the macOS app by hand.

## Files

| File | Contents |
| --- | --- |
| `drone_and_jammer.py` | what the app runs: the window, as `python -m drone_jammer` does |
| `drone_and_jammer.spec` | the recipe for PyInstaller: the name, no console window, the fonts |
| `check_app.py` | the check described above |

`.github/workflows/drone-jammer.yml`, at the top of the repository, builds, checks and packs all three on GitHub.
