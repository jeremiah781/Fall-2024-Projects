"""The two examples: training on several cores, and the hunter that is given no jammer position."""
import math
import sys
from pathlib import Path

import numpy as np
import pytest

from drone_jammer import DroneJammerEnv, Flight
from drone_jammer.env import HEADINGS

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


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


def by_compass(radio):
    """A hunter set by hand to fly up the measured bearing, which saves a test the practice."""
    policy, around = radio.Policy(), np.linspace(0, 2 * math.pi, radio.HIDDEN, endpoint=False)
    policy.weights[0] = np.column_stack([np.cos(around), np.sin(around), np.zeros((radio.HIDDEN, radio.FEATURES - 2))])
    policy.weights[1] = np.cos(np.subtract.outer(HEADINGS, around))
    return policy


def test_the_new_options_parse(train, radio, tmp_path):
    assert train.parse([]).cores == 1 and train.parse(["--cores", "3", "--rounds", "2"]).cores == 3
    options = radio.parse(["--cores", "2", "--rounds", "3", "--missions", "5", "--no-window"])
    assert (options.cores, options.rounds, options.missions, options.no_window) == (2, 3, 5, True)
    assert radio.parse([]).cores == 1 and not radio.parse([]).elsewhere
    missing = str(tmp_path / "nobody")
    for parse, wrong in ((train.parse, ["--cores", "0"]), (radio.parse, ["--cores", "0"]), (radio.parse, ["--rounds", "0"]),
                         (radio.parse, ["--missions", "0"]), (radio.parse, ["--mission", "-1"]),
                         (radio.parse, ["--watch", "--agent", missing]), (radio.parse, ["--elsewhere", "--agent", missing]),
                         (train.parse, ["--watch", "--agent", missing])):
        with pytest.raises(SystemExit):
            parse(wrong)


def test_two_cores_train_the_same_agent_as_one(train):
    one = train.train(rounds=2, missions=4)
    two = train.train(rounds=2, missions=4, cores=2)
    assert all(np.array_equal(a, b) for a, b in zip(one.weights, two.weights))
    assert not np.array_equal(one.weights[1], train.Policy(0).weights[1])       # and it did learn something


def test_two_cores_train_the_same_hunter_as_one(radio):
    one = radio.train(rounds=2, missions=4)
    two = radio.train(rounds=2, missions=4, cores=2)
    assert all(np.array_equal(a, b) for a, b in zip(one.weights, two.weights))
    assert not np.array_equal(one.weights[1], radio.Policy(0).weights[1])


def test_practice_does_not_need_the_radio_picture(train):
    whole, short = DroneJammerEnv(max_episode_steps=30), DroneJammerEnv(max_episode_steps=30, spectrogram=False)
    seen, same = train.fly(whole, 4, lambda _: 3), train.fly(short, 4, lambda _: 3)
    assert np.array_equal(seen[0], same[0]) and np.array_equal(seen[2], same[2])


def test_agents_come_back_as_they_were_saved(train, radio, tmp_path):
    for example, name in ((train, "agent.npz"), (radio, "my hunter")):
        policy = example.Policy(4)
        policy.save(tmp_path / name)
        x = np.random.default_rng(0).normal(size=(5, example.FEATURES))
        assert (tmp_path / name).exists()
        assert np.array_equal(example.Policy.load(tmp_path / name).probabilities(x)[0], policy.probabilities(x)[0])
    with open(tmp_path / "old", "wb") as file:      # what the hunter that went by loudness kept: six numbers
        np.savez(file, level=-34.2, fall=23.7, slow=4.4, quick=1.7, keep=0.988, nearest=0.25)
    with pytest.raises(SystemExit, match="Train a new one"):
        radio.Policy.load(tmp_path / "old")


