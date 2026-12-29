"""Who plays each percussion paper of a work (2026-12-29). The percussion papers are grouped per player; a paper two
instruments of which sound at once may need two, and then they share it out between them. One percussionist can play two
papers that never sound at once if there is time to change; where the score does not say, it is a doubt for the director."""
from backend.analyzers.percussion_distribution import SWITCH_SECONDS, distribute_percussion
from backend.domain.models import PartMetadata, Score, ScoreMeasure, ScoreNote, ScorePart, TempoMark

REST = ScoreNote(None, 4.0, is_rest=True, offset_quarters=0.0)
HIT = ScoreNote("C5", 4.0, offset_quarters=0.0)
TWO_AT_ONCE = ScoreNote("F4", 4.0, offset_quarters=0.0, chord_pitches=("F4", "C5"))


def paper(name, playing=(1,), together=(), measures=8, players=None, instruments=()):
    """A paper that plays in the measures `playing`, two of its instruments at once in `together`; the parser counts what
    coincides when it reads the MusicXML (simultaneous_lines)."""
    bars = tuple(ScoreMeasure(number, (TWO_AT_ONCE if number in together else HIT if number in playing else REST,),
                              duration_quarters=4.0) for number in range(1, measures + 1))
    return ScorePart(name, bars, PartMetadata(part_id=name, part_name=name, players=players,
                                              instrument_names=tuple(instruments),
                                              simultaneous_lines=2 if together else None))


def work(*parts, bpm=60):
    """At crotchet = 60 every 4/4 measure lasts four seconds."""
    return Score("Obra", tuple(parts), (TempoMark(1, 0.0, bpm, 1.0),))


def people(result):
    return [(group["players"], group["parts"]) for group in result["groups"]]


def test_with_enough_percussionists_each_paper_has_its_own():
    result = distribute_percussion(work(paper("Timpani"), paper("Percussion 1"), paper("Percussion 2", players=2)), 5)
    assert people(result) == [([1], ["Timpani"]), ([2], ["Percussion 1"]), ([3, 4], ["Percussion 2"])]
    assert (result["required"], result["missing"], result["free"]) == (4, 0, [5])


def test_a_paper_for_two_is_shared_out_between_them():
    result = distribute_percussion(work(paper("Percussion 2", players=2)), 2)
    [group] = result["groups"]
    assert group["shared"] is True, "the two of them share out its instruments"


def test_without_a_band_each_paper_gets_what_it_needs():
    result = distribute_percussion(work(paper("Percussion 1"), paper("Percussion 2", players=2)), None)
    assert people(result) == [([1], ["Percussion 1"]), ([2, 3], ["Percussion 2"])]


def test_other_instruments_take_no_percussionist():
    flute = ScorePart("Flute", (ScoreMeasure(1, (HIT,)),), PartMetadata(part_id="Flute", part_name="Flute"))
    result = distribute_percussion(work(flute, paper("Percussion 1")), 3)
    assert people(result) == [([1], ["Percussion 1"])]


# --- two instruments at once on one paper --------------------------------------------------------------------------------

def test_bass_drum_and_crash_cymbals_together_are_two_for_sure():
    """Mónica's example: the crash cymbals take both hands, so nobody can play the bass drum with them."""
    result = distribute_percussion(work(paper("Percusión 1 (Bombo y Platos)", playing=(1, 2), together=(2,))), 4)
    [found] = result["papers"]
    assert (found["players"], found["sure"], found["together"]) == (2, True, [2])


def test_snare_and_suspended_cymbal_together_are_a_doubt():
    """One percussionist plays them with a stick in each hand, unless the snare drum takes both sticks (2026-12-29)."""
    result = distribute_percussion(work(paper("Percusión 1 (Caja y Plato suspendido)", playing=(1,), together=(3, 5))), 4)
    [found] = result["papers"]
    assert (found["players"], found["sure"], found["together"]) == (2, False, [3, 5])


def test_the_players_the_pdf_prints_are_sure():
    [found] = distribute_percussion(work(paper("Percussion 3 (2 player)", players=2)), 4)["papers"]
    assert (found["players"], found["sure"]) == (2, True)


def test_a_drum_set_is_one_player():
    [found] = distribute_percussion(work(paper("Drumset", together=(1,))), 4)["papers"]
    assert (found["players"], found["sure"]) == (1, True)


