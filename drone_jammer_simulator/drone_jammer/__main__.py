"""``python -m drone_jammer`` opens the window."""
from __future__ import annotations

import argparse
import copy
import faulthandler
import sys
from pathlib import Path

from .config import JAMMER_KINDS, PRESETS


def parse(arguments=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m drone_jammer", description="Hunt a GPS jammer with a drone.")
    parser.add_argument("flight", nargs="?", type=Path, help="a saved flight to watch")
    parser.add_argument("--mission", "--seed", type=int, metavar="NUMBER", help="fly this mission: always the same map")
    parser.add_argument("--hunt", action="store_true", help="hide the jammer and find it yourself")
    parser.add_argument("--daily", action="store_true", help="today's hunt: the same jammer for everyone")
    parser.add_argument("--compare", type=Path, metavar="FLIGHT", help="show this flight on the same map")
    parser.add_argument("--gif", type=Path, metavar="FILE", help="write the saved flight to a GIF and leave")
    parser.add_argument("--preset", choices=[name.lower() for name in PRESETS], help="difficulty to start with")
    parser.add_argument("--jammer", choices=JAMMER_KINDS,
                        help="what the jammer sends (default: sweep); spoof is fake GPS, which does not jam but lies")
    parser.add_argument("--no-spoof-check", action="store_true",
                        help="the drone believes GPS even when its motion sensors say otherwise")
    parser.add_argument("--drones", type=int, choices=(1, 2), help="2 adds a wingman that takes bearings of its own")
    parser.add_argument("--theme", choices=("day", "night", "high_contrast"), help="default: the one used last")
    parser.add_argument("--unit", choices=("m", "km", "ft", "NM"), help="for distances, default: the one used last")
    parser.add_argument("--text-size", choices=("normal", "large", "largest"), help="default: the one used last")
    parser.add_argument("--compact", action="store_true", help="only the chart and the flight recorder")
    parser.add_argument("--fullscreen", action="store_true", help="fill the screen")
    options = parser.parse_args(arguments)
    if options.mission is not None and not 0 <= options.mission < 10 ** 9:
        parser.error("--mission must be from 0 to 999999999")
    if options.gif and not options.flight:
        parser.error("--gif needs a saved flight: python -m drone_jammer my.flight --gif my.gif")
    if options.gif and options.gif.suffix.lower() != ".gif":
        options.gif = options.gif.with_name(options.gif.name + ".gif")
    return options


def main(arguments=None) -> None:
    options = parse(arguments)
    if sys.stderr is not None:      # a double-click app has none
        faulthandler.enable()       # if the machinery below Python falls over, say where
    from .config import Config
    from .flight import Flight, FlightError
    from .simulation import Simulation
    try:
        flight = Flight.load(options.flight) if options.flight else None
        rival = Flight.load(options.compare) if options.compare else None
    except FlightError as problem:
        sys.exit(str(problem))
    if options.gif:
        from .gui.movie import make_gif
        try:
            options.gif.parent.mkdir(parents=True, exist_ok=True)
            with open(options.gif, "ab"):       # better to learn now than after the whole film is made
                pass
            count = make_gif(flight, options.gif, options.theme or "day", options.unit or "m", rival)
        except OSError as problem:
            sys.exit(f"{options.gif} could not be written: {problem.strerror or problem}")
        print(f"Wrote {options.gif}, {count} pictures.")
        return

    from .gui.app import App
    # Flying against a saved flight means flying what it flew: its map, its settings, its game.
    racing = rival is not None and flight is None
    config = copy.deepcopy(rival.sim.config) if racing else Config()
    if options.jammer:
        config.radio.jammer_kind = options.jammer
    if options.drones:
        config.world.drones = options.drones
    if options.no_spoof_check:
        config.radio.spoof_check = False
    number = options.mission
    if number is None and racing:
        number = rival.sim.number
    sim = Simulation(config, seed=number)
    preset = options.preset or (rival.sim.preset if racing and rival.sim.preset != "Custom" else None)
    if preset:
        sim.apply_preset(preset)
        sim.start(sim.number)               # so the obstacles follow the preset too
    app = App(sim, theme=options.theme, fullscreen=options.fullscreen, compact=options.compact,
              hunt=True if options.hunt else rival.hunt if racing else None,
              text_size=options.text_size.capitalize() if options.text_size else None,
              remember=not (options.preset or options.jammer or options.no_spoof_check or options.drones or racing))
    if options.unit:
        app.chart.unit = options.unit
    if flight or rival or options.daily or options.hunt or options.mission is not None:
        app.lesson.put_off()        # the guided first hunt can wait: this start was for something else
    if options.daily:
        app.fly_daily()
    if flight:
        app.open_flight(flight)
    if rival:
        app.compare(rival)
    app.run()


if __name__ == "__main__":
    main()
