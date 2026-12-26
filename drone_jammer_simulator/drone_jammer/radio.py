"""The two radios on board: the GPS receiver and the telemetry link.

GPS is modelled by its carrier-to-noise density, the figure real receivers
report, using the standard anti-jam equation.  A spoofer does not jam: where its
fake signal is the stronger one the receiver follows it, and reads a signal that
is better than the real thing.  Telemetry is simulated sample by
sample: 32 bits of position, BPSK modulated, with the jammer added on top, then
demodulated with a matched filter.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .config import RadioConfig

CHIP_RATE = 1.023e6                                     # GPS C/A code, chips/s
# Jammer spectrum vs GPS spectrum.  A fake has the spectrum of GPS itself.
ANTIJAM_Q = {"sweep": 1.5, "noise": 2.22, "tone": 1.0, "spoof": 1.5}
# Tracking loops that hold the real signal let go of it only for a fake with a few dB
# to spare.  Once they follow the fake they stay with it for as long as it is the stronger.
SPOOF_MARGIN_DB = 3.0
CN0_CEILING = 55.0          # dB-Hz, the most a receiver reports however strong the signal
TOO_STRONG_DB = 2.0         # over what the satellites deliver: more than this does not come from the sky
FINDER_BAND_DB = 54         # dB-Hz: the direction finder listens for a jammer across 250 kHz
CODE_BAND_DB = 20           # dB-Hz: correlating with a satellite's code for 10 ms leaves the noise of 100 Hz

# The spectrogram given to a learning agent.  Fixed, whatever the bit rate, so
# that the observation space never changes shape.
OBS_WINDOW, OBS_FRAMES, OBS_MAX_HZ = 272, 42, 100e3
OBS_FLOOR_DBM, OBS_CEILING_DBM = -145.0, -45.0


def effective_cn0(jammer_dbm: float, radio: RadioConfig) -> float:
    """Carrier-to-noise density left once the jammer is added, in dB-Hz."""
    clean = radio.gps_rx_dbm - radio.noise_dbm_hz
    jam_to_signal = np.asarray(jammer_dbm) - radio.gps_rx_dbm
    spread = ANTIJAM_Q[radio.jammer_kind] * CHIP_RATE
    return -10 * np.log10(10 ** (-clean / 10) + 10 ** (jam_to_signal / 10) / spread)


def jam_to_signal_limit(radio: RadioConfig) -> float:
    """Jammer power over GPS power, in dB, at which tracking is lost.

    For a spoofer it is where the fake is as strong as the real signal: inside that
    line it can take the receiver over.
    """
    if radio.jammer_kind == "spoof":
        return 0.0
    clean = radio.gps_rx_dbm - radio.noise_dbm_hz
    room = 10 ** (-radio.tracking_threshold / 10) - 10 ** (-clean / 10)
    return float(10 * np.log10(room * ANTIJAM_Q[radio.jammer_kind] * CHIP_RATE))


def spoofed_cn0(fake_dbm: float, radio: RadioConfig) -> float:
    """What a receiver measures that follows a fake: a signal as much better as the fake is stronger."""
    return min(float(fake_dbm) - radio.noise_dbm_hz, CN0_CEILING)


def strongest_real_cn0(radio: RadioConfig) -> float:
    """The most the satellites deliver, in dB-Hz.  A stronger signal is a clue that it is not theirs."""
    return radio.gps_rx_dbm - radio.noise_dbm_hz + TOO_STRONG_DB


def finder_noise_dbm(radio: RadioConfig) -> float:
    """The noise a signal has to rise above for the direction finder to take a bearing.

    A fake lies far under the noise of the band a jammer is heard in, as GPS itself does.
    But the finder knows the satellites' codes, and correlating with them leaves so
    little noise that the fake stands as far out of it as a jammer does at the same
    place relative to its limit line.
    """
    return radio.noise_dbm_hz + (CODE_BAND_DB if radio.jammer_kind == "spoof" else FINDER_BAND_DB)


def power_spectrogram(signal, sample_rate, window, frames, max_hz):
    """Short-time spectrum with exactly ``frames`` columns.

    Returns ``(frequencies, times, power)`` where a sine of amplitude A reads
    A**2 / 2 in its bin.
    """
    if len(signal) < window:            # a very fast link: pad, so the shape stays the same
        signal = np.pad(signal, (0, window - len(signal)))
    starts = np.linspace(0, len(signal) - window, frames).round().astype(int)
    taper = np.hanning(window)
    pieces = signal[starts[:, None] + np.arange(window)] * taper
    spectrum = np.fft.rfft(pieces, axis=1)
    power = 2 * np.abs(spectrum) ** 2 / taper.sum() ** 2
    frequencies = np.fft.rfftfreq(window, 1 / sample_rate)
    keep = frequencies <= max_hz
    return frequencies[keep], (starts + window / 2) / sample_rate, power[:, keep].T


@dataclass
class TelemetryFrame:
    """One 32-bit position report as it was sent and as it arrived."""

    sent: np.ndarray            # bits
    soft: np.ndarray            # matched-filter output, +1 / -1 when clean
    received: np.ndarray        # bits
    position: np.ndarray        # m, decoded from the received bits
    signal: np.ndarray          # samples, scaled so that telemetry has amplitude 1
    duration: float             # s

    @property
    def bit_errors(self) -> int:
        return int(np.count_nonzero(self.sent != self.received))


class TelemetryLink:
    def __init__(self, radio: RadioConfig, size: float):
        self.radio, self.size = radio, float(size)
        self.bits = 2 * radio.bits_per_coordinate
        self.retune()

    def retune(self) -> None:
        """Rebuild the time base after the bit rate or the carrier changed."""
        radio = self.radio
        self.duration = self.bits / radio.symbol_rate
        count = round(self.duration * radio.sample_rate)
        self.t = np.arange(count) / radio.sample_rate
        # The small offset keeps a sample that falls exactly on a bit edge in the
        # later bit despite rounding.
        self.symbol = np.minimum((self.t * radio.symbol_rate + 1e-9).astype(int), self.bits - 1)
        self.edges = np.searchsorted(self.symbol, np.arange(self.bits))
        self.carrier = np.cos(2 * np.pi * radio.carrier_freq * self.t)
        self.energy = np.add.reduceat(self.carrier ** 2, self.edges)

    # -- position <-> bits ------------------------------------------------
    def encode(self, position) -> np.ndarray:
        top = 2 ** self.radio.bits_per_coordinate - 1
        levels = np.rint(np.clip(np.asarray(position) / self.size, 0, 1) * top).astype(int)
        shifts = np.arange(self.radio.bits_per_coordinate - 1, -1, -1)
        return ((levels[:, None] >> shifts) & 1).ravel()

    def decode(self, bits) -> np.ndarray:
        top = 2 ** self.radio.bits_per_coordinate - 1
        weights = 2 ** np.arange(self.radio.bits_per_coordinate - 1, -1, -1)
        return np.asarray(bits).reshape(2, -1) @ weights / top * self.size

    # -- bits <-> waveform --------------------------------------------------
    def modulate(self, bits) -> np.ndarray:
        return (2 * np.asarray(bits) - 1)[self.symbol] * self.carrier

    def demodulate(self, signal) -> np.ndarray:
        """Correlate each bit with the carrier: +1 for a clean 1, -1 for a clean 0."""
        return np.add.reduceat(signal * self.carrier, self.edges) / self.energy

    def jamming(self, power: float, rng: np.random.Generator) -> np.ndarray:
        """Jammer waveform with the given mean power across the received band."""
        kind, band = self.radio.jammer_kind, self.radio.sample_rate / 2
        if kind in ("noise", "spoof"):      # in this band fake GPS is as featureless as noise
            return rng.normal(0.0, np.sqrt(power), len(self.t))
        if kind == "tone":
            offset = self.radio.carrier_freq + rng.normal(0.0, 60.0)
            phase = 2 * np.pi * offset * self.t
        else:
            # A sawtooth in frequency, as cheap GPS jammers use: four and a bit
            # sweeps per frame so successive frames do not line up.
            period = self.duration / 4.3
            local = (self.t + rng.uniform(0, period)) % period
            phase = np.pi * band / period * local ** 2
        return np.sqrt(2 * power) * np.cos(phase + rng.uniform(0, 2 * np.pi))

    def in_band_dbm(self, jammer_dbm: float) -> float:
        """The part of the transmitter's power that falls into the telemetry band.

        A jammer puts all of it there.  Fake GPS is spread over 2 MHz like the real
        thing, so only an eighth arrives.  Where the fake is as strong as the real
        signal that is 17 dB under the noise of the band, and with the usual settings
        it comes level with the noise only some 80 m from the spoofer.
        """
        if self.radio.jammer_kind == "spoof":
            return jammer_dbm + 10 * np.log10(self.radio.sample_rate / 2 / CHIP_RATE)
        return jammer_dbm

    def transmit(self, position, jammer_dbm: float, rng: np.random.Generator) -> TelemetryFrame:
        """Send ``position`` through the jammed channel and decode what arrives."""
        radio = self.radio
        sent = self.encode(position)
        # Everything is relative to the telemetry carrier: amplitude 1, power 1/2.
        jammer = 0.5 * 10 ** ((self.in_band_dbm(jammer_dbm) - radio.telemetry_rx_dbm) / 10)
        thermal_dbm = radio.noise_dbm_hz + 10 * np.log10(radio.sample_rate / 2)
        thermal = 0.5 * 10 ** ((thermal_dbm - radio.telemetry_rx_dbm) / 10)
        signal = (self.modulate(sent) + self.jamming(jammer, rng)
                  + rng.normal(0.0, np.sqrt(thermal), len(self.t)))
        soft = self.demodulate(signal)
        received = (soft > 0).astype(int)
        return TelemetryFrame(sent, soft, received, self.decode(received), signal, self.duration)

    def spectrogram_dbm(self, signal, window=OBS_WINDOW, frames=OBS_FRAMES, max_hz=OBS_MAX_HZ):
        frequencies, times, power = power_spectrogram(
            signal, self.radio.sample_rate, window, frames, max_hz)
        level = 10 * np.log10(2 * power + 1e-12) + self.radio.telemetry_rx_dbm
        return frequencies, times, level


def observation_spectrogram(link: TelemetryLink, signal) -> np.ndarray:
    """Spectrogram scaled to [-4, 4].  Absolute level survives, so distance is readable."""
    level = link.spectrogram_dbm(signal)[2]
    unit = (level - OBS_FLOOR_DBM) / (OBS_CEILING_DBM - OBS_FLOOR_DBM)
    return np.clip(8 * unit - 4, -4, 4).astype(np.float32)
