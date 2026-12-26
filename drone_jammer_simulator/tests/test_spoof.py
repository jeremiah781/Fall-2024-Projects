"""A spoofer: fake GPS that the receiver believes, and the check that catches it."""
import math

import numpy as np
import pytest

from drone_jammer.config import Config, RadioConfig
from drone_jammer.field import InterferenceField, transmitted_dbm
from drone_jammer.navigation import SPOOF_REACH, SPOOFED, MotionCheck, Navigator
from drone_jammer.radio import (
    CN0_CEILING,
    SPOOF_MARGIN_DB,
    TelemetryLink,
    effective_cn0,
    finder_noise_dbm,
    jam_to_signal_limit,
    strongest_real_cn0,
)
from drone_jammer.simulation import CAPTURED, FLYING, Simulation


def open_field(away=150.0, check=True, pull=3.0, kind="spoof", seed=0) -> Simulation:
    """Flat ground, no obstacles and a clear sky, with the transmitter ``away`` metres east of the drone.

    At 150 m a fake is 9 dB stronger than the real signal, at 600 m 6 dB weaker.
    """
    config = Config()
    config.world.min_obstacles = config.world.max_obstacles = 0
    radio = config.radio
    radio.jammer_kind, radio.spoof_check, radio.spoof_pull, radio.shadow_std = kind, check, pull, 0.0
    sim = Simulation(config, seed=seed)
    sim.weather.set_state("Sunny")
    sim.jammer = sim.position + [away, 0.0]
    sim.navigator.forget_fake()         # whatever the first look made of the place the mission chose
    sim._sense(0.0, np.zeros(2))
    return sim


def hover(sim, seconds, dt=0.1):
    for _ in range(round(seconds / dt)):
        sim.advance(dt, None)
    return sim


def fix_error(sim) -> float:
    return float(np.linalg.norm(sim.navigator.estimate - sim.position))


def fly_in(sim, seconds=40.0):
    """Fly east towards the transmitter and stop 120 m short.  Returns when the receiver was taken over and when the drone knew."""
    taken = noticed = None
    while sim.time < seconds:
        sim.advance(0.1, 0.0 if sim.distance > 120 else None)
        if taken is None and sim.navigator.spoofed:
            taken = sim.time
        if noticed is None and sim.navigator.status == SPOOFED:
            noticed = sim.time
    return taken, noticed


# -- the signal -----------------------------------------------------------------------
def test_a_spoofer_sends_a_thousandth_of_a_jammers_power():
    jammer, spoofer = RadioConfig(), RadioConfig(jammer_kind="spoof")
    assert transmitted_dbm(jammer) == 3 and transmitted_dbm(spoofer) == -27
    rng = np.random.default_rng(1)
    loud, faint = (InterferenceField(1000.0, [200.0, 500.0], radio, np.random.default_rng(1)) for radio in (jammer, spoofer))
    points = rng.uniform(0, 1000, (20, 2))
    assert loud.power_dbm(points, []) - faint.power_dbm(points, []) == pytest.approx(30)
    assert loud.at(points[0], [])[0][1] - faint.at(points[0], [])[0][1] == pytest.approx(30)


def test_the_chart_is_zero_where_the_fake_is_as_strong_as_the_real_signal():
    from drone_jammer.gui.chart import height_above_limit
    radio = RadioConfig(jammer_kind="spoof", shadow_std=0.0)
    field = InterferenceField(1000.0, [500.0, 500.0], radio, np.random.default_rng(1))
    assert jam_to_signal_limit(radio) == 0
    height = height_above_limit(field, np.zeros((0, 4)), 0.0, radio)
    received = field.power_dbm([[500.0 + 250.0, 500.0]], [])[0]
    assert height[64, 96] == pytest.approx(received - radio.gps_rx_dbm)     # the node 250 m east of it
    assert height[64, 80] > 3 and height[64, 128] < 0                       # 125 m and 500 m east


