from pathlib import Path
import re
from dataclasses import replace
from typing import Optional, Union
from collections import Counter
from xml.etree import ElementTree

from music21 import articulations, chord, converter, dynamics, expressions, note, stream, tempo

from backend.parsers.instrument_changes import note_instruments, note_key, split_name
from backend.parsers.musicxml_source import extract_musicxml
from backend.domain.models import PartMetadata, PartTransposition, Score, ScoreMeasure, ScoreNote, ScorePart, TempoMark


def _text(element) -> Optional[str]:
    if element is None:
        return None
    return " ".join("".join(element.itertext()).split()) or None


def _integers(elements) -> tuple[int, ...]:
    values = []
    for element in elements:
        try:
            values.append(int(_text(element)))
        except (TypeError, ValueError):
            continue
    return tuple(values)


def _transposition(transpose) -> Optional[PartTransposition]:
    chromatic = _integers(transpose.iter("chromatic"))
    if not chromatic:
        return None
    diatonic = _integers(transpose.iter("diatonic"))
    octave_change = _integers(transpose.iter("octave-change"))
    return PartTransposition(chromatic[0], diatonic[0] if diatonic else None, octave_change[0] if octave_change else 0)


def _has_phrase_mark(element) -> bool:
    """Breath marks, caesuras and fermatas written on a note or rest."""
    marks = (articulations.BreathMark, articulations.Caesura)
    return any(isinstance(mark, marks) for mark in getattr(element, "articulations", [])) or \
        any(isinstance(mark, expressions.Fermata) for mark in getattr(element, "expressions", []))


def _coinciding(part) -> tuple[Optional[int], Optional[int]]:
    """Most instruments and most lines struck at one moment of a part; None when they never coincide (lines: when they
    coincide only once). A chord and a voice written over another coincide alike."""
    moments: dict[tuple[int, int], list] = {}
    for index, measure in enumerate(part.iter("measure")):
        now = last = 0
        for element in measure:
            if element.tag == "backup":
                now -= int(float(element.findtext("duration") or 0))
            elif element.tag == "forward":
                now += int(float(element.findtext("duration") or 0))
            elif element.tag == "note":
                chord_note = element.find("chord") is not None
                if not chord_note:
                    last = now
                    now += int(float(element.findtext("duration") or 0))
                if element.find("rest") is None and element.find("grace") is None:
                    sound = element.find("unpitched")
                    sound = sound if sound is not None else element.find("pitch")
                    named = element.find("instrument")
                    moments.setdefault((index, last), []).append(
                        (named.get("id") if named is not None else None,
                         tuple(child.text for child in sound) if sound is not None else None))
    instruments = max((len({name for name, _ in hits if name}) for hits in moments.values()), default=0)
    line_counts = [count for count in (len({line for _, line in hits}) for hits in moments.values()) if count > 1]
    return instruments if instruments > 1 else None, max(line_counts) if len(line_counts) > 1 else None


def _articulations(element) -> tuple[str, ...]:
    """Technique marks (accent, staccato, tenuto…); breath marks and caesuras are phrase marks, not technique."""
    return tuple(item.name for item in getattr(element, "articulations", ())
                 if not isinstance(item, (articulations.BreathMark, articulations.Caesura)))


def _ornaments(element) -> tuple[str, ...]:
    return tuple(item.name for item in getattr(element, "expressions", ()) if isinstance(item, expressions.Ornament))


def read_part_metadata(content: bytes) -> dict[str, PartMetadata]:
    """Declared metadata of every <score-part>, keyed by part id, without interpreting it.

    Only the first <transpose> of each part is kept; later transposition changes are not modelled yet.
    """
    root = ElementTree.fromstring(content)
    metadata = {}
    for score_part in root.iter("score-part"):
        texts = lambda name: tuple(value for value in map(_text, score_part.iter(name)) if value)
        metadata[score_part.get("id")] = PartMetadata(
            part_id=score_part.get("id"),
            part_name=_text(score_part.find("part-name")),
            part_abbreviation=_text(score_part.find("part-abbreviation")),
            instrument_names=texts("instrument-name"),
            instrument_sounds=texts("instrument-sound"),
            midi_programs=_integers(score_part.iter("midi-program")),
            midi_channels=_integers(score_part.iter("midi-channel")),
            players=len(list(score_part.iter("player"))) or None,
        )
    for part in root.iter("part"):
        if part.get("id") in metadata:
            instruments, lines = _coinciding(part)
            metadata[part.get("id")] = replace(metadata[part.get("id")], simultaneous_instruments=instruments,
                                               simultaneous_lines=lines)
        sign = next((_text(found) for found in part.iter("sign")), None)
        if part.get("id") in metadata and sign:
            metadata[part.get("id")] = replace(metadata[part.get("id")], clef_sign=sign)
        transpose = next(part.iter("transpose"), None)
        if part.get("id") in metadata and transpose is not None:
            metadata[part.get("id")] = replace(metadata[part.get("id")], transposition=_transposition(transpose))
    return metadata


