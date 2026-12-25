"""The two examples: training on several cores, and the hunter that is given no jammer position."""
import sys
from pathlib import Path

import numpy as np
import pytest

from drone_jammer import DroneJammerEnv, Flight

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
EAR = (-34.2, 23.7, 4.4, 1.7, 0.988, 0.25)      # about what thirty practice flights give


@pytest.fixture
def train(monkeypatch):
    monkeypatch.syspath_prepend(str(EXAMPLES))
    import train
    yield train
    sys.modules.pop("train")


@pytest.fixture
def radio(monkeypatch):
    monkeypatch.syspath_prepend(str(EXAMPLES))
    import hunt_by_radio
    yield hunt_by_radio
    sys.modules.pop("hunt_by_radio")


def test_the_new_options_parse(train, radio, tmp_path):
    assert train.parse([]).cores == 1 and train.parse(["--cores", "3", "--rounds", "2"]).cores == 3
    options = radio.parse(["--cores", "2", "--no-battery", "--missions", "5", "--no-window"])
    assert (options.cores, options.no_battery, options.missions, options.no_window) == (2, True, 5, True)
    assert radio.parse([]).cores == 1 and not radio.parse([]).no_battery
    missing = str(tmp_path / "nobody")
    for parse, wrong in ((train.parse, ["--cores", "0"]), (radio.parse, ["--cores", "0"]),
                         (radio.parse, ["--missions", "0"]), (radio.parse, ["--mission", "-1"]),
                         (radio.parse, ["--watch", "--agent", missing]), (train.parse, ["--watch", "--agent", missing])):
        with pytest.raises(SystemExit):
            parse(wrong)


def test_two_cores_train_the_same_agent_as_one(train):
    one = train.train(rounds=2, missions=4)
    two = train.train(rounds=2, missions=4, cores=2)
    assert all(np.array_equal(a, b) for a, b in zip(one.weights, two.weights))
    assert not np.array_equal(one.weights[1], train.Policy(0).weights[1])       # and it did learn something


def test_practice_does_not_need_the_radio_picture(train):
    whole, short = DroneJammerEnv(max_episode_steps=30), DroneJammerEnv(max_episode_steps=30, spectrogram=False)
    seen, same = train.fly(whole, 4, lambda _: 3), train.fly(short, 4, lambda _: 3)
    assert np.array_equal(seen[0], same[0]) and np.array_equal(seen[2], same[2])


def test_agents_come_back_as_they_were_saved(train, radio, tmp_path):
    policy = train.Policy(4)
    policy.save(tmp_path / "agent.npz")
    x = np.random.default_rng(0).normal(size=(5, train.FEATURES))
    assert np.array_equal(train.Policy.load(tmp_path / "agent.npz").probabilities(x)[0], policy.probabilities(x)[0])
    ear = radio.Ear(*EAR)
    ear.save(tmp_path / "my hunter")
    assert (tmp_path / "my hunter").exists() and radio.Ear.load(tmp_path / "my hunter") == ear


def test_the_hunter_cannot_peek(radio):
    env = radio.world(True, True)       # the very environment the example flies in

    def flown(meddle: bool):
        hunter, actions = radio.Hunter(radio.Ear(*EAR)), []
        observation, _ = env.reset(seed=3)
        assert not observation[-radio.STATE + 2:-radio.STATE + 4].any()      # no jammer position in what it is given
        for _ in range(60):
            jammer, place = env.sim.jammer.copy(), env.sim.position.copy()
            if meddle:      # behind its back the jammer and the drone are somewhere else
                env.sim.jammer, env.sim.position[:] = (30.0, 40.0), 900.0
            actions.append(hunter.best(observation))
            env.sim.jammer, env.sim.position[:] = jammer, place
            observation, *_ = env.step(actions[-1])
        return actions, hunter.tracker.score
    actions, score = flown(meddle=False)
    again, same = flown(meddle=True)
    assert again == actions and np.array_equal(same, score)
    # What it knows of the jammer comes through the observation: nearer is louder there.
    far = radio.loudness(env.reset(seed=3)[0])
    env.sim.jammer = env.sim.position + 20
    assert radio.loudness(env.step(0)[0]) > far + 10


def test_the_reward_teaches_the_ear(radio):
    flights = [radio.practise(seed) for seed in (0, 2)]
    levels, distance = flights[-1]
    sim = radio.world(True, True).sim
    # Adding up the metres the reward speaks of gives the distance at the start, and ends on the jammer.
    assert distance[0] * 1000 == pytest.approx(sim.start_distance, abs=5) and distance[-1] < 0.02
    assert len(levels) == len(distance) and levels[-1] > levels[0] + 15
    ear = radio.learn(flights)
    assert 15 < ear.fall < 35 and 0 < ear.quick < ear.slow < 10 and 0.9 < ear.keep < 1 and 0.2 < ear.nearest < 0.7


def test_missions_can_be_shared_out(radio):
    jobs = [(None, 5, True), (None, 6, True), (None, 7, True)]
    assert radio.share_out(radio.trial, jobs, 2) == [radio.trial(*job) for job in jobs]


def test_the_hunter_flies_a_mission_and_saves_it(radio, tmp_path, monkeypatch, capsys):
    radio.Ear(*EAR).save(tmp_path / "hunter.npz")
    monkeypatch.setattr(sys, "argv", ["hunt_by_radio.py", "--mission", "10011", "--agent", str(tmp_path / "hunter.npz")])
    radio.main()
    assert f'--compare "{tmp_path / "hunter-10011.flight"}"' in capsys.readouterr().out
    flight = Flight.load(tmp_path / "hunter-10011.flight")
    assert flight.sim.number == 10011 and flight.pilot == "Agent" and len(flight.readings) > 100