def test_of_several_fakes_only_the_strongest_counts():
    middle = [[500.0, 500.0]]
    spots = [[400.0, 500.0], [600.0, 500.0]]
    levels = {}
    for kind in ("spoof", "noise"):
        radio = RadioConfig(jammer_kind=kind, shadow_std=0.0)
        both = InterferenceField(1000.0, spots, radio, np.random.default_rng(1))
        one = InterferenceField(1000.0, spots[:1], radio, np.random.default_rng(1))
        levels[kind] = both.power_dbm(middle, [])[0] - one.power_dbm(middle, [])[0]
    assert levels["spoof"] == pytest.approx(0) and levels["noise"] == pytest.approx(3.01, abs=0.01)


# -- capture ---------------------------------------------------------------------------
def test_capture_begins_where_the_fake_wins():
    navigator = Navigator([500.0, 500.0], np.random.default_rng(1), np.random.default_rng(2))

    def listen(over, seconds=5.0):
        for _ in range(round(seconds * 10)):
            navigator.hear_fake(over, 3.0, 0.1)
        return navigator.spoofed
    assert not listen(-2.0)                         # the real signal is the stronger one
    assert not listen(SPOOF_MARGIN_DB - 1.0)        # not enough to pull the loops off it
    assert listen(SPOOF_MARGIN_DB + 1.0)
    assert listen(1.0)                              # once it has them, being the stronger is enough
    assert not listen(-1.0) and not navigator.pull.any()
    assert not hover(open_field(away=600.0, check=False), 5).navigator.spoofed
    assert hover(open_field(away=150.0, check=False), 5).navigator.spoofed


def test_one_strong_moment_does_not_take_the_receiver_over():
    navigator = Navigator([500.0, 500.0], np.random.default_rng(1), np.random.default_rng(2))
    for k in range(300):                            # the fake fades in and out around the real signal
        navigator.hear_fake(8.0 if k % 10 == 9 else -2.0, 3.0, 0.1)
        assert not navigator.spoofed


def test_a_fake_signal_looks_better_than_a_real_one():
    far, near = hover(open_field(away=600.0, check=False), 5), hover(open_field(away=150.0, check=False), 5)
    radio = near.config.radio
    clean = radio.gps_rx_dbm - radio.noise_dbm_hz
    assert far.cn0 == pytest.approx(clean, abs=0.1) and far.navigator.status == "locked"
    assert strongest_real_cn0(radio) < near.cn0 <= CN0_CEILING
    assert near.navigator.status == "locked"        # nothing is drowned, and nothing looks wrong
    assert hover(open_field(away=12.0, check=False), 5).cn0 == pytest.approx(CN0_CEILING, abs=0.5)
    # A fake that is heard but not followed is one more signal under the noise.
    assert effective_cn0(radio.gps_rx_dbm + 2.0, radio) == pytest.approx(clean, abs=0.1)


def test_telemetry_and_its_spectrum_stay_calm():
    rng = np.random.default_rng(3)

    def loudness(link, frame):
        """Mean power across the band, in dBm."""
        return 10 * np.log10(np.mean(10 ** (link.spectrogram_dbm(frame.signal)[2] / 10)))
    for kind in ("spoof", "sweep"):
        radio = RadioConfig(jammer_kind=kind)
        link = TelemetryLink(radio, 1000.0)
        level = radio.gps_rx_dbm + jam_to_signal_limit(radio) + 10      # well past the limit line of either
        frame, quiet = link.transmit((400.0, 700.0), level, rng), link.transmit((400.0, 700.0), -200.0, rng)
        louder = loudness(link, frame) - loudness(link, quiet)
        if kind == "spoof":
            assert frame.bit_errors == 0 and louder < 1
        else:
            assert louder > 5


# -- the pull ---------------------------------------------------------------------------
def test_the_estimate_walks_off_at_the_pull_speed_with_the_check_off():
    sim = hover(open_field(check=False), 20)
    assert sim.navigator.spoofed and sim.navigator.status == "locked"       # GPS claims to be fine
    assert fix_error(sim) == pytest.approx(3.0 * 20, abs=5)
    way = (sim.navigator.estimate - sim.position) / fix_error(sim)
    hover(sim, 10)
    assert fix_error(sim) == pytest.approx(3.0 * 30, abs=5)
    assert (sim.navigator.estimate - sim.position) @ way == pytest.approx(fix_error(sim), abs=1)      # always the same way
    hover(sim, 80)
    assert fix_error(sim) == pytest.approx(SPOOF_REACH, abs=4)             # and no further than this


