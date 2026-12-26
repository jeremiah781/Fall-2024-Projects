# -*- mode: python ; coding: utf-8 -*-
"""How PyInstaller builds the app: a folder on Linux and Windows, an .app on macOS.

Run ``pyinstaller drone_and_jammer.spec`` in this folder.  The result is in ``dist``.
"""
import sys
from importlib.metadata import version
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files

NAME = "Drone and jammer"

analysis = Analysis(
    ["drone_and_jammer.py"],
    pathex=[str(Path(SPECPATH).parent)],            # PyInstaller does not see a package installed with pip -e
    datas=collect_data_files("drone_jammer"),       # the fonts and their licence
    excludes=["matplotlib", "pytest"],              # SciPy would take them along wherever they are installed
)
# pip's notes on the package go along, because a crash report reads the version from them.
# One of them names the folder the app was built in; that one stays here.
analysis.datas = [entry for entry in analysis.datas if Path(entry[0]).name != "direct_url.json"]
program = EXE(PYZ(analysis.pure), analysis.scripts, exclude_binaries=True, name=NAME, console=False)
folder = COLLECT(program, analysis.binaries, analysis.datas, name=NAME)
if sys.platform == "darwin":
    BUNDLE(folder, name=f"{NAME}.app", version=version("drone-jammer"))
