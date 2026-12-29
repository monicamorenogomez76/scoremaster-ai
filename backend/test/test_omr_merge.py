"""PDF scores (decided 2026-10-27): the reader in GitHub Actions (omr/) writes one MusicXML per
page; omr/merge.py joins the pages of a score staff by staff, and the parts read from several PDFs into one work."""
from xml.etree import ElementTree as ET

import pytest

from backend.parsers.musicxml_parser import parse_musicxml
from omr.merge import combine_parts, join_pages, staff_of


def page(parts: int, measures: int, first_pitch: str = "C") -> bytes:
    """A page as copista writes it: parts Part 1..n, measures numbered from 1, divisions in the first measure."""
    part_list = "".join(f'<score-part id="P{n}"><part-name>Part {n}</part-name></score-part>' for n in range(1, parts + 1))
    body = ""
    for n in range(1, parts + 1):
        bars = ""
        for number in range(1, measures + 1):
            attributes = ("<attributes><divisions>2</divisions><key><fifths>0</fifths></key><time><beats>2</beats>"
                          "<beat-type>4</beat-type></time><clef><sign>G</sign><line>2</line></clef></attributes>"
                          if number == 1 else "")
            bars += (f'<measure number="{number}">{attributes}<note><pitch><step>{first_pitch}</step><octave>5</octave>'
                     "</pitch><duration>4</duration><type>half</type></note></measure>")
        body += f'<part id="P{n}">{bars}</part>'
    return (f'<?xml version="1.0" encoding="UTF-8"?><score-partwise version="4.0"><part-list>{part_list}</part-list>'
            f"{body}</score-partwise>").encode()


def parts_of(xml: bytes):
    root = ET.fromstring(xml)
    names = [item.findtext("part-name") for item in root.find("part-list").findall("score-part")]
    return root, names, [part.findall("measure") for part in root.findall("part")]


def test_the_pages_of_a_score_are_joined_part_by_part():
    root, names, measures = parts_of(join_pages([page(2, 2, "C"), page(2, 3, "D")], title="Oregon Trail II"))
    assert names == ["Parte 1", "Parte 2"], "without OCR the director confirms the instruments later"
    assert [len(bars) for bars in measures] == [5, 5]
    assert [bar.get("number") for bar in measures[0]] == ["1", "2", "3", "4", "5"]
    assert measures[1][2].find("note/pitch/step").text == "D", "the second page follows the first"
    assert root.findtext("work/work-title") == "Oregon Trail II"


def test_a_part_missing_from_a_page_rests_there_so_the_parts_stay_aligned():
    """A page may show fewer staves (the first page of a score, a section that rests): the part rests for as long."""
    _, names, measures = parts_of(join_pages([page(3, 2), page(2, 2)], title="Obra"))
    assert names == ["Parte 1", "Parte 2", "Parte 3"]
    assert [len(bars) for bars in measures] == [4, 4, 4]
    rest = measures[2][2]
    assert rest.find("note/rest") is not None and rest.find("note/rest").get("measure") == "yes"
    assert rest.findtext("note/type") in (None, "half"), "a whole 2/4 measure"


def test_the_parts_read_from_several_pdfs_are_one_work_named_after_their_files():
    flute, trombone = join_pages([page(1, 2)], title="x"), join_pages([page(1, 3, "E")], title="x")
    _, names, measures = parts_of(combine_parts([("Flauta 1.pdf", flute), ("Trombón 1.pdf", trombone)], title="Obra"))
    assert names == ["Flauta 1", "Trombón 1"]
    assert [len(bars) for bars in measures] == [2, 3]


def test_a_pdf_with_several_parts_numbers_them_after_its_file():
    _, names, _ = parts_of(combine_parts([("Clarinetes.pdf", join_pages([page(2, 1)], title="x"))], title="Obra"))
    assert names == ["Clarinetes 1", "Clarinetes 2"]


def test_staves_grouped_differently_on_each_page_are_aligned_by_clef_and_key():
    """copista groups the staves under a page's braces, and a resting staff may be left out: here the second page
    lacks the middle staff (bass clef), and its last staff (C clef, two sharps) still joins the last part."""
    def staff(number, sign, line, fifths, step):
        return (f'<part id="P{number}"><measure number="1"><attributes><divisions>1</divisions><key><fifths>{fifths}'
                f'</fifths></key><time><beats>2</beats><beat-type>4</beat-type></time><clef><sign>{sign}</sign><line>{line}'
                f'</line></clef></attributes><note><pitch><step>{step}</step><octave>4</octave></pitch><duration>2</duration>'
                '<type>half</type></note></measure></part>')

    def score(*staves):
        names = "".join(f'<score-part id="P{n}"><part-name>Part {n}</part-name></score-part>' for n in range(1, len(staves) + 1))
        return f'<score-partwise version="4.0"><part-list>{names}</part-list>{"".join(staves)}</score-partwise>'.encode()

    first = score(staff(1, "G", 2, 0, "C"), staff(2, "F", 4, -1, "D"), staff(3, "C", 3, 2, "E"))
    second = score(staff(1, "G", 2, 0, "F"), staff(2, "C", 3, 2, "G"))
    _, _, measures = parts_of(join_pages([first, second], title="Obra"))
    assert [bar.findtext("note/pitch/step") for bar in measures[2]] == ["E", "G"], "the C-clef staff stays together"
    assert measures[1][1].find("note/rest") is not None, "the bass staff rests on the second page"