def test_the_hunter_cannot_peek(radio, monkeypatch):
    env = radio.world()         # the very environment the example flies in
    # A trial asks for its world in another way and would be handed a second one.  From here on there
    # is only this one, so whichever way a hunter reaches for a world, it gets the one that flies on.
    monkeypatch.setattr(radio, "world", lambda *args, **kwargs: env)
    assert not env.reveal_state and not env.reset(seed=3)[0][2:4].any()     # no jammer position in what it is given

    def twice(hunter) -> tuple[list, list]:
        """What a hunter does on one mission, and what a second one does when it is shown
        the very same observations while its own world flies another mission."""
        first, second, shown, actions, again = hunter(), hunter(), [], [], []
        observation, _ = env.reset(seed=3)
        for _ in range(80):
            shown.append(observation)
            actions.append(first.best(observation))
            observation, *_ = env.step(actions[-1])
        env.reset(seed=4)
        for observation in shown:
            again.append(second.best(observation))
            env.step(again[-1])
        return actions, again

    def peeking(look):
        """A hunter that takes its bearing from the world behind the observation, reached as a trial reaches it."""
        def hunter():
            policy = by_compass(radio)

            def best(observation):
                angle = look(radio.world(None).sim)
                return radio.Policy.best(policy, np.concatenate([observation[:16], [math.cos(angle), math.sin(angle)],
                                                                 observation[18:]]))
            policy.best = best
            return policy
        return hunter

    actions, again = twice(lambda: by_compass(radio))
    assert again == actions and len(set(actions)) > 1
    # The check is a sharp one: it catches a hunter that reads anything hidden, even one
    # that reads the antenna behind the observation and so flies exactly as the honest one does.
    hidden = (lambda sim: sim.finder.bearing, lambda sim: sim.last_reading.bearing,
              lambda sim: math.atan2(*(sim.jammer - sim.position)[::-1]),
              lambda sim: sim.distance / 100, lambda sim: sim.jammer_dbm / 10)
    for look in hidden:
        flown, replayed = twice(peeking(look))
        assert replayed != flown
    assert twice(peeking(hidden[0]))[0] == actions
    # And it looks at nothing but the antenna and the room around it: not at its position, the battery or the clock.
    observation = env.reset(seed=3)[0]
    other = observation.copy()
    other[:8] = 0.5
    assert np.array_equal(radio.features(other), radio.features(observation)) and len(radio.features(other)) == radio.FEATURES


def test_a_mission_hands_the_hunter_the_observation_and_nothing_else(radio):
    given = []

    def choose(*what):
        given.append(what)
        return 3
    seen, done, earned, _ = radio.fly(radio.world(steps=5), 3, choose)
    assert len(given) == 5 and all(len(what) == 1 and what[0].shape == (radio.STATE,) for what in given)
    assert seen.shape == (5, radio.FEATURES) and done.tolist() == [3] * 5 and len(earned) == 5


def test_practice_teaches_the_hunter_to_fly_up_the_bearing(radio):
    def along(policy) -> float:
        """How well the heading it picks agrees with the bearing, over bearings all around: 1 is as well as can be."""
        marks = []
        for bearing in np.linspace(0, 2 * math.pi, 48, endpoint=False):
            observation = np.concatenate([np.full(8, 0.5), np.ones(8), [math.cos(bearing), math.sin(bearing), 0.9]])
            marks.append(math.cos(HEADINGS[policy.best(observation)] - bearing))
        return float(np.mean(marks))
    assert along(radio.Policy(0)) < 0.2 and along(radio.train(rounds=12)) > 0.5


def test_missions_can_be_shared_out(radio):
    jobs = [(None, 5), (None, 6), (None, 7)]
    assert radio.share_out(radio.trial, jobs, 2) == [radio.trial(*job) for job in jobs]


def test_the_hunter_flies_a_mission_and_saves_it(radio, tmp_path, monkeypatch, capsys):
    by_compass(radio).save(tmp_path / "hunter.npz")
    monkeypatch.setattr(sys, "argv", ["hunt_by_radio.py", "--mission", "10011", "--agent", str(tmp_path / "hunter.npz")])
    radio.main()
    said = capsys.readouterr().out
    assert "Mission 10011: captured after" in said and f'--compare "{tmp_path / "hunter-10011.flight"}"' in said
    flight = Flight.load(tmp_path / "hunter-10011.flight")
    assert flight.sim.number == 10011 and flight.pilot == "Agent" and len(flight.readings) > 100


def test_the_hunter_is_tried_elsewhere_as_it_is(radio, tmp_path, monkeypatch, capsys):
    worlds = [radio.world(place) for place in radio.ELSEWHERE]
    assert [env.sim.preset for env in worlds] == ["Challenging", "Custom", "Custom", "Custom"]
    assert [env.config.radio.jammer_kind for env in worlds] == ["sweep", "tone", "noise", "sweep"]
    assert [env.config.world.jammers for env in worlds] == [1, 1, 1, 2]
    assert all(env.observation_space.shape == (radio.STATE,) and not env.reveal_state for env in worlds)
    by_compass(radio).save(tmp_path / "hunter.npz")
    flown = []
    monkeypatch.setattr(radio, "trial", lambda policy, seed, place: flown.append((seed, place)) or (seed % 2 == 0, 20.0))
    monkeypatch.setattr(radio, "train", None)       # practising again would fail
    monkeypatch.setattr(sys, "argv", ["hunt_by_radio.py", "--elsewhere", "--agent", str(tmp_path / "hunter.npz")])
    radio.main()
    lines = capsys.readouterr().out.splitlines()[1:]
    assert [line.split(":")[0].strip() for line in lines] == list(radio.ELSEWHERE)
    assert all(line.endswith("25 of 50, half of them within 20 s") for line in lines)
    assert len(flown) == 200 and flown[0] == (10_000, "the Challenging preset") and flown[-1] == (10_049, "two jammers")
