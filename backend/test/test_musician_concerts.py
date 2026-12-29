"""What a musician of a band sees (2026-12-02): the coming concerts of their bands, and in each work of the programme the
parts of their instrument and the critical passages of those parts, read from the director's analysis; and the work's file
to open them. Nothing else of the director: a past concert, another band's, a work out of the programme, all 404."""
from datetime import date, timedelta

import pytest

from backend.application.musician_parts import musician_work, plays
from backend.test.test_band_api import band
from backend.test.test_concert_api import concert
from backend.test.test_library_api import SCORES, analyze, clients  # noqa: F401 (pytest fixture)

pytestmark = pytest.mark.real_auth
SOON, PAST = str(date.today() + timedelta(days=30)), str(date.today() - timedelta(days=1))


def _programme(ana, when=SOON, invited="berta@banda.org", instrument="clarinet.bb", part_number=None):
    """Ana's band with a musician, and a concert of it with «evaluation_study» (flute, clarinet and tuba)."""
    created = ana.post("/bands", json=band()).json()
    ana.post(f"/bands/{created['id']}/musicians", json={"email": invited, "instrument": instrument, "part_number": part_number})
    work = analyze(ana, "evaluation_study.musicxml").json()
    planned = ana.post("/concerts", json=concert([work["work_id"]], date=when, schedule=None, band_id=created["id"])).json()
    return created, work, planned


def test_a_musician_sees_the_passages_of_their_part_in_the_coming_concerts(clients):
    ana, berta = clients
    created, work, planned = _programme(ana)

    [seen] = berta.get("/me/concerts").json()["concerts"]

    assert {key: seen[key] for key in ("concert_id", "title", "date", "band", "instrument", "part_number")} == {
        "concert_id": planned["id"], "title": "Concierto de Santa Cecilia", "date": SOON,
        "band": "Unió Musical d'Albalat dels Sorells", "instrument": "clarinet.bb", "part_number": None}
    [piece] = seen["works"]
    assert piece["work_id"] == work["work_id"] and piece["parts"] == ["Clarinet"]
    assert [(item["part"], item["measure_range"]) for item in piece["passages"]] == [("Clarinet", "9-15")], \
        "the flute's and the tuba's passages are not theirs"


def test_a_musician_opens_the_works_of_their_concerts_and_nothing_else(clients):
    ana, berta = clients
    _, work, planned = _programme(ana)
    other = analyze(ana, "high_density.musicxml").json()

    opened = berta.get(f"/me/concerts/{planned['id']}/works/{work['work_id']}/file")
    assert opened.status_code == 200 and opened.content == (SCORES / "evaluation_study.musicxml").read_bytes()
    assert berta.get(f"/me/concerts/{planned['id']}/works/{other['work_id']}/file").status_code == 404, "not in the programme"
    assert berta.get(f"/works/{work['work_id']}").status_code == 404, "the director's library stays theirs"
    assert berta.get(f"/concerts/{planned['id']}").status_code == 404


def test_past_concerts_other_bands_and_uninvited_accounts_show_nothing(clients):
    ana, berta = clients
    _, work, past = _programme(ana, when=PAST)
    youth = ana.post("/bands", json=band(name="Banda juvenil")).json()
    other = ana.post("/concerts", json=concert([work["work_id"]], date=SOON, schedule=None, band_id=youth["id"])).json()

    assert berta.get("/me/concerts").json() == {"concerts": []}
    for planned in (past, other):
        assert berta.get(f"/me/concerts/{planned['id']}/works/{work['work_id']}/file").status_code == 404


def test_a_concert_without_a_band_is_the_active_band_s(clients):
    """A concert need not say its band: it is played by the director's active band, whose musicians see it."""
    ana, berta = clients
    created = ana.post("/bands", json=band()).json()
    youth = ana.post("/bands", json=band(name="Banda juvenil")).json()
    ana.post(f"/bands/{youth['id']}/musicians", json={"email": "berta@banda.org", "instrument": "flute"})
    work = analyze(ana, "evaluation_study.musicxml").json()
    ana.post("/concerts", json=concert([work["work_id"]], date=SOON, schedule=None))

    assert berta.get("/me/concerts").json() == {"concerts": []}, "the youth band is not the active one"
    ana.post(f"/bands/{youth['id']}/activate")
    [seen] = berta.get("/me/concerts").json()["concerts"]
    assert seen["band"] == "Banda juvenil" and seen["works"][0]["parts"] == ["Flute"]
    assert created["active"] is True


