"""What is kept when the window stops because of an error: a report to send, and the flight."""
from __future__ import annotations

import os
import platform
import sys
import time
import traceback
from importlib import metadata
from pathlib import Path

import numpy as np
import pygame

from ..flight import SUFFIX, Flight, FlightError
from .preferences import data_folder

STALE = 20.0        # s without a new autosave, after which the window that wrote it is taken to be gone


def write_report(app, problem: BaseException) -> Path | None:
    """Write what happened to a text file and return where it is.  Never raises."""
    try:
        try:
            version = metadata.version("drone-jammer")
        except metadata.PackageNotFoundError:
            version = "not installed, run from its folder"
        sim = app.sim
        lines = [
            "Drone and jammer stopped because of an error.",
            "Sending this file to whoever looks after the program helps to get it fixed.",
            "It holds no names and no files of yours: your home folder is written as ~.",
            "",
            f"When:      {time.strftime('%Y-%m-%d %H:%M:%S')}",
            f"Program:   {version}",
            f"Python:    {platform.python_version()} on {platform.system()} {platform.release()} ({platform.machine()})",
            f"Libraries: pygame {pygame.version.ver}, SDL {'.'.join(map(str, pygame.get_sdl_version()))}, NumPy {np.__version__}",
            (f"Window:    {app.window.get_width()} x {app.window.get_height()}, {app.theme.name}, text {app.text_size}, "
             f"tab {app.tab}, {app.frame_rate} pictures a second"),
            (f"Mission:   {sim.number}, {'hunt' if app.session.hunt else 'free flight'}, {sim.preset}, "
             f"{len(sim.jammers)} jammer(s), {sim.status} at {sim.time:.1f} s"),
            f"Watching:  {'a saved flight' if app.watching else 'no'}; replay: {'yes' if app.recorder.cursor is not None else 'no'}",
            "",
            *traceback.format_exception(type(problem), problem, problem.__traceback__),
        ]
        text = "\n".join(line.rstrip("\n") for line in lines).replace(str(Path.home()), "~") + "\n"
        path = data_folder() / "crashes" / f"crash-{time.strftime('%Y%m%d-%H%M%S')}.txt"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path
    except Exception:       # noqa: BLE001 - the report must not hide the error it is about
        return None


def say_so(report: Path | None, kept: bool) -> None:
    """Tell whoever started the program, in the terminal, what was kept."""
    if sys.stderr is None:      # a double-click app has no terminal
        return
    words = ["", "Drone and jammer stopped because of an error."]
    if report:
        words.append(f"A report was written to {report}")
    if kept:
        words.append("The flight so far was kept. It will be in the Record tab next time.")
    print("\n".join(words), file=sys.stderr)


def autosave_path() -> Path:
    return data_folder() / "autosave" / f"flight-{os.getpid()}{SUFFIX}"


def left_behind() -> list[Flight]:
    """Flights that a window was in the middle of when it stopped, oldest first; their files are removed.

    A window that is still running writes its file anew every few seconds, so a file
    that has not changed for a while belongs to one that is gone.
    """
    found = []
    try:
        files = sorted((data_folder() / "autosave").glob("*" + SUFFIX), key=lambda path: path.stat().st_mtime)
    except OSError:
        return found
    for path in files:
        try:
            if time.time() - path.stat().st_mtime < STALE:
                continue
            flight = Flight.load(path)
            flight.cut_short = True
            found.append(flight)
        except (FlightError, OSError):
            pass                # a file cut off by the crash itself
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
    return found
