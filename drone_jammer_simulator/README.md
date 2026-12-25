# Drone and jammer

A drone hunts a hidden GPS jammer. The project is two things that share one simulation:

- a window in which you fly the drone, or watch the autopilot do it, over a chart where **the jamming is the terrain**;
- a [Gymnasium](https://gymnasium.farama.org) environment for training an agent in the same world.

![Day chart with the receiver open](docs/chart-day.png)

## Run it

From this folder, with Python 3.10 or newer:

```bash
pip install -e .
```

```bash
python -m drone_jammer
```

The first time, four short notes explain the chart. The autopilot flies until you click the map or touch an arrow key; `P` hands it back. `N` starts another mission.

| Option | What it does |
| --- | --- |
| `--mission 48213` | flies that mission: always the same map |
| `--hunt` | hides the jammer, so that you have to find it |
| `--daily` | today's hunt: the same jammer for everyone |
| `my.flight` | opens a saved flight |
| `--compare my.flight` | shows a saved flight on the same map while you fly |
| `my.flight --gif my.gif` | turns a saved flight into a GIF |
| `--preset easy` | `easy`, `challenging` or `custom` |
| `--jammer noise` | `sweep`, `noise` or `tone` |
| `--theme night` | `day`, `night` or `high_contrast` |
| `--compact` | only the chart and the flight recorder; opening a tab brings the rest |
| `--text-size large` | `normal`, `large` or `largest`; also in Setup |
| `--fullscreen` | fills the screen |

The window draws as many frames a second as your screen shows, or 120 if it cannot tell; Setup offers 30, 60 and 120. It remembers its size, your settings and every mission you finish. All of it is in `~/.drone_jammer`; set `DRONE_JAMMER_HOME` to use another folder.

## Run it without installing Python

The window also comes as an app for Linux, Windows and Macs with Apple silicon. The builds appear in two places:

- on the [releases page](https://github.com/jeremiah781/Fall-2024-Projects/releases), each time a tag such as `drone-jammer-v1.0.0` is pushed;
- under *Artifacts* at the bottom of every run of the [Drone and jammer workflow](https://github.com/jeremiah781/Fall-2024-Projects/actions/workflows/drone-jammer.yml), for 14 days. GitHub asks you to sign in for these.

| System | File | After unpacking |
| --- | --- | --- |
| Linux: Ubuntu 22.04, or another system of that age or newer | `Drone-and-jammer-linux-x86_64.tar.gz` | run the file `Drone and jammer` in the folder of that name |
| Windows | `Drone-and-jammer-windows-x86_64.zip` | open `Drone and jammer.exe` in the folder of that name |
| macOS | `Drone-and-jammer-macos-arm64.zip` | open `Drone and jammer.app` |

The apps are not signed. Windows asks before it starts one: choose *More info*, then *Run anyway*. macOS refuses the first time: open System Settings, go to *Privacy & Security* and choose *Open Anyway*.

The app is the same window and takes the same options. It keeps its settings and flights in the same `~/.drone_jammer`. Each build is started once on GitHub, without a screen, before it is offered: it has to fly and make a GIF. Nobody has yet opened the Windows or the macOS app by hand. [packaging/README.md](packaging/README.md) says how to build one yourself.

**Automatic tests**: every push and pull request that touches this folder runs Ruff and the tests on GitHub, on Linux and Windows with Python 3.10, 3.13 and 3.15 and on macOS with 3.13, and builds the three apps. The steps are in `.github/workflows/drone-jammer.yml` at the top of the repository.

## Hunt

Press `B` and the jammer disappears from the chart, which now fills in only where you have flown.

![A hunt: three bearing lines cross near the mark](docs/hunt.png)

1. **Take a bearing.** The magenta lobe points at the jammer. `O` rules a line along it.
2. **Take another from somewhere else.** Click the map to fly there; Shift-click adds more points. The lines cross near the jammer.
3. **Mark the spot** with a right-click, and move the mark as you learn more.
4. **Report it** with Enter. Being 80 m off costs half the points, and so does using up the clock.

When the hunt is over the chart shows the answer, and a few lines say where the points went and how close your bearing lines passed.

The skill is to find the jammer from a distance: flying right onto it also ends the hunt, but for half the points, and staying 200 m away keeps them all. The battery lasts 1,000 m; if it or the clock runs out, your mark counts as your report.

Close to the jammer GPS fails, and the drone then goes by dead reckoning: it flies to where it *thinks* your point is, and your bearing lines start from where it thinks *it* is.

Setup can hide two or three jammers, to be reported one after the other, and set them on the move, which makes old bearing lines go stale.

**Today's hunt** (in Setup, or `--daily`) is one map a day with the standard settings, so everyone hunts the same jammer; only your first try counts. `Ctrl+C` copies the result of a flight as one line to pass on.

Every mission has a number, at the bottom right. Type a friend's number there and you both hunt the same jammer.

## Replay, compare, share

The **Record** tab lists the missions you have finished. Choose one to fly it again, watch it, or compare: the earlier flight then flies beside you on the same map. The last 60 flights are kept.

![A trained agent, in blue, against the autopilot](docs/race.gif)

`Ctrl+S` saves the flight on the chart to a file and `Ctrl+G` makes a GIF of it. Both go to `~/.drone_jammer`, in `saved` and `pictures`. Drop a flight file on the window to open it, or to compare if it is the mission you are flying. Flight files hold only numbers, never code, so they are safe to open.

If the window ever stops because of an error, or the power goes, the flight in the air is not lost: it is saved every few seconds, and the next start puts it in the Record tab and offers it. An error also leaves a report in `~/.drone_jammer/crashes` that you can send; it names no folders of yours.

A gamepad works if SDL knows it: left stick to fly, right stick for the crosshair, A to mark, X for a bearing, Y to report, B for the autopilot. `V` turns the sound off.

## Read the chart

Height is how far the jammer drowns out GPS, in decibels. On green ground GPS works. Past the magenta line with the comb it does not, and the drone falls back on dead reckoning. The comb points towards the trouble. Obstacles block the radio as well as the drone, so each one drags a green shadow away from the jammer; flying up a shadow is flying blind to the jammer, too.

Blue is always the drone and what it knows. Magenta is always the jammer and what it does. The magenta lobe inside the compass rose is the drone's direction finder: long and thin when it is sure, fat when it is not.

The **Receiver** tab follows one 32-bit position report from radio spectrum to decoded metres on a single time axis. Where the jammer's sweep crosses the carrier, look straight down to see which bit it broke.

Press `I` to lift the same chart into a block you can turn with the mouse:

![Night block view with the weather tab open](docs/block-night.png)

The strip along the bottom records the whole flight. Drag along it to look back, or replay it; the live flight waits.

Press `H` for the legend and the keys. The wheel zooms, dragging moves the map.

## Train on it

```python
import gymnasium as gym
import drone_jammer

env = gym.make("DroneJammer-v0", preset="Challenging")
observation, info = env.reset(seed=1)
observation, reward, terminated, truncated, info = env.step(env.action_space.sample())
```

The seed of an episode is its mission number, so `env.reset(seed=48213)` and mission 48213 in the window are the same map. `env.unwrapped.save_flight("agent")` writes the episode to `agent.flight`.

### An agent in under a minute

```bash
python examples/train.py
```

This trains a small network with the simplest policy gradient, using nothing but NumPy, and then opens the window to show it flying. Training takes about a quarter of a minute. The agent then finds roughly nine jammers in ten on maps it has never seen; now and then it gets stuck: it keeps pressing its favourite heading against a wall, because its short practice flights rarely meet one. Drawing headings by chance instead of always taking the likeliest, or practising on longer flights, are two ways out worth trying. Then race it:

```bash
python examples/train.py --mission 1259
```

```bash
python -m drone_jammer --mission 1259 --compare examples/agent-1259.flight
```

**Presets**: `Easy` has a weak jammer (0 dBm), no moving obstacles, no battery limit and a clear sky. `Challenging` has 8 dBm, 3 m per step, 70 % moving obstacles and a constant storm. `Custom`, the default, has 3 dBm, 2 m per step, 30 % and a changing forecast.

**Actions**: 8 headings (up, down, left, right, up-right, up-left, down-right, down-left), all the same speed. The drone changes speed at once; in the window it takes about 0.3 s. Set `config.world.response_time = 0.3` to train with that lag.

**Observation**: 4510 numbers. The first 4494 are the telemetry-band spectrogram, 107 frequencies × 42 moments, scaled to [-4, 4] against fixed levels, so a stronger jammer looks stronger. Then drone x, y; jammer x, y; velocity x, y; battery; time left; and the free distance along each of the 8 headings.

`reveal_state=False` replaces the true drone position with the drone's own estimate and blanks the jammer position. That is the interesting problem: with the default, two subtractions solve it. `examples/hunt_by_radio.py` tries it.

`spectrogram=False` leaves the radio picture out: 16 numbers remain and a step takes a third of the time, which suits agents that are told where the jammer is. `jammers=2` or `3` hides several, and `jammer_speed=3.0` sets them wandering; the jammer in the observation is then the nearest that is still sending.

**Episode end**: `terminated` when every jammer is reached or the battery is empty; `truncated` when the mission clock runs out after 300 s (3,000 steps), or after `max_episode_steps` if you set it. `gym.make(..., max_episode_steps=500)` also cuts the episode, but from outside: the time left still counts to 300 s and there is no `mission` summary. `DroneJammerEnv(max_episode_steps=500)` gives you both.

**Reward**: 0.1 per metre closer, −0.05 per step, −1 per collision, −50 for an empty battery or the mission clock running out, and 100 plus up to 20 for the battery left on reaching the jammer. Progress cancels out over any detour, so circling earns nothing.

**`info`**: `drone_pos`, `jammer_pos`, `distance`, `cn0`, `jam_to_signal`, `snr` (telemetry), `gps`, `fix_error`, `bit_errors`, `energy`, `time`, `event`, `intrinsic_reward` (a novelty bonus) and, on the last step, `mission`. `jam_to_signal` is in dB over the GPS signal; the zero of the chart is about 34 on that scale (35 for noise, 32 for a tone).

`render_mode="human"` opens the same window on the agent's flight; `"rgb_array"` returns the picture.

### Training on several cores

```bash
python examples/train.py --cores 4
```

`--cores` flies the practice missions of a round in that many processes. The agent that comes out is the same for any number of cores, bit for bit, because the dice of a round are thrown before its missions are shared out. Measured on a four-core machine that other people were using: about 4 rounds a second on one core (3.3 to 4.4), 7 on two (6.5 to 7.1) and 10 on four (9.9 to 12.2), plus under a second to start the processes. The usual 45 rounds take 12 to 16 s on one core, 8 s on two and 5 s on four. Practice no longer computes the radio picture, which this agent never looks at; that alone made it three times as fast.

### An agent that hunts by radio

```bash
python examples/hunt_by_radio.py
```

This one flies with `reveal_state=False`: no jammer position, only what the radio hears. It is not a learned policy. A tracker written by hand scores every place on a grid by how well a jammer there would explain the loudness heard so far, and the drone flies to the best place. Six numbers are learned, in thirty practice flights that take ten seconds: how loud the jammer is at a given distance, how fast that falls, by how much and for how long a reading can be off, and how near the start a jammer can be. The reward teaches them: it says how many metres closer each step brought the drone, which gives the distance at every reading. After practice the hunter is given the observation and nothing else. The whole command takes about a minute on one core; `--cores 4` shares out the practice and the trial.

On missions that none of the three had seen:

| | With the battery, good for 1,000 m | `--no-battery`: only the 300 s clock |
| --- | --- | --- |
| Hunter by radio | 46 of 200 (23 %), half of them within 40 s | 71 of 80 (89 %), half within 107 s |
| Flying at random | 0 of 200 | 0 of 80 |
| Agent of `train.py`, told where the jammer is | 183 of 200 (92 %), half within 22 s | 75 of 80 (94 %), half within 22 s |

Loudness is a poor compass: ground and buildings put a reading off by about 4 dB for a hundred metres at a time, and halving the distance adds only 7 dB. Far from the jammer the hunter knows roughly how far away it is but not on which side, and the battery seldom forgives a wrong first guess. The command itself tries 40 missions and finds 5 of them, or 34 with `--no-battery`; a share measured on 40 is good to about 7 points either way, and `--missions 200` gives a steadier figure. A network trained by REINFORCE on the slope of the loudness found 0 and 1 of 40 jammers in two attempts of two minutes each, which is why the tracker is written by hand. A jammer that sends a tone is not heard at all, and the other presets have not been tried.

```bash
python examples/hunt_by_radio.py --no-battery --cores 4
```

```bash
python examples/hunt_by_radio.py --mission 10011
```

```bash
python -m drone_jammer --mission 10011 --compare examples/hunter-10011.flight
```

### Coming from the old script

| Old | New |
| --- | --- |
| `DroneJammerEnv(...).main_loop()` | the same, or `python -m drone_jammer`. The window flies a copy, so your environment stays as it was. |
| `gps_freq=1.57542e6` | in Hz: `1.57542e9`, which is the default |
| `render_mode="human"` by default | no window unless you ask for one |
| `use_logging=True` by default | off; with it on, one line per episode goes to `log_path` (`training_log.csv` in the current folder) |
| `apply_preset("Stormy Weather")` | `env.sim.weather.set_state("Stormy")` before `reset()` |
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
| `drone_jammer/config.py` | the settings: world, radio, weather, presets, rewards |
| `drone_jammer/simulation.py` | the world and its rules |
| `drone_jammer/field.py`, `radio.py`, `navigation.py`, `weather.py` | propagation, telemetry, GPS and autopilot, weather |
| `drone_jammer/env.py` | the Gymnasium environment |
| `drone_jammer/flight.py` | saved flights |
| `drone_jammer/gui/` | the window |
| `examples/train.py` | an agent that learns |
| `examples/hunt_by_radio.py` | an agent that finds the jammer by radio alone |
| `tests/` | `pip install -e ".[test]"`, then `pytest` |

[IMPROVEMENTS.md](IMPROVEMENTS.md) lists what was wrong with the original script and what replaced it.

The typeface is [B612](https://b612-font.com), drawn for Airbus cockpit displays, under the SIL Open Font License (`drone_jammer/fonts/OFL.txt`).
