"""Analysing a work and keeping it in its owner's library: what POST /analyze does once the upload is
validated, shared with the demo account's seed (2026-10-14)."""
import hashlib
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from backend.analyzers.band_fit import compute_band_fit
from backend.analyzers.percussion_distribution import distribute_percussion
import logging

from backend.analyzers.difficulty import DIFFICULTY_VERSION, compute_difficulty_score
from backend.analyzers.rehearsal_plan import build_rehearsal_plan
from backend.analyzers.tempo import compute_tempo_metrics, estimate_duration
from backend.app.stored_scores import confirm_instruments, kept_work, parsed_work
from backend.application.library import WorkUpload, named_result
from backend.application.save_analysis import save_analysis
from backend.domain.instrument_catalog import catalog_version, instrument_name_key
from backend.domain.instrument_resolver import RESOLVED, RESOLVER_VERSION, resolve_part
from backend.parsers.pdf_measures import fit_measures
from backend.parsers.reader import StartupStopped, startup_turn
from backend.parsers.pdf_transpositions import add_transpositions, fix_key_signatures


logger = logging.getLogger(__name__)


def _result(score, profile: dict, total_minutes: int) -> dict:
    difficulty = compute_difficulty_score(score)
    return {
        "title": score.title,
        "composer": score.composer,
        "parts": [part.name for part in score.parts],
        "instruments": [resolve_part(part).as_dict() for part in score.parts],
        "difficulty": difficulty,
        "tempo": compute_tempo_metrics(score),
        "duration": estimate_duration(score),
        "band_fit": compute_band_fit(score, profile),
        # Who plays each percussion paper with the band's percussionists (2026-12-29).
        "percussion": distribute_percussion(score, profile.get("percussion")),
        "rehearsal_plan": build_rehearsal_plan(score, total_minutes, difficulty),
        # A work in movements (2026-12-29): where each starts, to show the number printed with its movement.
        **({"movements": movement_labels(score.movements)} if score.movements else {}),
    }


ROMAN_NUMERALS = ("I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI", "XII")


def movement_labels(starts: tuple[int, ...]) -> list[dict]:
    return [{"first": first, "label": ROMAN_NUMERALS[index] if index < len(ROMAN_NUMERALS) else str(index + 1)}
            for index, first in enumerate(starts)]


def learned_overrides(score, learned: dict[str, str]) -> dict[str, str]:
    """The instruments the account confirmed before for parts the catalog does not recognise (2026-10-28): «Fiscornio 3»
    takes what «Fiscornio 1» was confirmed as. A part the catalog recognises keeps its instrument."""
    found = {}
    for part in score.parts:
        instrument = learned.get(instrument_name_key(part.metadata.part_name or part.name))
        if instrument and resolve_part(part).status != RESOLVED:
            found[part.name] = instrument
    return found


def analyze_and_store(content: bytes, file_name: str, user_id: UUID, profile: dict, total_minutes: int, overrides: dict,
                      repository, library, score_store=None, source_format: str = "musicxml",
                      learned: dict | None = None) -> dict:
    """The saved analysis with its work id. Raises SQLAlchemyError when the storage fails."""
    # Parsed once per file: updating the band or the rehearsal minutes reuses the kept model.
    parsed = parsed_work(content, score_store)
    overrides = {**learned_overrides(parsed, learned or {}), **overrides}
    score = confirm_instruments(parsed, overrides)
    # Template: what the work needs for instruments never configured, then the saved band,
    # then the musicians sent with this request.
    needed = {item["key"]: item["required"] for item in compute_band_fit(score, {})["requirements"]}
    profile = {**needed, **library.band_profile(user_id), **profile}
    result = _result(score, profile, total_minutes)
    title = (score.title or "").strip() or Path(file_name).stem
    work = library.store_work(user_id, WorkUpload(title, score.composer, Path(file_name).name, content,
                                                  hashlib.sha256(content).hexdigest(), source_format))
    result = named_result(result, work)
    saved = save_analysis(result, content, profile, total_minutes, repository,
                          {part.name: overrides[part.name] for part in score.parts if part.name in overrides},
                          user_id=user_id, work_id=work.id)
    return {**saved, "work_id": str(work.id)}



