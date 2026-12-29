"""One work from the pages copista reads (decided 2026-10-27). copista writes one MusicXML per page, its
parts named Part 1..n and grouped under the page's braces, so a page may group its staves differently from the next
(flutes 1 and 2 as one part here, as two there) or leave a resting staff out. The pages of a score are therefore joined
staff by staff: music21 splits every part into its staves, as ScoreLint's reader does, and the staves of each page
are aligned with those of the fullest page by clef and key signature (transposing instruments differ in key). A
staff missing from a page rests there. The parts read from several PDFs (one per instrument) are put together, named
after their files. The staves of a score take the instrument names written beside them when there is one per staff
(2026-10-28); otherwise they are confirmed in «Mi banda»."""
from __future__ import annotations

from collections import Counter
import copy
from dataclasses import dataclass
from fractions import Fraction
import re
from xml.etree import ElementTree
from xml.sax.saxutils import escape

from music21 import chord, clef, converter, duration, instrument, key, layout, metadata, note, stream, meter, spanner
from music21.musicxml.m21ToXml import GeneralObjectExporter
from music21.musicxml.xmlObjects import MusicXMLExportException


def _true_measure_rests(xml: bytes) -> bytes:
    """A rest copista marked as a whole-measure one that shares its measure is an ordinary rest: music21 reads a marked rest
    a whole measure long (2026-11-17, «Pirates of the Caribbean»: 81 of 693, three beats and one in 4/4 became five)."""
    def honest(measure: re.Match) -> bytes:
        block = measure.group(0)
        if len(re.findall(rb"<note\b", block)) - len(re.findall(rb"<chord\s*/>", block)) <= 1:
            return block
        return re.sub(rb'(<rest\b[^>]*?)\s+measure="yes"', rb"\1", block)
    return re.sub(rb"<measure\b.*?</measure>", honest, xml, flags=re.S)


def _staves(xml: bytes) -> list[stream.Part]:
    return list(converter.parseData(_true_measure_rests(xml).decode("utf-8"), format="musicxml").parts)


def _signature(staff: stream.Part) -> tuple:
    found_clef = next(iter(staff.recurse().getElementsByClass(clef.Clef)), None)
    found_key = next(iter(staff.recurse().getElementsByClass(key.KeySignature)), None)
    return (found_clef.sign if found_clef else None, found_key.sharps if found_key else None)


def _align(reference: list[tuple], page: list[tuple]) -> list[int]:
    """The reference staff of each page staff, in order, the one that best matches clefs and keys (a page never has
    more staves than the reference)."""
    def similarity(left, right):
        return (2 if left[0] == right[0] else -1) + (2 if left[1] == right[1] else -1)

    rows, cols = len(page), len(reference)
    best = [[float("-inf")] * (cols + 1) for _ in range(rows + 1)]
    best[0] = [0.0] * (cols + 1)
    for i in range(1, rows + 1):
        for j in range(i, cols + 1):
            best[i][j] = max(best[i][j - 1], best[i - 1][j - 1] + similarity(page[i - 1], reference[j - 1]))
    mapping, j = [0] * rows, cols
    for i in range(rows, 0, -1):
        while best[i][j] == best[i][j - 1] and j > i:
            j -= 1
        mapping[i - 1] = j - 1
        j -= 1
    return mapping


def _measures(staff: stream.Part) -> list[stream.Measure]:
    return list(staff.getElementsByClass(stream.Measure))


def _rest(model: stream.Measure) -> stream.Measure:
    """A whole-measure rest as long as the model measure."""
    measure = stream.Measure()
    rest = note.Rest(quarterLength=model.barDuration.quarterLength)
    rest.fullMeasure = True
    measure.append(rest)
    return measure


def _part(name: str, measures: list[stream.Measure]) -> stream.Part:
    part = stream.Part()
    part.partName = name
    named = instrument.Instrument()
    named.partName = name
    part.insert(0, named)
    in_force = {}
    copies, slurs = {}, {}
    for number, measure in enumerate(measures, 1):
        source = measure
        measure = copy.deepcopy(source)
        for original, copied in zip(source.recurse().notes, measure.recurse().notes):
            copies[id(original)] = copied
            slurs.update((id(found), found) for found in original.getSpannerSites() if isinstance(found, spanner.Slur))
        for old in list(measure.recurse().getElementsByClass(instrument.Instrument)):
            old.activeSite.remove(old)
        _drop_repeated(measure, in_force)
        measure.number = number
        part.append(measure)
    # A slur hangs from its staff, not from a measure: the copied notes need one of their own (2026-11-05, every slur
    # copista wrote was lost here).
    for slur in slurs.values():
        ends = [copies.get(id(end)) for end in slur.getSpannedElements()]
        if all(ends):
            part.insert(0, spanner.Slur(ends))
    return part


# What a signature says, to tell when a measure only repeats the one in force.
_SIGNATURES = {meter.TimeSignature: lambda item: item.ratioString, key.KeySignature: lambda item: item.sharps,
               clef.Clef: lambda item: (item.sign, item.line, item.octaveChange)}


def _drop_repeated(measure: stream.Measure, in_force: dict) -> None:
    """copista writes the time signature again in most measures (2026-11-01, «Paco el barba»): each measure then
    showed its 2/4. A meter, key or clef equal to the one in force is left out."""
    for kind, said in _SIGNATURES.items():
        for element in list(measure.recurse().getElementsByClass(kind)):
            if in_force.get(kind) == said(element):
                element.activeSite.remove(element)
            else:
                in_force[kind] = said(element)


def _first_attributes(part: stream.Part, model: stream.Measure) -> None:
    """A part that starts resting takes the model's meter and key, so its rests have a length."""
    first = part.getElementsByClass(stream.Measure).first()
    if first is None or first.timeSignature is not None:
        return
    found_meter = next(iter(model.recurse().getElementsByClass(meter.TimeSignature)), None)
    found_key = next(iter(model.recurse().getElementsByClass(key.KeySignature)), None)
    for element in (found_key, found_meter):
        if element is not None:
            first.insert(0, copy.deepcopy(element))


# Shorter than a 128th: no band part carries it; copista sometimes reads an ornament so (2026-10-28) and music21 then
# refuses to write the whole work.
SHORTEST_QUARTERS = 1 / 32


