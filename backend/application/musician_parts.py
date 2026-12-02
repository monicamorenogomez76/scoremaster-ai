"""What a musician of a band plays in a work (2026-12-02): the parts of their instrument and part number, and the critical
passages of those parts, read from the director's analysis. ScoreLint found the passages; nothing is computed again."""
from __future__ import annotations

import re
from typing import Optional

PERCUSSION = "percussion"


def plays(entry: dict, instrument: str, part_number: Optional[int]) -> bool:
    """Whether a part of the analysis (its catalog instrument and part numbers) is the musician's. The template counts the
    percussionists in total, so «percussion» plays every percussion part; a part without number, or a musician without one,
    every part of the instrument."""
    same = entry.get("section") == PERCUSSION if instrument == PERCUSSION else entry.get("canonical_id") == instrument
    numbers = entry.get("part_numbers") or []
    return same and (part_number is None or not numbers or part_number in numbers)


def _first_measure(passage: dict) -> int:
    found = re.match(r"\d+", str(passage.get("measure_range") or ""))
    return int(found.group()) if found else 0


def musician_work(result: dict, instrument: str, part_number: Optional[int]) -> dict:
    """The musician's parts of a work, in score order, and their critical passages in the order they are played."""
    parts = [entry["part"] for entry in result.get("instruments") or [] if plays(entry, instrument, part_number)]
    mine = set(parts)
    passages = [{"part": item["instrument"], "measure_range": item.get("measure_range"), "core_range": item.get("core_range")}
                for item in (result.get("difficulty") or {}).get("critical_passages") or [] if item.get("instrument") in mine]
    return {"parts": parts, "passages": sorted(passages, key=_first_measure)}
