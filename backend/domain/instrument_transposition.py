"""Written to sounding pitch of each catalog instrument (2026-10-29), as MusicXML's <transpose> says it: chromatic and
diatonic steps within the octave, plus whole octaves. Parts are printed in the key of their instrument, and a MusicXML
without <transpose> (the PDF reader's) would sound as written."""
from __future__ import annotations

# (chromatic, diatonic, octave-change); instruments written at sounding pitch are not listed.
_WRITTEN_TO_SOUNDING = {
    "piccolo": (0, 0, 1),
    # The D♭ piccolo of old American band editions (2026-11-23): a minor ninth above written.
    "piccolo.db": (1, 1, 1),
    "flute.alto": (-5, -3, 0),
    "english_horn": (-7, -4, 0),
    "contrabassoon": (0, 0, -1),
    "clarinet.eb": (3, 2, 0),
    "clarinet.bb": (-2, -1, 0),
    "clarinet.a": (-3, -2, 0),
    "clarinet.alto": (-9, -5, 0),
    "clarinet.bass": (-2, -1, -1),
    "clarinet.contra_alto": (-9, -5, -1),
    "clarinet.contrabass": (-2, -1, -2),
    "saxophone.soprano": (-2, -1, 0),
    "saxophone.alto": (-9, -5, 0),
    "saxophone.tenor": (-2, -1, -1),
    "saxophone.baritone": (-9, -5, -1),
    "saxophone.bass": (-2, -1, -2),
    "horn.f": (-7, -4, 0),
    "horn.eb": (-9, -5, 0),
    "alto_horn": (-9, -5, 0),
    "trumpet.bb": (-2, -1, 0),
    "trumpet.eb": (3, 2, 0),
    "cornet.bb": (-2, -1, 0),
    "cornet.eb": (3, 2, 0),
    "flugelhorn.bb": (-2, -1, 0),
    "double_bass": (0, 0, -1),
    "electric_bass": (0, 0, -1),
    "guitar.electric": (0, 0, -1),
    "guitar.acoustic": (0, 0, -1),
    "glockenspiel": (0, 0, 2),
    "crotales": (0, 0, 2),
    "celesta": (0, 0, 1),
    "xylophone": (0, 0, 1),
}
# In treble clef these are the B♭ parts of Spanish and brass bands, a ninth above sounding; in bass clef, as written.
_IN_B_FLAT_IN_TREBLE_CLEF = {"euphonium", "baritone_horn", "trombone.tenor"}


# In treble clef the basses of British and European editions (2026-11-21): in E♭ an octave and a major sixth below, in B♭
# two octaves and a major second (brass band guides: neopragma.github.io/dnmusic, brasscrest.com). In bass clef, as written.
_TUBA_IN_TREBLE_CLEF = {"eb": (-9, -5, -1), "bb": (-2, -1, -2)}


def written_to_sounding(canonical_id: str, clef_sign: str | None = None, key: str | None = None) -> tuple[int, int, int] | None:
    """The interval from written to sounding pitch, None when the instrument sounds as written. key: the one a tuba part
    in treble clef is written in («eb» or «bb»); without it, it is left as written."""
    if canonical_id in ("tuba", "sousaphone"):
        return _TUBA_IN_TREBLE_CLEF.get(key) if clef_sign == "G" else None
    if canonical_id in _IN_B_FLAT_IN_TREBLE_CLEF:
        return (-2, -1, -1) if clef_sign == "G" else None
    return _WRITTEN_TO_SOUNDING.get(canonical_id)


def instrument_shift(canonical_id: str, clef_sign: str | None = None) -> int:
    """Written to sounding pitch in semitones (a B-flat clarinet, -2; a bass clarinet, -14); 0 when it sounds as written."""
    interval = written_to_sounding(canonical_id, clef_sign)
    return interval[0] + 12 * interval[2] if interval else 0