UNWRITABLE_TYPES = {"256th", "512th", "1024th", "2048th"}


def _unwritable(element) -> bool:
    written = element.duration
    return (written.type in UNWRITABLE_TYPES or any(component.type in UNWRITABLE_TYPES for component in written.components)
            or any(tuplet.durationNormal is not None and tuplet.durationNormal.type in UNWRITABLE_TYPES
                   for tuplet in written.tuplets))


def _fix_unwritable(part: stream.Part) -> None:
    """A note written with a type no MusicXML carries takes the type of how long it lasts; one too short to play goes."""
    for element in list(part.recurse().notesAndRests):
        if element.duration.isGrace or not _unwritable(element):
            continue
        if element.duration.quarterLength < SHORTEST_QUARTERS:
            element.activeSite.remove(element)
        else:
            element.duration = duration.Duration(element.duration.quarterLength)


def _write(title: str, parts: list[stream.Part]) -> bytes:
    score = stream.Score()
    score.metadata = metadata.Metadata(title=title)
    for part in parts:
        score.insert(0, part)
    try:
        return _without_made_up_composer(GeneralObjectExporter(score).parse())
    except (MusicXMLExportException, KeyError):
        # music21 retouching the notation copista wrote may make up a 2048th (2026-10-28, «Paco el barba») or break
        # completing triplets with a KeyError (2026-11-20, «Arabian Dances»): the notation is written as read, with only
        # the impossible types fixed and the notes MusicXML cannot write in one (five quarters) split.
        for part in parts:
            _fix_unwritable(part)
            part.splitAtDurations(recurse=True)
        exporter = GeneralObjectExporter(score)
        exporter.makeNotation = False
        return _without_made_up_composer(exporter.parse())


def _without_made_up_composer(xml: bytes) -> bytes:
    """music21 names itself the composer of a work without one; the viewer showed «Music21» on the page."""
    return xml.replace(b'<creator type="composer">Music21</creator>', b"")


def _by_name(reference: list, page: list, same) -> list[int] | None:
    """The staff of the reference with the same name as each staff of the page, in order; None when one is missing."""
    mapping, at = [], 0
    for name in page:
        while at < len(reference) and not (name and reference[at] and same(name, reference[at])):
            at += 1
        if at == len(reference):
            return None
        mapping.append(at)
        at += 1
    return mapping


def join_pages(pages: list[bytes], title: str, names: list[str] | None = None, labels: list | None = None,
               same=None) -> bytes:
    """The pages of one PDF, staff by staff, aligned with the fullest page; names, one per staff, name them (the
    instruments written beside a score's staves). labels, the names beside each page's staves when its text gives
    them, place the staves of a page that shows fewer (2026-11-02, «Arabian Dances»: its percussion section is printed
    alone); otherwise clef and key do."""
    staves = [_staves(xml) for xml in pages]
    labels = labels if labels and len(labels) == len(pages) else [None] * len(pages)
    widest = max((len(page) for page in staves), default=0)
    fullest = next((index for index, page in enumerate(staves) if len(page) == widest and labels[index]),
                   next((index for index, page in enumerate(staves) if len(page) == widest), None))
    reference = [_signature(staff) for staff in staves[fullest]] if fullest is not None else []
    reference_names = labels[fullest] if fullest is not None else None
    joined: list[list[stream.Measure]] = [[] for _ in reference]
    for number, page in enumerate(staves):
        by_name = (_by_name(reference_names, labels[number], same) if same and reference_names and labels[number]
                   and len(page) < len(reference) else None)
        mapping = by_name or _align(reference, [_signature(staff) for staff in page])
        model = max((_measures(staff) for staff in page), key=len, default=[])
        for index in range(len(reference)):
            found = [_measures(page[at]) for at, target in enumerate(mapping) if target == index]
            joined[index].extend(found[0] if found else [_lost_rest(measure) for measure in model])
    if not (names and len(names) == len(joined)):
        # The names beside the reference page's staves, where it has them (a staff of a group has none).
        names = [(reference_names[number - 1] if reference_names and len(reference_names) == len(joined)
                  and reference_names[number - 1] else f"Parte {number}") for number in range(1, len(joined) + 1)]
    parts = [_part(name, measures) for name, measures in zip(names, joined)]
    # Where each page of the PDF starts (2026-11-22): the viewer turns its pages there, as the PDF does.
    starts, at = [], 0
    for page in staves[:-1]:
        at += max((len(_measures(staff)) for staff in page), default=0)
        starts.append(at)
    for part in parts:
        bars = list(part.getElementsByClass(stream.Measure))
        for start in starts:
            if start < len(bars):
                bars[start].insert(0, layout.PageLayout(isNew=True))
    first_page = max((_measures(staff) for staff in staves[0]), key=len, default=[]) if staves else []
    for part in parts:
        if first_page:
            _first_attributes(part, first_page[0])
    return _write(title, parts)