def test_scorelint_reads_the_joined_work(tmp_path):
    path = tmp_path / "obra.musicxml"
    path.write_bytes(join_pages([page(2, 2), page(2, 2)], title="Obra leída"))
    score = parse_musicxml(path)
    assert score.title == "Obra leída"
    assert [len(part.measures) for part in score.parts] == [4, 4]


def test_a_note_too_short_to_write_does_not_spoil_the_work():
    """2026-10-28 («Paco el barba»): copista read an ornament as a 2048th note and music21 refused to write the whole
    work. Notes no music could carry (shorter than a 128th) are dropped; the rest of the measure stays."""
    tiny = page(1, 1).replace(b"<duration>4</duration><type>half</type>",
                              b"<duration>4</duration><type>half</type></note><note><pitch><step>D</step><octave>5</octave>"
                              b"</pitch><duration>1</duration><type>2048th</type><time-modification><actual-notes>3</actual-notes>"
                              b"<normal-notes>2</normal-notes><normal-type>2048th</normal-type></time-modification>")
    root, _, measures = parts_of(join_pages([tiny], title="Obra"))
    assert measures[0][0].findtext("note/pitch/step") == "C"
    assert all(note.findtext("type") != "2048th" for note in measures[0][0].findall("note"))


def work(*staves: list[str]) -> bytes:
    """A work in 2/4: each staff a list of measures, «r» a whole-measure rest, «h» a half note, «q» two quarters."""
    part_list = "".join(f'<score-part id="P{n}"><part-name>Part {n}</part-name></score-part>' for n in range(1, len(staves) + 1))
    notes = {"r": '<note><rest measure="yes"/><duration>4</duration></note>',
             "h": "<note><pitch><step>C</step><octave>5</octave></pitch><duration>4</duration><type>half</type></note>",
             "q": "<note><pitch><step>D</step><octave>5</octave></pitch><duration>2</duration><type>quarter</type></note>" * 2,
             "e": "<note><pitch><step>E</step><octave>5</octave></pitch><duration>1</duration><type>eighth</type></note>" * 4}
    body = ""
    for n, measures in enumerate(staves, 1):
        bars = ""
        for number, content in enumerate(measures, 1):
            attributes = ("<attributes><divisions>2</divisions><key><fifths>0</fifths></key><time><beats>2</beats>"
                          "<beat-type>4</beat-type></time><clef><sign>G</sign><line>2</line></clef></attributes>"
                          if number == 1 else "")
            bars += f'<measure number="{number}">{attributes}{notes[content]}</measure>'
        body += f'<part id="P{n}">{bars}</part>'
    return (f'<?xml version="1.0" encoding="UTF-8"?><score-partwise version="4.0"><part-list>{part_list}</part-list>'
            f"{body}</score-partwise>").encode()


def contents(xml: bytes) -> list[str]:
    _, _, [measures] = parts_of(xml)
    kinds = []
    for bar in measures:
        found = bar.findall("note")
        kinds.append("r" if all(item.find("rest") is not None for item in found)
                     else {1: "h", 2: "q", 4: "e"}.get(len(found), "?"))
    return kinds


# The score of «Paco el barba» (2026-10-29): copista skips the multi-measure rests of the parts, so each part started a
# different number of measures early. Each part is aligned measure by measure with its score staff.
SCORE = work(list("rrrrqhqhe"), list("hhhhqqqqh"))


def test_a_part_gets_back_the_rests_copista_skipped():
    from omr.merge import fill_lost_rests
    [(name, fixed)] = fill_lost_rests([("Flauta", work(list("rqhqhe")))], SCORE)
    assert name == "Flauta"
    assert contents(fixed) == list("rrrrqhqhe"), "the opening rest of four measures, read as one"


def test_a_rest_lost_in_the_middle_is_put_back_where_it_was():
    from omr.merge import fill_lost_rests
    score = work(list("qhrrrqhe"))
    [(_, fixed)] = fill_lost_rests([("Oboe", work(list("qhrqhe")))], score)
    assert contents(fixed) == list("qhrrrqhe")


def test_a_complete_part_or_one_unlike_every_staff_is_left_as_read():
    from omr.merge import fill_lost_rests
    complete = work(list("hhhhqqqqh"))
    unlike = work(list("eeeeeee"))
    assert fill_lost_rests([("Tuba", complete), ("Otra", unlike)], SCORE) == [("Tuba", complete), ("Otra", unlike)]


def test_a_measure_only_the_part_has_is_kept():
    """Nothing the part read is thrown away: only rests are added."""
    from omr.merge import fill_lost_rests
    [(_, fixed)] = fill_lost_rests([("Flauta", work(list("rqhqhee")))], SCORE)
    assert contents(fixed).count("e") == 2 and contents(fixed)[:4] == list("rrrr")


def test_a_meter_key_or_clef_repeated_in_every_measure_is_written_once():
    """copista writes the time signature again in most measures (2026-11-01, «Paco el barba»): every measure then
    showed its 2/4 and the score viewer could not fit four measures in a line."""
    from omr.merge import combine_parts
    repeated = work(list("hqhq")).replace(b"<note>", b"<attributes><time><beats>2</beats><beat-type>4</beat-type></time>"
                                          b"<clef><sign>G</sign><line>2</line></clef></attributes><note>")
    _, _, [measures] = parts_of(combine_parts([("Flauta", repeated)], "Obra"))
    assert [len(bar.findall("attributes/time")) for bar in measures] == [1, 0, 0, 0]
    assert [len(bar.findall("attributes/clef")) for bar in measures] == [1, 0, 0, 0]


