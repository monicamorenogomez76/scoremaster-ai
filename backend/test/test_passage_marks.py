"""A musician marks each passage of their part as ready («lo tengo») or hard («me cuesta») (2026-12-02), and the director
sees, by instrument, how the musicians of their bands are doing with the passages of the coming concerts. Only a passage of
the musician's own part can be marked; nobody else sees a musician's marks but their director, and never by email."""
import pytest

from backend.test.test_library_api import clients  # noqa: F401 (pytest fixture)
from backend.test.test_musician_concerts import _programme

pytestmark = pytest.mark.real_auth


def _marks(planned, work):
    return f"/me/concerts/{planned['id']}/works/{work['work_id']}/marks"


def test_a_musician_marks_a_passage_of_their_part_and_sees_it(clients):
    ana, berta = clients
    _, work, planned = _programme(ana)

    marked = berta.put(_marks(planned, work), json={"part": "Clarinet", "measure_range": "9-15", "status": "hard"})

    assert marked.status_code == 200 and marked.json() == {"part": "Clarinet", "measure_range": "9-15", "status": "hard"}
    [passage] = berta.get("/me/concerts").json()["concerts"][0]["works"][0]["passages"]
    assert passage["status"] == "hard"
    berta.put(_marks(planned, work), json={"part": "Clarinet", "measure_range": "9-15", "status": "ready"})
    assert berta.get("/me/concerts").json()["concerts"][0]["works"][0]["passages"][0]["status"] == "ready"
    berta.put(_marks(planned, work), json={"part": "Clarinet", "measure_range": "9-15", "status": None})
    assert berta.get("/me/concerts").json()["concerts"][0]["works"][0]["passages"][0]["status"] is None, "unmarked again"


def test_only_a_passage_of_their_own_part_is_marked(clients):
    ana, berta = clients
    _, work, planned = _programme(ana)
    assert berta.put(_marks(planned, work), json={"part": "Flute", "measure_range": "9-15", "status": "ready"}).status_code == 404
    assert berta.put(_marks(planned, work), json={"part": "Clarinet", "measure_range": "1-4", "status": "ready"}).status_code == 404
    assert berta.put(_marks(planned, work), json={"part": "Clarinet", "measure_range": "9-15", "status": "perfecto"}).status_code == 422
    assert ana.put(_marks(planned, work), json={"part": "Clarinet", "measure_range": "9-15", "status": "ready"}).status_code == 404, \
        "the director is not a musician of the band"


def test_the_director_sees_by_instrument_how_the_passages_are_going(clients):
    ana, berta = clients
    _, work, planned = _programme(ana, part_number=2)
    berta.put(_marks(planned, work), json={"part": "Clarinet", "measure_range": "9-15", "status": "hard"})

    progress = ana.get("/me/band-progress").json()
    assert progress == {"works": [{"work_id": work["work_id"], "title": work["title"], "passages": [
        {"part": "Clarinet", "measure_range": "9-15", "ready": 0, "hard": 1,
         "musicians": [{"instrument": "clarinet.bb", "part_number": 2, "status": "hard"}]}]}]}
    assert "berta@" not in str(progress)
    assert berta.get("/me/band-progress").json() == {"works": []}, "a musician sees no one else's marks"


def test_a_musician_who_leaves_the_band_takes_their_marks(clients):
    ana, berta = clients
    created, work, planned = _programme(ana)
    berta.put(_marks(planned, work), json={"part": "Clarinet", "measure_range": "9-15", "status": "ready"})
    [musician] = ana.get(f"/bands/{created['id']}/musicians").json()["musicians"]
    ana.delete(f"/bands/{created['id']}/musicians/{musician['id']}")
    assert ana.get("/me/band-progress").json() == {"works": []}