def shorten_upbeat(xml: bytes, printed: int | None) -> bytes:
    """The bar without number of a page (2026-11-25, «1812» bar 95): the upbeat of a new section, which copista completes to
    the meter in force. With one bar more than the numbers printed and one place where the key or the meter changes, that bar
    takes the length of what starts it in most parts, when nothing but silence follows, and joins the bar it starts (2026-11-26),
    which lasts that much more under a hidden meter: the bars keep the numbers of the PDF."""
    from collections import Counter
    from xml.etree import ElementTree
    root = ElementTree.fromstring(xml)
    parts = [part.findall("measure") for part in root.findall("part")]
    count = max((len(measures) for measures in parts), default=0)
    if printed is None or count != printed + 1 or any(len(measures) != count for measures in parts):
        return xml
    places = {index for measures in parts for index, measure in enumerate(measures)
              if index and (measure.find("attributes/key") is not None or measure.find("attributes/time") is not None)}
    if len(places) != 1 or (index := places.pop()) + 1 >= count:
        return xml
    firsts, divisions, sounds, meter = Counter(), {}, False, {}
    for at, measures in enumerate(parts):
        divisions[at], meter[at] = 1, None
        for measure in measures[:index + 1]:
            for attributes in measure.findall("attributes"):
                divisions[at] = int(attributes.findtext("divisions") or divisions[at])
                if attributes.find("time/beats") is not None:
                    meter[at] = (attributes.findtext("time/beats"), attributes.findtext("time/beat-type"))
        notes = [element for element in measures[index].findall("note") if element.find("chord") is None and element.find("grace") is None]
        if not notes or meter[at] is None or measures[index].find("backup") is not None:
            return xml
        firsts[Fraction(int(notes[0].findtext("duration") or 0), divisions[at])] += 1
        sounds = sounds or notes[0].find("rest") is None
    length, parts_with_it = firsts.most_common(1)[0]
    if not sounds or length <= 0 or parts_with_it * 2 <= len(parts) or length * 2 > Fraction(int(meter[0][0]) * 4, int(meter[0][1])):
        return xml
    for at, measures in enumerate(parts):
        position = Fraction(0)
        for element in measures[index].findall("note"):
            if element.find("grace") is not None:
                continue
            if element.find("rest") is None and position >= length and element.find("chord") is None:
                return xml   # it plays on: a whole bar
            if element.find("chord") is None:
                position += Fraction(int(element.findtext("duration") or 0), divisions[at])
    beats = length / 4
    for at, measures in enumerate(parts):
        position = Fraction(0)
        for element in measures[index].findall("note"):
            if element.find("grace") is not None:
                continue
            if element.find("chord") is None:
                if position >= length:
                    measures[index].remove(element)
                position += Fraction(int(element.findtext("duration") or 0), divisions[at])
    # The bar it starts takes it (2026-11-26), so that every bar after it has the number the PDF prints; not a bar that opens a
    # repeat, whose barline must come first.
    joined = all(measures[index + 1].find("barline[@location='left']") is None for measures in parts)
    for at, measures in enumerate(parts):
        upbeat, bar = measures[index], measures[index + 1]
        if not joined:
            _hidden_meter(upbeat, str(beats.numerator), str(beats.denominator))
            if bar.find("attributes/time") is None:
                _hidden_meter(bar, *meter[at])
            continue
        whole = beats + Fraction(int(meter[at][0]), int(meter[at][1]))
        after = measures[index + 2] if index + 2 < len(measures) else None
        if after is not None and after.find("attributes/time") is None:
            _hidden_meter(after, *meter[at])
        for item in bar.findall("print"):
            bar.remove(item)
            upbeat.insert(0, item)
        own = bar.find("attributes")
        if own is not None and list(bar).index(own) == 0 and own.find("divisions") is None:
            # A key or a clef of the bar goes with the upbeat's.
            target = upbeat.find("attributes")
            if target is None:
                target = ElementTree.Element("attributes")
                upbeat.insert(0, target)
            for child in list(own):
                target.append(child)
            bar.remove(own)
        for child in list(bar):
            upbeat.append(child)
        upbeat.set("number", bar.get("number", upbeat.get("number", "")))
        upbeat.attrib.pop("width", None)
        beat_type = max(whole.denominator, int(meter[at][1]))
        _hidden_meter(upbeat, str(whole * beat_type), str(beat_type))
        measures[index + 1] = upbeat
        part = next(item for item in root.findall("part") if bar in list(item))
        part.remove(bar)
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + ElementTree.tostring(root, encoding="utf-8")


# A page of a score: a staff alone says nothing of the measure's meter.
METER_STAVES = 3


def agree_meters(pages: list[bytes]) -> list[bytes]:
    """The pages of a score, each measure with one time signature in all its staves (2026-12-29, «Three Movements for an
    Imaginary City»: Dorico prints each time signature once, large, across the staves of a group, and copista read the
    7/8 of a measure on a few staves only and the 4/4 back on none). The length most staves that sound in a measure hold
    decides it: the time signature read on a staff with that length, else the one in force or the last one seen that
    lasts that much, else the plainest one that does (seven eighths, 7/8), this last only when METER_STAVES staves hold
    it. A measure that decides nothing keeps the meter in force. The meter goes on from page to page."""
    in_force, seen, fixed = None, [], []
    for xml in pages:
        xml, in_force = _agreed_page(xml, in_force, seen)
        fixed.append(xml)
    return fixed


def _agreed_page(xml: bytes, in_force: tuple[str, str] | None, seen: list) -> tuple[bytes, tuple[str, str] | None]:
    from collections import Counter
    from xml.etree import ElementTree
    root = ElementTree.fromstring(xml)
    parts = [part.findall("measure") for part in root.findall("part")]
    if len(parts) < METER_STAVES:
        return xml, in_force
    read = [_read_meters(measures) for measures in parts]
    changed = False
    for index in range(max(len(measures) for measures in parts)):
        meter = _measure_meter([read[at][index] for at in range(len(parts)) if index < len(read[at])], in_force, seen)
        if meter is None:
            continue
        for measures in parts:
            if index < len(measures):
                changed |= _set_meter(measures[index], meter if index == 0 or meter != in_force else None)
        if meter not in seen or seen[-1] != meter:
            seen.append(meter)
        in_force = meter
    if not changed:
        return xml, in_force
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + ElementTree.tostring(root, encoding="utf-8"), in_force


def _measure_meter(found: list, in_force: tuple[str, str] | None, seen: list) -> tuple[str, str] | None:
    """The time signature of one measure from (length, signature read) on each staff; None when nothing decides it and
    no meter is in force yet."""
    from collections import Counter
    sounding = [(length, signature) for length, signature in found if length]
    lengths = Counter(length for length, _ in sounding)
    if lengths:
        length, count = lengths.most_common(1)[0]
        if count * 2 > len(sounding):
            signatures = Counter(signature for found_length, signature in sounding
                                 if signature and _meter_length(signature) == length)
            if signatures:
                return signatures.most_common(1)[0][0]
            if in_force and _meter_length(in_force) == length:
                return in_force
            before = next((meter for meter in reversed(seen) if _meter_length(meter) == length), None)
            if count >= METER_STAVES:
                return before or _plainest_meter(length) or in_force
    return in_force


