"""Every mission flown in the window: one line each in a table, and the flight itself in a file."""
from __future__ import annotations

import csv
import time
from dataclasses import astuple, dataclass, fields
from pathlib import Path

from ..flight import SUFFIX, Flight
from ..simulation import CLOSE_ENOUGH

KEEP = 60           # recorded flights; the table itself is never shortened


@dataclass
class Entry:
    when: str
    mission: int
    difficulty: str
    game: str           # "hunt" or "flight"
    pilot: str          # "You" or "Autopilot"
    outcome: str
    seconds: float
    metres: float
    score: float
    off_by: float       # metres between the report and the jammer, -1 without a report
    file: str           # in the flights folder, may have been cleared away since

    @property
    def found(self) -> bool:
        """Every jammer was flown to, or reported closely enough: ``off_by`` is the worst report."""
        return self.outcome == "captured" or (self.outcome == "reported" and self.off_by <= CLOSE_ENOUGH)


class Record:
    def __init__(self, folder: Path):
        self.table, self.folder = folder / "record.csv", folder / "flights"
        self.entries: list[Entry] = []
        try:
            with open(self.table, newline="", encoding="utf-8") as file:
                for row in csv.DictReader(file):
                    try:
                        self.entries.append(Entry(*(_convert(f.type, row[f.name]) for f in fields(Entry))))
                    except (KeyError, TypeError, ValueError):
                        continue        # a line someone edited by hand
        except OSError:
            pass                        # nothing flown yet

    def add(self, flight: Flight, difficulty: str) -> Entry:
        """Remember a flight.  Raises OSError when it cannot be written."""
        sim = flight.sim
        reported = [find.error for find in sim.finds if find.point is not None]
        name = f"{time.strftime('%Y%m%d-%H%M%S')}-{sim.number}{SUFFIX}"
        entry = Entry(time.strftime("%Y-%m-%d %H:%M"), sim.number or 0, difficulty, "hunt" if flight.hunt else "flight",
                      flight.pilot, flight.outcome, round(sim.time, 1), round(sim.distance_flown, 1),
                      round(flight.score, 1), round(max(reported), 1) if reported and not sim.active.any() else -1.0,
                      name)
        self.entries.append(entry)
        flight.save(self.folder / name)
        fresh = not self.table.exists() or self.table.stat().st_size == 0
        with open(self.table, "a", newline="", encoding="utf-8") as file:
            writer = csv.writer(file)
            if fresh:
                writer.writerow([f.name for f in fields(Entry)])
            writer.writerow(astuple(entry))
        for old in sorted(self.folder.glob("*" + SUFFIX))[:-KEEP]:
            old.unlink(missing_ok=True)
        return entry

    def select(self, group: str) -> list[Entry]:
        """'Hunts', 'By hand' or 'Autopilot', oldest first."""
        if group == "Hunts":
            return [e for e in self.entries if e.game == "hunt"]
        pilot = "You" if group == "By hand" else "Autopilot"
        return [e for e in self.entries if e.game == "flight" and e.pilot == pilot]

    @staticmethod
    def group_of(hunt: bool, pilot: str) -> str:
        return "Hunts" if hunt else "Autopilot" if pilot == "Autopilot" else "By hand"

    def flown(self, mission: int | None) -> bool:
        """Has this map been on the screen before?"""
        return any(e.mission == mission for e in self.entries)

    def counted(self, group: str) -> list[Entry]:
        """The entries that count towards a best score.

        A hunt on a map that was flown before is practice: its answer had been shown.
        """
        if group != "Hunts":
            return self.select(group)
        first = {}
        for entry in self.entries:
            first.setdefault(entry.mission, entry)
        return [entry for entry in self.select(group) if first[entry.mission] is entry]

    def best(self, group: str) -> float | None:
        return max((e.score for e in self.counted(group)), default=None)

    def path(self, entry: Entry) -> Path | None:
        """The recording that belongs to an entry, if it is still there."""
        path = self.folder / Path(entry.file).name if entry.file else None
        return path if path and path.is_file() else None


def _convert(kind: str, text: str):
    return {"int": int, "float": float, "str": str}[kind](text)
