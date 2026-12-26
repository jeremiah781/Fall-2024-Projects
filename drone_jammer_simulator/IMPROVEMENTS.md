# What the script did, what was wrong, and what changed

## What it does

`DroneJammerEnv` was one 4,000-line class doing five jobs: a Gymnasium environment, a radio simulator, a weather system, a game with an autopilot, and a pygame dashboard. A drone starts in the middle of a square kilometre and has to reach a hidden jammer. On the way the script synthesises a telemetry signal carrying the drone's position, adds jammer noise, computes a spectrogram, decodes the position again, and shows all of it.

The idea was good. There were two versions of the script: the second is newer and about twice as long, so it counts as the original here, and the first was checked only for features the second had lost.

The main problem was not the looks. **The jammer had no effect on anything you could see**, because errors in the radio chain hid one another. Every number in the "before" column below was measured by running the original script, not guessed.

| Measured on the original | Before | Now |
| --- | --- | --- |
| Position decoded from telemetry, no jammer | always one of the same two points: 550 m wrong on average, up to 1,070 m | within 2 cm |
| Jammer power falls per tenfold distance | 50 dB (exponent 5) | 25 dB (exponent 2.5) |
| Change in the spectrogram caused by the jammer at 100 m | 0.002 on a 12-unit scale | plainly visible |
| Default missions the autopilot finishes | 79 % (then stuck on a wall) | 100 % of 150 |
| Episodes in which the jammer can be reached at all | 78 % | 100 % |
| Same seed gives the same episode | no | yes, to the bit |
| `gymnasium.utils.env_checker` | fails | passes with warnings as errors |
| Time to draw a frame | 31 ms (first version: about 500 ms) | 5 ms, 7 ms in a storm |

| Before | Now |
| --- | --- |
| ![The original window](docs/before.png) | ![The new window](docs/chart-day.png) |

## Radio

| # | Before | Now |
| --- | --- | --- |
| 1 | The decoder's sixth-order low-pass filter was numerically unstable, so its output was noise. | Matched filter: each bit is correlated with the carrier. No filter to go unstable. |
| 2 | The decoder multiplied by the carrier twice, which broke it a second time. | Once. |
| 3 | "Position error" decoded the clean transmitted signal, so jamming could never change it. | The received signal is decoded, jammer included. |
| 4 | Path loss was applied to amplitude, doubling the exponent. | A link budget in dB. |
| 5 | The jammer was too weak to break a single bit at 2 m. | 3 dBm transmitted, GPS lost inside roughly 250 to 300 m in the open, telemetry bits lost close in. |
| 6 | A floor in the spectrogram hid whatever jamming was left beyond 30 m. | Real thermal noise sets the floor. |
| 7 | Each spectrogram column was stretched to its own minimum and maximum, erasing signal strength. | Fixed levels in dBm. |
| 8 | "SNR" counted the jammer as signal and read 120 dB at 400 m. A tooltip disagreed with it by 140 dB. | One definition each for C/N₀, jamming over the GPS limit and telemetry SNR. |
| 9 | GPS was at 1.575 MHz, a thousand times too low, and sampled exactly at the point where a sine can vanish. | 1.57542 GHz in the link budget. A value in the wrong unit raises an error. |
| 10 | GPS itself was never simulated; the "estimate" came from telemetry. | C/N₀ from the standard anti-jam equation, loss of lock, reacquisition, and dead reckoning in between. |
| 11 | Shadowing was redrawn at random on every call, so signal strength flickered by 17 dB while hovering. | A smooth random surface fixed for the mission, plus fading that depends on whether the jammer is in view. |
| 12 | Echoes arrived up to 5 ms late, a detour of 1,500 km inside a 1 km field. | Removed; short-range fading covers it. |
| 13 | Obstacles did not affect the radio. | They absorb up to 14 dB each and cast radio shadows. |
| 14 | Turbulence was added as radio noise with no distance, so in a storm the jammer was equally strong everywhere. | Turbulence moves the drone, not the signal. |
| 15 | One jammer type, white noise. | Sweep, noise and tone. |
| 16 | "Dominant frequency" and "average intensity" were constants dressed as measurements. | Dropped. Point at the spectrogram to read any level and frequency. |

## Reinforcement learning