def test_the_work_names_no_composer_it_does_not_know():
    from omr.merge import combine_parts
    assert b"Music21" not in combine_parts([("Flauta", work(list("hq")))], "Obra")


def test_the_parts_aligned_with_the_score_follow_its_order():
    """The parts come in the order of the PDF (2026-11-01: «Paco el barba» put the tuba on top); the score's staves
    give the order of the band."""
    from omr.merge import fill_lost_rests
    files = [("Tuba", work(list("hhhhqqqqh"))), ("Flauta", work(list("rqhqhe")))]
    assert [name for name, _ in fill_lost_rests(files, SCORE)] == ["Flauta", "Tuba"]
    assert [name for name, _ in fill_lost_rests([("Otra", work(list("eeeeeee"))), *files], SCORE)] == \
        ["Flauta", "Tuba", "Otra"], "a part like no staff goes after the others"
    trumpets = [(f"Trompeta {n}", work(list("hhhhqqqqh"))) for n in (3, 2, 1)]
    assert [name for name, _ in fill_lost_rests(trumpets, SCORE)] == ["Trompeta 1", "Trompeta 2", "Trompeta 3"]


def staves_with_clefs(*staves: tuple[list[str], list[str]]) -> bytes:
    """A work whose staves have a clef per measure: «G», «F» or «percussion»."""
    xml = work(*[measures for _, measures in staves]).decode()
    for number, (clefs, _) in enumerate(staves, 1):
        part = xml[xml.index(f'<part id="P{number}">'):]
        part = part[:part.index("</part>")]
        changed = part.replace("<clef><sign>G</sign><line>2</line></clef>", "", 1)
        for index, sign in enumerate(clefs):
            line = {"G": 2, "F": 4}.get(sign)
            clef_xml = f"<clef><sign>{sign}</sign>{f'<line>{line}</line>' if line else ''}</clef>"
            marker = f'<measure number="{index + 1}">'
            at = changed.index(marker) + len(marker)
            changed = changed[:at] + f"<attributes>{clef_xml}</attributes>" + changed[at:] if index else \
                changed.replace("</time></attributes>", "</time>" + clef_xml + "</attributes>", 1)
        xml = xml.replace(part, changed)
    return xml.encode()


# «Arabian Dances» (2026-11-02): the percussion section of its score is printed alone, four systems of timpani and
# percussion 1–4 a page. Joined by clef and key, those five staves went to the first staves with a bass clef (bassoon,
# trombones), because copista reads a percussion clef as a bass clef. The names beside the staves place them.
def test_a_page_with_fewer_staves_is_placed_by_the_names_beside_them():
    from omr.merge import join_pages
    full = staves_with_clefs((["G", "G"], list("hh")), (["F", "F"], list("hh")), (["F", "F"], list("hh")))
    percussion = staves_with_clefs((["F", "F"], list("ee")))
    labels = [["Fl.", "Tuba", "Perc. 1"], ["Perc. 1"]]
    _, _, measures = parts_of(join_pages([full, percussion], "Obra", labels=labels, same=lambda a, b: a == b))
    notes = [[len(bar.findall("note")) if bar.find("note/rest") is None else 0 for bar in staff][2:] for staff in measures]
    assert notes == [[0, 0], [0, 0], [4, 4]], "on the percussion's staff, not on the tuba's"
    _, _, measures = parts_of(join_pages([full, percussion], "Obra"))
    assert [len(bar.findall("note")) for bar in measures[1]][2:] == [4, 4], "without names, by clef as before"


def test_a_percussion_part_is_aligned_only_with_a_percussion_staff():
    from omr.merge import fill_lost_rests
    score = staves_with_clefs((["G"] * 6, list("rrqqqq")), (["F", "F", "percussion", "F", "F", "F"], list("qqqqrr")))
    part = staves_with_clefs((["F", "percussion", "F", "F"], list("qqqq")))
    [(_, fixed)] = fill_lost_rests([("Percussion 1", part)], score)
    assert contents(fixed) == list("qqqqrr"), "its rests where the percussion staff rests, not the flute's"
    flute = staves_with_clefs((["G"] * 4, list("qqqq")))
    [(_, fixed)] = fill_lost_rests([("Flauta", flute)], score)
    assert contents(fixed) == list("rrqqqq"), "and a pitched part never with the percussion staff"
    timpani = staves_with_clefs((["F"] * 4, list("qqqq")))
    assert len(contents(fill_lost_rests([("Timpani", timpani)], score)[0][1])) == 6, "the timpani, with a clef, with either"


def test_a_part_follows_the_staff_of_its_name_before_its_rhythm():
    """Between staves of percussion the rhythms are too alike (2026-11-02: «Percussion 2» and «Percussion 4» of «Arabian
    Dances» swapped staves): the joined score keeps the names beside its staves, and a part with the same name is aligned
    with that staff."""
    from omr.merge import fill_lost_rests, join_pages
    full = staves_with_clefs((["percussion"] * 6, list("qqqqrr")), (["percussion"] * 6, list("rrqqqq")))
    score = join_pages([full], "Obra", labels=[["Perc. 1", "Perc. 2"]], same=lambda a, b: a == b)
    assert parts_of(score)[1] == ["Perc. 1", "Perc. 2"], "the staves keep their names"
    part = staves_with_clefs((["percussion"] * 4, list("qqqq")))
    same = lambda part_name, staff_name: part_name.endswith(staff_name[-1])
    [(_, fixed)] = fill_lost_rests([("Percussion 2", part)], score, same)
    assert contents(fixed) == list("rrqqqq"), "with «Perc. 2», though «Perc. 1» starts with the same rhythm"


