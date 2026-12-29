"""Who plays each percussion paper of a work (2026-12-29, as Mónica plays it).

The percussion papers are grouped per player. A paper two instruments of which sound at once may need two percussionists
(bass drum and crash cymbals); then they share its instruments out between them, ScoreMaster does not say who plays what.
With fewer percussionists than papers, one percussionist can play two papers that never sound at once if there is time to
change instrument. Still short, a paper for two that is not sure (a snare drum and a suspended cymbal at once) goes to
one percussionist, a stick in each hand. Where the score does not say for sure, it is a doubt for the director, never a decision: two instruments
at once that one player might play with a stick in each hand, a change of instrument with little time.

Percussionists are numbered 1, 2… in score order: a band musician of percussion with part number 3 plays what
percussionist 3 plays here. The proposal only uses what the score says; the director shares the papers out in the end.
"""
from __future__ import annotations

from typing import Optional

from backend.analyzers.band_fit import percussion_need
from backend.domain.instrument_resolver import RESOLVED, resolve_part
from backend.domain.models import Score
from backend.domain.timing import DEFAULT_QUARTER_BPM, is_attack, measure_length, quarter_bpm_at, sounding_pitches

# Less silence than this between two papers of one percussionist is a doubt: maybe there is time to change, maybe not.
SWITCH_SECONDS = 4.0
# The measures listed where a paper's instruments coincide.
MEASURES_SHOWN = 12


def _timeline(score: Score) -> dict[int, tuple[float, float]]:
    """Start and end, in seconds, of every measure number, from the first part and the tempo in force."""
    times, now = {}, 0.0
    for measure in score.parts[0].measures if score.parts else ():
        seconds = measure_length(measure) * 60.0 / (quarter_bpm_at(score.tempo_marks, measure.number) or DEFAULT_QUARTER_BPM)
        times.setdefault(measure.number, (now, now + seconds))
        now += seconds
    return times


def _playing(part) -> set[int]:
    return {measure.number for measure in part.measures if any(is_attack(note) for note in measure.notes)}


def _together(part) -> list[int]:
    """Measures where two lines of the paper are struck at the same moment: a chord or two voices."""
    found = []
    for measure in part.measures:
        moments: dict[float, set[str]] = {}
        for note in measure.notes:
            if is_attack(note) and not note.is_grace and note.offset_quarters is not None:
                moments.setdefault(note.offset_quarters, set()).update(sounding_pitches(note))
        if any(len(pitches) > 1 for pitches in moments.values()):
            found.append(measure.number)
    return found


def _changes(group: list[dict], times: dict) -> Optional[list[dict]]:
    """The changes of paper of one percussionist with less than SWITCH_SECONDS of silence; None if two of the papers
    play in the same measure."""
    owner: dict[int, str] = {}
    for paper in group:
        for number in paper["playing"]:
            if number in owner:
                return None
            owner[number] = paper["part"]
    played = sorted(owner, key=lambda number: times.get(number, (number, number)))
    changes = []
    for before, after in zip(played, played[1:]):
        if owner[before] != owner[after]:
            seconds = round(max(0.0, times.get(after, (0, 0))[0] - times.get(before, (0, 0))[1]), 1)
            if seconds < SWITCH_SECONDS:
                changes.append({"from_part": owner[before], "to_part": owner[after], "measure": after, "seconds": seconds})
    return changes


def _silence(group: list[dict], times: dict) -> float:
    """The shortest silence between two papers of the group, to join first the ones with most time to change."""
    starts_ends = sorted((times.get(number, (0, 0)), paper["part"]) for paper in group for number in paper["playing"])
    gaps = [after[0][0] - before[0][1] for before, after in zip(starts_ends, starts_ends[1:]) if before[1] != after[1]]
    return min(gaps, default=float("inf"))


def distribute_percussion(score: Score, percussionists: Optional[int]) -> dict:
    """The percussion papers with the players they need, and who plays each one with the band's percussionists (None:
    as many as the work needs)."""
    times = _timeline(score)
    papers = []
    for order, part in enumerate(score.parts):
        resolution = resolve_part(part)
        identity = resolution.identity
        if resolution.status != RESOLVED or identity is None or identity.section != "percussion":
            continue
        players, sure = percussion_need(part, identity)
        together = _together(part) if players > 1 and not part.metadata.players else []
        papers.append({"part": part.name, "players": players, "sure": sure, "together": together[:MEASURES_SHOWN],
                       "playing": _playing(part), "order": order, "assigned": players,
                       "staff": part.metadata.part_id or part.name})
    # The instruments of one staff (a part that changes instrument, with one id) are one percussionist's from the start.
    by_staff: dict[str, list[dict]] = {}
    for paper in papers:
        by_staff.setdefault(paper["staff"], []).append(paper)
    groups = list(by_staff.values())
    required = sum(max(paper["players"] for paper in group) for group in groups)
    available = required if percussionists is None else max(0, int(percussionists))
    needed = lambda: sum(max(paper["assigned"] for paper in group) for group in groups)
    while needed() > available:
        candidates = [(_silence(first + second, times), -index, -other, index, other)
                      for index, first in enumerate(groups) for other, second in enumerate(groups)
                      if index < other and _changes(first + second, times) is not None]
        if not candidates:
            # Still short: a paper for two that is not sure goes to one, the one where its instruments coincide least.
            doubtful = [paper for paper in papers if not paper["sure"] and paper["assigned"] > 1]
            if not doubtful:
                break
            min(doubtful, key=lambda paper: (len(paper["together"]), paper["order"]))["assigned"] = 1
            continue
        *_, index, other = max(candidates)
        groups[index] = sorted(groups[index] + groups.pop(other), key=lambda paper: paper["order"])

    result_groups, number = [], 1
    for group in sorted(groups, key=lambda group: group[0]["order"]):
        players = max(paper["assigned"] for paper in group)
        result_groups.append({"players": list(range(number, number + players)), "parts": [paper["part"] for paper in group],
                              "shared": players > 1, "changes": _changes(group, times) or [],
                              # One percussionist for a paper that may need two: if each instrument goes with one hand.
                              "one_for_two": any(paper["assigned"] < paper["players"] for paper in group)})
        number += players
    used = number - 1
    return {"percussionists": available, "required": required, "missing": max(0, used - available),
            "free": list(range(used + 1, available + 1)),
            "papers": [{key: paper[key] for key in ("part", "players", "sure", "together")} for paper in papers],
            "groups": result_groups}