| # | Before | Now |
| --- | --- | --- |
| 17 | The drone moved in 2 m steps and had to pass within 1 m, so one episode in five could not be won. | Capture at 10 m, tested along the whole step so a fast drone cannot jump over it. |
| 18 | A bonus for remaining energy on every step paid the agent to stall. On Easy, never arriving beat arriving. | Progress reward that cancels over detours, and one terminal reward. |
| 19 | The −50 for a collision was clipped to −10. | −1, once per contact, unclipped. |
| 20 | Running out of energy on the winning step cancelled the win. | Arriving counts first. |
| 21 | `step()` called `reset()` itself and returned half of the old episode with half of the new one. | The final observation belongs to the final state. |
| 22 | Rewards and time limits used the wall clock, so a slow computer scored differently. | Simulated time only. |
| 23 | `reset(seed=...)` did not repeat the map. NumPy seeds silently became 42. | Same seed, same episode, including weather and radio noise. |
| 24 | `reset()` turned any exception into an observation of zeros. | Exceptions reach you. |
| 25 | Obstacles were placed once, when the environment was made, and never moved in `step()`. | New layout each episode; the moving ones move. |
| 26 | Obstacles, battery and time decided the outcome but were not observed. | Battery, time left and the free distance along each action are in the observation. The mission clock really ends the episode. |
| 27 | The last two observation values, meant to be velocity, were always zero. | They are the velocity. |
| 28 | Observations left the declared space (−6 in a box that ends at −4). | Always inside. |
| 29 | Choosing a preset resized the observation from 4500 to 3002 in mid-run. | One size for every setting. |
| 30 | The jammer's coordinates were always in the observation, so the radio was never needed. | `reveal_state=False` hides them. |
| 31 | Diagonal actions were 41 % faster. | All headings cover the same ground. |
| 32 | The window and `step()` ran two different simulations. | One `Simulation` class drives both. |
| 33 | `frame_stack` was ignored; "intrinsic reward" was a random number. | Both work; the reward is a count-based novelty bonus. |
| 34 | `render()` raised `NotImplementedError` and the metadata key was misspelt. | `human` and `rgb_array` both work, and drawing never changes the episode. |
| 35 | High score, episode counter and CSV log stayed at zero in normal use. | Updated at the end of every episode or mission. |
| 36 | Not registered. | `gym.make("DroneJammer-v0")` |
| 37 | Hitting the step limit also reported a genuine ending (first version). | `terminated` and `truncated` are kept apart. |

## Flying

| # | Before | Now |
| --- | --- | --- |
| 38 | Up flew down the screen. | North is up. |
| 39 | The autopilot could not be switched off and flew against you. | `P` or the tick box. Touching an arrow key takes over. |
| 40 | It knew where the jammer was and flew straight into walls. | It follows the direction finder and steers around obstacles. |
| 41 | "Sunny" began with full rain and fog, and fog moved the *real* drone about 25 m at random, 14 times a second. | Sunny is clear. Fog degrades what the drone knows, not where it is. |
| 42 | `A` flew left and opened a blocking dialog; `D` flew right and toggled debugging. | Movement keys do nothing else. |
| 43 | Keys stuck down after a dialog or the tuning mode. | There are no blocking dialogs, and keys are read as they are held. |
| 44 | Closing a dialog replayed all the missed time in one frame. | At most a tenth of a second is made up. |
| 45 | Moving obstacles switched themselves off after 0.6 s. When they did move, they rolled over the drone, the start and the jammer. | They cruise, bounce off one another and keep clear of the drone and the jammer. |
| 46 | Difficulty adjusted itself and overwrote your preset within a second. | Your settings stay. |
| 47 | The weather overwrote your sliders, sometimes under the wrong name. | Moving a slider or picking a sky holds it until you choose Forecast. |
| 48 | Gust frequency did nothing. | Gusts push the drone. |
| 49 | Wind mattered equally with and without GPS. | With a fix the drone holds its course; without one, a third of the wind goes uncorrected. |
| 50 | Presets changed the displayed speed but not the real one (first version). | They change the real one. |
| 51 | The drone changed velocity instantly. | In the window it accelerates; for agents it stays crisp. |

## The window