def test_a_part_of_its_staff_s_name_is_aligned_even_when_its_rhythm_was_read_unlike():
    from omr.merge import fill_lost_rests, join_pages
    full = staves_with_clefs((["percussion"] * 6, list("eeeerr")), (["percussion"] * 6, list("rrqqqq")))
    score = join_pages([full], "Obra", labels=[["Perc. 1", "Perc. 4"]], same=lambda a, b: a == b)
    part = staves_with_clefs((["percussion"] * 4, list("hhhh")))
    same = lambda part_name, staff_name: part_name[-1] == staff_name[-1]
    [(_, fixed)] = fill_lost_rests([("Percussion 4", part)], score, same)
    assert len(contents(fixed)) == 6, "its staff by name, though no measure of it was read alike"
    [(_, unchanged)] = fill_lost_rests([("Percussion 4", part)], score)
    assert len(contents(unchanged)) == 4, "without names, unlike every staff, it is left as read"


def test_the_staff_of_its_name_wins_over_the_clefs():
    from omr.merge import fill_lost_rests, join_pages
    full = staves_with_clefs((["G"] * 6, list("qqqqrr")), (["percussion"] * 6, list("rrqqqq")))
    score = join_pages([full], "Obra", labels=[["Flauta", "Platos"]], same=lambda a, b: a == b)
    part = staves_with_clefs((["G"] * 4, list("qqqq")))
    [(_, fixed)] = fill_lost_rests([("Platos", part)], score, lambda a, b: a == b)
    assert contents(fixed) == list("rrqqqq"), "the cymbals in treble clef follow their percussion staff"


# --- slurs (2026-11-05): copista writes them, and joining the pages lost every one -------------------------------------

def slurred(first="C", second="D", staves=1) -> bytes:
    """A page with a slur from the first note to the last of a measure, on every staff."""
    bar = ('<attributes><divisions>2</divisions><key><fifths>0</fifths></key><time><beats>2</beats><beat-type>4</beat-type>'
           '</time><clef><sign>G</sign><line>2</line></clef></attributes>'
           f'<note><pitch><step>{first}</step><octave>5</octave></pitch><duration>2</duration><type>quarter</type>'
           '<notations><slur type="start" number="1"/></notations></note>'
           f'<note><pitch><step>{second}</step><octave>5</octave></pitch><duration>2</duration><type>quarter</type>'
           '<notations><slur type="stop" number="1"/></notations></note>')
    names = "".join(f'<score-part id="P{n}"><part-name>Part {n}</part-name></score-part>' for n in range(1, staves + 1))
    body = "".join(f'<part id="P{n}"><measure number="1">{bar}</measure></part>' for n in range(1, staves + 1))
    return (f'<?xml version="1.0" encoding="UTF-8"?><score-partwise version="4.0"><part-list>{names}</part-list>{body}'
            '</score-partwise>').encode()


def slurs_of(xml: bytes) -> list[tuple[str, str]]:
    """(the pitch step, start or stop) of each end of a slur, in the order of the music."""
    from xml.etree import ElementTree as ET
    return [(found.find("pitch/step").text, slur.get("type")) for found in ET.fromstring(xml).iter("note")
            for slur in found.iter("slur")]


def test_joining_pages_keeps_the_slurs_on_their_notes():
    joined = join_pages([slurred("C", "D"), slurred("E", "F")], "Obra")
    assert slurs_of(joined) == [("C", "start"), ("D", "stop"), ("E", "start"), ("F", "stop")]


def test_each_staff_keeps_its_own_slurs():
    joined = join_pages([slurred("C", "D", staves=3)], "Obra")
    assert len(slurs_of(joined)) == 6


def test_a_measure_without_slurs_stays_without_them():
    assert slurs_of(join_pages([page(2, 2)], "Obra")) == []


def test_the_parts_of_a_work_keep_their_slurs():
    combined = combine_parts([("Flauta", join_pages([slurred()], "x")), ("Oboe", join_pages([slurred("E", "F")], "x"))], "Obra")
    assert slurs_of(combined) == [("C", "start"), ("D", "stop"), ("E", "start"), ("F", "stop")]


def test_a_staff_taken_from_the_score_keeps_its_slurs():
    assert len(slurs_of(staff_of(join_pages([slurred(staves=2)], "Obra"), 1))) == 2


def test_a_work_music21_refuses_to_retouch_keeps_its_slurs(monkeypatch):
    """The second way of writing a work, with the notation as read (2026-10-28), keeps them too."""
    from music21.musicxml.xmlObjects import MusicXMLExportException
    from omr import merge

    class Refusing(merge.GeneralObjectExporter):
        def parse(self, *args, **kwargs):
            if self.makeNotation:
                raise MusicXMLExportException("a 2048th")
            return super().parse(*args, **kwargs)

    monkeypatch.setattr(merge, "GeneralObjectExporter", Refusing)
    assert slurs_of(join_pages([slurred()], "Obra")) == [("C", "start"), ("D", "stop")]