# --- one percussionist for two papers ------------------------------------------------------------------------------------

def test_short_of_percussionists_two_papers_that_never_coincide_go_to_one():
    result = distribute_percussion(work(paper("Percussion 1", playing=(1, 2)), paper("Percussion 2", playing=(5, 6))), 1)
    assert people(result) == [([1], ["Percussion 1", "Percussion 2"])]
    assert (result["missing"], result["groups"][0]["changes"]) == (0, [])


def test_papers_that_play_at_once_are_never_joined():
    result = distribute_percussion(work(paper("Percussion 1", playing=(1, 2)), paper("Percussion 2", playing=(2, 3))), 1)
    assert people(result) == [([1], ["Percussion 1"]), ([2], ["Percussion 2"])]
    assert result["missing"] == 1


def test_little_time_to_change_is_a_doubt_for_the_director():
    """Percussion 2 starts the measure after Percussion 1 stops: maybe there is time to change, maybe not."""
    result = distribute_percussion(work(paper("Percussion 1", playing=(1, 2)), paper("Percussion 2", playing=(3,)), bpm=240),
                                   1)
    [group] = result["groups"]
    assert group["parts"] == ["Percussion 1", "Percussion 2"]
    assert group["changes"] == [{"from_part": "Percussion 1", "to_part": "Percussion 2", "measure": 3, "seconds": 0.0}]


def test_time_enough_to_change_is_no_doubt():
    rest_measures = int(SWITCH_SECONDS // 4) + 1
    result = distribute_percussion(work(paper("Percussion 1", playing=(1,)),
                                        paper("Percussion 2", playing=(2 + rest_measures,))), 1)
    assert result["groups"][0]["changes"] == []


def test_the_papers_with_most_time_to_change_are_joined_first():
    """Three papers for two percussionists: the two with the longest silence between them go together."""
    score = work(paper("Percussion 1", playing=(1,), measures=12), paper("Percussion 2", playing=(2,), measures=12),
                 paper("Percussion 3", playing=(12,), measures=12))
    assert people(distribute_percussion(score, 2)) == [([1], ["Percussion 1", "Percussion 3"]), ([2], ["Percussion 2"])]


def test_the_analysis_of_a_work_keeps_its_percussion_distribution_with_the_band_s_percussionists():
    from backend.app.work_analysis import _result
    score = work(paper("Percussion 1", playing=(1, 2)), paper("Percussion 2", playing=(5, 6)))
    assert people(_result(score, {"percussion": 1}, 90)["percussion"]) == [([1], ["Percussion 1", "Percussion 2"])]


def test_short_of_percussionists_a_doubtful_paper_for_two_goes_to_one():
    """Snare drum and suspended cymbal at once: with only one percussionist left, one plays both if each goes with one
    hand, and the doubt stays for the director. The crash cymbals never: they take both hands."""
    score = work(paper("Percussion 1", playing=(1, 2)),
                 paper("Percusión 2 (Caja y Plato suspendido)", playing=(1,), together=(2,)),
                 paper("Percusión 3 (Bombo y Platos)", playing=(1,), together=(2,)))
    result = distribute_percussion(score, 4)
    assert people(result) == [([1], ["Percussion 1"]), ([2], ["Percusión 2 (Caja y Plato suspendido)"]),
                              ([3, 4], ["Percusión 3 (Bombo y Platos)"])]
    assert (result["missing"], result["groups"][1]["one_for_two"]) == (0, True)
    assert distribute_percussion(score, 3)["missing"] == 1


def test_the_instruments_of_one_staff_are_one_percussionist():
    """A staff that changes instrument is a part per instrument with one id (2026-12-29, «Three Movements»: the soloist's
    marimba and vibraphone): one player plays them all, never two."""
    from dataclasses import replace
    marimba, vibraphone = paper("Marimba", playing=(1, 2, 7, 8)), paper("Marimba (Vibraphone)", playing=(4, 5))
    vibraphone = replace(vibraphone, metadata=replace(vibraphone.metadata, part_id="Marimba", part_name="Vibraphone"))
    result = distribute_percussion(work(marimba, vibraphone, paper("Timpani")), None)
    assert people(result) == [([1], ["Marimba", "Marimba (Vibraphone)"]), ([2], ["Timpani"])]
    assert result["required"] == 2