def _read_meters(measures: list) -> list[tuple[Fraction, tuple[str, str] | None]]:
    """(length in quarters, 0 for a measure of rests only, and the time signature copista wrote there or None) of each
    measure of a staff."""
    divisions, found = 1, []
    for measure in measures:
        signature = None
        for attributes in measure.findall("attributes"):
            if attributes.findtext("divisions"):
                divisions = int(float(attributes.findtext("divisions")))
            if attributes.find("time/beats") is not None:
                signature = (attributes.findtext("time/beats").strip(), (attributes.findtext("time/beat-type") or "4").strip())
        length, sounding = 0, False
        for element in measure:
            if element.tag == "backup":
                break
            if element.tag == "note" and element.find("chord") is None and element.find("grace") is None:
                length += int(float(element.findtext("duration") or 0))
                sounding |= element.find("rest") is None
        # A measure of rests only says nothing: copista gives a measure rest the length of the meter it believes. Nor does
        # a <forward>: copista fills with one a measure shorter than that meter (the 7/8 measure 4 of «Three Movements»).
        found.append((Fraction(length, divisions) if sounding else Fraction(0), signature))
    return found


def _meter_length(signature: tuple[str, str]) -> Fraction | None:
    """Quarters a time signature lasts; None for one that is no number («3+2» is five)."""
    try:
        return Fraction(sum(int(piece) for piece in re.findall(r"\d+", signature[0])) * 4, int(signature[1]))
    except (ValueError, ZeroDivisionError):
        return None


def _plainest_meter(length: Fraction) -> tuple[str, str] | None:
    """The time signature in quarters, eighths or sixteenths that lasts length: 4/4, 7/8; None for less than a quarter or
    a length none of them gives (eleven triplet eighths are a misread)."""
    if length < 1:
        return None
    for beat_type in (4, 8, 16):
        beats = length * beat_type / 4
        if beats.denominator == 1:
            return str(beats.numerator), str(beat_type)
    return None


def _set_meter(measure, meter: tuple[str, str] | None) -> bool:
    """Writes meter in the measure, or no time signature with None; whether that changed anything."""
    from xml.etree import ElementTree
    written = [(attributes, time) for attributes in measure.findall("attributes") for time in attributes.findall("time")]
    if meter is None and not written:
        return False
    if (meter is not None and len(written) == 1
            and (written[0][1].findtext("beats"), written[0][1].findtext("beat-type")) == meter):
        return False
    for attributes, time in written:
        attributes.remove(time)
    if meter is not None:
        attributes = measure.find("attributes")
        if attributes is None:
            attributes = ElementTree.Element("attributes")
            measure.insert(0, attributes)
        time = ElementTree.Element("time")
        ElementTree.SubElement(time, "beats").text = meter[0]
        ElementTree.SubElement(time, "beat-type").text = meter[1]
        before = [place for place, child in enumerate(attributes) if child.tag in ("divisions", "key")]
        attributes.insert(before[-1] + 1 if before else 0, time)
    return True


def _hidden_meter(measure, beats: str, beat_type: str) -> None:
    from xml.etree import ElementTree
    attributes = measure.find("attributes")
    if attributes is None:
        attributes = ElementTree.Element("attributes")
        measure.insert(0, attributes)
    for old in attributes.findall("time"):
        attributes.remove(old)
    time = ElementTree.Element("time", {"print-object": "no"})
    ElementTree.SubElement(time, "beats").text = beats
    ElementTree.SubElement(time, "beat-type").text = beat_type
    before = [place for place, child in enumerate(attributes) if child.tag in ("divisions", "key")]
    attributes.insert(before[-1] + 1 if before else 0, time)


def silent_page(xml: bytes, count: int, measures: int | None = None) -> bytes:
    """The page's measures as rests, on `count` staves; only its first `measures` when the page repeats them."""
    page = _staves(xml)
    model = max((_measures(staff) for staff in page), key=len, default=[])[:measures]
    return _write("", [_part(f"Parte {number}", [_lost_rest(measure) for measure in model]) for number in range(1, count + 1)])


def combine_parts(files: list[tuple[str, bytes]], title: str) -> bytes:
    """Parts read from several PDFs (one per instrument), named after their files: «Flauta 1.pdf» is «Flauta 1»; a
    file with several staves numbers them («Clarinetes 1», «Clarinetes 2»)."""
    parts = []
    for file_name, xml in files:
        # «Flauta 1.pdf» is «Flauta 1»; a name read from the page («Cl. 1») keeps its dots.
        stem = (file_name[:-4] if file_name.lower().endswith(".pdf") else file_name).strip() or "Parte"
        found = _staves(xml)
        for number, staff in enumerate(found, 1):
            parts.append(_part(stem if len(found) == 1 else f"{stem} {number}", _measures(staff)))
    return _write(title, parts)


def staff_of(xml: bytes, index: int) -> bytes:
    """One staff of a joined score as a work of its own, for a part copista could not read (2026-10-28)."""
    staff = _staves(xml)[index]
    return _write("", [_part(staff.partName or f"Parte {index + 1}", _measures(staff))])


# --- multi-measure rests ---------------------------------------------------------------------------------------------
# copista skips the multi-measure rests of the parts (2026-10-29, «Paco el barba»: the flute's opening rest of eight
# measures was lost, so every part started a different number of measures early). When the PDF also brings the score,
# whose staves keep every measure, each part is aligned measure by measure with the staff whose rhythm it shares, and
# the measures it lost become rests. Rhythm, not pitch: a part and its staff may be in different keys.

# Alignment scores: a measure where both rest or attack at the same points matches; a rest the part lost costs nothing;
# a measure with notes the part lacks costs, and a measure only the part has costs more (it is kept all the same).
LOST_REST, LOST_NOTES, ONLY_IN_PART = 0.0, -0.8, -1.5
# How alike a part and its staff must be to be aligned, on average over the measures they share (-1 to 1). 0.4 lets
# in the snare drum of «Paco el barba» (0.44, a noisy reading) and keeps out a part unlike every staff (0.33).
SAME_STAFF = 0.4


def _onsets(measure: stream.Measure) -> frozenset:
    """Where the measure attacks, in twelfths of a quarter; empty when it only rests."""
    return frozenset(round(float(element.getOffsetInHierarchy(measure)) * 12) for element in measure.recurse().notes
                     if isinstance(element, (note.Note, note.Unpitched, chord.ChordBase))
                     and not (element.tie and element.tie.type in ("continue", "stop")))