def test_a_work_music21_breaks_on_while_retouching_is_written_as_read(monkeypatch):
    """«Arabian Dances» (2026-11-20): completing its triplets music21 fails with a KeyError, not with its own exception,
    and the whole reading failed. Written as read, a note of five quarters is split into notes MusicXML can write."""
    from omr import merge

    class Breaking(merge.GeneralObjectExporter):
        def parse(self, *args, **kwargs):
            if self.makeNotation:
                raise KeyError(4629967312)
            return super().parse(*args, **kwargs)

    monkeypatch.setattr(merge, "GeneralObjectExporter", Breaking)
    long_note = page(1, 1).replace(b"<duration>4</duration><type>half</type>", b"<duration>10</duration>")
    root, _, measures = parts_of(join_pages([long_note], "Obra"))
    assert len(measures[0]) == 1 and len(measures[0][0].findall("note")) >= 2

def measure_lengths(xml: bytes) -> list[float]:
    """The length of each measure of each part, in quarters, voices overlapping."""
    found = []
    for part in ET.fromstring(xml).findall("part"):
        divisions = 1
        for bar in part.findall("measure"):
            if bar.findtext("attributes/divisions"):
                divisions = int(bar.findtext("attributes/divisions"))
            now = end = 0
            for element in bar:
                duration = int(float(element.findtext("duration") or 0))
                if element.tag == "backup":
                    now -= duration
                elif element.tag in ("forward", "note") and element.find("chord") is None:
                    now += duration
                    end = max(end, now)
            found.append(end / divisions)
    return found


def test_a_rest_copista_marks_as_a_whole_measure_keeps_its_length():
    """copista marks some rests as whole-measure ones that are not (2026-11-17, «Pirates of the Caribbean»: 81 of 693): a
    rest of three beats and one of one in 4/4. Joined with the other parts, music21 wrote the first one a whole measure
    long, and the measure had five beats."""
    from omr.merge import combine_parts
    marked = work(list("hh")).replace(b'<note><pitch><step>C</step><octave>5</octave></pitch><duration>4</duration><type>half</type></note>',
                                      b'<note><rest measure="yes"/><duration>2</duration><type>quarter</type></note>'
                                      b'<note><rest/><duration>2</duration><type>quarter</type></note>', 1)
    assert measure_lengths(marked) == [2.0, 2.0]
    assert measure_lengths(combine_parts([("Flauta", marked), ("Tuba", work(list("hh")))], "Obra")) == [2.0] * 4


# The score first (2026-11-17): with a score, the work is the score's; its parts check it. Where both attack alike the
# reading is trusted; where they differ one of them misread, and the part, read alone on its page, is taken and the measure
# said to be checked. A page of the score copista misread is silent, and its measures come from the parts as well.
def names_of(xml: bytes) -> list[str]:
    return [item.findtext("part-name") for item in ET.fromstring(xml).find("part-list")]


def staff_contents(xml: bytes, index: int) -> list[str]:
    kinds = []
    for bar in ET.fromstring(xml).findall("part")[index].findall("measure"):
        found = bar.findall("note")
        kinds.append("r" if all(item.find("rest") is not None for item in found)
                     else {1: "h", 2: "q", 4: "e"}.get(len(found), "?"))
    return kinds


def test_a_score_its_parts_agree_with_is_kept_and_named_after_them():
    from omr.merge import check_with_parts
    score = work(list("hhqq"), list("qqhh"))
    checked = check_with_parts(score, [("Flauta", work(list("hhqq"))), ("Tuba", work(list("qqhh")))], "Obra")
    assert checked.agreement == 1.0 and checked.compared == 8 and checked.dubious == []
    assert names_of(checked.musicxml) == ["Flauta", "Tuba"], "staves without a name take their part's"
    assert staff_contents(checked.musicxml, 0) == list("hhqq")


def test_a_measure_the_score_and_its_part_read_unlike_is_the_parts():
    """The part is read better than the score's small staves (2026-12-02, «Poble de foc»): its measure stays, unsaid."""
    from omr.merge import check_with_parts
    checked = check_with_parts(work(list("hhqq")), [("Flauta", work(list("hheq")))], "Obra")
    assert checked.agreement == 0.75 and checked.dubious == []
    assert staff_contents(checked.musicxml, 0) == list("hheq")


def test_a_part_s_notes_sound_even_where_its_rhythm_is_the_score_s():
    """«Poble de foc» (2026-12-02): a tenth to a third of the measures alike in rhythm had another note in the score, mostly
    an accidental; the score's stayed."""
    from omr.merge import check_with_parts
    part = work(list("hhqq")).replace(b"<step>C</step>", b"<step>B</step>")
    checked = check_with_parts(work(list("hhqq")), [("Flauta", part)], "Obra")
    first = ET.fromstring(checked.musicxml).findall("part")[0].findall("measure")[0]
    assert [item.findtext("pitch/step") for item in first.findall("note")] == ["B"]


def test_a_measure_only_the_score_plays_stays_and_is_said():
    """The part rests where the score plays: the score's notes stay, for the director to check."""
    from omr.merge import check_with_parts
    checked = check_with_parts(work(list("hhhh")), [("Flauta", work(list("hhrh")))], "Obra")
    assert staff_contents(checked.musicxml, 0) == list("hhhh") and checked.dubious == [(0, 3)]


