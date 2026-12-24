# Drone and jammer

A drone hunts a hidden GPS jammer. The project is two things that share one simulation:

- a window in which you fly the drone, or watch the autopilot do it, over a chart where **the jamming is the terrain**;
- a [Gymnasium](https://gymnasium.farama.org) environment for training an agent on exactly the same physics.

![Day chart with the receiver open](docs/chart-day.png)

## Run it

From this folder, with Python 3.10 or newer:

```bash
pip install -e .
```

```bash
python -m drone_jammer
```

The autopilot flies first. Touch an arrow key and you have control; `P` hands it back. `N` starts another mission.

| Option | What it does |
| --- | --- |
| `--seed 7` | flies the same missions again |
| `--preset easy` | `easy`, `challenging` or `custom` |
| `--jammer noise` | `sweep`, `noise` or `tone` |
| `--theme night` | `day`, `night` or `high_contrast` |
| `--compact` | only the chart and the flight recorder; opening a tab brings the rest |
| `--fullscreen` | fills the screen |

Preferences, the mission log (`missions.csv`) and pictures saved with F12 go to `~/.drone_jammer`. Set `DRONE_JAMMER_HOME` to use another folder.

## Read the chart

Height is how far the jammer drowns out GPS, in decibels. On green ground GPS works. Past the magenta line with the comb it does not, and the drone falls back on dead reckoning. The comb points towards the trouble. Obstacles block the radio as well as the drone, so each one drags a green shadow away from the jammer; flying up a shadow is flying blind to the jammer, too.

Blue is always the drone and what it knows. Magenta is always the jammer and what it does. The magenta lobe inside the compass rose is the drone's direction finder: long and thin when it is sure, fat when it is not.

The **Receiver** tab follows one 32-bit position report from radio spectrum to decoded metres on a single time axis. Where the jammer's sweep crosses the carrier, look straight down to see which bit it broke.

Press `I` to lift the same chart into a block you can turn with the mouse:

![Night block view with the weather tab open](docs/block-night.png)

The strip along the bottom records the whole flight. Drag along it to look back, or replay it; the live flight waits.

Press `H` for the full legend and all keys.

## Train on it

```python
import gymnasium as gym
import drone_jammer

env = gym.make("DroneJammer-v0", preset="Challenging")
observation, info = env.reset(seed=1)
observation, reward, terminated, truncated, info = env.step(env.action_space.sample())
```

**Actions**: 8 headings (up, down, left, right, up-right, up-left, down-right, down-left), all the same speed.

**Observation**: 4510 numbers. The first 4494 are the telemetry-band spectrogram, 107 frequencies × 42 moments, scaled to [-4, 4] against fixed levels, so a stronger jammer looks stronger. Then drone x, y; jammer x, y; velocity x, y; battery; time left; and the free distance along each of the 8 headings.

`reveal_state=False` replaces the true drone position with the drone's own estimate and blanks the jammer position. That is the interesting problem: with the default, two subtractions solve it.

**Episode end**: `terminated` when the jammer is reached or the battery is empty; `truncated` when the mission clock runs out after 300 s (3,000 steps), or after `max_episode_steps` if you set it. `gym.make(..., max_episode_steps=500)` works too.

**Reward**: 0.1 per metre closer, −0.05 per step, −1 per collision, −50 for an empty battery or running out of time, and 100 plus up to 20 for the battery left on reaching the jammer. Progress cancels out over any detour, so circling earns nothing.

**`info`**: positions of drone and jammer, distance, C/N₀, jamming level, GPS state, position error, bit errors, battery, time, a novelty bonus (`intrinsic_reward`) and, on the last step, a `mission` summary.

`render_mode="human"` opens the same window on the agent's flight; `"rgb_array"` returns the picture.

### Coming from the old script

| Old | New |
| --- | --- |
| `DroneJammerEnv(...).main_loop()` | the same, or `python -m drone_jammer`. The window flies a copy, so your environment stays as it was. |
| `gps_freq=1.57542e6` | in Hz: `1.57542e9`, which is the default |
| `render_mode="human"` by default | no window unless you ask for one |
| `use_logging=True` by default | off; with it on, one line per episode goes to `log_path` |
| `max_episode_steps=1000` by default | the mission clock ends the episode |
| 4500 observations, the last two always zero | 4510: velocity is real, and battery, time left and free distances are new |
| `theme="light"` or `"dark"` | still accepted; the names are now `day` and `night` |
| `env.hover_mode = True` | `env.sim.precision = True` |
| `space_size=5000` | battery and clock grow with the field, so the jammer stays in range |

## How the radio works

| Quantity | Model |
| --- | --- |
| Jammer power at the drone | transmitted power − path loss (exponent 2.5) + terrain shadowing (4 dB, smooth over 85 m) − up to 14 dB per obstacle in the way |
| GPS | standard anti-jam equation for C/N₀; tracking is lost below 28 dB-Hz and regained above 31 |
| Position without GPS | dead reckoning whose velocity error wanders; wind and fog make it worse |
| Telemetry | two 16-bit coordinates, BPSK at 1 kbit/s on a 10 kHz carrier, matched-filter receiver |
| Jammer | sweep, noise or tone, mixed into the actual samples before decoding |

Two things are exaggerated for the sake of the game: rain and fog weaken the signal by up to 6 dB together (over a kilometre the real loss is negligible), and they slow the drone.

## Where things are

| File | Contents |
| --- | --- |
| `drone_jammer/config.py` | every number, in one place |
| `drone_jammer/simulation.py` | the world and its rules |
| `drone_jammer/field.py`, `radio.py`, `navigation.py`, `weather.py` | propagation, telemetry, GPS and autopilot, weather |
| `drone_jammer/env.py` | the Gymnasium environment |
| `drone_jammer/gui/` | the window |
| `tests/` | `pip install -e ".[test]"`, then `pytest` |

[IMPROVEMENTS.md](IMPROVEMENTS.md) lists what was wrong with the original script and what replaced it.

The typeface is [B612](https://b612-font.com), drawn for Airbus cockpit displays, under the SIL Open Font License (`drone_jammer/fonts/OFL.txt`).