def _alike(left: frozenset, right: frozenset) -> float:
    if not left and not right:
        return 1.0
    if not left or not right:
        return -1.0
    return 4 * len(left & right) / (len(left) + len(right)) - 1


def _matched(part: list[frozenset], staff: list[frozenset]) -> tuple[float, list[tuple[int | None, int | None]]]:
    """The best alignment (Needleman-Wunsch) as (part measure, staff measure) pairs, and how alike the pairs are."""
    rows, cols = len(part), len(staff)
    lost = [LOST_REST if not measure else LOST_NOTES for measure in staff]
    best = [[0.0] * (cols + 1) for _ in range(rows + 1)]
    for j in range(1, cols + 1):
        best[0][j] = best[0][j - 1] + lost[j - 1]
    for i in range(1, rows + 1):
        best[i][0] = best[i - 1][0] + ONLY_IN_PART
        for j in range(1, cols + 1):
            best[i][j] = max(best[i - 1][j - 1] + _alike(part[i - 1], staff[j - 1]),
                             best[i][j - 1] + lost[j - 1], best[i - 1][j] + ONLY_IN_PART)
    pairs, i, j = [], rows, cols
    while i or j:
        if i and j and best[i][j] == best[i - 1][j - 1] + _alike(part[i - 1], staff[j - 1]):
            pairs.append((i - 1, j - 1))
            i, j = i - 1, j - 1
        elif j and best[i][j] == best[i][j - 1] + lost[j - 1]:
            pairs.append((None, j - 1))
            j -= 1
        else:
            pairs.append((i - 1, None))
            i -= 1
    pairs.reverse()
    shared = [_alike(part[a], staff[b]) for a, b in pairs if a is not None and b is not None]
    return (sum(shared) / len(shared) if shared else -1.0), pairs


def _lost_rest(model: stream.Measure) -> stream.Measure:
    """A rest for a measure the part lost, with the meter of the score when it changes there. Also the rests of a staff
    missing from a page or of a silenced page: without their meter music21 wrote them in 4/4 (2026-11-20, «Arabian
    Dances»: two measures of 4/2 became three)."""
    rest = _rest(model)
    if model.timeSignature is not None:
        rest.insert(0, copy.deepcopy(model.timeSignature))
    return rest


PITCHED_PERCUSSION = re.compile(r"timp|tymp|timbal|mallet|xyl|xil|glock|marimb|vibra|bell|campan", re.IGNORECASE)


def _unpitched(staff: stream.Part) -> bool:
    """A staff with a percussion clef anywhere: copista reads the first clef of a percussion staff as a bass clef."""
    return any(found.sign == "percussion" for found in staff.recurse().getElementsByClass(clef.Clef))


def _written_likeness(part: list[frozenset], staff: list[frozenset], pairs) -> float:
    shared = [_alike(part[a], staff[b]) for a, b in pairs if a is not None and b is not None and staff[b]]
    return sum(shared) / len(shared) if shared else -1.0


def _candidates(rhythm: list[frozenset], rhythms: list, indexes: list[int], silenced: bool) -> list[tuple[int, float, list]]:
    """(staff, likeness, pairs) of a part's rhythm with each staff it may be."""
    found = [(index, *_matched(rhythm, rhythms[index])) for index in indexes]
    if silenced:
        found = [(index, _written_likeness(rhythm, rhythms[index], pairs), pairs) for index, _, pairs in found]
    return found


def _staff_of_part(name: str, found: list, rhythms: list, unpitched_staves: list, staff_names: list, same,
                   silenced: bool = False):
    """The score staff of a part of one staff and how their measures pair (part measure, staff measure); (None, []) when the
    part is like no staff. silenced: an empty measure of the score may be a page copista misread, so it does not count
    against the likeness."""
    measures = _measures(found[0]) if len(found) == 1 else []
    rhythm = [_onsets(measure) for measure in measures]
    unpitched = len(found) == 1 and _unpitched(found[0])
    either = not unpitched and bool(PITCHED_PERCUSSION.search(name))
    allowed = [index for index, staff in enumerate(rhythms)
               if len(staff) >= len(rhythm) and (either or unpitched_staves[index] == unpitched)]
    # The staff of its own name wins over the clefs (2026-11-02: the cymbals of «Paco el barba» are written in treble
    # clef in their part and with a percussion clef in the score).
    named = [index for index, staff in enumerate(rhythms) if same and not GENERIC_STAFF.match(staff_names[index]) and len(staff) >= len(rhythm)
             and same(name, staff_names[index])]
    candidates = _candidates(rhythm, rhythms, named or allowed, silenced)
    index, alike, pairs = max(candidates, key=lambda item: item[1], default=(None, -1.0, []))
    # A staff of the part's own name is the part's even with an unlike rhythm: percussion read by copista differs
    # much from its staff, and a sparse part is alike any staff full of rests (2026-11-02, «Arabian Dances»).
    if not measures or index is None or (alike < SAME_STAFF and not named):
        return None, []
    return index, pairs