def test_the_pull_goes_the_same_way_whenever_a_mission_is_flown():
    ways = []
    for seed in (4, 4, 5):
        sim = hover(open_field(check=False, seed=seed), 10)
        ways.append(sim.navigator.pull / np.linalg.norm(sim.navigator.pull))
    assert np.allclose(ways[0], ways[1]) and not np.allclose(ways[0], ways[2])


def test_release_brings_the_fix_back():
    sim = hover(open_field(check=False), 15)
    assert fix_error(sim) > 35
    sim.config.radio.jammer_eirp_dbm -= 20          # the spoofer turns its power down
    hover(sim, 6)
    assert not sim.navigator.spoofed and fix_error(sim) < 4


def test_another_transmitter_in_mid_flight_lets_the_receiver_go():
    sim = hover(open_field(check=False), 10)
    sim.config.radio.jammer_kind, sim.config.radio.jammer_eirp_dbm = "sweep", -30.0
    hover(sim, 4)
    assert not sim.navigator.spoofed and sim.navigator.status == "locked" and fix_error(sim) < 4


# -- the check --------------------------------------------------------------------------
@pytest.mark.parametrize("seed", range(4))
def test_the_drone_notices_within_a_few_seconds_and_stays_close(seed):
    sim = open_field(away=600.0, seed=seed)
    taken, noticed = fly_in(sim, 25)
    assert taken is not None and 0 < noticed - taken < 4
    sim = open_field(away=600.0, seed=seed)
    fly_in(sim, noticed + 1)
    assert fix_error(sim) < 5                       # back at the last fix it trusted
    blind = open_field(away=600.0, check=False, seed=seed)
    fly_in(blind, 32), fly_in(sim, 32)
    assert sim.navigator.status == SPOOFED and blind.navigator.status == "locked"
    assert fix_error(blind) > 3.0 * (32 - taken) - 6
    assert fix_error(sim) < 0.6 * fix_error(blind)  # dead reckoning drifts, but it does not follow the fake


def test_a_drone_that_starts_inside_notices_too():
    sim = open_field()
    assert sim.navigator.spoofed                    # from the first moment: there never was a fix to trust
    while sim.navigator.status != SPOOFED and sim.time < 10:
        sim.advance(0.1, None)
    assert sim.time < 6 and fix_error(sim) < 12


def test_gps_is_believed_again_once_the_fake_is_gone():
    sim = hover(open_field(), 20)
    assert sim.navigator.status == SPOOFED
    sim.config.radio.jammer_eirp_dbm -= 20
    seen = []
    for _ in range(150):
        sim.advance(0.1, None)
        seen.append(sim.navigator.status)
    # Not while the fix is still on its way back, but once it has kept step for four seconds: and then for good.
    assert 50 < seen.index("locked") < 80 and set(seen[seen.index("locked"):]) == {"locked"}
    assert fix_error(sim) < 4
    sim.config.radio.jammer_eirp_dbm += 20          # and it is caught again when it comes back
    hover(sim, 12)
    assert sim.navigator.status == SPOOFED


def test_a_fake_that_has_stopped_pulling_is_still_not_believed():
    check, rng = MotionCheck(np.random.default_rng(1)), np.random.default_rng(2)

    def hovering(seconds, off, speed=0.0):
        """What the check makes of fixes that lie ``off`` metres east of the drone and move on at ``speed``."""
        fixes = [[500.0 + off + speed * k / 10, 500.0] + rng.normal(0, 1.5, 2) for k in range(round(seconds * 10))]
        return [check.believes(fix.tolist(), (0.0, 0.0), 1.0, False, 0.1) for fix in fixes]
    assert all(hovering(10, 0.0))
    assert not hovering(10, 0.0, speed=3.0)[-1]
    assert not any(hovering(60, 30.0))              # it sits still and is no stronger than a satellite: all the same
    assert hovering(15, 0.0)[-1]                    # the truth is where the sensors expect it