def test_an_account_not_invited_sees_no_concert(clients):
    ana, berta = clients
    _, work, planned = _programme(ana, invited="carla@banda.org")
    assert berta.get("/me/concerts").json() == {"concerts": []}
    assert berta.get(f"/me/concerts/{planned['id']}/works/{work['work_id']}/file").status_code == 404
    assert berta.get(f"/me/concerts/no-es-un-id/works/{work['work_id']}/file").status_code == 404


def test_in_production_an_unconfirmed_email_sees_no_concert(clients, monkeypatch):
    ana, berta = clients
    _programme(ana)
    monkeypatch.setenv("APP_ENV", "production")
    assert berta.get("/me/concerts").json() == {"concerts": []}


# --- which parts are a musician's --------------------------------------------------------------------------------------
def _entry(part, canonical_id, part_numbers=(), section="woodwinds"):
    return {"part": part, "canonical_id": canonical_id, "part_numbers": list(part_numbers), "section": section}


def test_a_musician_plays_the_parts_of_their_instrument_and_part_number():
    assert plays(_entry("Clarinet 2", "clarinet.bb", [2]), "clarinet.bb", 2)
    assert not plays(_entry("Clarinet 1", "clarinet.bb", [1]), "clarinet.bb", 2)
    assert plays(_entry("Clarinets 1 2", "clarinet.bb", [1, 2]), "clarinet.bb", 2), "a staff shared with another part"
    assert plays(_entry("Clarinet", "clarinet.bb"), "clarinet.bb", 2), "a part without number is everyone's"
    assert plays(_entry("Clarinet 1", "clarinet.bb", [1]), "clarinet.bb", None), "without a part number, every part"
    assert not plays(_entry("Flute", "flute"), "clarinet.bb", None)
    assert plays(_entry("Snare Drum", "snare_drum", section="percussion"), "percussion", None), \
        "the template counts the percussionists in total"


def test_the_work_of_a_musician_keeps_their_parts_and_passages_in_score_order():
    result = {"instruments": [_entry("Clarinet 1", "clarinet.bb", [1]), _entry("Clarinet 2", "clarinet.bb", [2]),
                              _entry("Flute", "flute")],
              "difficulty": {"critical_passages": [
                  {"instrument": "Flute", "measure_range": "1-4", "core_range": "2-3", "score": 90.0},
                  {"instrument": "Clarinet 2", "measure_range": "20-28", "core_range": "22-25", "score": 80.0},
                  {"instrument": "Clarinet 2", "measure_range": "5-8", "core_range": "6-7", "score": 120.0}]}}
    found = musician_work(result, "clarinet.bb", 2)
    assert found["parts"] == ["Clarinet 2"]
    assert [item["measure_range"] for item in found["passages"]] == ["5-8", "20-28"], "in the order they are played"
    assert musician_work({}, "clarinet.bb", 2) == {"parts": [], "passages": []}, "a work not analysed yet"


# --- a percussionist plays what the percussion distribution of the work gives them (2026-12-29) ---------------------------
def _percussion_result():
    return {"instruments": [_entry("Timpani", "timpani", section="percussion"),
                            _entry("Percussion 1", "percussion", [1], section="percussion"),
                            _entry("Percussion 2", "percussion", [2], section="percussion")],
            "difficulty": {"critical_passages": [{"instrument": "Percussion 2", "measure_range": "9-12"}]},
            "percussion": {"free": [5], "groups": [
                {"players": [1], "parts": ["Timpani"], "shared": False, "changes": []},
                {"players": [2, 3], "parts": ["Percussion 1"], "shared": True, "changes": []},
                {"players": [4], "parts": ["Percussion 2"], "shared": False, "changes": [
                    {"from_part": "Timpani", "to_part": "Percussion 2", "measure": 9, "seconds": 1.0}]}]}}


def test_a_percussionist_plays_the_papers_the_distribution_gives_them():
    found = musician_work(_percussion_result(), "percussion", 4)
    assert (found["parts"], [item["measure_range"] for item in found["passages"]]) == (["Percussion 2"], ["9-12"])
    assert found["percussion"] == {"shares_with": [], "changes": [
        {"from_part": "Timpani", "to_part": "Percussion 2", "measure": 9, "seconds": 1.0}], "free": False}


def test_two_percussionists_on_one_paper_know_who_they_share_it_with():
    found = musician_work(_percussion_result(), "percussion", 3)
    assert (found["parts"], found["percussion"]["shares_with"]) == (["Percussion 1"], [2])


def test_a_spare_percussionist_has_no_paper_in_the_work():
    found = musician_work(_percussion_result(), "percussion", 5)
    assert (found["parts"], found["percussion"]["free"]) == ([], True)


