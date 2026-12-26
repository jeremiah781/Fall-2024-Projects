"""Every mission flown in the window: one line each in a table, and the flight itself in a file."""
from __future__ import annotations

import csv
import time
from dataclasses import MISSING, astuple, dataclass, fields
from pathlib import Path

from ..flight import SUFFIX, Flight, replace_file
from ..simulation import CLOSE_ENOUGH

KEEP = 60           # recorded flights; the table itself is never shortened
HUNTS = ("Hunts", "Autopilot hunts")        # the groups that are scored as hunts


@dataclass
class Entry:
    when: str
    mission: int
    difficulty: str
    game: str           # "hunt" or "flight"
    pilot: str          # "You", or "Autopilot": a hunt in which it made a move is its own
    outcome: str
    seconds: float
    metres: float
    score: float
    off_by: float       # metres between the report and the jammer, -1 without a report
    file: str           # in the flights folder, may have been cleared away since
    drones: int = 1     # 2 if a wingman flew along, which makes a hunt easier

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
                    try:        # a line from before a column was added keeps what that column is by default
                        self.entries.append(Entry(**{f.name: _convert(f.type, row[f.name]) for f in fields(Entry)
                                                     if not _left_out(row.get(f.name), f)}))
                    except (KeyError, TypeError, ValueError):
                        continue        # a line someone edited by hand
        except OSError:
            pass                        # nothing flown yet

    def add(self, flight: Flight, difficulty: str) -> Entry:
        """Remember a flight.  Raises OSError when it cannot be written."""
        sim = flight.sim
        reported = [find.error for find in sim.finds if find.point is not None]
        stem, more = f"{time.strftime('%Y%m%d-%H%M%S')}-{sim.number}", 1
        name = stem + SUFFIX
        while (self.folder / name).exists():        # the same mission ended twice within a second
            more += 1
            name = f"{stem}-{more}{SUFFIX}"
        entry = Entry(time.strftime("%Y-%m-%d %H:%M"), sim.number or 0, difficulty, "hunt" if flight.hunt else "flight",
                      flight.pilot, flight.outcome, round(sim.time, 3), round(sim.distance_flown, 3),
                      round(flight.score, 3), round(max(reported), 3) if reported and not sim.active.any() else -1.0,
                      name, sim.config.world.drones)
        self.entries.append(entry)
        flight.save(self.folder / name)
        fresh = not self.table.exists() or self.table.stat().st_size == 0
        if not fresh:
            self._bring_heading_up_to_date()
        with open(self.table, "a", newline="", encoding="utf-8") as file:
            writer = csv.writer(file)
            if fresh:
                writer.writerow([f.name for f in fields(Entry)])
            writer.writerow(astuple(entry))
        for old in sorted(self.folder.glob("*" + SUFFIX))[:-KEEP]:
            old.unlink(missing_ok=True)
        return entry

    def _bring_heading_up_to_date(self) -> None:
        """A table begun by an older version gets today's heading; its lines stay as they are."""
        heading = ",".join(f.name for f in fields(Entry))
        with open(self.table, newline="", encoding="utf-8") as file:
            first = file.readline()
            if first.strip() == heading or not heading.startswith(first.strip()):
                return
            rest = file.read()
        ending = first[len(first.rstrip("\r\n")):] or "\r\n"
        replace_file(self.table, lambda file: file.write((heading + ending + rest).encode("utf-8")))

    def select(self, group: str) -> list[Entry]:
        """'Hunts', 'Autopilot hunts', 'By hand' or 'Autopilot', oldest first.

        The hunts of the autopilot are kept apart from the user's own, which they are to be measured against.
        """
        game = "hunt" if group in HUNTS else "flight"
        by_autopilot = group.startswith("Autopilot")
        return [e for e in self.entries if e.game == game and (e.pilot == "Autopilot") == by_autopilot]

    @staticmethod
    def group_of(hunt: bool, pilot: str) -> str:
        if hunt:
            return "Autopilot hunts" if pilot == "Autopilot" else "Hunts"
        return "Autopilot" if pilot == "Autopilot" else "By hand"

    def flown(self, mission: int | None) -> bool:
        """Has this map been on the screen before?"""
        return any(e.mission == mission for e in self.entries)

    def counted(self, group: str) -> list[Entry]:
        """The entries that count towards a best score.

        A hunt on a map that was flown before is practice: its answer had been shown, by
        the user's own flight or by the autopilot's.  The autopilot remembers no map.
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


def _left_out(cell, column) -> bool:
    """Is this the cell of a line written before its column was added?

    Such a line is short, and a spreadsheet program that saves the table pads it with an empty cell.
    """
    return cell is None or (cell == "" and column.default is not MISSING)


def _convert(kind: str, text: str):
    return {"int": int, "float": float, "str": str}[kind](text)