def analyse_again(content: bytes, score, configuration: dict, repository, user_id: UUID, work_id: UUID) -> dict:
    """The work analysed again with the band, minutes and confirmed instruments of its latest analysis."""
    overrides = configuration.get("instrument_overrides") or {}
    profile = configuration.get("band_profile") or {}
    minutes = int(configuration.get("total_minutes") or 90)
    result = _result(confirm_instruments(score, overrides), profile, minutes)
    return save_analysis(result, content, profile, minutes, repository, overrides, user_id=user_id, work_id=work_id)


def refresh_outdated_analyses(repository, library, score_store=None, only_prepared: bool = False) -> int:
    """Analyses every work whose latest analysis came from an earlier ScoreLint again (difficulty-v2,
    2026-10-14), with the band, minutes and confirmed instruments it was made with. The old analysis stays
    as history and the work itself is not touched. Returns how many works were analysed again. only_prepared leaves a work without
    its model for the next start: this process may have no room for music21 (2026-11-06)."""
    refreshed = 0
    for outdated in repository.outdated_latest(DIFFICULTY_VERSION, {"resolver_version": RESOLVER_VERSION,
                                                                    "catalog_version": catalog_version()}):
        stored = library.work_file(outdated.user_id, outdated.work_id)
        if stored is None:
            continue
        content, _ = stored
        configuration = outdated.configuration
        overrides = configuration.get("instrument_overrides") or {}
        try:
            with startup_turn():
                parsed = kept_work(content, score_store) if only_prepared else parsed_work(content, score_store)
                if parsed is None:
                    continue
                score = confirm_instruments(parsed, overrides)
                result = _result(score, configuration.get("band_profile") or {}, int(configuration.get("total_minutes") or 90))
                save_analysis(result, content, configuration.get("band_profile") or {}, int(configuration.get("total_minutes") or 90),
                              repository, overrides, user_id=outdated.user_id, work_id=outdated.work_id)
            refreshed += 1
        except StartupStopped:
            raise
        except Exception:
            logger.warning("No se pudo volver a analizar una obra con la versión actual de ScoreLint.", exc_info=True)
    return refreshed


# When ScoreMaster started adding the transposition to what the PDF reader sends (#142, deployed on 2026-10-29).
TRANSPOSED_SINCE = datetime(2026, 10, 29, 17, 0, tzinfo=timezone.utc)


def repair_pdf_works(imports, library, instruments=None) -> int:
    """Works read from a PDF before these fixes are repaired as a reading is now, without reading the PDF again: every
    measure takes the length of its time signature (fit_measures, 2026-10-29), if read before #142 each part the
    transposition of its instrument (copista writes none), and a transposed part the key signature the reader missed. refresh_outdated_analyses then analyses them again because
    their file changed. Returns how many changed; once repaired, a work is not even downloaded again (2026-11-06)."""
    untransposed = {work_id for _, work_id, _ in imports.read_before(TRANSPOSED_SINCE)}
    changed = 0
    for user_id, work_id, kind in imports.to_repair():
        stored = library.work_file(user_id, work_id)
        if stored is None:
            continue
        try:
            repaired = fit_measures(stored[0])
            if work_id in untransposed:
                learned = instruments.learned(user_id) if instruments else None
                repaired = add_transpositions(repaired, learned, source="score" if kind == "score" else "parts")
            repaired = fix_key_signatures(repaired)
            if repaired != stored[0] and library.replace_source(user_id, work_id, repaired):
                changed += 1
            imports.repaired(work_id)
        except Exception:
            logger.warning("No se pudo reparar una obra leída de PDF.", exc_info=True)
    return changed