def test_without_a_distribution_or_a_number_a_percussionist_sees_every_paper():
    """An analysis made before the distribution, or a percussionist without number: as before."""
    everything = ["Timpani", "Percussion 1", "Percussion 2"]
    assert musician_work(_percussion_result(), "percussion", None)["parts"] == everything
    old = {key: value for key, value in _percussion_result().items() if key != "percussion"}
    assert musician_work(old, "percussion", 1)["parts"] == ["Timpani", "Percussion 1"]


# Scalability (2026-12-29): with 40 musicians opening «Mi parte» at once on Render's tenth of a CPU, each request took
# 6 s, most of it spent going to the database. The page reads it the same number of times whatever the programme, and
# a score the browser already has is not sent again.
class _Statements:
    def __init__(self, engine):
        from sqlalchemy import event
        self.count, self.engine, self.event = 0, engine, event
        event.listen(engine, "before_cursor_execute", self._seen)

    def _seen(self, *args):
        self.count += 1

    def close(self):
        self.event.remove(self.engine, "before_cursor_execute", self._seen)


def _statements_of(engine, call):
    counter = _Statements(engine)
    try:
        call()
    finally:
        counter.close()
    return counter.count


def test_a_musician_s_page_reads_the_database_the_same_times_whatever_the_programme(clients, postgres_engine):
    ana, berta = clients
    created, work, planned = _programme(ana)
    berta.get("/me/concerts")   # connections opened
    one = _statements_of(postgres_engine, lambda: berta.get("/me/concerts"))
    others = [analyze(ana, name).json()["work_id"] for name in ("high_density.musicxml", "high_register.musicxml")]
    ana.put(f"/concerts/{planned['id']}", json=concert([work["work_id"], *others], date=SOON, schedule=None,
                                                      band_id=created["id"]))
    assert len(berta.get("/me/concerts").json()["concerts"][0]["works"]) == 3
    three = _statements_of(postgres_engine, lambda: berta.get("/me/concerts"))
    assert three == one, "one query per work would grow with the programme"


def test_a_signed_in_request_finds_its_session_and_account_in_one_query(clients, postgres_engine):
    _, berta = clients
    berta.get("/me/bands")
    from backend.application.auth import AuthService, token_hash
    from backend.infrastructure.account_repository import PostgresAccountRepository
    token = berta.cookies.get("scoremaster_session")
    service = AuthService(PostgresAccountRepository(postgres_engine))
    found = []
    assert _statements_of(postgres_engine, lambda: found.append(service.current(token))) == 1
    assert found[0][0].email == "berta@banda.org"


def test_the_musician_s_score_is_not_sent_again_if_the_browser_has_it(clients):
    ana, berta = clients
    _, work, planned = _programme(ana)
    url = f"/me/concerts/{planned['id']}/works/{work['work_id']}/file"
    first = berta.get(url)
    assert first.status_code == 200 and first.headers["etag"] and first.headers["cache-control"] == "private, no-cache"
    again = berta.get(url, headers={"If-None-Match": first.headers["etag"]})
    assert again.status_code == 304 and again.content == b""


def test_the_lighter_page_keeps_the_percussion_distribution_of_the_work(clients, postgres_engine):
    """Of the analysis only some fields travel to the musician's page: the percussion distribution is one of them."""
    from sqlalchemy import update
    from backend.infrastructure.analysis_repository import StoredAnalysis
    ana, berta = clients
    _, work, _ = _programme(ana, instrument="percussion", part_number=4)
    with postgres_engine.begin() as connection:
        connection.execute(update(StoredAnalysis).where(StoredAnalysis.work_id == work["work_id"])
                           .values(result=_percussion_result()))
    [piece] = berta.get("/me/concerts").json()["concerts"][0]["works"]
    assert piece["parts"] == ["Percussion 2"] and piece["percussion"]["changes"][0]["measure"] == 9


def test_a_score_the_browser_has_is_answered_without_reading_it(clients, postgres_engine):
    """The 304 needs the session and the check that the work is the musician's, which also gives its fingerprint:
    neither the score nor its hash is computed again (2026-12-29, Render's tenth of a CPU)."""
    ana, berta = clients
    _, work, planned = _programme(ana)
    url = f"/me/concerts/{planned['id']}/works/{work['work_id']}/file"
    tag = berta.get(url).headers["etag"]
    assert tag == '"{}"'.format(__import__("hashlib").sha256((SCORES / "evaluation_study.musicxml").read_bytes()).hexdigest())
    answered = []
    assert _statements_of(postgres_engine, lambda: answered.append(berta.get(url, headers={"If-None-Match": tag}))) == 2
    assert answered[0].status_code == 304