| # | Before | Now |
| --- | --- | --- |
| 52 | A dashboard of unrelated boxes in default fonts and rainbow colours. | One idea, an aeronautical chart in which jamming is terrain, carried through every view. |
| 53 | The map showed dots on a grid and a glow around the jammer that was the same size whatever its power. | Shaded relief, contours, and the edge of usable GPS drawn like the edge of restricted airspace. |
| 54 | A 3-D spectrogram drawn by matplotlib stalled the window for 350 ms every second. | A spectrogram and a ridge view, both drawn in milliseconds. matplotlib is gone. |
| 55 | The spectrogram was mostly solid yellow: its colour range covered 5 % of the data. | A single-hue scale over the full range. |
| 56 | Zooming and panning the spectrogram mislabelled it, and dragging went backwards. | Zoom about the cursor; axis and picture move together. |
| 57 | Nothing connected the spectrum to its consequences. | Spectrum, matched-filter output, bits sent, bits received and decoded position share one time axis. |
| 58 | The isometric view put things in the wrong places. | A block diagram of the same relief that you can turn, with correct hiding. |
| 59 | Playback animated an invented sine curve and failed the mission three times. | The recorder replays the real flight, with the same bits. |
| 60 | A left click on Play toggled it twice, so it did nothing. The slider and Reset did nothing. | One click, one action. Drag the trace to scrub. |
| 61 | Hover tooltips looked at the mirror image of the cursor position. | They describe what is under the cursor, anywhere on the map. |
| 62 | Map zoom was anchored to a corner, with no way to pan. | The wheel zooms about the cursor, dragging pans, `F` follows the drone. |
| 63 | Everything was placed for exactly 1600 × 1120, so resizing, full screen and compact mode broke. | The layout and type scale with the window, from 800 × 600 to 4K. |
| 64 | The metrics panel overlapped itself and was half hidden by the playback bar. | One sentence that says what is happening, and four gauges with their limits marked. |
| 65 | Weather sliders ran out of their box, and the wind dial was stuck at zero. | A weather tab with working scales, a wind barb and what the weather does to this flight. |
| 66 | Help text was black on black, with half the lines cut off. | A legend tab with the chart's symbols and the keys. |
| 67 | Tuning keys 1 to 5 had no handler; "hover mode" was unreachable. | Every setting is a control in the Setup tab. Shift flies at half speed. |
| 68 | Click targets in the axis dialog were 40 px apart, the fields 30 px. | Controls are drawn and hit-tested from the same rectangle. |
| 69 | A tick interval of 1 blanked the map, permanently, because it was saved. | Units and grid interval are choices that cannot be invalid. Unreadable preferences are ignored. |
| 70 | Weather was painted over the text. | Weather lies on the ground, under the symbols and the lettering. |
| 71 | Wind particles were simulated but never drawn. | Wind and rain are visible, and can be stopped. |
| 72 | The light and high-contrast themes were unreadable in places. | Day, night and high contrast, each checked for contrast and for colour-blind separation. |
| 73 | Mouse only. | Tab, arrows and Enter reach every control, with a visible focus frame. |
| 74 | Nothing said how a mission went, and the high score never moved. | The headline says what happened, what it cost and the score, by the same rules an agent is scored by. The mission is logged. |
| 75 | | New: survey mode, in which the chart stays blank until the drone has been there. |
| 76 | | New: pause, 2× and 4× speed, F12 to save a picture, metres, kilometres, feet or nautical miles. |

## The code

| # | Before | Now |
| --- | --- | --- |
| 77 | One class of 4,000 lines. | Small modules; the physics does not know the window exists. |
| 78 | 47 broad `except` blocks that replaced errors with plausible data. | None. |
| 79 | A worker thread read the radio settings while the main thread changed them, and could freeze the window for minutes. | Workers get their own data and only paint pictures. |
| 80 | Quitting ended Python itself, with success reported even after a crash. | `main_loop()` returns. |
| 81 | Preference and log files were written to whatever folder you were in. | `~/.drone_jammer`. An environment writes only the log you ask for. |
| 82 | matplotlib and psutil were required. | numpy, scipy, gymnasium, pygame, contourpy and pillow. |
| 83 | No tests. | A test suite covering the radio, the rules, the environment and the window. |

## Added afterwards

