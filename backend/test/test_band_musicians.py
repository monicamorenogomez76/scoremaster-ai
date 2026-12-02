"""Musicians of a band with an account of their own (2026-12-02): the director invites each one by the email of their account,
with their instrument of the band's template and, if any, their part number. The musician sees the bands they are in once
the email is confirmed; nobody else sees or changes a band's musicians (404), and a musician never sees the others'
emails."""
import pytest

from backend.app.dependencies import get_mailer
from backend.app.main import app
from backend.test.test_band_api import band
from backend.test.test_library_api import clients  # noqa: F401 (pytest fixture)

pytestmark = pytest.mark.real_auth


class Outbox:
    def __init__(self):
        self.sent = []

    def send(self, to, subject, text):
        self.sent.append((to, subject, text))


@pytest.fixture
def outbox(monkeypatch):
    monkeypatch.setenv("APP_BASE_URL", "https://scoremaster.example")
    found = Outbox()
    saved = dict(app.dependency_overrides)
    app.dependency_overrides[get_mailer] = lambda: found
    yield found
    app.dependency_overrides.clear()
    app.dependency_overrides.update(saved)


def _band(client):
    return client.post("/bands", json=band()).json()


def test_a_director_invites_a_musician_who_then_sees_the_band(clients, outbox):
    ana, berta = clients
    created = _band(ana)

    added = ana.post(f"/bands/{created['id']}/musicians",
                     json={"email": " Berta@Banda.org ", "instrument": "clarinet.bb", "part_number": 2})

    assert added.status_code == 201
    musician = added.json()
    assert {key: musician[key] for key in ("email", "instrument", "part_number")} == \
        {"email": "berta@banda.org", "instrument": "clarinet.bb", "part_number": 2}
    assert ana.get(f"/bands/{created['id']}/musicians").json() == {"musicians": [musician]}
    [membership] = berta.get("/me/bands").json()["bands"]
    assert membership == {"band_id": created["id"], "band": "Unió Musical d'Albalat dels Sorells",
                          "instrument": "clarinet.bb", "part_number": 2}, "no emails, neither the director's nor the others'"
    [(to, subject, text)] = outbox.sent
    assert to == "berta@banda.org" and "Unió Musical d'Albalat dels Sorells" in subject + text
    assert "https://scoremaster.example" in text


def test_nobody_else_sees_or_changes_a_band_s_musicians(clients, outbox):
    ana, berta = clients
    created = _band(ana)
    musician = ana.post(f"/bands/{created['id']}/musicians", json={"email": "carla@banda.org", "instrument": "flute"}).json()

    musicians = f"/bands/{created['id']}/musicians"
    assert berta.get(musicians).status_code == 404
    assert berta.post(musicians, json={"email": "berta@banda.org", "instrument": "flute"}).status_code == 404
    assert berta.delete(f"{musicians}/{musician['id']}").status_code == 404
    assert berta.get("/me/bands").json() == {"bands": []}
    assert len(ana.get(musicians).json()["musicians"]) == 1


def test_a_musician_removed_or_whose_band_is_deleted_no_longer_sees_it(clients, outbox):
    ana, berta = clients
    first, second = _band(ana), ana.post("/bands", json=band(name="Banda juvenil")).json()
    removed = ana.post(f"/bands/{first['id']}/musicians", json={"email": "berta@banda.org", "instrument": "flute"}).json()
    ana.post(f"/bands/{second['id']}/musicians", json={"email": "berta@banda.org", "instrument": "percussion"})

    assert ana.delete(f"/bands/{first['id']}/musicians/{removed['id']}").status_code == 204
    assert [item["band"] for item in berta.get("/me/bands").json()["bands"]] == ["Banda juvenil"]
    ana.delete(f"/bands/{second['id']}")
    assert berta.get("/me/bands").json() == {"bands": []}


@pytest.mark.parametrize("body", [
    {"email": "no es un email", "instrument": "flute"},
    {"email": "carla@banda.org", "instrument": "tuba"},          # not in the band's template
    {"email": "carla@banda.org", "instrument": "flute", "part_number": 0},
    {"email": "carla@banda.org", "instrument": "flute", "part_number": 13},
])
def test_a_musician_is_invited_with_an_email_and_an_instrument_of_the_band(clients, outbox, body):
    ana, _ = clients
    created = _band(ana)
    assert ana.post(f"/bands/{created['id']}/musicians", json=body).status_code == 422
    assert outbox.sent == []


def test_a_musician_is_in_a_band_once(clients, outbox):
    ana, _ = clients
    created = _band(ana)
    body = {"email": "carla@banda.org", "instrument": "flute"}
    ana.post(f"/bands/{created['id']}/musicians", json=body)
    assert ana.post(f"/bands/{created['id']}/musicians", json={**body, "email": "CARLA@banda.org"}).status_code == 409


def test_without_mail_the_musician_is_invited_all_the_same(clients):
    ana, berta = clients
    saved = dict(app.dependency_overrides)
    app.dependency_overrides[get_mailer] = lambda: None
    try:
        created = _band(ana)
        assert ana.post(f"/bands/{created['id']}/musicians",
                        json={"email": "berta@banda.org", "instrument": "flute"}).status_code == 201
        assert len(berta.get("/me/bands").json()["bands"]) == 1
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(saved)


def test_in_production_a_musician_sees_the_band_once_the_email_is_confirmed(clients, outbox, monkeypatch):
    """Anyone could register a musician's email first: as with the evaluation campaigns, only a confirmed email counts."""
    ana, berta = clients
    created = _band(ana)
    ana.post(f"/bands/{created['id']}/musicians", json={"email": "berta@banda.org", "instrument": "flute"})
    monkeypatch.setenv("APP_ENV", "production")
    assert berta.get("/me/bands").json() == {"bands": []}


def test_a_director_who_plays_in_their_own_band_gets_no_notice(clients, outbox):
    ana, _ = clients
    created = _band(ana)
    assert ana.post(f"/bands/{created['id']}/musicians", json={"email": "ana@banda.org", "instrument": "flute"}).status_code == 201
    assert outbox.sent == []
    assert len(ana.get("/me/bands").json()["bands"]) == 1
