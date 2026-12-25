"""Find the jammer by radio alone, then watch the hunt.

    python examples/hunt_by_radio.py                  practise for 20 seconds, try it on new missions, open the window
    python examples/hunt_by_radio.py --watch          open the window on the hunter trained last
    python examples/hunt_by_radio.py --mission 48213  let it fly this mission and save the flight
    python examples/hunt_by_radio.py --cores 4        practise and try in four processes at once
    python examples/hunt_by_radio.py --elsewhere      try the hunter trained last where it never practised

With ``reveal_state=False`` an observation does not say where the jammer is, and
the drone's position in it is the drone's own estimate, which drifts once the
jammer drowns GPS.  What is left is what the drone's instruments measure.  This
hunter flies with ``direction_finder=True``, which adds the instrument the
autopilot flies by in the window: an antenna that measures the bearing of the
jammer and says how sure it is.  On flights that reach the jammer, six readings
in ten are within 5 degrees of the truth and one in fifteen is more than 20 off;
on the few that end in front of a wall, one in three is that far off.

How it works.  A small network looks at eleven numbers: the cosine and sine of
the measured bearing, how sure the antenna is, and how much room there is along
each of the eight headings.  It gives every heading a probability, and the hunter
flies the likeliest.  It keeps nothing in mind from one step to the next.

What is learned.  The whole network, starting from noise, by REINFORCE as in
``train.py``: a thousand practice flights of six seconds each, and after every
ten of them the headings that went better than usual are made more likely.  The
reward says what went well: it pays for each metre closer to the jammer.  It is
for practice only.  When the hunter acts it is given the observation and nothing
else.

What is not learned.  Which numbers to look at, and the antenna itself.

How good it is.  Of 200 missions it has never seen, with the usual battery and
clock, it finds 197, half of them within 22 s.  The agent of ``train.py``, which
is told where the jammer is, finds 183.  Where it never practised it does as
well: 50 of 50 with the Challenging preset, 50 of 50 jammers that send a tone, 50
of 50 that send noise, and both of two jammers in 49 of 50.  Only the first and
the last are a real test: the antenna goes by how strong the jammer is, not by
what it sends, so a tone or noise flight is the usual one, heading for heading,
until GPS gives out near the jammer.  What it has learned is little more than to
fly the heading nearest the bearing.  That rule, written by hand, found 996 of
another 1,000 jammers and the hunter 994.

Where it fails.  At a wall that stands squarely between the drone and the jammer.
The bearing points through the wall, so the hunter slides along it to the spot in
front of the jammer and wavers there until the battery or the clock runs out.  It
cannot notice that it is getting nowhere, because it remembers nothing; the
autopilot does notice, and goes round.  The three missions of the 200 that it
loses end like this: 10107, 10164 and 10189.  The restless bearing shakes it
loose from most walls: flown on the true bearing instead, the same hunter lost
13.  Something to remember by is what to try next: ``frame_stack``, or the
headway of the last seconds as one more number, and practice flights long enough
to meet a wall.

What was tried.  The first version of this file had no antenna and went by how
loud the jammer is: a tracker written by hand scored every place on a grid by how
well a jammer there would explain what was heard.  It found 46 of the same 200
jammers, because loudness is a poor compass and the battery does not forgive a
wrong first guess.  With the antenna the bearing does nearly all the work, and
the drone's other instruments add nothing that these trials can show.  A hunter
that is also given the drone's own position found 997 of the 1,000 jammers; one
that is also given the loudness found 398 of 400 others where this one found 399,
at three times the cost of a step; one that looks at the bearing alone found 397.
"""
from __future__ import annotations

import argparse
import functools
import multiprocessing
import time
from pathlib import Path

import numpy as np

from drone_jammer import DroneJammerEnv

HERE = Path(__file__).resolve().parent
STATE = 19          # the last 19 numbers of an observation: the 16 of DroneJammerEnv, then the direction finder's 3
PRACTICE = 60       # steps of a practice mission: its first six seconds
FEATURES, HIDDEN, ACTIONS = 12, 32, 8
# Worlds the hunter never practises in, and what makes each one.
ELSEWHERE = {"the Challenging preset": {"preset": "Challenging"}, "a jammer that sends a tone": {"jammer_kind": "tone"},
             "a jammer that sends noise": {"jammer_kind": "noise"}, "two jammers": {"jammers": 2}}


def features(observation: np.ndarray) -> np.ndarray:
    """What the hunter looks at: the measured bearing, how sure it is, and how much room each heading has."""
    state = observation[-STATE:]
    return np.concatenate([state[16:19], state[8:16], [1.0]])


