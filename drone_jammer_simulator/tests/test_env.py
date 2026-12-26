import csv
import math
import sys
import warnings

import gymnasium as gym
import numpy as np
import pytest
from gymnasium.utils.env_checker import check_env

import drone_jammer  # noqa: F401  (registers the environment)
from drone_jammer import DroneJammerEnv


def test_gymnasium_accepts_it():
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        check_env(DroneJammerEnv(), skip_render_check=True)


def test_registered():
    env = gym.make("DroneJammer-v0", preset="Easy")
    observation, _ = env.reset(seed=1)
    assert env.observation_space.contains(observation)


def rollout(env, seed, actions):
    observation, _ = env.reset(seed=seed)
    trace = [observation]
    rewards = []
    for action in actions:
        observation, reward, terminated, truncated, _ = env.step(action)
        trace.append(observation)
        rewards.append(reward)
        if terminated or truncated:
            break
    return np.array(trace), np.array(rewards)


def test_a_seed_repeats_an_episode_exactly():
    actions = np.random.default_rng(0).integers(8, size=60)
    env = DroneJammerEnv()
    first, reward = rollout(env, np.int64(7), actions)
    rollout(env, 8, actions)
    again, reward_again = rollout(env, 7, actions)
    other, _ = rollout(DroneJammerEnv(), 7, actions)
    assert np.array_equal(first, again) and np.array_equal(first, other) and np.array_equal(reward, reward_again)


def test_looking_does_not_change_the_episode():
    actions = np.random.default_rng(0).integers(8, size=12)
    blind, _ = rollout(DroneJammerEnv(), 7, actions)
    env = DroneJammerEnv(render_mode="rgb_array")
    env.reset(seed=7)
    for step, action in enumerate(actions):
        picture = env.render()
        assert picture.shape == (1000, 1600, 3) and picture.dtype == np.uint8 and picture.std() > 20
        observation, *_ = env.step(action)
        assert np.array_equal(observation, blind[step + 1])
    env.close()


@pytest.mark.parametrize("preset", ["Easy", "Challenging", "Custom"])
def test_presets_keep_the_observation_space(preset):
    env = DroneJammerEnv(preset=preset)
    assert env.observation_space.shape == (4510,)
    env.reset(seed=0)
    env.apply_preset("Challenging")
    assert env.observation_space.contains(env.step(0)[0])


def test_the_autopilot_scores_more_than_wandering():
    from drone_jammer.env import HEADINGS

    def play(env, choose):
        env.reset(seed=11)
        total, over = 0.0, False
        while not over:
            _, reward, terminated, truncated, info = env.step(choose(env))
            total, over = total + reward, terminated or truncated
        return total, info["mission"]["outcome"]

    def toward(env):
        want = env.sim.autopilot_heading()
        return int(np.argmax(np.cos(np.array(HEADINGS) - want)))
    env = DroneJammerEnv()
    good, outcome = play(env, toward)
    rng = np.random.default_rng(0)
    poor, _ = play(env, lambda _: int(rng.integers(8)))
    assert outcome == "captured" and good > 100 > poor


def test_step_after_the_end_is_an_error():
    env = DroneJammerEnv(max_episode_steps=2)
    with pytest.raises(RuntimeError):
        env.step(0)
    env.reset(seed=0)
    env.step(0)
    _, _, terminated, truncated, info = env.step(0)
    assert truncated and not terminated and info["mission"]["steps"] == 2
    with pytest.raises(RuntimeError):
        env.step(0)


def test_hidden_state_hides_the_jammer():
    env = DroneJammerEnv(reveal_state=False)
    observation, _ = env.reset(seed=0)
    assert not observation[-14:-12].any()
    observation, _ = DroneJammerEnv().reset(seed=0)
    assert observation[-14:-12].all()


def test_the_agent_sees_battery_time_and_walls():
    env = DroneJammerEnv()
    env.reset(seed=0)
    env.sim.obstacles = np.array([[540.0, 450.0, 50.0, 100.0]])
    env.sim.obstacle_velocity = np.zeros((1, 2))
    observation, *_ = env.step(3)                   # right, towards the wall
    battery, time_left, up, down, left, right = observation[-10:-4]
    assert battery == pytest.approx(0.998, abs=1e-3) and time_left == pytest.approx(0.999, abs=1e-3)
    assert (up, down, left) == (1, 1, 1) and right == pytest.approx(0.33, abs=0.02)