def fill_lost_rests(files: list[tuple[str, bytes]], score: bytes, same=None) -> list[tuple[str, bytes]]:
    """Each part (name, MusicXML of one staff) with the rests copista skipped put back, from the score's staves. A part
    with every measure, with several staves or unlike every staff is left as read. With same, a part is aligned with the
    staff of its own name when the score has one («Percussion 2» and «Perc. 2»), and by rhythm otherwise."""
    parsed = _staves(score)
    staves = [_measures(staff) for staff in parsed]
    rhythms = [[_onsets(measure) for measure in staff] for staff in staves]
    # A part with a percussion clef is aligned only with percussion staves, and a part named like pitched percussion
    # (timpani, mallets: written with clefs) with any; the others never with percussion staves (2026-11-02).
    unpitched_staves = [_unpitched(staff) for staff in parsed]
    staff_names = [staff.partName or "" for staff in parsed]
    fixed = []
    for position, (name, xml) in enumerate(files, 1):
        found = _staves(xml)
        measures = _measures(found[0]) if len(found) == 1 else []
        index, pairs = _staff_of_part(name, found, rhythms, unpitched_staves, staff_names, same)
        if index is None:
            fixed.append((None, name, xml))
            continue
        lost = sum(1 for a, _ in pairs if a is None)
        if lost == 0:
            fixed.append((index, name, xml))
            continue
        aligned = [measures[a] if a is not None else _lost_rest(staves[index][b]) for a, b in pairs]
        # The log of the public reader numbers the part: it never says which work was read (2026-11-01).
        print(f"Parte {position}: {lost} compases de silencio recuperados de la partitura general (pentagrama {index + 1}).",
              flush=True)
        part = _part(name, aligned)
        _first_attributes(part, measures[0])
        fixed.append((index, name, _write(name, [part])))
    # In the order of the score's staves (the PDF may bring the parts in any order), the parts of one staff by their
    # number (Trompeta 1, 2, 3); a part like no staff goes last.
    numbered = lambda name: [int(piece) if piece.isdigit() else piece for piece in re.split(r"(\d+)", name)]
    ordered = sorted(fixed, key=lambda item: (item[0] is None, item[0] or 0, numbered(item[1]) if item[0] is not None else []))
    return [(name, xml) for _, name, xml in ordered]


def measure_count(xml: bytes) -> int:
    """Measures of the longest staff of a part."""
    return max((len(_measures(staff)) for staff in _staves(xml)), default=0)


# --- tempo -------------------------------------------------------------------------------------------------------------
_BEAT_UNITS = {2.0: ("half", False), 3.0: ("half", True), 1.0: ("quarter", False), 1.5: ("quarter", True),
               0.5: ("eighth", False), 0.75: ("eighth", True)}


def add_tempo(xml: bytes, beats_per_minute: int, beat_quarters: float, measure: int = 0) -> bytes:
    """The work with a tempo written on its pages (copista reads none), in the first part: at its start, or at the start
    of the measure given (counted from 0, 2026-11-22)."""
    unit, dotted = _BEAT_UNITS[beat_quarters]
    direction = (f'<direction placement="above"><direction-type><metronome><beat-unit>{unit}</beat-unit>'
                 + ("<beat-unit-dot/>" if dotted else "")
                 + f'<per-minute>{beats_per_minute}</per-minute></metronome></direction-type>'
                 f'<sound tempo="{beats_per_minute * beat_quarters:g}"/></direction>').encode()
    part = xml.find(b"<part ")
    end = xml.find(b"</part>", part)
    at_measure = xml.find(b"<measure", part)
    for _ in range(measure):
        at_measure = xml.find(b"<measure", at_measure + 1)
    if part < 0 or at_measure < 0 or at_measure > end:
        return xml
    measure = at_measure
    opened = xml.find(b">", measure) + 1
    attributes = xml.find(b"</attributes>", opened)
    next_measure = xml.find(b"</measure>", opened)
    at = attributes + len(b"</attributes>") if 0 <= attributes < next_measure else opened
    return xml[:at] + direction + xml[at:]


# --- long rests ----------------------------------------------------------------------------------------------------------
def resting_measures(xml: bytes) -> list[bool]:
    """For each measure of the first part, whether it only rests."""
    part = ElementTree.fromstring(xml).find("part")
    return [bool(notes) and all(item.find("rest") is not None for item in notes)
            for notes in (measure.findall("note") for measure in (part.findall("measure") if part is not None else []))]


