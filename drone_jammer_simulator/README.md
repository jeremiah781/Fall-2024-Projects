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

The first time, the window takes you through a first hunt: five cards on the chart, and each waits until you have done what it says. *Skip the first hunt* is on every card. In a free flight the autopilot flies until you click the map or touch an arrow key; `P` hands it back. In a hunt, `P` lets it [show how a hunt is done](#hunt). `N` starts another mission.

| Option | What it does |
| --- | --- |
| `--mission 48213` | flies that mission: always the same map |
| `--hunt` | hides the jammer, so that you have to find it |
| `--daily` | today's hunt: the same jammer for everyone |
| `my.flight` | opens a saved flight |
| `--compare my.flight` | shows a saved flight on the same map while you fly |
| `my.flight --gif my.gif` | turns a saved flight into a GIF |
| `--preset easy` | `easy`, `challenging` or `custom` |
| `--jammer noise` | `sweep`, `noise`, `tone` or `spoof`, which is [fake GPS](#fake-gps) |
| `--no-spoof-check` | the drone believes GPS even when its motion sensors say otherwise |
| `--drones 2` | adds a wingman: a second drone that takes bearings of its own |
| `--theme night` | `day`, `night` or `high_contrast` |
| `--compact` | only the chart and the flight recorder; opening a tab brings the rest |
| `--text-size large` | `normal`, `large` or `largest`; also in Setup |
| `--unit km` | distances in `m`, `km`, `ft` or `NM`; also in Setup |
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

**Automatic tests**: every pull request that touches this folder, and every change of it that lands on `main`, runs Ruff and the tests on GitHub, on Linux and Windows with Python 3.10, 3.13 and 3.15 and on macOS with 3.13, and builds the three apps. The steps are in `.github/workflows/drone-jammer.yml` at the top of the repository.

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

**A wingman.** One bearing line says which way the jammer lies, not how far. Setup can add a second drone, the wingman (`--drones 2`). It flies itself, 150 m to one side of yours and across the direction of the jammer, and it has a direction finder of its own; the chart fills in around it too. `O` then rules a line from each drone at the same moment, and a blue ring marks where the two cross. That ring is a first idea, not an answer. From 400 m two presses in three give one, and half of those rings lie within about 105 m of the jammer, which is about what two lines ruled 150 m apart by one drone give, without the flying in between. From 250 m half lie within 60 m, and the middle of the rings of five presses within 40 m. The wingman finds nothing by itself and uses no battery. Today's hunt is always flown alone, and the Record tab marks the missions that had a wingman.

**The autopilot hunts too.** In a hunt, `P` or the tick box *Autopilot* under the two buttons hands it the controls, so that you can watch how it is done and then try to beat it. It goes by what you have in front of you and nothing else: where the drone thinks it is, the lobe and how fat it is, the *Jamming* gauge, what GPS says of itself, the obstacles and the edge of the field, the clock and the battery. It watches the lobe swing and rules a line down its middle, flies a leg to one side along the edge of where GPS still works, rules more lines on the way, moves the mark to where the lines meet, and reports when another leg would cost more than it brings, or when the battery is nearly empty, which is how about a quarter of its hunts end. Where GPS gives out it backs out the way it came and rules nothing until GPS is back. A wingman's line counts for it only while the wingman had GPS in the last eight seconds. The line under the title says what it is doing and why. A click on the map, an arrow key or the stick takes the controls back in mid-hunt, and so does a line, a mark or a report of your own; the lines and the mark stay as they are.

![The autopilot in mid-hunt: ten lines ruled from a leg along the edge of GPS meet at its mark, and the line under the title says what it does next](docs/autopilot-hunt.png)

What it is worth, measured with the window's time steps on missions 1,000 to 1,199, which it was not tuned on. Each figure is the middle hunt of the 200, with the quarter marks in brackets:

| Hunt | Score | Report off by | Time | Reported within 40 m | Came closer than 200 m | Flying onto it scores |
| --- | --- | --- | --- | --- | --- | --- |
| One jammer, Custom | 68 (52 to 77) | 31 m (19 to 64) | 60 s (54 to 68) | 59 of 100 | 7 of 100 | 50 |
| One jammer, Challenging | 64 (47 to 74) | 41 m (24 to 76) | 57 s (52 to 60) | 50 of 100 | 0 of 100 | 50 |
| Two jammers | 50 (40 to 62) | 90 m (47 to 152), the worse of the two | 140 s (125 to 156) | 20 of 100 | 24 of 100 | 49 |
| A jammer on the move | 45 (29 to 65) | 87 m (46 to 138) | 22 s (19 to 33) | 20 of 100 | 1 of 100 | 50 |
| One jammer, with a wingman | 66 (54 to 76) | 36 m (19 to 59) | 62 s (57 to 71) | 56 of 100 | 4 of 100 | 50 |
| A spoofer, and the drone checks its GPS | 63 (51 to 73) | 40 m (23 to 68) | 64 s (53 to 73) | 50 of 100 | 1 of 100 | 50 |
| A spoofer, and the drone believes its GPS | 66 (51 to 75) | 35 m (21 to 67) | 61 s (54 to 70) | 55 of 100 | 1 of 100 | 50 |

All 1,400 hunts ended with a report. With one jammer the autopilot is worth 18 points more than flying onto it. With two jammers it is worth hardly more, and a jammer that moves at 3 m a second is better flown onto. A wingman makes no difference to it. Buildings give it the most trouble: in the 36 hunts of the first row in which the lobe was fat for more than a third of the time, the middle score was 53, and in the other 164 it was 70. So it can be beaten, and the Record tab says whether you did: its hunts are listed apart, as *Autopilot hunts*, and never count as yours. A hunt in which it made one move is its own, whoever finished it. Choose one of its hunts there and *Compare* flies the same map against it; a map that it has hunted, to the end or not, is practice for you afterwards, like any map you have seen.

**The first hunt** takes a new user through these steps on one friendly map, a card at a time: mission 8437 with the easy settings, whatever your own are. `F1` flies it again, and so does a button in the Legend tab. It is practice: it is not kept in the Record tab and sets no best, and your settings are back when it is over. A start that asks for something else (a flight file, `--mission`, `--daily`, `--compare` or `--hunt`) leaves it for the next time, and so does the compact window.

The map was found by measuring. Of the first 28,000 missions, 23 have the jammer 350 to 500 m from the start and in clear view, the limit line between the two, a lobe of 12° or less, and free ground with GPS to both sides. Each was flown by script the way the cards ask, 16 times; the best five through the first hunt itself, 66 times; and the best two 198 times, with different timings. This one gives a careful beginner the most: 48 of 100 in the middle, half of the tries between 32 and 67, with the mark 77 m off; the runner-up gives 36. From that far the lobe is good to about 9°, so two lines cannot do much better.

**Today's hunt** (in Setup, or `--daily`) is one map a day with the standard settings, so everyone hunts the same jammer; only your first try counts. `Ctrl+C` copies the result of a flight as one line to pass on. In today's hunt the autopilot gets the controls only after your try, and a hunt of its own is never the line that is copied.

Every mission has a number, at the bottom right. Type a friend's number there and you both hunt the same jammer.

## Fake GPS

A jammer takes GPS away. A spoofer makes it lie: it sends counterfeit satellite signals, and where they are stronger than the real ones the receiver follows them without noticing. The signal looks healthy, even stronger than usual, and the position is wherever the spoofer wants it. Here it leads the position away at 3 m a second, as far as 250 m.

In Setup, the row *It sends* offers **Fake GPS** beside the three kinds of jamming; `--jammer spoof` starts with it. The chart then shows by how much the fake signal beats the real one, and the magenta line runs where the two are equally strong. Matching the satellites takes a thousandth of the power that drowning them does, so a spoofer sends 30 dB less than a jammer would at the same place of the power slider, and the window shows what it really sends. With a spoofer out there the rows *Jammers* and *Jammer power* are called *Spoofers* and *Spoofer power*.

Fly the same hunt twice. First with a drone that believes its GPS:

```bash
python -m drone_jammer --jammer spoof --no-spoof-check --hunt --mission 5
```

![A hunt in which the drone believes fake GPS: it thinks it is 128 m from where it is, and its bearing lines start from the wrong places](docs/fake-gps.png)

The title says "GPS looks strong", and the Receiver tab stays calm, because fake GPS hides under the noise just as the real signal does. Only the *GPS signal* gauge has a clue: more than the satellites deliver. A thin blue line on the chart shows the lie: it runs from the drone to where the drone thinks it is, with the metres between the two. Click the map and the drone stops beside the point; rule a bearing line and it starts from the wrong place.

Then with the check:

```bash
python -m drone_jammer --jammer spoof --hunt --mission 5
```

In the window the tick box *Checks its GPS*, in the row *Drones* of Setup, switches between the two. Now the drone compares where GPS says it went with what its motion sensors felt. Once the two are more than 5 m apart over four seconds, which takes two to three seconds, the title turns to "Fake GPS" and the drone goes back to the last fix it trusted. From there it flies on dead reckoning, as it does when GPS is jammed, until the receiver is back on the real satellites and GPS has kept step with the sensors for four seconds.

What the check is worth, measured with the window's time steps on missions 0 to 199 flown by the autopilot, and on 60 two-minute hunts in which the drone was sent by click to three places 180 m from the spoofer:

| | Believes GPS | Checks GPS |
| --- | --- | --- |
| Spoofers the autopilot found | 200 of 200 | 200 of 200 |
| Until the drone knows | never | 2.3 s for half of them, 3.3 s at most |
| Furthest off during a two-minute hunt | 199 m for half of them, 251 m at most | 109 m for half of them, 300 m at most |
| Off at the end of the two minutes, for half of them | 109 m or more | 57 m or more |

On 240 flights without a spoofer, half of them in storms among moving obstacles, the check raised no alarm. It does not give GPS back: a spoofer that has been found out is as good as a jammer. The drone then flies on dead reckoning, and in wind and fog that drifts as far as the fake would have led. The autopilot finds a spoofer either way, because it flies up the bearing and never asks where it is. The autopilot of a [hunt](#hunt) does ask, since its lines start from where the drone thinks it is, and it cannot know more than the drone does. It keeps to where the gauge says that the real signal is the stronger one, and on missions 1,000 to 1,199 that was enough for a score of 63 with the check and 66 without. At its worst moment of a hunt the drone was 12 m from where it thought it was without the check and 6 m with it, for half of the hunts; in one hunt of ten it was 32 m off or more without the check and 26 m with it, and in the worst hunt 84 m and 144 m.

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

`reveal_state=False` replaces the true drone position with the drone's own estimate and blanks the jammer position. That is the interesting problem: with the default, two subtractions solve it. `examples/hunt_by_radio.py` flies that way.

`direction_finder=True` appends three numbers, which makes 4513: the cosine and sine of the bearing that the drone's direction-finding antenna measures, and how sure the antenna is, from 1 down to 0 at a spread of 60° or more. This is the instrument the autopilot flies by, and it is a measurement, not the truth: exact only at the first moment of a mission, then a few degrees off most of the time, and more where the signal is weak or a wall is in the way. With several jammers it points at the loudest.

`jammer_kind="spoof"` hides a spoofer instead of a jammer; the shapes stay the same. With `reveal_state=False` the position in the observation is then wherever the fake GPS has led it, unless the drone's own check has caught the fake; `spoof_check=False` switches the check off.

`spectrogram=False` leaves the radio picture out: 16 numbers remain and a step takes a third of the time, which suits agents that are told where the jammer is. `jammers=2` or `3` hides several, and `jammer_speed=3.0` sets them wandering; the jammer in the observation is then the nearest that is still sending. `drones=2` adds the wingman, which keeps station by itself: the observation stays as it is, and `info` gains `wing_pos` and `wing_bearing`, the bearing the wingman measures, in radians.

**Episode end**: `terminated` when every jammer is reached or the battery is empty; `truncated` when the mission clock runs out after 300 s (3,000 steps), or after `max_episode_steps` if you set it. `gym.make(..., max_episode_steps=500)` also cuts the episode, but from outside: the time left still counts to 300 s and there is no `mission` summary. `DroneJammerEnv(max_episode_steps=500)` gives you both.

**Reward**: 0.1 per metre closer, −0.05 per step, −1 per collision, −50 for an empty battery or the mission clock running out, and 100 plus up to 20 for the battery left on reaching the jammer. Progress cancels out over any detour, so circling earns nothing.

**`info`**: `drone_pos`, `jammer_pos`, `distance`, `cn0`, `jam_to_signal`, `snr` (telemetry), `gps`, `spoofed`, `fix_error`, `bit_errors`, `energy`, `time`, `jammers_left`, `event`, `intrinsic_reward` (a novelty bonus) and, on the last step, `mission`. `jam_to_signal` is in dB over the GPS signal; the zero of the chart is about 34 on that scale (35 for noise, 32 for a tone, 0 for a spoofer). `spoofed` is the truth, whether the receiver follows a fake; `gps` says `"spoofed"` only once the drone has noticed.

`render_mode="human"` opens the same window on the agent's flight; `"rgb_array"` returns the picture.

### Training on several cores

```bash
python examples/train.py --cores 4
```

`--cores` flies the practice missions of a round in that many processes. The agent that comes out is the same for any number of cores, bit for bit, because the dice of a round are thrown before its missions are shared out. Measured on a four-core machine that other people were using: about 4 rounds a second on one core (3.3 to 4.4), 6 to 7 on two (5.3 to 7.1) and 10 on four (9.9 to 12.2), plus under a second to start the processes. The usual 45 rounds take 11 to 16 s on one core, 7 to 8 s on two and 5 s on four. Practice no longer computes the radio picture, which this agent never looks at; that alone made it three times as fast.

### An agent that hunts by radio

```bash
python examples/hunt_by_radio.py
```

This one flies with `reveal_state=False`: it is never told where the jammer is. It goes by the drone's direction finder, which `direction_finder=True` puts in the observation. The network of `train.py` looks at eleven numbers: the cosine and sine of the measured bearing, how sure the antenna is, and the room along each of the eight headings. It learns which heading to fly by the same REINFORCE, starting from noise, in a thousand practice flights of six seconds each. That takes about 20 s on one core and the whole command half a minute; `--cores 4` shares out the practice and the trial. The reward is for practice only: when the hunter acts it is given the observation and nothing else, and a test proves it by showing a second hunter the observations of one flight while its own world flies another mission.

On 200 missions that none of the three had seen (10,000 to 10,199), with the usual battery, good for 1,000 m, and the 300 s clock:

| | Jammers found |
| --- | --- |
| Hunter by radio | 197 of 200 (98.5 %), half of them within 22 s |
| Flying at random | 0 of 200 |
| Agent of `train.py`, told where the jammer is | 183 of 200 (92 %), half within 22 s |

The same hunter, without more practice, on 50 missions each of worlds it never practised in (`--elsewhere`):

| | Jammers found |
| --- | --- |
| The `Challenging` preset | 50 of 50, half of them within 23 s |
| A jammer that sends a tone | 50 of 50, half within 23 s |
| A jammer that sends noise | 50 of 50, half within 23 s |
| Two jammers | both in 49 of 50, half within 66 s |

Only the first and the last of these are a real test. The antenna goes by how strong the jammer is, not by what it sends, so a tone or noise flight is the usual one, heading for heading, until GPS gives out near the jammer. On the same 50 missions the usual world also gives 50 of 50, half within 23 s.

Not being told is no handicap here, because the bearing is a good compass: on the flights that reach the jammer, six readings in ten are within 5° of the truth and one in fifteen is more than 20° off. On the three that end in front of a wall, one in three is that far off. What the hunter learns is little more than to fly the heading nearest the bearing; that rule, written by hand, found 996 of another 1,000 jammers and the hunter 994. The command itself tries 40 missions; `--missions 200` gives the figures above.

It fails at a wall that stands squarely between the drone and the jammer. The bearing points through the wall, so the hunter slides along it to the spot in front of the jammer and wavers there until the battery or the clock runs out. It remembers nothing, so it cannot notice that it is getting nowhere; the autopilot does notice, and goes round. The three missions it loses, 10107, 10164 and 10189, all end like this. The restlessness of the measured bearing shakes it loose from most walls: flown on the true bearing instead, the same hunter loses 13 of the 200, and the agent of `train.py` loses its 17 the same way.

The first version of this example had no antenna and went by how loud the jammer is, with a tracker written by hand. It found 46 of the same 200 jammers: loudness is a poor compass, and the battery does not forgive a wrong first guess. With the antenna, the drone's other instruments add nothing that these trials can show. A hunter that is also given the drone's own position found 997 of the 1,000 jammers, one that is also given the loudness 398 of 400 others where this one found 399, and one that looks at the bearing alone 397.

```bash
python examples/hunt_by_radio.py --elsewhere --cores 4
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
| Spoofer | fake GPS at 30 dB less than the power setting; it takes the receiver over once it is 3 dB stronger than the real signal and loses it when it is the weaker one; meanwhile C/N₀ reads as much higher as the fake is stronger, up to 55 dB-Hz, and the fix walks off at 3 m/s, as far as 250 m; an eighth of its power falls into the telemetry band, where it stays under the noise until the drone is within some 80 m |
| Check against spoofing | GPS and the motion sensors, which feel what the airframe really does, compared over 4 s; more than 5 m apart and the drone goes by dead reckoning, until GPS has kept step with the sensors for 4 s |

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

Made by [jeremiah781](https://github.com/jeremiah781).