class Policy:
    """A network with one hidden layer that gives each heading a probability.  The same as in ``train.py``."""

    def __init__(self, seed: int = 0):
        rng = np.random.default_rng(seed)
        self.weights = [rng.normal(0, 0.3, (HIDDEN, FEATURES)), rng.normal(0, 0.01, (ACTIONS, HIDDEN))]
        self._mean = [np.zeros_like(w) for w in self.weights]       # for the Adam optimiser
        self._square = [np.zeros_like(w) for w in self.weights]
        self._updates = 0

    def probabilities(self, x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        hidden = np.tanh(x @ self.weights[0].T)
        score = hidden @ self.weights[1].T
        score = np.exp(score - score.max(axis=-1, keepdims=True))
        return score / score.sum(axis=-1, keepdims=True), hidden

    def best(self, observation: np.ndarray) -> int:
        """The heading to fly now.  All it is given is the observation."""
        return int(np.argmax(self.probabilities(features(observation))[0]))

    def learn(self, x, actions, advantages, rate: float = 0.02, curiosity: float = 0.01) -> None:
        """One step uphill on: log-probability of each action, times how good it was."""
        p, hidden = self.probabilities(x)
        push = -p * advantages[:, None]
        push[np.arange(len(actions)), actions] += advantages
        # A little pressure to keep trying things.
        push -= curiosity * p * (np.log(p + 1e-9) - (p * np.log(p + 1e-9)).sum(axis=1, keepdims=True))
        back = (push @ self.weights[1]) * (1 - hidden ** 2)
        self._updates += 1
        for k, slope in enumerate((back.T @ x / len(x), push.T @ hidden / len(x))):
            self._mean[k] += 0.1 * (slope - self._mean[k])
            self._square[k] += 0.001 * (slope ** 2 - self._square[k])
            mean = self._mean[k] / (1 - 0.9 ** self._updates)
            square = self._square[k] / (1 - 0.999 ** self._updates)
            self.weights[k] += rate * mean / (np.sqrt(square) + 1e-8)

    def save(self, path: Path) -> None:
        with open(path, "wb") as file:      # an open file, or NumPy would add ".npz" to the name
            np.savez(file, *self.weights)

    @classmethod
    def load(cls, path: Path) -> Policy:
        policy = cls()
        with np.load(path) as stored:
            policy.weights = [stored[name] for name in stored.files]
        if [w.shape for w in policy.weights] != [(HIDDEN, FEATURES), (ACTIONS, HIDDEN)]:
            raise SystemExit(f"{path} holds a hunter of an earlier kind. Train a new one: python examples/hunt_by_radio.py")
        return policy


@functools.cache
def world(place: str | None = None, steps: int | None = None) -> DroneJammerEnv:
    """The environment with the jammer's position left out and the direction finder in.  Every process makes its own, once.

    ``place`` is one of ELSEWHERE, or None for the usual world.  The radio picture
    is left out: the hunter does not look at it, and a step takes a third of the time.
    """
    return DroneJammerEnv(reveal_state=False, spectrogram=False, direction_finder=True, max_episode_steps=steps,
                          **ELSEWHERE.get(place, {}))


def fly(env, seed: int, choose):
    """One mission.  Returns what was seen, done and earned at every step, and how it ended.

    ``choose`` is given the observation and nothing else.
    """
    observation, _ = env.reset(seed=seed)
    seen, done, earned, over = [], [], [], False
    while not over:
        seen.append(features(observation))
        done.append(choose(observation))
        observation, reward, terminated, truncated, info = env.step(done[-1])
        earned.append(reward)
        over = terminated or truncated
    return np.array(seen), np.array(done), np.array(earned), info


def practise(policy: Policy, seed: int, chances: np.ndarray, foresight: float):
    """One practice mission, in whichever process is free.

    ``chances`` are the dice, thrown before the round began: a number from 0 to 1 for
    every step.  So the mission goes the same way wherever it is flown.  Returns what
    was seen and done and what each action led to; and for the progress line, which
    the hunter is not shown, the metres gained and the seconds flown.
    """
    env, dice = world(steps=len(chances)), iter(chances)

    def explore(observation):
        ladder = np.cumsum(policy.probabilities(features(observation))[0])
        return int(np.searchsorted(ladder / ladder[-1], next(dice), side="right"))
    x, actions, rewards, info = fly(env, seed, explore)
    # In six seconds the hunter never reaches the jammer: all it learns from is getting closer.
    value, returns = 0.0, np.empty(len(rewards))
    for i in range(len(rewards) - 1, -1, -1):
        value = returns[i] = rewards[i] + foresight * value
    return x, actions, returns, env.sim.start_distance - info["distance"], info["time"]


def train(rounds: int, missions: int = 10, foresight: float = 0.9, seed: int = 0, cores: int = 1) -> Policy:
    """Practise on the first six seconds of many missions: that is enough to learn from.

    ``foresight`` is the discount: at 0.9 an action answers for about the next ten steps.
    ``cores`` processes share the missions of a round.  The hunter that comes out is the
    same for any number of them, because all the dice are thrown here.
    """
    rng, policy = np.random.default_rng(seed), Policy(seed)
    # Started afresh on every system, as Windows and macOS do, so that it works the same on all three.
    pool = multiprocessing.get_context("spawn").Pool(cores) if cores > 1 else None
    start = time.perf_counter()
    try:
        for k in range(rounds):
            jobs = [(policy, int(rng.integers(2 ** 31)), rng.random(PRACTICE), foresight) for _ in range(missions)]
            flown = pool.starmap(practise, jobs) if pool else [practise(*job) for job in jobs]
            x, actions, returns, closer, seconds = zip(*flown)
            x, actions, returns = np.concatenate(x), np.concatenate(actions), np.concatenate(returns)
            policy.learn(x, actions, (returns - returns.mean()) / (returns.std() + 1e-6))
            if (k + 1) % 10 == 0 or k == 0:
                print(f"round {k + 1:3d} of {rounds}   nears the jammer at {sum(closer) / sum(seconds):5.1f} m/s   "
                      f"{time.perf_counter() - start:4.0f} s")
    finally:
        if pool:
            pool.terminate()
    return policy


def trial(policy: Policy | None, seed: int, place: str | None = None) -> tuple[bool, float]:
    """One whole mission, in whichever process is free: was the jammer found, and after how many seconds.

    Without a policy the mission is flown at random.
    """
    rng = np.random.default_rng(seed)
    info = fly(world(place), seed, policy.best if policy else lambda _: int(rng.integers(ACTIONS)))[3]
    return info["mission"]["outcome"] == "captured", info["time"]


def share_out(work, jobs: list, cores: int) -> list:
    """Do every job, ``cores`` at a time.  The results come back in the order of the jobs."""
    if cores == 1:
        return [work(*job) for job in jobs]
    with multiprocessing.get_context("spawn").Pool(cores) as pool:
        return pool.starmap(work, jobs)


def tally(policy: Policy | None, missions: int, cores: int, place: str | None = None) -> str:
    """Fly missions that practice never used and say how many jammers were found."""
    flown = share_out(trial, [(policy, 10_000 + k, place) for k in range(missions)], cores)
    found = [seconds for captured, seconds in flown if captured]
    return f"{len(found)} of {len(flown)}" + (f", half of them within {np.median(found):.0f} s" if found else "")


def watch(policy: Policy) -> None:
    """Missions in the window until it is closed."""
    env = DroneJammerEnv(reveal_state=False, spectrogram=False, direction_finder=True, render_mode="human")
    seed = 1
    while True:
        observation, _ = env.reset(seed=seed)
        over = False
        while not over:
            observation, _, terminated, truncated, _ = env.step(policy.best(observation))
            over = terminated or truncated
            if env.window_closed:
                env.close()
                return
        seed += 1


def parse(arguments=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--rounds", type=int, default=100, help="of ten short missions each (default 100)")
    parser.add_argument("--missions", type=int, default=40, help="new missions to try the hunter on (default 40)")
    parser.add_argument("--cores", type=int, default=1, help="processes that practise and try at once (default 1)")
    parser.add_argument("--watch", action="store_true", help="watch the hunter trained last")
    parser.add_argument("--mission", type=int, help="fly this mission with the hunter trained last and save it")
    parser.add_argument("--elsewhere", action="store_true",
                        help="try the hunter trained last on 50 missions each of: " + ", ".join(ELSEWHERE))
    parser.add_argument("--no-window", action="store_true", help="stop after the trial")
    parser.add_argument("--agent", type=Path, default=HERE / "hunter.npz", help="where the hunter is kept")
    options = parser.parse_args(arguments)
    if options.mission is not None and not 0 <= options.mission <= 999_999_999:
        parser.error("--mission must be from 0 to 999999999")
    if min(options.cores, options.missions, options.rounds) < 1:
        parser.error("--cores, --missions and --rounds must be at least 1")
    if (options.watch or options.elsewhere or options.mission is not None) and not options.agent.exists():
        parser.error(f"{options.agent} does not exist yet. Train a hunter first: python examples/hunt_by_radio.py")
    return options


def main() -> None:
    options = parse()
    if options.watch or options.elsewhere or options.mission is not None:
        policy = Policy.load(options.agent)
    else:
        options.agent.parent.mkdir(parents=True, exist_ok=True)    # before the practice, not after
        policy = train(options.rounds, cores=options.cores)
        policy.save(options.agent)
        print(f"\nTrying it on {options.missions} missions it has never seen ...")
        print(f"The hunter finds {tally(policy, options.missions, options.cores)}.")
        print(f"Flying at random finds {tally(None, options.missions, options.cores)}.")
        print(f"The hunter is in {options.agent}")
    if options.elsewhere:
        print("Where the hunter never practised, on 50 missions each:")
        for place in ELSEWHERE:
            print(f"    {place + ':':28}{tally(policy, 50, options.cores, place)}")
    elif options.mission is not None:
        env = world()
        info = fly(env, options.mission, policy.best)[3]
        path = env.save_flight(options.agent.with_name(f"hunter-{options.mission}"))
        print(f"Mission {options.mission}: {info['mission']['outcome']} after {info['time']:.0f} s. Fly against it with\n"
              f'    python -m drone_jammer --mission {options.mission} --compare "{path}"')
    elif not options.no_window:
        watch(policy)


if __name__ == "__main__":
    main()