| # | |
| --- | --- |
| 84 | **Hunt mode.** The jammer is hidden and the chart fills in as you fly. Bearing lines, a mark and a score make it a game: the points are for finding it from a distance. |
| 85 | **Click to fly.** The drone goes there around the obstacles; Shift-click adds to the route. |
| 86 | **Mission numbers.** Shown in the window, typed to fly one, and the same as the seed of an episode. `Z` starts the same mission again. |
| 87 | **The window remembers** its size, tab, text size, sound, game and every setting of the mission. |
| 88 | **A record** of all missions with best scores, a plot of how you are doing, and the last 60 flights to watch. |
| 89 | **A guided first hunt** in place of the four notes. Five cards on the chart take a new user through a hunt, and each waits until the thing is done: fly, rule a line, rule a second from one side, mark where they cross, report. The map was found by measuring: of the 23 missions in the first 28,000 that suit a first hunt, it is the one on which a careful beginner, flown by script, scores most, 48 of 100. `F1` flies it again. |
| 90 | **Text size**, separate from the size of the window. |
| 91 | **Sound.** A beep quickens and climbs with the jamming; losing and regaining GPS have their own. `V` mutes it. |
| 92 | **Gamepad**, with any heading and any speed. |
| 93 | **An example that learns**, in a quarter of a minute and with NumPy alone. |
| 94 | **Flight files and GIFs.** Files that cannot carry code; GIFs of one to five megabytes. |
| 95 | **Two flights on one map**, you against yourself, the autopilot or an agent, with the figures side by side. |
| 96 | **Two or three jammers**, reported one after the other, and **jammers on the move**, which make old bearing lines go stale. |
| 97 | **Training without the radio picture** (`spectrogram=False`): the same flight in a third of the time per step. |
| 98 | **120 frames a second, on a third of the processor.** Panels that have not changed are not drawn again, the sky is painted in the background, and the drone is shown between physics steps: a frame costs about 3 ms where it cost 6. The map painter no longer multiplies by matrices that are nearly all zeros, which had kept the maths library's helper threads spinning: with moving obstacles the whole program went from 1.6 processor cores to half of one. |
| 99 | **Nothing is lost in a crash.** The flight in the air is saved every few seconds and offered at the next start; an error leaves a report to send. Settings, the record and flights are written so that a power cut cannot leave half a file. |
| 100 | **Today's hunt.** One map a day with the same settings for everyone, and the result in one line to pass on. |
| 101 | **A debrief after each hunt**: where the points went, how close the bearing lines passed, and whether they crossed at a useful angle. |
| 102 | **Training on several cores.** `examples/train.py --cores 4` flies the practice missions in four processes and gives the same agent, bit for bit, as one core. With the radio picture left out of practice, the usual run takes a quarter of a minute where it took 39 s, and 5 s on four cores. |
| 103 | **An agent that hunts by radio alone.** `examples/hunt_by_radio.py` is never told where the jammer is. It learns in 20 seconds to fly by the drone's direction finder, which `direction_finder=True` puts in the observation, and then finds 197 of 200 jammers it has never seen. A first version that went by loudness alone found 46. |
| 104 | **Tests that run themselves.** Every pull request runs Ruff and all the tests on GitHub: on Linux and Windows with three versions of Python, and on macOS with one. |
| 105 | **A double-click app.** The same runs build the window as an app for the three systems, so nobody has to install Python to try it. |
| 106 | **Fake GPS.** The transmitter can send counterfeit satellite signals instead of jamming. Where they are the stronger ones the receiver follows them without noticing: the signal looks better than ever, the Receiver tab stays calm, and the position walks off at 3 m a second, as far as 250 m. The chart shows the fake over the real signal, a thin blue line shows how far the drone has been led, and agents get the same with `jammer_kind="spoof"`. |
| 107 | **A check against fake GPS.** The drone compares where GPS says it went with what its motion sensors felt. On 200 missions it knew within 3.3 s of being taken over, half of the time within 2.3 s, and on 240 flights without a spoofer, half of them in storms among moving obstacles, it raised no false alarm. From then on it flies on dead reckoning, as under a jammer. |
| 108 | **A wingman.** Setup can add a second drone (`--drones 2`, or `drones=2` in the environment). It flies itself, 150 m beside the first and across the direction of the jammer, and takes bearings of its own. `O` rules a line from each drone at the same moment and a blue ring marks where the two cross: from 400 m as good as two lines ruled 150 m apart by one drone, without the flying in between. Flights, replays, comparisons and GIFs show it, and the Record tab marks the hunts that had one. |
| 109 | **The direction finder in the observation.** `direction_finder=True` appends the bearing that the drone's antenna measures and how sure it is, so an agent can train with the instrument the autopilot flies by. It is off unless asked for, and the rest of the observation stays where it was. |
| 110 | **An autopilot that hunts.** In a hunt, `P` or the tick box under the two buttons hands the controls to an autopilot that finds the transmitter from a distance, with the instruments a person has and the moves a person makes: it watches the lobe swing, rules lines, flies legs across the bearing along the edge of GPS, marks where the lines meet and reports, and a line under the title says what it is doing and why. A click or an arrow key takes over in mid-hunt. It never reads where the transmitter is, which a test proves. On 200 missions that it was not tuned on, the middle hunt for one jammer scores 68 of 100 and is 31 m off after 60 s, against 50 for flying onto the jammer; with two jammers it does hardly better than that, and with one on the move worse. Its hunts are listed apart in the Record tab, can be flown again and compared with, and never count as the user's own or as today's try. |

## Left out on purpose

- **Difficulty that follows the score.** It fought your settings (46).
- **Free axis labels and conversion factors, the settings dialog, and the draggable metrics panel.** Four units and a fixed layout that adapts replaced them (63, 64, 69).
- **Processor and memory figures.** `M` shows frame rate and drawing time, which is what you can act on.
- **Echoes with separate delays** (12).

## Worth knowing

- Rain and fog weaken the jammer by up to 6 dB together. The original script did this too and it makes a better game, but over a kilometre the real effect at this frequency is close to nothing.
- Numbers in the tables were measured on a four-core machine without a graphics card. Frame times on yours will differ.