def test_the_silent_measures_of_a_misread_page_come_from_the_parts():
    from omr.merge import check_with_parts
    checked = check_with_parts(work(list("hhrrqq")), [("Flauta", work(list("hhqhqq")))], "Obra")
    assert staff_contents(checked.musicxml, 0) == list("hhqhqq")
    assert checked.dubious == []


def test_the_rests_a_part_lost_are_no_disagreement():
    from omr.merge import check_with_parts
    checked = check_with_parts(SCORE, [("Flauta", work(list("rqhqhe")))], "Obra")
    assert checked.agreement == 1.0 and checked.dubious == []


def test_a_measure_taken_from_a_transposed_part_sounds_as_the_score_writes_it():
    """A score in C and a part in B♭: the part's measure is written a tone higher than the score writes it."""
    from omr.merge import check_with_parts
    part = work(list("hhhh")).replace(b"<step>C</step>", b"<step>D</step>")
    checked = check_with_parts(work(list("hhrh")), [("Clarinete", part)], "Obra")
    third = ET.fromstring(checked.musicxml).findall("part")[0].findall("measure")[2]
    assert [item.findtext("pitch/step") for item in third.findall("note")] == ["C"]


def test_a_staff_of_several_parts_is_compared_with_them_together():
    """Trumpets 1 and 2 on one staff of the score: the staff attacks where any of them does."""
    from omr.merge import check_with_parts
    checked = check_with_parts(work(list("hhqq")), [("Trompeta 1", work(list("hhqq"))), ("Trompeta 2", work(list("hhqq")))], "Obra")
    assert checked.compared == 4 and checked.agreement == 1.0


def test_a_staff_of_several_parts_is_split_into_them():
    """«Poble de foc» (2026-12-02): «Flute 1-2», «Trumpet 2-3»… stayed as the score read them, two players on one staff.
    Each part is a staff of its own now, with what its part reads."""
    from omr.merge import check_with_parts
    checked = check_with_parts(work(list("hhqq"), list("qqhh")),
                               [("Trompeta 2", work(list("hhqq"))), ("Trompeta 3", work(list("hheq"))), ("Tuba", work(list("qqhh")))],
                               "Obra")
    assert names_of(checked.musicxml) == ["Trompeta 2", "Trompeta 3", "Tuba"]
    assert [staff_contents(checked.musicxml, index) for index in range(3)] == [list("hhqq"), list("hheq"), list("qqhh")]
    assert checked.dubious == []


def test_a_measure_no_part_of_a_shared_staff_plays_stays_and_is_said():
    from omr.merge import check_with_parts
    checked = check_with_parts(work(list("hhhh")), [("Trompeta 1", work(list("hhrh"))), ("Trompeta 2", work(list("hhrh")))], "Obra")
    assert staff_contents(checked.musicxml, 0) == list("hhhh") and staff_contents(checked.musicxml, 1) == list("hhrh")
    assert checked.dubious == [(0, 3)], "the score's notes go to the first part only: in both they would sound twice"


def test_parts_are_paired_with_the_staves_all_together():
    """Each part chose its staff alone (2026-11-17): the string bass took the bassoon's, and six low brass parts one staff.
    They are paired all together: one part per staff, and the ones left over with a part of their instrument."""
    from omr.merge import check_with_parts
    checked = check_with_parts(work(list("hhqq"), list("hhqq")), [("Flauta", work(list("hhqq"))), ("Oboe", work(list("hhqq")))], "Obra")
    assert names_of(checked.musicxml) == ["Flauta", "Oboe"] and checked.agreement == 1.0


def test_a_staff_numbered_like_a_part_is_not_its_by_the_name():
    """The score's staves without names are numbered «Parte N», and so are the parts without one: no likeness by name."""
    from omr.merge import check_with_parts
    score = work(list("hhqq"), list("qqhh"))
    checked = check_with_parts(score, [("Part 1", work(list("qqhh")))], "Obra", same=lambda left, right: left == right)
    assert checked.agreement == 1.0 and names_of(checked.musicxml)[1] == "Part 1"


# Rests in the meter of their page (2026-11-20, «Arabian Dances» pages 32 and 33, two measures of 4/2 each): the rests of
# a silenced page or of a staff missing from a page had no meter, music21 wrote them in 4/4 and each page came out with
# three measures.

def breve_page(parts: int, measures: int) -> bytes:
    return (page(parts, measures).replace(b"<beats>2</beats><beat-type>4</beat-type>", b"<beats>4</beats><beat-type>2</beat-type>")
            .replace(b"<duration>4</duration><type>half</type>", b"<duration>16</duration><type>breve</type>"))


def test_a_silenced_page_keeps_its_measures_in_its_meter():
    from omr.merge import silent_page
    _, _, measures = parts_of(silent_page(breve_page(2, 2), 3))
    assert [len(bars) for bars in measures] == [2, 2, 2]


def test_a_staff_missing_from_a_page_rests_in_the_meter_of_the_page():
    _, _, measures = parts_of(join_pages([page(2, 2), breve_page(1, 2)], title="Obra"))
    assert [len(bars) for bars in measures] == [4, 4]


# The pages of the PDF in the work (2026-11-22, «1812»): the viewer turns its pages where the PDF does, so the director
# compares page by page. MusicXML's own page break marks the first measure of each page after the first.
def test_each_page_of_the_score_starts_a_page_of_the_work():
    from omr.merge import join_pages
    joined = join_pages([page(2, 3), page(2, 2), page(2, 4)], "Obra")
    _, _, measures = parts_of(joined)
    breaks = [index + 1 for index, bar in enumerate(measures[0])
              if bar.find("print") is not None and bar.find("print").get("new-page") == "yes"]
    assert breaks == [4, 6]