def read_movements(content: bytes) -> tuple[int, ...]:
    """The first measure of each movement (2026-12-29): MusicXML 4.0 counts the work on in number and writes the number
    printed in text, which starts from 1 again in each movement. Empty for a work of one movement."""
    root = ElementTree.fromstring(content)
    part = root.find("part")
    starts, before = [], None
    for measure in part.findall("measure") if part is not None else ():
        printed, number = measure.get("text"), measure.get("number")
        if not (printed and printed.isdigit() and number and number.isdigit()):
            return ()
        if before is None or int(printed) <= before:
            starts.append(int(number))
        before = int(printed)
    return tuple(starts) if len(starts) > 1 else ()


def read_structure(content: bytes) -> dict[str, list[dict]]:
    """The marks of the structure of each measure of each part, by part id and measure index: barline, repeats, ending,
    rehearsal mark, words, segno and coda (2026-11-18). music21 keeps some of them in its own objects; the MusicXML says
    them plainly."""
    root = ElementTree.fromstring(content)
    found = {}
    for part in root.iter("part"):
        measures = []
        for measure in part.iter("measure"):
            marks: dict = {}
            for barline in measure.iter("barline"):
                repeat = barline.find("repeat")
                if repeat is not None:
                    marks["repeat_start" if repeat.get("direction") == "forward" else "repeat_end"] = True
                ending = barline.find("ending")
                if ending is not None and ending.get("type") == "start" and ending.get("number"):
                    marks["ending"] = ending.get("number")
                style = _text(barline.find("bar-style"))
                if style and barline.get("location", "right") == "right":
                    marks["barline"] = style
            for kind in measure.iter("direction-type"):
                rehearsal = _text(kind.find("rehearsal"))
                if rehearsal and "rehearsal" not in marks:
                    marks["rehearsal"] = rehearsal
                marks["words"] = marks.get("words", ()) + tuple(text for text in map(_text, kind.findall("words")) if text)
                marks["segno"] = marks.get("segno", False) or kind.find("segno") is not None
                marks["coda"] = marks.get("coda", False) or kind.find("coda") is not None
            measures.append(marks)
        found[part.get("id")] = measures
    return found


def metadata_for_part(parsed_part, declared: dict[str, PartMetadata]) -> PartMetadata:
    """music21 keeps the MusicXML part id in `groups` ("P1"), or "P1-Staff2" for each staff of a
    multi-staff part; staves of one part share its metadata."""
    for candidate in (*getattr(parsed_part, "groups", ()), parsed_part.id):
        if not isinstance(candidate, str):
            continue
        staff = re.match(r"^(.*)-Staff(\d+)$", candidate)
        if staff and staff.group(1) in declared:
            return replace(declared[staff.group(1)], staff_number=int(staff.group(2)))
        if candidate in declared:
            return declared[candidate]
    return PartMetadata()


def _by_instrument(part: ScorePart, change) -> tuple[ScorePart, ...]:
    """A part that changes instrument, one part per instrument: the notes of the others become rests of their length. They
    keep the part id, so one player still plays them all."""
    if change is None:
        return (part,)
    instruments, by_note = change
    staff = part.metadata.staff_number

    def played(measure_index: int, item: ScoreNote) -> str:
        return by_note.get(note_key(staff, measure_index, item.offset_quarters or 0), instruments[0])

    def silenced(item: ScoreNote) -> ScoreNote:
        return replace(item, pitch=None, is_rest=True, chord_pitches=(), tie=None, articulations=(), ornaments=())

    return tuple(ScorePart(
        name=split_name(part.name, instrument),
        measures=tuple(replace(measure, notes=tuple(item if item.is_rest or played(index, item) == instrument else silenced(item)
                                                   for item in measure.notes if not (item.is_grace and played(index, item) != instrument)))
                       for index, measure in enumerate(part.measures)),
        metadata=replace(part.metadata, part_name=instrument, instrument_names=(instrument,)))
        for instrument in instruments)


