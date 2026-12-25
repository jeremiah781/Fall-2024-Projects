"""Find the jammer by radio alone, then watch the hunt.

    python examples/hunt_by_radio.py                  practise, try it on new missions, then open the window
    python examples/hunt_by_radio.py --watch          open the window on the hunter trained last
    python examples/hunt_by_radio.py --mission 48213  let it fly this mission and save the flight
    python examples/hunt_by_radio.py --cores 4        practise and try in four processes at once
    python examples/hunt_by_radio.py --no-battery     try it with nothing but the mission clock to stop it

With ``reveal_state=False`` an observation does not say where the jammer is, and
the drone's position in it is the drone's own estimate, which drifts once the
jammer drowns GPS.  What is left is the radio picture, and this hunter takes one
thing from it: how loud the jammer is.

How it works.  Loudness falls with distance, so a reading draws a ring around the
drone on which the jammer may lie, and readings from several places narrow that
down.  The hunter keeps a score for every place on a grid: how well a jammer there
would explain all that was heard.  It flies to the best place and changes its mind
only when another has become clearly better.

What is learned.  Six numbers, in thirty practice flights that take ten seconds:
how loud the jammer is at a given distance, how fast that falls, by how much and
for how long a reading can be off, and how near the start a jammer can be.  The
reward teaches them.  It says how many metres closer each step brought the drone,
so a flight steered by the reward ends on the jammer, and adding the metres up
backwards from there gives the distance at every reading.  After practice the
hunter never sees a reward, nor anything else that tells where the jammer is.

What is not learned.  The tracker, the steering rule and the settings below are
written by hand.  A learned policy did not work: the network of ``train.py``,
taught the same way for two minutes but fed the slope of the loudness along its
path instead of the jammer's position, found none of 40 jammers, and one of 40
with a longer memory and more foresight.

Where it fails.  Loudness is a poor compass.  Ground and buildings put a reading
off by 4 dB or so for a hundred metres at a time, and halving the distance adds
only 7 dB.  So far from the jammer the hunter knows roughly how far away it is
but hardly on which side, tries one, and often has to turn back.  The battery
lasts 1,000 m and seldom forgives that: with it the hunter finds about one jammer
in four, without it nine in ten, though in two minutes where the agent of
``train.py``, which is told where the jammer is, takes 22 seconds.  Behind a
building the jammer sounds further away than it is.  Within some 250 m of it the
drone's own position drifts by a metre or more a second, so the last metres can
take several passes.  The six numbers belong to the jammer they were learned on.
A jammer that sends a tone is not heard at all: the tone sits on the telemetry
carrier, in the part of the picture left out here.  Several jammers, moving
jammers and the other presets have not been tried.
"""
from __future__ import annotations

import argparse
import functools
import multiprocessing
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

from drone_jammer import Config, DroneJammerEnv
from drone_jammer.env import HEADINGS

HERE = Path(__file__).resolve().parent
STATE = 16          # the last 16 numbers of an observation, see the docstring of DroneJammerEnv
COMPASS = np.column_stack([np.cos(HEADINGS), np.sin(HEADINGS)])     # where each of the 8 actions points
CELLS = 100         # places along each side of the tracker's grid
DROWNED = 0.25      # of the field: nearer the jammer than this GPS is lost, and the drone's own position drifts
FORGET = 0.99       # share of a score that is left a step later, once the position drifts
DOUBT = 2.0         # how much better another place must explain things before the hunter turns to it
CHECK = 15          # steps between two looks at the reward in a practice flight