def test_the_pages_of_the_pdf_are_kept_when_scoremaster_finishes_the_work():
    from omr.merge import join_pages
    from backend.parsers.prepare import final_musicxml
    joined = join_pages([page(2, 3), page(2, 2)], "Obra")
    assert final_musicxml(joined, None, False, "score").count(b'new-page="yes"') == 2, "one per part"


def test_a_tempo_is_written_in_the_measure_where_it_starts_and_kept_when_the_pages_are_joined():
    from omr.merge import add_tempo, join_pages
    marked = add_tempo(page(2, 3), 132, 1.0, measure=2)
    _, _, measures = parts_of(marked)
    assert [bar.find("direction/sound") is not None for bar in measures[0]] == [False, False, True]
    assert all(bar.find("direction") is None for bar in measures[1]), "only in the first part"
    _, _, joined = parts_of(join_pages([page(2, 2), marked], "Obra"))
    tempos = [index for index, bar in enumerate(joined[0]) if bar.find(".//metronome") is not None]
    assert tempos == [4], "the third measure of the second page"



# A bar without number inside a score (2026-11-25, «1812» bar 95): the upbeat of a new section, an eighth long. copista gave it the
# four beats of the meter in force, and the whole band fell silent three and a half beats in the middle of the work.
def pickup_page(*bars, parts=2, fifths_at=None):
    """Bars of a page as lists of (step or None, duration in eighths) per part, in 4/4 with two divisions a beat."""
    body = ""
    for part in range(parts):
        body += f'<part id="P{part}">'
        for index, bar in enumerate(bars, 1):
            attributes = ('<attributes><divisions>2</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>' if index == 1
                          else '<attributes><key><fifths>-6</fifths></key></attributes>' if index == fifths_at else "")
            notes = "".join(f"<note>{'<rest/>' if step is None else f'<pitch><step>{step}</step><octave>4</octave></pitch>'}<duration>{length}</duration></note>"
                            for step, length in bar[part])
            body += f'<measure number="{index}">{attributes}{notes}</measure>'
        body += "</part>"
    names = "".join(f'<score-part id="P{part}"><part-name/></score-part>' for part in range(parts))
    return f"<score-partwise><part-list>{names}</part-list>{body}</score-partwise>".encode()


FULL = [[("C", 8)], [(None, 8)]]
UPBEAT = [[("C", 1), (None, 7)], [(None, 1), (None, 7)]]


def meters_and_lengths(xml, part=0):
    from xml.etree import ElementTree
    found = []
    for measure in ElementTree.fromstring(xml).findall("part")[part].findall("measure"):
        time = measure.find("attributes/time")
        found.append((f"{time.findtext('beats')}/{time.findtext('beat-type')}" if time is not None else None,
                      sum(int(note.findtext("duration")) for note in measure.findall("note"))))
    return found


# The numbers of the PDF (2026-11-26): the upbeat joins the bar it starts, bar 95, which lasts half a beat more, so that every
# bar after it has the number printed. The barline that ends the section stays.
def test_the_upbeat_of_a_section_joins_the_bar_it_starts():
    from omr.merge import shorten_upbeat
    fixed = shorten_upbeat(pickup_page(FULL, UPBEAT, FULL, FULL, fifths_at=2), printed=3)
    assert meters_and_lengths(fixed) == [("4/4", 8), ("9/8", 9), ("4/4", 8)]
    assert meters_and_lengths(fixed, 1) == [("4/4", 8), ("9/8", 9), ("4/4", 8)]
    assert b"<fifths>-6</fifths>" in fixed and b'print-object="no"' in fixed


def test_the_upbeat_is_not_joined_to_a_bar_that_opens_a_repeat():
    from omr.merge import shorten_upbeat
    page_xml = pickup_page(FULL, UPBEAT, FULL, fifths_at=2).replace(
        b'<measure number="3">', b'<measure number="3"><barline location="left"><repeat direction="forward"/></barline>')
    assert meters_and_lengths(shorten_upbeat(page_xml, printed=2)) == [("4/4", 8), ("1/8", 1), ("4/4", 8)]


@pytest.mark.parametrize("page_xml, printed", [
    (pickup_page(FULL, UPBEAT, FULL, fifths_at=2), 3),                  # as many numbers as bars
    (pickup_page(FULL, UPBEAT, FULL, fifths_at=2), None),               # the page prints none
    (pickup_page(FULL, UPBEAT, FULL, fifths_at=2), 1),                  # more than one bar without number
    (pickup_page(FULL, UPBEAT, FULL), 2),                               # nothing starts there
    (pickup_page(FULL, [[("C", 1), ("D", 7)], [(None, 8)]], FULL, fifths_at=2), 2),   # its notes fill it
    (pickup_page(FULL, [[(None, 8)], [(None, 8)]], FULL, fifths_at=2), 2),            # a bar of rest
])
def test_any_other_bar_is_left_as_it_was_read(page_xml, printed):
    from omr.merge import shorten_upbeat
    assert shorten_upbeat(page_xml, printed) == page_xml