def test_frame_stack():
    env = DroneJammerEnv(frame_stack=3)
    first, _ = env.reset(seed=0)
    second = env.step(0)[0]
    assert first.shape == (13530,)
    assert np.array_equal(first[4510:], second[:9020])


def test_bad_arguments_are_named():
    with pytest.raises(ValueError, match="gps_freq"):
        DroneJammerEnv(gps_freq=1.57542e6)
    with pytest.raises(ValueError, match="render_mode"):
        DroneJammerEnv(render_mode="ansi")
    with pytest.raises(ValueError, match="action"):
        env = DroneJammerEnv()
        env.reset(seed=0)
        env.step(8)


def test_the_log_gets_a_line_per_episode(tmp_path):
    log = tmp_path / "log.csv"
    env = DroneJammerEnv(use_logging=True, log_path=str(log), max_episode_steps=3)
    for _ in range(2):
        rollout(env, 0, [0, 1, 2])
    rows = list(csv.DictReader(log.read_text().splitlines()))
    assert [row["Episode"] for row in rows] == ["1", "2"] and rows[0]["Outcome"] == "out of steps"


def test_the_reward_is_what_the_mission_score_says():
    env = DroneJammerEnv()
    env.reset(seed=4)
    total, over = 0.0, False
    rng = np.random.default_rng(1)
    while not over:
        _, reward, terminated, truncated, _ = env.step(rng.integers(8))
        total, over = total + reward, terminated or truncated
    assert total == pytest.approx(env.sim.score()) and total == pytest.approx(env.score)


def test_a_constructor_seed_counts_once():
    env = DroneJammerEnv(seed=1)
    first = env.reset()[1]["jammer_pos"]
    assert np.array_equal(first, DroneJammerEnv().reset(seed=1)[1]["jammer_pos"])
    env = DroneJammerEnv(seed=1)
    env.reset(seed=9)
    assert not np.array_equal(first, env.reset()[1]["jammer_pos"])


def test_vector_environments_do_not_fly_in_step():
    venv = gym.vector.SyncVectorEnv([lambda: DroneJammerEnv(seed=0, max_episode_steps=3)] * 3)
    venv.reset(seed=42)
    for _ in range(5):
        venv.step(np.zeros(3, dtype=int))
    jammers = np.array([env.sim.jammer for env in venv.envs])
    assert len(np.unique(jammers[:, 0])) == 3
    venv.close()


def test_arguments_win_over_config_and_preset_and_the_config_is_left_alone():
    from drone_jammer import Config
    config = Config()
    env = DroneJammerEnv(space_size=2000, velocity=5.0, jammer_kind="tone", preset="easy", config=config)
    world = env.config.world
    assert (world.size, world.velocity, env.config.radio.jammer_kind) == (2000, 5.0, "tone")
    assert world.energy_per_metre == 0.05 and world.mission_time_limit == 600
    assert config == Config()


def test_the_step_limit_of_gym_make_is_the_limit(tmp_path):
    log = tmp_path / "log.csv"
    env = gym.make("DroneJammer-v0", max_episode_steps=5, use_logging=True, log_path=str(log))
    assert not env.unwrapped.window_closed          # what wrappers do not pass on is reached this way
    for _ in range(2):
        env.reset(seed=0)
        truncated = False
        while not truncated:
            *_, truncated, _ = env.step(0)
    env.close()
    rows = list(csv.DictReader(log.read_text().splitlines()))
    assert [(row["Steps"], row["Outcome"]) for row in rows] == [("5", "cut short")] * 2


def test_the_mission_clock_ends_an_episode():
    env = DroneJammerEnv(preset="Easy")
    env.reset(seed=0)
    env.config.world.mission_time_limit = 1.0
    for _ in range(10):
        _, reward, terminated, truncated, info = env.step(0)
    assert truncated and not terminated and info["mission"]["outcome"] == "out of time" and reward < -40