def _measure_lengths(measures) -> list[tuple[int, int]]:
    """(divisions, length in divisions) of each measure, by the divisions and time signature in force."""
    divisions, beats, beat_type, found = 1, 4, 4, []
    for measure in measures:
        for attributes in measure.findall("attributes"):
            divisions = int(attributes.findtext("divisions") or divisions)
            if attributes.find("time/beats") is not None:
                beats = sum(int(piece) for piece in re.findall(r"\d+", attributes.findtext("time/beats")))
                beat_type = int(attributes.findtext("time/beat-type") or beat_type)
        found.append((divisions, divisions * 4 * beats // beat_type))
    return found


def add_rests(xml: bytes, rests: list[tuple[int, int, bool]]) -> bytes:
    """The page of one part with each long rest as many measures as it lasts: (measure counted from 0, measures it
    lasts, whether that measure is the rest read as one or the one after a rest copista missed). The measures are
    numbered again from the first."""
    root = ElementTree.fromstring(xml)
    part = root.find("part")
    measures = part.findall("measure")
    lengths = _measure_lengths(measures)
    for index, count, read_as_one in sorted(rests, reverse=True):
        model = measures[index]
        made = []
        for _ in range(count - 1 if read_as_one else count):
            measure = ElementTree.Element("measure")
            rest = ElementTree.SubElement(measure, "note")
            ElementTree.SubElement(rest, "rest", measure="yes")
            ElementTree.SubElement(rest, "duration").text = str(lengths[index][1])
            made.append(measure)
        at = list(part).index(model) + (1 if read_as_one else 0)
        if not read_as_one and made:
            # The line starts with the rest now: its layout and signatures go with it.
            for child in [child for child in model if child.tag in ("print", "attributes")]:
                model.remove(child)
                made[0].append(child)
            made[0][:] = sorted(made[0], key=lambda child: child.tag == "note")
        part[at:at] = made
    first = int(measures[0].get("number") or 1) if (measures[0].get("number") or "1").isdigit() else 1
    for number, measure in enumerate(part.findall("measure"), first):
        measure.set("number", str(number))
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + ElementTree.tostring(root, encoding="utf-8")


# --- percussion of several instruments -----------------------------------------------------------------------------------
def add_instrumentation(xml: bytes, plan: dict[str, dict], same_part) -> bytes:
    """Each percussion part of the plan declares its instruments and players (2026-11-02): a <score-instrument> each and
    a <player> each (MusicXML 4.0), after the ones music21 wrote and before its MIDI elements."""
    def declared(match: re.Match) -> bytes:
        block = match.group(0).decode("utf-8")
        name = re.search(r"<part-name>([^<]*)</part-name>", block)
        key = next((key for key in plan if name and same_part(name.group(1), key)), None)
        if key is None:
            return match.group(0)
        part_id = re.search(r'id="([^"]+)"', block).group(1)
        written = set(re.findall(r"<instrument-name>([^<]*)</instrument-name>", block))
        added = "".join(f'<score-instrument id="{part_id}-X{number}"><instrument-name>{escape(instrument)}</instrument-name>'
                        "</score-instrument>"
                        for number, instrument in enumerate(plan[key]["instruments"], 1) if instrument not in written)
        added += "".join(f'<player id="{part_id}-M{number}"><player-name>{escape(key)} ({number})</player-name></player>'
                         for number in range(1, (plan[key]["players"] or 0) + 1))
        midi = re.search(r"<midi-(device|instrument)", block)
        at = midi.start() if midi else block.rindex("</score-part>")
        return (block[:at] + added + block[at:]).encode("utf-8")
    return re.sub(rb"<score-part\b.*?</score-part>", declared, xml, flags=re.S)


# --- the score checked with its parts ------------------------------------------------------------------------------------
# The score first (2026-11-17): with a score, the work is the score's, and its parts check it measure by measure, by rhythm.
# Where both attack alike, the reading is trusted. Where they differ one of them misread: the part, read alone on its page,
# is taken and the measure is said, so that the director can check it against the PDF. A page of the score copista misread
# was silenced, and its measures come from the parts the same way.
GENERIC_STAFF = re.compile(r"^(part|parte)?\s*\d*$", re.IGNORECASE)


@dataclass
class Checked:
    musicxml: bytes
    agreement: float | None                 # share of the measures with notes where score and part attack alike
    compared: int                           # measures with notes in the score or its part, of staves with one part
    dubious: list[tuple[int, int]]          # (staff from 0, measure number) taken from the part
    unmatched: int = 0                      # parts like no staff: their measures with notes count as disagreements


def _transposition(part: list[stream.Measure], staff: list[stream.Measure], pairs) -> int:
    """Semitones from the part to the score where they agree: a score in C and its parts in B♭ or F."""
    found = Counter()
    for a, b in pairs:
        if a is None or b is None or _onsets(part[a]) != _onsets(staff[b]):
            continue
        heard = [[item.pitch.midi for item in measure.recurse().notes if isinstance(item, note.Note)] for measure in (part[a], staff[b])]
        found.update(score - written for written, score in zip(*heard))
    return found.most_common(1)[0][0] if found else 0


def _take(target: stream.Measure, source: stream.Measure, semitones: int) -> None:
    """The notes of the part's measure in the score's measure, as the score writes them: its first voice only, since voices
    added to one measure alone break music21's writing."""
    for element in list(target.recurse().notesAndRests) + list(target.getElementsByClass(stream.Voice)):
        target.remove(element, recurse=True)
    taken = copy.deepcopy(source)
    if semitones:
        taken.transpose(semitones, inPlace=True)
    voices = list(taken.getElementsByClass(stream.Voice))
    for element in list(voices[0] if voices else taken):
        if isinstance(element, note.GeneralNote):
            target.insert(element.offset, element)


def _instrument(name: str) -> str:
    """A part's name without its numbers: «Trumpet 1» and «Trumpet 2», «F Horn 1, 2» and «F Horn 3, 4» are one instrument."""
    return " ".join(re.sub(r"[\d\W_]+", " ", name.casefold()).split())


def _check_shared(index: int, matched: list, staff: list[stream.Measure], rhythm: list[frozenset]):
    """A staff that several parts share (trumpets 1 and 2) attacks where any of them does. Where it does not, which part
    misread cannot be told: the score's measure stays and is said; a silent one (a misread page) gets the first part that
    plays there (voices added to one measure alone break music21's writing)."""
    by_measure: dict[int, list] = {}
    for _, measures, pairs in matched:
        semitones = _transposition(measures, staff, pairs)
        for a, b in pairs:
            if a is not None and b is not None:
                by_measure.setdefault(b, []).append((measures[a], semitones))
    agreed = compared = 0
    dubious = []
    for b, written in enumerate(rhythm):
        sources = by_measure.get(b, [])
        together = frozenset().union(*(_onsets(source) for source, _ in sources))
        if not written and not together:
            continue
        compared += 1
        if written == together:
            agreed += 1
            continue
        dubious.append((index, b + 1))
        playing = [(source, semitones) for source, semitones in sources if _onsets(source)]
        if not written and playing:
            _take(staff[b], *playing[0])
    return agreed, compared, dubious


# How alike a part left over must be to join a staff another part took: «Baritone T.C.» on the staff of «Baritone B.C.».
SHARED_STAFF = 0.7
CLEF_UNLIKE = 0.15


def _parts_in_order(files: list[tuple[str, bytes]], rhythms: list, unpitched_staves: list, staff_names: list, same):
    """(name, measures, staff or None, pairs) of each part, paired all together (2026-11-17): each part chosing alone, the
    string bass took the bassoon's staff and six low brass parts one staff. A staff takes several parts only of one
    instrument (trumpets 2 and 3)."""
    options = []
    for name, xml in files:
        found = _staves(xml)
        measures = _measures(found[0]) if len(found) == 1 else []
        choices = {}
        if measures:
            rhythm = [_onsets(measure) for measure in measures]
            unpitched = _unpitched(found[0])
            either = not unpitched and bool(PITCHED_PERCUSSION.search(name))
            named = {index for index in range(len(rhythms)) if same and not GENERIC_STAFF.match(staff_names[index]) and same(name, staff_names[index])}
            for index, alike, pairs in _candidates(rhythm, rhythms, sorted(named) or range(len(rhythms)), silenced=True):
                # A clef unlike the staff's only weighs: in a score of many pages one misread percussion clef made the
                # trombones' staff a percussion one (2026-11-17).
                if not either and unpitched_staves[index] != unpitched:
                    alike -= CLEF_UNLIKE
                if alike >= SAME_STAFF or index in named:
                    choices[index] = (alike + (1.0 if index in named else 0.0), pairs)
        options.append((name, measures, choices))
    # The most alike pairs first: a free staff, or one a part of the same instrument or rhythm took (trumpets 2 and 3, the
    # baritone in both clefs). An edition may bring the horns before the trumpets and print them after.
    chosen: list[int | None] = [None] * len(options)
    taken: dict[int, int] = {}
    # Ties go in order: the first part to the first staff.
    for score, at, index in sorted(((score, at, index) for at, (_, _, choices) in enumerate(options)
                                    for index, (score, _) in choices.items()), key=lambda item: (-item[0], item[1], item[2])):
        if chosen[at] is not None:
            continue
        if index not in taken:
            chosen[at], taken[index] = index, at
            continue
        # A free staff almost as alike is the part's own: two staves of one rhythm, two parts.
        free = max((other for staff, (other, _) in options[at][2].items() if staff not in taken), default=-2.0)
        if free < score - 0.1 and (score >= SHARED_STAFF or _instrument(options[taken[index]][0]) == _instrument(options[at][0])):
            chosen[at] = index
    return [(name, measures, index, choices[index][1] if index is not None else [])
            for (name, measures, choices), index in zip(options, chosen)]


def check_with_parts(score: bytes, files: list[tuple[str, bytes]], title: str, same=None) -> Checked:
    """The score with what its parts read. Each staff of a pitched instrument with its own part plays that part, aligned
    with the score's measures (2026-12-02, «Poble de foc»: its 27 staves a page were read far worse than the parts, with an
    accidental wrong in a tenth to a third of the measures alike in rhythm); a staff several parts share (Flute 1-2) is
    split into them. The score stays where no part plays and it does, said as a doubt, and in the percussion and a score
    in C, which keep the score with the measures where the parts differ."""
    parsed = _staves(score)
    staves = [_measures(staff) for staff in parsed]
    rhythms = [[_onsets(measure) for measure in staff] for staff in staves]
    unpitched_staves = [_unpitched(staff) for staff in parsed]
    staff_names = [staff.partName or "" for staff in parsed]
    by_staff: dict[int, list] = {}
    agreed = compared = unmatched = 0
    for name, measures, index, pairs in _parts_in_order(files, rhythms, unpitched_staves, staff_names, same):
        if index is not None:
            by_staff.setdefault(index, []).append((name, measures, pairs))
        elif measures:
            # A part like no staff: the score misread it, or left it out.
            unmatched += 1
            compared += sum(1 for measure in measures if _onsets(measure))
    # How alike score and parts attack, for the log.
    for index, matched in by_staff.items():
        if len(matched) > 1:
            found = _shared_agreement(matched, rhythms[index])
        else:
            found = _agreement(matched[0][1], matched[0][2], rhythms[index])
        agreed, compared = agreed + found[0], compared + found[1]
    shifts = [_transposition(matched[0][1], staves[index], matched[0][2]) % 12
              for index, matched in by_staff.items() if len(matched) == 1 and not unpitched_staves[index]]
    in_c = sum(1 for shift in shifts if shift) * 2 > len(shifts)
    written, dubious = [], []
    for index, staff in enumerate(parsed):
        matched = by_staff.get(index, [])
        if matched and GENERIC_STAFF.match(staff_names[index]):
            staff.partName = ", ".join(name for name, _, _ in matched)
        if not matched or unpitched_staves[index] or in_c:
            dubious += [(len(written), number) for number in _checked_in_score(matched, staves[index], rhythms[index])]
            written.append(staff)
            continue
        numbered = lambda item: [int(piece) if piece.isdigit() else piece for piece in re.split(r"(\d+)", item[0])]
        shared = len(matched) > 1
        played = set()
        for name, measures, pairs in matched:
            played.update(b for a, b in pairs if a is not None and b is not None and _onsets(measures[a]))
        for order, (name, measures, pairs) in enumerate(sorted(matched, key=numbered) if shared else matched):
            by_measure = {b: a for a, b in pairs if b is not None}
            aligned, said = [], []
            for b, model in enumerate(staves[index]):
                a = by_measure.get(b)
                plays = a is not None and bool(_onsets(measures[a]))
                if plays or not rhythms[index][b] or (shared and (b in played or order)):
                    aligned.append(measures[a] if a is not None else _lost_rest(model))
                else:
                    # Only the score plays here: its notes stay, for the director to check.
                    aligned.append(model)
                    said.append(b + 1)
            part = _part(name if shared else staff.partName or name, aligned)
            _first_attributes(part, staves[index][0])
            dubious += [(len(written), number) for number in said]
            written.append(part)
    return Checked(_write(title, written), agreed / compared if compared else None, compared, dubious, unmatched)


def _agreement(measures: list[stream.Measure], pairs, rhythm: list[frozenset]) -> tuple[int, int]:
    """(measures alike, measures compared) of a staff and its one part, by where they attack."""
    agreed = compared = 0
    for a, b in pairs:
        if b is None:
            continue
        part_rhythm = _onsets(measures[a]) if a is not None else frozenset()
        if rhythm[b] or part_rhythm:
            compared += 1
            agreed += rhythm[b] == part_rhythm
    return agreed, compared


def _shared_agreement(matched: list, rhythm: list[frozenset]) -> tuple[int, int]:
    """(measures alike, measures compared) of a staff several parts share: it attacks where any of them does."""
    together: dict[int, frozenset] = {}
    for _, measures, pairs in matched:
        for a, b in pairs:
            if a is not None and b is not None:
                together[b] = together.get(b, frozenset()) | _onsets(measures[a])
    found = [(written, together.get(b, frozenset())) for b, written in enumerate(rhythm)]
    compared = [written == parts for written, parts in found if written or parts]
    return sum(compared), len(compared)


def _checked_in_score(matched: list, staff: list[stream.Measure], rhythm: list[frozenset]) -> list[int]:
    """The score's staff kept, with the measures where its one part attacks otherwise taken from it; a shared staff gets
    only the measures it leaves silent. The measure numbers said."""
    if not matched:
        return []
    if len(matched) > 1:
        return [number for _, number in _check_shared(0, matched, staff, rhythm)[2]]
    _, measures, pairs = matched[0]
    semitones = _transposition(measures, staff, pairs)
    said = []
    for a, b in pairs:
        if b is None:
            continue
        part_rhythm = _onsets(measures[a]) if a is not None else frozenset()
        if (rhythm[b] or part_rhythm) and rhythm[b] != part_rhythm:
            said.append(b + 1)
            if a is not None:
                _take(staff[b], measures[a], semitones)
    return said