def loudness(observation: np.ndarray) -> float:
    """How strong the jammer is, in dB, from the radio picture.

    The lowest fifth of the picture is left out, because the drone's own telemetry
    is there.  Eight units of the picture are 100 dB, hence the 1.25.
    """
    picture = observation[:-STATE].astype(float)
    return float(10 * np.log10(np.mean(10 ** (1.25 * picture[len(picture) // 5:]))))


def steer(way: np.ndarray, free: np.ndarray, heading: int) -> int:
    """The action that leads ``way``, but not into a wall within 50 m, and rather straight on than zigzag."""
    return int(np.argmax(COMPASS @ way - 2 * np.clip(1 - 2 * free, 0, 1) + 0.3 * COMPASS @ COMPASS[heading]))


@dataclass
class Ear:
    """What practice teaches.  Distances are in field lengths, as in an observation."""

    level: float        # dB heard one field length from the jammer
    fall: float         # dB lost for every tenfold of distance
    slow: float         # dB by which readings stay off for a while: ground and buildings
    quick: float        # dB by which a reading differs from the next: flutter
    keep: float         # share of the slow error that is still there a step later
    nearest: float      # the jammer was never closer to the start than this

    def save(self, path: Path) -> None:
        with open(path, "wb") as file:      # an open file, or NumPy would add ".npz" to the name
            np.savez(file, **asdict(self))

    @classmethod
    def load(cls, path: Path) -> Ear:
        with np.load(path) as stored:
            return cls(**{name: float(stored[name]) for name in stored.files})


class Tracker:
    """Where the jammer may be: a score for every place on a grid, higher where it explains what was heard."""

    def __init__(self, ear: Ear, start: np.ndarray):
        middle = (np.arange(CELLS) + 0.5) / CELLS
        self.places = np.stack(np.meshgrid(middle, middle), axis=-1).reshape(-1, 2)
        self.ear = ear
        self.score = np.where(np.linalg.norm(self.places - start, axis=1) < ear.nearest, -np.inf, 0.0)
        self.off = np.zeros(len(self.places))       # the slow error each place has to assume by now
        self.unsure = ear.slow ** 2                 # how little is known of it: the same for every place
        self.loud = ear.level - ear.fall * np.log10(DROWNED)
        self.choice = None

    def hear(self, place: np.ndarray, level: float) -> None:
        """Score every place against one reading taken at ``place``.

        A jammer at some place ought to sound a certain level here.  What it does not
        explain is partly the slow error that place has been assuming all along; only
        the rest, the surprise, counts against it.  This is a Kalman filter per place.
        """
        ear = self.ear
        distance = np.maximum(np.linalg.norm(self.places - place, axis=1), 0.5 / CELLS)
        surprise = level - (ear.level - ear.fall * np.log10(distance)) - self.off
        spread = self.unsure + ear.quick ** 2
        self.score = (FORGET if level > self.loud else 1.0) * self.score - surprise ** 2 / (2 * spread)
        share = self.unsure / spread
        self.off = ear.keep * (self.off + share * surprise)
        self.unsure = ear.keep ** 2 * (1 - share) * self.unsure + (1 - ear.keep ** 2) * ear.slow ** 2

    def guess(self) -> np.ndarray:
        """The best place, unless the one chosen before is still nearly as good."""
        if self.choice is None or self.score[self.choice] < self.score.max() - DOUBT:
            self.choice = int(np.argmax(self.score))
        return self.places[self.choice]


class Hunter:
    """The agent for one mission.  All it is ever given is the observation."""

    def __init__(self, ear: Ear):
        self.ear, self.tracker, self.heading = ear, None, 0

    def best(self, observation: np.ndarray) -> int:
        """The action to take now.  It remembers what it heard before, so call it once per step."""
        state = observation[-STATE:].astype(float)
        if self.tracker is None:
            self.tracker = Tracker(self.ear, state[:2])
        self.tracker.hear(state[:2], loudness(observation))
        way = self.tracker.guess() - state[:2]
        self.heading = steer(way / (np.linalg.norm(way) + 1e-6), state[8:], self.heading)
        return self.heading


@functools.cache
def world(battery: bool, radio: bool) -> DroneJammerEnv:
    """The environment with the jammer's position left out.  Every process makes its own, once.

    Without ``battery`` only the mission clock ends a flight.  Without ``radio`` there is
    no picture in the observation, which is three times as fast for flying at random.
    """
    config = Config()
    config.world.use_energy = battery
    return DroneJammerEnv(reveal_state=False, spectrogram=radio, config=config)


def practise(seed: int) -> tuple[np.ndarray, np.ndarray] | None:
    """One practice flight steered by the reward.  Returns each level heard and the distance it was heard at.

    A step east and a step north: how much closer each brought the drone, which the
    reward tells, gives the direction of the jammer for the steps that follow.
    Returns None if the flight did not end on the jammer.
    """
    env = world(True, True)
    rewards, size = env.config.rewards, env.config.world.size
    observation, _ = env.reset(seed=seed)
    heard, closer, way, heading, over = [], [], np.zeros(2), 0, False
    while not over:
        look = len(heard) % CHECK
        heard.append(loudness(observation))
        heading = (3, 0)[look] if look < 2 else steer(way, observation[-8:], heading)
        observation, reward, terminated, truncated, _ = env.step(heading)
        closer.append((reward - rewards.step) / rewards.progress_per_metre)
        if look == 1:
            way = np.clip(closer[-2:], -3, 3)       # a collision costs as much as 10 m: not a direction
            way /= np.linalg.norm(way) + 1e-6
        over = terminated or truncated
    if reward < rewards.captured:
        return None
    closer = np.array(closer[:-1])                  # the last step earned the prize, not metres
    closer[closer < -5] -= rewards.collision / rewards.progress_per_metre
    distance = env.config.world.capture_radius + np.cumsum(closer[::-1])[::-1]
    return np.array(heard[:-1]), distance / size


def learn(flights: list) -> Ear:
    """The numbers of the ear, from practice flights that ended on the jammer."""
    levels, distance = (np.concatenate(part) for part in zip(*flights))
    far = distance > 0.03                           # the last metres are not known well enough
    fall, level = np.polyfit(-np.log10(distance[far]), levels[far], 1)
    # What the curve leaves over is a slow error that lasts plus a quick one that does not.
    # How alike two readings some steps apart are tells the two apart.
    left = [heard - (level - fall * np.log10(away)) for heard, away in flights]
    spread = float(np.mean(np.concatenate(left) ** 2))

    def alike(steps: int) -> float:
        return float(np.mean(np.concatenate([part[steps:] * part[:-steps] for part in left]))) / spread
    keep = (alike(20) / alike(5)) ** (1 / 15)
    lasting = min(alike(5) / keep ** 5, 1.0)
    return Ear(float(level), float(fall), float(np.sqrt(lasting * spread)), float(np.sqrt((1 - lasting) * spread)),
               float(keep), float(min(away[0] for _, away in flights)))


def fly(env, seed: int, choose) -> dict:
    """One mission.  Returns how it ended, for the report: the hunter is not shown it."""
    observation, _ = env.reset(seed=seed)
    over = False
    while not over:
        observation, _, terminated, truncated, info = env.step(choose(observation))
        over = terminated or truncated
    return info


def trial(ear: Ear | None, seed: int, battery: bool = True) -> tuple[bool, float]:
    """One mission, in whichever process is free: was the jammer found, and after how many seconds.

    Without an ear the mission is flown at random.
    """
    rng = np.random.default_rng(seed)
    choose = Hunter(ear).best if ear else lambda _: int(rng.integers(len(COMPASS)))
    info = fly(world(battery, ear is not None), seed, choose)
    return info["mission"]["outcome"] == "captured", info["time"]


def share_out(work, jobs: list, cores: int) -> list:
    """Do every job, ``cores`` at a time.  The results come back in the order of the jobs."""
    if cores == 1:
        return [work(*job) for job in jobs]
    # Started afresh on every system, as Windows and macOS do, so that it works the same on all three.
    with multiprocessing.get_context("spawn").Pool(cores) as pool:
        return pool.starmap(work, jobs)


def train(flights: int = 30, cores: int = 1) -> Ear:
    """Practise on the first missions there are; the trials use others."""
    flown = [flight for flight in share_out(practise, [(seed,) for seed in range(flights)], cores) if flight]
    ear = learn(flown)
    print(f"{len(flown)} of {flights} practice flights ended on the jammer. From them: a tenth of the field away the "
          f"jammer reads {ear.level + ear.fall:.0f} dB, and {ear.fall:.0f} dB less for every tenfold of distance; "
          f"readings are off by {ear.slow:.1f} dB for a while and by {ear.quick:.1f} dB from one to the next.")
    return ear


def watch(ear: Ear, battery: bool) -> None:
    """Missions in the window until it is closed."""
    config = Config()
    config.world.use_energy = battery
    env = DroneJammerEnv(reveal_state=False, render_mode="human", config=config)
    seed = 1
    while True:
        observation, _ = env.reset(seed=seed)
        hunter, over = Hunter(ear), False
        while not over:
            observation, _, terminated, truncated, _ = env.step(hunter.best(observation))
            over = terminated or truncated
            if env.window_closed:
                env.close()
                return
        seed += 1


def parse(arguments=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--missions", type=int, default=40, help="new missions to try the hunter on (default 40)")
    parser.add_argument("--cores", type=int, default=1, help="processes that practise and try at once (default 1)")
    parser.add_argument("--no-battery", action="store_true", help="only the mission clock ends a flight")
    parser.add_argument("--watch", action="store_true", help="watch the hunter trained last")
    parser.add_argument("--mission", type=int, help="fly this mission with the hunter trained last and save it")
    parser.add_argument("--no-window", action="store_true", help="stop after the trial")
    parser.add_argument("--agent", type=Path, default=HERE / "hunter.npz", help="where the hunter is kept")
    options = parser.parse_args(arguments)
    if options.mission is not None and not 0 <= options.mission <= 999_999_999:
        parser.error("--mission must be from 0 to 999999999")
    if options.cores < 1 or options.missions < 1:
        parser.error("--cores and --missions must be at least 1")
    if (options.watch or options.mission is not None) and not options.agent.exists():
        parser.error(f"{options.agent} does not exist yet. Train a hunter first: python examples/hunt_by_radio.py")
    return options


def main() -> None:
    options = parse()
    battery = not options.no_battery
    if options.watch or options.mission is not None:
        ear = Ear.load(options.agent)
    else:
        options.agent.parent.mkdir(parents=True, exist_ok=True)    # before the practice, not after
        ear = train(cores=options.cores)
        ear.save(options.agent)
        print(f"\nTrying it on {options.missions} missions it has never seen ...")
        for name, who in (("The hunter", ear), ("Flying at random", None)):
            flown = share_out(trial, [(who, 10_000 + k, battery) for k in range(options.missions)], options.cores)
            found = [seconds for captured, seconds in flown if captured]
            print(f"{name} finds {len(found)} of the {len(flown)} jammers"
                  + (f", half of them within {np.median(found):.0f} s." if found else "."))
        if battery:
            print("The battery lasts 1,000 m and ends most of these hunts. With --no-battery only the clock does.")
        print(f"The hunter is in {options.agent}")
    if options.mission is not None:
        env = world(battery, True)
        info = fly(env, options.mission, Hunter(ear).best)
        path = env.save_flight(options.agent.with_name(f"hunter-{options.mission}"))
        print(f"Mission {options.mission}: {info['mission']['outcome']} after {info['time']:.0f} s. Fly against it with\n"
              f'    python -m drone_jammer --mission {options.mission} --compare "{path}"')
    elif not options.no_window:
        watch(ear, battery)


if __name__ == "__main__":
    main()
