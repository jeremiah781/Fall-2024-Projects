"""What the transmitter is called and what its signal does to GPS, in the words of the window.

A jammer drowns GPS out.  A spoofer sends a fake that the receiver believes.  Every
part of the window that names one or the other asks here, so that all of them say
the same thing.
"""
from __future__ import annotations

from dataclasses import dataclass

CHOICES = {"sweep": "Sweep", "noise": "Noise", "tone": "Tone", "spoof": "Fake GPS"}     # what it sends, in Setup


@dataclass(frozen=True)
class Words:
    thing: str          # what the transmitter is called
    gauge: str          # its signal at the drone, as a gauge
    against: str        # what that signal is measured against
    level: str          # it is as strong as that
    key: str            # the height of the chart, under it
    trace: str          # the same over the flight recorder, and for a narrow strip
    short_trace: str
    line: str           # lettered along the limit line
    edge: str           # the limit line in the legend
    legend: str         # the transmitter in the legend
    band: str           # what the telemetry band shows of it


JAMMER = Words(
    thing="jammer", gauge="Jamming", against="GPS limit", level="At the GPS limit",
    key="Jamming over GPS limit, dB", trace="Jamming at the drone, dB over GPS limit",
    short_trace="Jamming, dB over GPS limit", line="GPS unreliable beyond this line",
    edge="Edge of usable GPS", legend="Jammer", band="with the jammer's {kind}")

SPOOFER = Words(
    thing="spoofer", gauge="Fake GPS", against="real GPS", level="As strong as real GPS",
    key="Fake GPS over real GPS, dB", trace="Fake GPS at the drone, dB over real GPS",
    short_trace="Fake GPS, dB over real GPS", line="GPS can be faked beyond this line",
    edge="Where fake GPS wins", legend="Spoofer, sends fake GPS", band="where fake GPS hides")


def of(kind: str) -> Words:
    """The words for what the transmitter sends."""
    return SPOOFER if kind == "spoof" else JAMMER


def signal(kind: str, article: bool = False) -> str:
    """What it sends, for a sentence: 'sweep', or 'a sweep' with ``article``."""
    name = "fake GPS" if kind == "spoof" else kind
    return f"a {name}" if article and kind in ("sweep", "tone") else name


def level(kind: str, over: float, the: bool = False) -> str:
    """'12 dB over GPS limit': how strong the signal is at one place.  ``the`` is for a sentence: 'the GPS limit'."""
    against = of(kind).against
    if the and kind != "spoof":
        against = f"the {against}"
    return f"{abs(over):.0f} dB {'over' if over > 0 else 'under'} {against}"
