from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class ScoreNote:
	pitch: Optional[str]
	duration_quarters: float
	is_rest: bool = False
	# Position inside the measure, in quarter notes (None when unknown, e.g. hand-built scores).
	offset_quarters: Optional[float] = None
	# Written breath mark, caesura or fermata: a hint of a phrase ending.
	phrase_mark: bool = False
	# MusicXML voice inside the staff (None for a single voice or hand-built scores).
	voice: Optional[str] = None
	# "start", "continue" or "stop": a continued or stopped tie is not a new attack.
	tie: Optional[str] = None
	# Grace notes take no time but are attacked (decided 2026-10-05).
	is_grace: bool = False
	# Every written pitch of a chord, lowest first; `pitch` is then its top note.
	chord_pitches: tuple[str, ...] = ()
	# What the publishers' grading guides look at (difficulty-v3, 2026-10-25): a note inside a tuplet
	# (triplets and other irregular groups), its articulations (music21 names: accent, staccato, tenuto…)
	# and ornaments (trill, mordent, turn…).
	tuplet: bool = False
	articulations: tuple[str, ...] = ()
	ornaments: tuple[str, ...] = ()


@dataclass(frozen=True)
class ScoreMeasure:
	number: int
	notes: tuple[ScoreNote, ...]
	duration_quarters: Optional[float] = None
	# In force at this measure, written as the part reads it (difficulty-v3): sharps (+) or flats (-) of the
	# key signature, the time signature ("6/8") and the dynamics marked in it ("mf", "sfz"…).
	key_fifths: Optional[int] = None
	time_signature: Optional[str] = None
	dynamics: tuple[str, ...] = ()
	# The marks of the structure (2026-11-18), for the musical analysis: the style of the barline that ends the measure
	# ("light-light" a double bar, "light-heavy" a final one), repeats, the ending it belongs to ("1", "2"), the
	# rehearsal mark and the words written in it («Trio», «D.C. al Fine», «Allegro»), segno and coda.
	barline: Optional[str] = None
	repeat_start: bool = False
	repeat_end: bool = False
	ending: Optional[str] = None
	rehearsal: Optional[str] = None
	words: tuple[str, ...] = ()
	segno: bool = False
	coda: bool = False


@dataclass(frozen=True)
class PartTransposition:
	"""MusicXML <transpose>: interval from written to sounding pitch."""
	chromatic: int
	diatonic: Optional[int] = None
	octave_change: int = 0


@dataclass(frozen=True)
class PartMetadata:
	"""What the MusicXML declares about a part, kept verbatim for later resolution."""
	part_id: Optional[str] = None
	part_name: Optional[str] = None
	part_abbreviation: Optional[str] = None
	instrument_names: tuple[str, ...] = ()
	instrument_sounds: tuple[str, ...] = ()
	midi_programs: tuple[int, ...] = ()
	midi_channels: tuple[int, ...] = ()
	transposition: Optional[PartTransposition] = None
	staff_number: Optional[int] = None
	# Catalog identity confirmed by the user (step 09); not read from the MusicXML.
	confirmed_id: Optional[str] = None
	# Players of the part, one <player> each (MusicXML 4.0): a percussion part may need two (2026-11-02).
	players: Optional[int] = None
	# The sign of its first clef («G», «F», «C», «percussion»): it tells a brass baritone from a saxophone (2026-11-21).
	clef_sign: Optional[str] = None
	# What coincides on the staff (2026-11-05): most instruments at once when its notes say which they are, most lines at
	# once when that happens more than once (a reading from a PDF only has lines; once may be a misreading).
	simultaneous_instruments: Optional[int] = None
	simultaneous_lines: Optional[int] = None


@dataclass(frozen=True)
class ScorePart:
	name: str
	measures: tuple[ScoreMeasure, ...]
	metadata: PartMetadata = PartMetadata()


@dataclass(frozen=True)
class TempoMark:
	measure_number: int
	offset_quarters: float
	beats_per_minute: float
	beat_unit_quarters: float


@dataclass(frozen=True)
class Score:
	title: str
	parts: tuple[ScorePart, ...]
	tempo_marks: tuple[TempoMark, ...] = ()
	composer: Optional[str] = None
	# The first measure of each movement, counting the work on (2026-12-29): empty for a work of one movement. The
	# measures keep the count; the number shown is the one printed in its movement.
	movements: tuple[int, ...] = ()


@dataclass(frozen=True)
class Finding:
	code: str
	severity: str
	instrument: str
	measure_range: str
	description: str
	evidence: dict

