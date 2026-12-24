"""``python -m drone_jammer`` opens the window."""
from __future__ import annotations

import argparse

import numpy as np

from .config import JAMMER_KINDS, PRESETS


def parse(arguments=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m drone_jammer", description="Hunt a GPS jammer with a drone.")
    parser.add_argument("--seed", type=int, help="fly the same missions again")
    parser.add_argument("--preset", choices=[name.lower() for name in PRESETS], help="difficulty to start with")
    parser.add_argument("--jammer", choices=JAMMER_KINDS, help="jammer waveform (default: sweep)")
    parser.add_argument("--theme", choices=("day", "night", "high_contrast"), help="default: the one used last")
    parser.add_argument("--compact", action="store_true", help="only the chart and the flight recorder")
    parser.add_argument("--fullscreen", action="store_true")
    options = parser.parse_args(arguments)
    if options.seed is not None and options.seed < 0:
        parser.error("--seed must be 0 or more")
    return options


def main(arguments=None) -> None:
    options = parse(arguments)
    from .config import Config
    from .gui.app import App
    from .simulation import Simulation
    config = Config()
    if options.jammer:
        config.radio.jammer_kind = options.jammer
    sim = Simulation(config, seed=options.seed)
    if options.preset:
        sim.apply_preset(options.preset)
        sim.reset(np.random.default_rng(options.seed))      # so the obstacles follow the preset too
    App(sim, theme=options.theme, fullscreen=options.fullscreen, compact=options.compact).run()


if __name__ == "__main__":
    main()
