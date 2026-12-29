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


def _percussion_group(result: dict, instrument: str, part_number: Optional[int]) -> Optional[dict]:
    """With the percussion distribution of the work (2026-12-29), the papers percussionist number N plays, who they share
    them with and their changes of paper with little time; None without a distribution or a number: every paper."""
    distribution = result.get("percussion")
    if instrument != PERCUSSION or part_number is None or not distribution:
        return None
    for group in distribution.get("groups") or []:
        if part_number in group.get("players", []):
            return {"parts": set(group.get("parts") or []), "shares_with": [n for n in group["players"] if n != part_number],
                    "changes": group.get("changes") or [], "free": False}
    return {"parts": set(), "shares_with": [], "changes": [], "free": True}


def musician_work(result: dict, instrument: str, part_number: Optional[int]) -> dict:
    """The musician's parts of a work, in score order, and their critical passages in the order they are played; for a
    percussionist of the distribution, also who they share their paper with and their changes of paper."""
    group = _percussion_group(result, instrument, part_number)
    parts = [entry["part"] for entry in result.get("instruments") or []
             if (entry["part"] in group["parts"] if group else plays(entry, instrument, part_number))]
    mine = set(parts)
    passages = [{"part": item["instrument"], "measure_range": item.get("measure_range"), "core_range": item.get("core_range")}
                for item in (result.get("difficulty") or {}).get("critical_passages") or [] if item.get("instrument") in mine]
    found = {"parts": parts, "passages": sorted(passages, key=_first_measure)}
    if group:
        found["percussion"] = {key: group[key] for key in ("shares_with", "changes", "free")}
    # A work in movements (2026-12-29): the musician sees its measures as the director does, «II, c. 12».
    if result.get("movements"):
        found["movements"] = result["movements"]
    return found