@pytest.mark.parametrize("change", [{"sample_rate": 128e3}, {"symbol_rate": 40e3}])
def test_unusual_radios_still_fit_the_space(change):
    from drone_jammer import Config
    config = Config()
    for name, value in change.items():
        setattr(config.radio, name, value)
    env = DroneJammerEnv(config=config)
    assert env.observation_space.contains(env.reset(seed=0)[0])


@pytest.mark.parametrize("arguments, words", [
    ({"preset": "hard"}, "preset"), ({"space_size": 50}, "space_size"), ({"velocity": -1}, "velocity"),
    ({"theme": "neon"}, "theme"), ({"max_episode_steps": 0}, "max_episode_steps")])
def test_wrong_arguments_fail_at_once(arguments, words):
    with pytest.raises(ValueError, match=words):
        DroneJammerEnv(**arguments)


def test_the_window_cannot_change_the_environment(monkeypatch):
    import pygame

    from drone_jammer.gui.app import App
    env = DroneJammerEnv()
    before = rollout(env, 5, [3] * 20)[0]

    def fly_a_little(app):
        app.apply_preset("Challenging")
        app.update(0.1)
        app.close()
    monkeypatch.setattr(App, "run", fly_a_little)
    env.main_loop()
    assert np.array_equal(before, rollout(env, 5, [3] * 20)[0])
    assert not pygame.display.get_init()


def test_the_log_folder_is_made_when_it_is_missing(tmp_path):
    log = tmp_path / "runs" / "today" / "log.csv"
    rollout(DroneJammerEnv(use_logging=True, log_path=str(log), max_episode_steps=2), 0, [0, 1])
    assert len(log.read_text().splitlines()) == 2


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no signals to take over")
def test_drawing_leaves_the_process_alone():
    """SDL's display takes over SIGTERM, which would keep a scheduler from stopping a training job."""
    import signal
    import subprocess
    code = ("import signal, os; from drone_jammer import DroneJammerEnv;"
            "env = DroneJammerEnv(render_mode='rgb_array'); env.reset(seed=0); env.render();"
            "os.kill(os.getpid(), signal.SIGTERM); print('still here')")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                          check=False)
    assert done.returncode == -signal.SIGTERM and "still here" not in done.stdout


def test_the_window_starts_a_mission_when_the_episode_was_over():
    from drone_jammer.gui.app import App
    env = DroneJammerEnv()
    env.reset(seed=0)
    env.sim.jammer = env.sim.position + [5.0, 0.0]
    env.step(3)
    assert env.sim.status == "captured"
    app = App(env.sim, offscreen=True, size=(900, 600))
    assert app.sim.status == "flying"
    app.close()


def test_without_the_radio_picture_everything_else_is_the_same():
    whole, short = DroneJammerEnv(), DroneJammerEnv(spectrogram=False)
    a, b = whole.reset(seed=4)[0], short.reset(seed=4)[0]
    assert short.observation_space.shape == (16,) and np.array_equal(a[-16:], b)
    for action in (3, 3, 1, 6):
        (a, r, *_), (b, q, *_, info) = whole.step(action), short.step(action)
        assert np.array_equal(a[-16:], b) and r == q and info["bit_errors"] is None
    assert short.observation_space.contains(b)


def test_several_jammers_in_the_environment():
    env = DroneJammerEnv(jammers=3, jammer_speed=2.0, spectrogram=False)
    observation, info = env.reset(seed=1)
    assert info["jammers_left"] == 3 and np.allclose(observation[2:4] * 1000, env.sim.jammer, atol=0.01)
    for wrong in ({"jammers": 0}, {"jammers": 4}, {"jammer_speed": -1}):
        with pytest.raises(ValueError, match="jammer"):
            DroneJammerEnv(**wrong)


