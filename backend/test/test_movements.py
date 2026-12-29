"""A work in movements (2026-12-29, «Three Movements for an Imaginary City»): the measures keep counting the work on, and
ScoreMaster shows the number printed with its movement («II, c. 12»)."""
from backend.app.work_analysis import _result
from backend.domain.models import Score, ScoreMeasure, ScoreNote, ScorePart, PartMetadata


def work(movements=()):
    bars = tuple(ScoreMeasure(number, (ScoreNote("C5", 4.0, offset_quarters=0.0),), 4.0) for number in range(1, 7))
    return Score("Obra", (ScorePart("Flute", bars, PartMetadata(part_id="P1", part_name="Flute")),), (), None, movements)


def test_the_analysis_says_where_each_movement_starts():
    assert _result(work((1, 3, 5)), {}, 30)["movements"] == [{"first": 1, "label": "I"}, {"first": 3, "label": "II"},
                                                           {"first": 5, "label": "III"}]
    assert "movements" not in _result(work(), {}, 30), "a work of one movement: the analysis is as before"


def test_a_musician_sees_the_movements_of_each_work():
    from backend.application.musician_parts import musician_work
    result = {"instruments": [{"part": "Flute", "canonical_id": "flute", "status": "resolved"}], "difficulty": {},
              "movements": [{"first": 1, "label": "I"}, {"first": 3, "label": "II"}]}
    assert musician_work(result, "flute", None)["movements"] == result["movements"]
    del result["movements"]
    assert "movements" not in musician_work(result, "flute", None), "a work of one movement: as before"