def parse_musicxml(source: Union[str, Path]) -> Score:
    score_xml = extract_musicxml(Path(source).read_bytes())
    if score_xml is None:
        raise ValueError("The file is not a MusicXML score.")
    # Entity declarations enable expansion attacks; real MusicXML scores do not need them.
    if b"<!ENTITY" in score_xml:
        raise ValueError("MusicXML with entity declarations is not accepted.")
    declared_metadata = read_part_metadata(score_xml)
    changes = note_instruments(score_xml)
    structure = read_structure(score_xml)
    # music21 receives the extracted document, so the file extension does not matter.
    parsed_score = converter.parse(score_xml, format="musicxml")
    # bestTitle: <movement-title> is kept by music21 as movementName with an empty title (2026-10-14: those
    # scores were shown as «Untitled score»).
    title = parsed_score.metadata.bestTitle if parsed_score.metadata else ""
    composer = parsed_score.metadata.composer if parsed_score.metadata else None

    parts = []
    raw_part_names = [
        parsed_part.partName
        or (parsed_part.id if isinstance(parsed_part.id, str) else "Part {}".format(index))
        for index, parsed_part in enumerate(parsed_score.parts, start=1)
    ]
    duplicate_part_names = Counter(raw_part_names)
    repeated_part_indexes = Counter()
    tempo_marks = set()
    for part_index, parsed_part in enumerate(parsed_score.parts, start=1):
        part_name = parsed_part.partName
        if not part_name and isinstance(parsed_part.id, str):
            part_name = parsed_part.id
        if not part_name:
            part_name = "Part {}".format(part_index)
        if duplicate_part_names[part_name] > 1:
            repeated_part_indexes[part_name] += 1
            staff_match = re.search(r"-Staff(\d+)$", str(parsed_part.id))
            part_number = int(staff_match.group(1)) if staff_match else repeated_part_indexes[part_name]
            part_name = "{} {}".format(part_name, part_number)
        measures = []
        source_measures = parsed_part.getElementsByClass(stream.Measure)
        key_fifths, time_signature = None, None   # in force: a measure repeats them only when they change

        for measure_index, parsed_measure in enumerate(source_measures, start=1):
            # music21 numbers 0 a measure without a number; the first one numbered 0 is an upbeat (2026-11-22).
            measure_number = int(parsed_measure.number if parsed_measure.number or measure_index == 1 else measure_index)
            if parsed_measure.keySignature is not None:
                key_fifths = int(parsed_measure.keySignature.sharps)
            if parsed_measure.timeSignature is not None:
                time_signature = parsed_measure.timeSignature.ratioString
            notes = []
            for mark in parsed_measure.recurse().getElementsByClass(tempo.MetronomeMark):
                if mark.number is None:
                    continue
                beat_unit = float(mark.referent.quarterLength) if mark.referent else 1.0
                if mark.number <= 0 or beat_unit <= 0:
                    continue
                tempo_marks.add(
                    TempoMark(
                        measure_number=measure_number,
                        offset_quarters=float(mark.getOffsetInHierarchy(parsed_measure)),
                        beats_per_minute=float(mark.number),
                        beat_unit_quarters=beat_unit,
                    )
                )
            for element in parsed_measure.recurse().getElementsByClass(note.GeneralNote):
                if not isinstance(element, (note.Note, note.Rest, note.Unpitched, chord.ChordBase)):
                    continue
                # Lowest first; a percussion chord has no pitch, like a single unpitched hit.
                chord_pitches = tuple(item.nameWithOctave for item in sorted(element.pitches)) \
                    if isinstance(element, chord.Chord) else ()
                voice = element.activeSite if isinstance(element.activeSite, stream.Voice) else None
                notes.append(
                    ScoreNote(
                        pitch=chord_pitches[-1] if chord_pitches else
                        element.pitch.nameWithOctave if isinstance(element, note.Note) else None,
                        duration_quarters=float(element.duration.quarterLength),
                        is_rest=isinstance(element, note.Rest),
                        offset_quarters=float(element.getOffsetInHierarchy(parsed_measure)),
                        phrase_mark=_has_phrase_mark(element),
                        voice=str(voice.id) if voice is not None else None,
                        tie=element.tie.type if getattr(element, "tie", None) is not None else None,
                        is_grace=element.duration.isGrace,
                        chord_pitches=chord_pitches,
                        tuplet=bool(element.duration.tuplets),
                        articulations=_articulations(element),
                        ornaments=_ornaments(element),
                    )
                )
            marked = tuple(str(item.value) for item in parsed_measure.recurse().getElementsByClass(dynamics.Dynamic))
            measures.append(ScoreMeasure(number=measure_number, notes=tuple(notes),
                                         duration_quarters=float(parsed_measure.duration.quarterLength),
                                         key_fifths=key_fifths, time_signature=time_signature, dynamics=marked))

        metadata = metadata_for_part(parsed_part, declared_metadata)
        marks = structure.get(metadata.part_id, [])
        measures = [replace(measure, **marks[index]) if index < len(marks) else measure for index, measure in enumerate(measures)]
        part = ScorePart(name=part_name, measures=tuple(measures), metadata=metadata)
        parts.extend(_by_instrument(part, changes.get(part.metadata.part_id)))

    return Score(
        title=title or "Untitled score",
        parts=tuple(parts),
        tempo_marks=tuple(
            sorted(
                tempo_marks,
                key=lambda mark: (mark.measure_number, mark.offset_quarters, mark.beats_per_minute),
            )
        ),
        composer=composer,
        movements=read_movements(score_xml),
    )