def test_a_drone_led_away_from_its_first_fix_knows_where_it_started():
    """A mission that begins within reach of the spoofer: the window never was whole, but the start was known."""
    check, rng = MotionCheck(np.random.default_rng(1)), np.random.default_rng(2)
    # Hovering, while the fixes walk east at 3 m/s from the very first, stop after 30 m and stay there for a minute.
    fixes = [[500.0 + min(3.0 * k / 10, 30.0), 500.0] + rng.normal(0, 1.5, 2) for k in range(600)]
    believed = [check.believes(fix.tolist(), (0.0, 0.0), 1.0, False, 0.1) for fix in fixes]
    caught = believed.index(False)
    assert caught < 40 and not any(believed[caught:])


def led_away(seconds, until):
    """What the check makes of a hovering drone whose fixes are led east at 3 m/s until the fake lets go."""
    check, rng = MotionCheck(np.random.default_rng(1)), np.random.default_rng(2)
    fixes = [[500.0 + (3.0 * k / 10 if k < until * 10 else 0.0), 500.0] + rng.normal(0, 1.5, 2) for k in range(seconds * 10)]
    return [check.believes(fix.tolist(), (0.0, 0.0), 1.0, False, 0.1) for fix in fixes]


def test_gps_is_not_believed_while_the_fix_is_still_on_its_way_back():
    believed = led_away(20, until=5.4)
    caught, again = believed.index(False), len(believed) - believed[::-1].index(False)
    assert 2 < caught / 10 < 4 and not any(believed[caught:again])     # doubted once, and without a break
    assert 5.4 + 4 < again / 10 < 5.4 + 7                              # until it has kept step for a whole window


def test_a_fix_that_comes_back_from_a_short_pull_is_not_doubted():
    """A drone that starts inside and leaves at once: the fake lets go before the check has caught it."""
    assert all(led_away(15, until=2.5))


def test_a_check_switched_on_too_late_has_no_fix_to_go_back_to():
    sim = hover(open_field(check=False), 20)
    sim.config.radio.spoof_check = True
    hover(sim, 6)
    assert sim.navigator.status == SPOOFED and fix_error(sim) > 40     # it knows that GPS lies, not where it is
    sim.config.radio.jammer_eirp_dbm -= 20
    hover(sim, 10)
    assert sim.navigator.status == "locked" and fix_error(sim) < 4     # so the next steady fix is all it has


@pytest.mark.parametrize("seed", range(3))
def test_a_check_switched_on_under_a_slow_fake_does_not_trust_its_fixes_either(seed):
    """At 1.3 m/s the alarm comes after a whole window, whose first fix was the fake's: too strong to be the sky's."""
    sim = hover(open_field(check=False, pull=1.3, seed=seed), 20)
    sim.config.radio.spoof_check = True
    hover(sim, 20)
    assert sim.navigator.status == SPOOFED and fix_error(sim) > 15
    sim.config.radio.jammer_eirp_dbm -= 20
    hover(sim, 12)
    assert sim.navigator.status == "locked" and fix_error(sim) < 4


def test_a_check_that_began_in_mid_flight_on_true_gps_keeps_the_fix_it_trusted():
    """GPS came back from a jammer, or the check was switched on, well before the fake took the receiver."""
    check, rng = MotionCheck(np.random.default_rng(1)), np.random.default_rng(2)
    check.rest()
    # Hovering: ten seconds of true fixes, then led east at 3 m/s by a signal that is too strong,
    # then left 30 m off for a minute by one that is not.
    offs = [0.0] * 100 + [3.0 * k / 10 for k in range(1, 100)] + [30.0] * 600
    believed = [check.believes([500.0 + off + rng.normal(0, 1.5), 500.0 + rng.normal(0, 1.5)], (0.0, 0.0), 1.0, 0 < off < 30, 0.1)
                for off in offs]
    assert all(believed[:100]) and not any(believed[140:])