def test_the_direction_finder_can_be_in_the_observation():
    plain, env = DroneJammerEnv(spectrogram=False), DroneJammerEnv(spectrogram=False, direction_finder=True)
    assert env.observation_space.shape == (19,) and DroneJammerEnv(direction_finder=True).observation_space.shape == (4513,)
    a, b = plain.reset(seed=4)[0], env.reset(seed=4)[0]
    off = []
    for action in (3, 3, 1, 6) * 5:
        finder, gap = env.sim.finder, env.sim.jammer - env.sim.position
        assert np.array_equal(a, b[:16]) and env.observation_space.contains(b)      # all the rest is as it was
        assert b[16:18] == pytest.approx([math.cos(finder.bearing), math.sin(finder.bearing)], abs=1e-6)
        assert 0 < b[18] == pytest.approx(1 - finder.spread / math.radians(60), abs=1e-6)
        off.append(math.remainder(finder.bearing - math.atan2(gap[1], gap[0]), 2 * math.pi))
        a, b = plain.step(action)[0], env.step(action)[0]
    assert abs(off[0]) < 1e-9 < np.abs(off[1:]).min()   # exact at the first moment of a mission only
    assert 0.01 < np.abs(off).mean() < 1                # what is measured is near the truth, but it is not the truth
    near = b[18]
    env.sim.jammer = env.sim.position + [900.0, 0.0]    # far off the field: hardly heard, so not sure
    assert env.step(0)[0][18] < near - 0.2


def test_the_direction_finder_goes_with_the_other_options():
    hidden = DroneJammerEnv(reveal_state=False, spectrogram=False, direction_finder=True)
    hidden.reset(seed=0)
    observation, finder = hidden.step(0)[0], hidden.sim.finder
    assert not observation[2:4].any()       # the jammer stays hidden, and the antenna still says what it measures
    assert observation[16:18] == pytest.approx([math.cos(finder.bearing), math.sin(finder.bearing)], abs=1e-6)
    stacked = DroneJammerEnv(frame_stack=2, spectrogram=False, direction_finder=True)
    first, second = stacked.reset(seed=0)[0], stacked.step(0)[0]
    assert first.shape == (38,) and np.array_equal(first[19:], second[:19]) and stacked.observation_space.contains(second)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        check_env(DroneJammerEnv(direction_finder=True), skip_render_check=True)


def test_a_wingman_in_the_environment():
    alone, pair = DroneJammerEnv(spectrogram=False), DroneJammerEnv(drones=2, spectrogram=False)
    (lonely, told), (observation, info) = alone.reset(seed=1), pair.reset(seed=1)
    assert np.array_equal(lonely, observation) and "wing_pos" not in told       # what the agent sees stays as it was
    assert np.linalg.norm(info["wing_pos"] - info["drone_pos"]) == pytest.approx(150, abs=1)
    before = info["wing_pos"]
    observation, _, _, _, info = pair.step(3)
    assert pair.observation_space.contains(observation) and not np.array_equal(info["wing_pos"], before)
    assert info["wing_bearing"] == pair.sim.wing.finder.bearing and 0 <= info["wing_bearing"] < 2 * np.pi
    with pytest.raises(ValueError, match="drones must be 1 or 2"):
        DroneJammerEnv(drones=3)


def test_a_spoofer_keeps_every_shape_and_shows_the_agent_the_lie():
    plain = DroneJammerEnv(spectrogram=False)
    assert plain.reset(seed=1)[1]["spoofed"] is False

    def hover(**options):
        """Three seconds on the spot, 150 m from the spoofer: well within its reach."""
        env = DroneJammerEnv(jammer_kind="spoof", reveal_state=False, spectrogram=False, **options)
        assert env.observation_space == plain.observation_space and env.action_space == plain.action_space
        env.reset(seed=1)
        env.sim.jammer = env.sim.position + [150.0, 0.0]
        for k in range(100):
            observation, _, _, _, info = env.step(k % 2)        # up and down
        return env, observation, info
    env, observation, info = hover(spoof_check=False)
    assert info["spoofed"] and info["gps"] == "locked" and info["fix_error"] > 20       # GPS claims to be fine
    assert np.allclose(observation[:2] * 1000, env.sim.navigator.estimate, atol=0.01)
    assert np.linalg.norm(observation[:2] * 1000 - info["drone_pos"]) == pytest.approx(info["fix_error"], abs=0.01)
    assert not observation[2:4].any()
    env, observation, info = hover()
    assert info["spoofed"] and info["gps"] == "spoofed" and info["fix_error"] < 20      # the drone has seen through it
    assert env.config.radio.spoof_check and not DroneJammerEnv(spoof_check=False).config.radio.spoof_check
