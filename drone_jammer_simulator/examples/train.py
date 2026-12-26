"""Teach a small agent to find the jammer, then watch it fly.

    python examples/train.py                     learn for a quarter of a minute, then open the window
    python examples/train.py --watch             open the window on the agent trained last
    python examples/train.py --mission 48213     let it fly this mission and save the flight
    python examples/train.py --cores 4           practise in four processes at once

It needs nothing beyond what the simulator needs.  The method is REINFORCE, the
simplest policy gradient there is: fly some missions, then make the actions that
went better than usual more likely, and the others less.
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
STATE = 16          # the last 16 numbers of an observation, see the docstring of DroneJammerEnv
PRACTICE = 60       # steps of a practice mission: its first six seconds
FEATURES, HIDDEN, ACTIONS = 12, 32, 8


def features(observation: np.ndarray) -> np.ndarray:
    """What the agent looks at: where the jammer lies, and how much room each heading has.

    This uses the jammer's position, which the environment reveals by default.  With
    ``reveal_state=False`` you would have to work it out from the radio instead: the
    spectrogram is ``observation[:-STATE]``.
    """
    state = observation[-STATE:]
    gap = state[2:4] - state[:2]
    distance = np.linalg.norm(gap) + 1e-6
    return np.concatenate([gap / distance, [distance], state[8:16], [1.0]])


class Policy:
    """A network with one hidden layer that gives each heading a probability."""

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
        return policy


def fly(env, seed: int, choose):
    """One mission.  Returns what was seen, done and earned at every step, and how it ended."""
    observation, _ = env.reset(seed=seed)
    seen, done, earned, over = [], [], [], False
    while not over:
        seen.append(features(observation))
        done.append(choose(observation))
        observation, reward, terminated, truncated, info = env.step(done[-1])
        earned.append(reward)
        over = terminated or truncated
    return np.array(seen), np.array(done), np.array(earned), info


@functools.cache
def practice_env(steps: int) -> DroneJammerEnv:
    """Where practice missions are flown.  Every process makes its own, once.

    This agent never looks at the radio picture, and without it a step takes a third of the time.
    """
    return DroneJammerEnv(max_episode_steps=steps, spectrogram=False)


def practise(policy: Policy, seed: int, chances: np.ndarray, foresight: float):
    """One practice mission, in whichever process is free.

    ``chances`` are the dice, thrown before the round began: a number from 0 to 1 for
    every step.  So the mission goes the same way wherever it is flown.  Returns what
    was seen and done, what each action led to, the metres gained and the seconds flown.
    """
    env, dice = practice_env(len(chances)), iter(chances)

    def explore(observation):
        ladder = np.cumsum(policy.probabilities(features(observation))[0])
        return int(np.searchsorted(ladder / ladder[-1], next(dice), side="right"))
    x, actions, rewards, info = fly(env, seed, explore)
    # In six seconds the agent never reaches the jammer: all it learns from is getting closer.
    value, returns = 0.0, np.empty(len(rewards))
    for i in range(len(rewards) - 1, -1, -1):
        value = returns[i] = rewards[i] + foresight * value
    return x, actions, returns, env.sim.start_distance - info["distance"], info["time"]


def train(rounds: int, missions: int = 10, foresight: float = 0.9, seed: int = 0, cores: int = 1) -> Policy:
    """Practise on the first six seconds of many missions: that is enough to learn from.

    ``foresight`` is the discount: at 0.9 an action answers for about the next ten steps.
    ``cores`` processes share the missions of a round.  The agent that comes out is the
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
            if (k + 1) % 5 == 0 or k == 0:
                print(f"round {k + 1:3d} of {rounds}   nears the jammer at {sum(closer) / sum(seconds):5.1f} m/s   "
                      f"{time.perf_counter() - start:4.0f} s")
    finally:
        if pool:
            pool.terminate()
    return policy


def success(choose, missions: int = 20) -> float:
    """Share of missions it has never seen in which the jammer is found within a minute."""
    env = DroneJammerEnv(max_episode_steps=600, spectrogram=False)
    ends = [fly(env, 10_000 + k, choose)[3]["mission"]["outcome"] for k in range(missions)]
    env.close()
    return ends.count("captured") / missions


def watch(policy: Policy) -> None:
    """Missions in the window until it is closed."""
    env = DroneJammerEnv(render_mode="human")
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
    parser.add_argument("--rounds", type=int, default=45, help="of ten short missions each (default 45)")
    parser.add_argument("--cores", type=int, default=1, help="processes that fly the practice missions (default 1)")
    parser.add_argument("--watch", action="store_true", help="watch the agent trained last")
    parser.add_argument("--mission", type=int, help="fly this mission with the agent trained last and save it")
    parser.add_argument("--no-window", action="store_true", help="stop after training")
    parser.add_argument("--agent", type=Path, default=HERE / "agent.npz", help="where the agent is kept")
    options = parser.parse_args(arguments)
    if options.mission is not None and not 0 <= options.mission <= 999_999_999:
        parser.error("--mission must be from 0 to 999999999")
    if options.cores < 1:
        parser.error("--cores must be at least 1")
    if (options.watch or options.mission is not None) and not options.agent.exists():
        parser.error(f"{options.agent} does not exist yet. Train an agent first: python examples/train.py")
    return options


def main() -> None:
    options = parse()
    if options.watch or options.mission is not None:
        policy = Policy.load(options.agent)
    else:
        options.agent.parent.mkdir(parents=True, exist_ok=True)    # before the training, not after
        policy = train(options.rounds, cores=options.cores)
        policy.save(options.agent)
        rng = np.random.default_rng(1)
        print("\nTrying it on missions it has never seen ...")
        print(f"On 20 of them it finds {100 * success(policy.best):.0f} % of the jammers. "
              f"Flying at random finds {100 * success(lambda _: int(rng.integers(ACTIONS))):.0f} %.")
        print(f"The agent is in {options.agent}")
    if options.mission is not None:
        env = DroneJammerEnv(spectrogram=False)
        info = fly(env, options.mission, policy.best)[3]
        path = env.save_flight(options.agent.with_name(f"agent-{options.mission}"))
        print(f"Mission {options.mission}: {info['mission']['outcome']} after {info['time']:.0f} s. Fly against it with\n"
              f'    python -m drone_jammer --mission {options.mission} --compare "{path}"')
    elif not options.no_window:
        watch(policy)


if __name__ == "__main__":
    main()