def test_switching_the_check_off_makes_the_drone_believe_again():
    sim = hover(open_field(), 12)
    assert sim.navigator.status == SPOOFED and fix_error(sim) < 25
    sim.config.radio.spoof_check = False
    hover(sim, 5)
    assert sim.navigator.status == "locked" and fix_error(sim) == pytest.approx(3.0 * 17, abs=5)


def test_a_slow_pull_slips_under_the_check():
    sim = hover(open_field(pull=0.5), 40)
    assert sim.navigator.status == "locked" and fix_error(sim) == pytest.approx(20, abs=5)


@pytest.mark.parametrize("kind", ["sweep", "spoof"])
def test_a_wall_and_a_storm_are_no_reason_to_doubt_gps(kind):
    """The check goes by what the airframe did, not by what it was told to do."""
    sim = open_field(away=900.0 if kind == "spoof" else 430.0, kind=kind)
    sim.weather.set_state("Stormy")
    sim.weather.now = dict(sim.weather.target)
    seen = set()
    for k in range(900):                            # along the north edge and into it, with gusts from the side
        sim.advance(0.1, math.radians(60) if k < 300 else math.pi / 2 if k < 600 else math.radians(250))
        seen.add(sim.navigator.status)
    assert sim.collisions and SPOOFED not in seen and not sim.navigator.spoofed


def test_missions_without_a_spoofer_raise_no_alarm():
    for seed in range(6):
        sim = Simulation(seed=seed)
        sim.apply_preset("Challenging")
        sim.start(seed)
        while sim.status == FLYING:
            sim.advance(0.1, sim.autopilot_heading())
            assert sim.navigator.status != SPOOFED, f"mission {seed} at {sim.time:.1f} s"


def test_the_check_takes_nothing_from_the_dice_of_the_mission():
    flights = []
    for check in (True, False):
        sim = Simulation(seed=9)
        sim.config.radio.spoof_check = check
        for _ in range(250):
            sim.advance(0.1, sim.autopilot_heading())
        flights.append(np.concatenate([sim.position, sim.navigator.estimate, [sim.cn0, sim.finder.bearing]]))
    assert np.array_equal(*flights)


# -- finding it ---------------------------------------------------------------------------
def test_the_finder_hears_a_fake_as_well_as_a_jammer_at_its_own_line():
    clear = []
    for kind in ("spoof", "sweep", "noise"):
        radio = RadioConfig(jammer_kind=kind)
        clear.append(radio.gps_rx_dbm + jam_to_signal_limit(radio) - finder_noise_dbm(radio))
    assert clear[0] == pytest.approx(clear[1], abs=1.5) and clear[0] == pytest.approx(clear[2], abs=1.5)


@pytest.mark.parametrize("check", [True, False])
def test_the_autopilot_finds_a_spoofer(check):
    for seed in range(8):
        config = Config()
        config.radio.jammer_kind, config.radio.spoof_check = "spoof", check
        sim = Simulation(config, seed=seed)
        while sim.status == FLYING:
            sim.advance(0.1, sim.autopilot_heading())
        assert sim.status == CAPTURED, f"seed {seed}: {sim.status}"


def test_a_click_takes_a_fooled_drone_to_the_wrong_place():
    """It steers by where it thinks it is: it arrives there in its own mind, and somewhere else in truth."""
    target = np.array([430.0, 380.0])

    def arrive(check):
        sim = hover(open_field(check=check), 3)
        while (heading := sim.heading_to(target)) is not None and sim.time < 60:
            sim.advance(0.1, heading)
        return sim
    fooled, wary = arrive(False), arrive(True)
    assert np.linalg.norm(fooled.navigator.estimate - target) < 6
    assert np.linalg.norm(fooled.position - target) == pytest.approx(3.0 * fooled.time, abs=6)
    assert np.linalg.norm(wary.position - target) < 0.5 * np.linalg.norm(fooled.position - target)
    frame = fooled.telemetry(fooled.reading())
    assert frame.bit_errors == 0 and np.linalg.norm(frame.position - fooled.navigator.estimate) < 0.1      # the report is the lie
