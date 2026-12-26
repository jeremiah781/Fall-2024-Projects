import numpy as np
import pytest

from drone_jammer.config import JAMMER_KINDS, RadioConfig
from drone_jammer.field import InterferenceField, reference_loss_db
from drone_jammer.radio import TelemetryLink, effective_cn0, jam_to_signal_limit, observation_spectrogram

SILENT = -300.0         # dBm, no jammer at all


def test_position_survives_a_clean_channel():
    link, rng = TelemetryLink(RadioConfig(), 1000.0), np.random.default_rng(0)
    for position in rng.uniform(0, 1000, (50, 2)):
        frame = link.transmit(position, SILENT, rng)
        assert frame.bit_errors == 0
        assert np.abs(frame.position - position).max() <= 1000 / (2 ** 16 - 1)


@pytest.mark.parametrize("rate, carrier", [(500, 5e3), (1000, 10e3), (1300, 17e3), (1500, 15e3), (4000, 45e3)])
def test_every_setting_of_the_sliders_decodes(rate, carrier):
    radio = RadioConfig(symbol_rate=rate, carrier_freq=carrier)
    link, rng = TelemetryLink(radio, 1000.0), np.random.default_rng(1)
    assert all(link.transmit(p, SILENT, rng).bit_errors == 0 for p in rng.uniform(0, 1000, (20, 2)))


@pytest.mark.parametrize("kind", JAMMER_KINDS)
def test_a_stronger_jammer_breaks_more_bits(kind):
    link = TelemetryLink(RadioConfig(jammer_kind=kind), 1000.0)

    def errors(dbm):
        rng = np.random.default_rng(2)
        return np.mean([link.transmit((500, 500), dbm, rng).bit_errors for _ in range(60)])
    assert errors(-110) == 0
    assert errors(-45) > 3


def test_path_loss_follows_the_exponent_in_power():
    radio = RadioConfig(shadow_std=0.0)
    field = InterferenceField(1000, (0, 0), radio, np.random.default_rng(0))
    near, far = field.power_dbm([(10, 0), (100, 0)], np.zeros((0, 4)))
    assert near - far == pytest.approx(10 * radio.path_loss_exponent)
    assert reference_loss_db(1.57542e9) == pytest.approx(36.4, abs=0.1)


def test_a_building_casts_a_radio_shadow():
    radio = RadioConfig(shadow_std=0.0)
    field = InterferenceField(1000, (100, 500), radio, np.random.default_rng(0))
    wall = np.array([[300, 450, 60, 100]])
    behind, beside = field.wall_loss_db([(600, 500), (600, 900)], wall)
    assert behind == pytest.approx(radio.wall_loss_db * (1 - np.exp(-60 / radio.wall_depth)))
    assert beside == 0


def test_gps_gives_out_exactly_at_the_limit():
    radio = RadioConfig()
    edge = radio.gps_rx_dbm + jam_to_signal_limit(radio)
    assert effective_cn0(edge, radio) == pytest.approx(radio.tracking_threshold, abs=1e-6)
    assert effective_cn0(edge - 3, radio) > radio.tracking_threshold > effective_cn0(edge + 3, radio)


def test_observation_shows_how_close_the_jammer_is():
    link, rng = TelemetryLink(RadioConfig(jammer_kind="noise"), 1000.0), np.random.default_rng(3)
    levels = [observation_spectrogram(link, link.transmit((500, 500), dbm, rng).signal).mean()
              for dbm in (-120, -100, -80, -60)]
    assert levels == sorted(levels) and levels[-1] - levels[0] > 2


def test_a_replayed_reading_shows_the_same_bits():
    from drone_jammer import Simulation
    sim = Simulation(seed=4)
    reading = sim.reading()
    first = sim.telemetry(reading)
    for _ in range(20):
        sim.advance(0.1, 0.0)
        sim.reading()
    again = sim.telemetry(reading)
    assert np.array_equal(first.signal, again.signal)