def test_the_upbeat_stays_short_in_the_finished_work():
    from backend.parsers.prepare import final_musicxml
    from omr.merge import join_pages, shorten_upbeat
    joined = join_pages([shorten_upbeat(pickup_page(FULL, UPBEAT, FULL, FULL, fifths_at=2), printed=3)], "Obra")
    _, _, measures = parts_of(final_musicxml(joined, None, False, "score"))
    from music21 import converter
    score = converter.parseData(final_musicxml(joined, None, False, "score").decode(), format="musicxml")
    assert [measure.offset for measure in score.parts[0].getElementsByClass("Measure")] == [0.0, 4.0, 8.5]
    assert [measure.number for measure in score.parts[0].getElementsByClass("Measure")] == [1, 2, 3]


def meter_page(*staves: list[tuple[int, str | None]]) -> bytes:
    """A score page: each staff a list of measures, (eighths it holds, time signature copista read there or None, and
    "rest" for a measure rest)."""
    part_list = "".join(f'<score-part id="P{n}"><part-name>Part {n}</part-name></score-part>' for n in range(1, len(staves) + 1))
    body = ""
    for n, measures in enumerate(staves, 1):
        bars = ""
        for number, (eighths, signature, *resting) in enumerate(measures, 1):
            attributes = "<divisions>2</divisions>" if number == 1 else ""
            if signature:
                beats, beat_type = signature.split("/")
                attributes += f"<time><beats>{beats}</beats><beat-type>{beat_type}</beat-type></time>"
            notes = ("<note><pitch><step>C</step><octave>5</octave></pitch><duration>1</duration><type>eighth</type></note>" * eighths
                     if not resting else f'<note><rest measure="yes"/><duration>{eighths}</duration></note>')
            bars += f'<measure number="{number}">{f"<attributes>{attributes}</attributes>" if attributes else ""}{notes}</measure>'
        body += f'<part id="P{n}">{bars}</part>'
    return (f'<?xml version="1.0" encoding="UTF-8"?><score-partwise version="4.0"><part-list>{part_list}</part-list>'
            f"{body}</score-partwise>").encode()


def meters_of(xml: bytes) -> list[list[str | None]]:
    """The time signature written in each measure of each staff, None where it writes none."""
    return [[f"{measure.findtext('attributes/time/beats')}/{measure.findtext('attributes/time/beat-type')}"
             if measure.find("attributes/time") is not None else None for measure in staff]
            for staff in parts_of(xml)[2]]


# «Three Movements for an Imaginary City» (2026-12-29): Dorico prints each time signature once, large, across the
# staves of a group (woodwinds, clarinets, percussion). copista read the 7/8 of measure 4 on a few staves only, and the
# 4/4 back in measure 5 on none: the parts measured differently in 104 of 310 measures. A measure of a score lasts the
# same in every staff: the time signature read on any staff, or the length most staves hold, is everyone's.
def test_a_time_signature_read_on_some_staves_of_a_page_is_every_staffs():
    from omr.merge import agree_meters
    first = meter_page([(8, "4/4"), (7, None), (8, None)],
                       [(8, "4/4"), (7, None), (8, None)],
                       [(8, "4/4"), (7, "7/8"), (8, None)],
                       [(8, "4/4"), (8, None), (8, None)])
    second = meter_page([(8, "4/4"), (7, None)], [(8, "4/4"), (7, None)], [(8, "4/4"), (7, None)], [(8, "4/4"), (6, None)])
    fixed = agree_meters([first, second])
    assert meters_of(fixed[0]) == [["4/4", "7/8", "4/4"]] * 4, "the 7/8 of one staff for all, and back to 4/4 after it"
    assert meters_of(fixed[1]) == [["4/4", "7/8"]] * 4, "seven eighths in most staves without a signature read: 7/8"
    lone = meter_page([(8, "4/4"), (6, None)], [(8, "4/4"), (8, None)], [(8, "4/4"), (8, None)])
    assert meters_of(agree_meters([lone])[0]) == [["4/4", None]] * 3, "one staff unlike the others is a misread"
    rests = meter_page(*[[(8, "4/4"), (7, None)]] * 3, *[[(8, "4/4"), (8, None, "rest")]] * 3)
    assert meters_of(agree_meters([rests])[0]) == [["4/4", "7/8"]] * 6, "a measure rest says nothing of its length"
    few = meter_page([(8, "4/4"), (7, None)], [(8, "4/4"), (7, None)], *[[(8, "4/4"), (8, None, "rest")]] * 3)
    assert meters_of(agree_meters([few])[0]) == [["4/4", None]] * 5, "two staves alone are no new meter without its signature"
    stray = meter_page([(8, "4/4"), (8, "3/4")], [(8, "4/4"), (8, None)], [(8, "4/4"), (8, None)], [(8, "4/4"), (6, None)])
    assert meters_of(agree_meters([stray])[0]) == [["4/4", None]] * 4, "a signature one staff misread goes"
    seen = meter_page([(6, "6/8"), (8, "4/4"), (6, None)], [(6, "6/8"), (8, None), (6, None)], [(6, "6/8"), (8, None), (6, None)])
    assert meters_of(agree_meters([seen])[0]) == [["6/8", "4/4", "6/8"]] * 3, "three quarters back: the 6/8 of before, not 3/4"
    split = meter_page([(8, "4/4"), (7, None)], [(8, "4/4"), (6, None)], [(8, "4/4"), (5, None)])
    assert meters_of(agree_meters([split])[0]) == [["4/4", None]] * 3, "no length most staves hold: nothing changes"
