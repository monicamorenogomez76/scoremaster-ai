import json
import inspect
from pathlib import Path
from uuid import UUID

import pytest

from fastapi.testclient import TestClient
from music21 import stream, note

from backend.app.main import analyze_score, app
from backend.app.dependencies import get_analysis_repository

client = TestClient(app)


@pytest.fixture(autouse=True)
def isolated_repository():
    class TestRepository:
        def save(self, record):
            return record.analysis_id
    app.dependency_overrides[get_analysis_repository] = TestRepository
    yield
    app.dependency_overrides.pop(get_analysis_repository, None)


def test_analyze_handler_is_sync_for_threadpool_execution():
    assert not inspect.iscoroutinefunction(analyze_score)


def test_health_returns_ok():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_root_serves_upload_page():
    response = client.get("/")
    assert response.status_code == 200
    assert "ScoreMasterAI" in response.text
    # React renders the whole workspace; the page ships its mount point, bundle and engine.
    assert '<div id="root"></div>' in response.text
    assert "/static/frontend/assets/" in response.text
    assert "opensheetmusicdisplay" in response.text
    assert "JSON.stringify(data, null, 2)" not in response.text


def test_analyze_score_endpoint_returns_summary():
    score_path = Path(__file__).resolve().parents[2] / "test-scores" / "high_density.musicxml"

    with score_path.open("rb") as musicxml_file:
        response = client.post(
            "/analyze",
            files={"file": ("high_density.musicxml", musicxml_file, "application/xml")},
            data={"band_profile": json.dumps({"Flute": 1, "Clarinet": 1})},
        )

    assert response.status_code == 200
    payload = response.json()
    assert UUID(payload['analysis_id']).version == 4
    assert payload["title"]
    assert payload["difficulty"]["overall_score"] >= 0
    assert payload["tempo"]["tempo_mark_count"] == 0
    assert payload["band_fit"]["status"] in {"ok", "warning", "critical"}
    assert "segments" in payload["rehearsal_plan"]


def test_analyze_accepts_mxl_files(tmp_path):
    score = stream.Score()
    part = stream.Part()
    melody = stream.Measure(number=1)
    melody.append(note.Note("C4", quarterLength=1))
    melody.append(note.Note("D4", quarterLength=1))
    part.append(melody)
    score.append(part)

    score_path = tmp_path / "example.mxl"
    score.write("mxl", fp=score_path)

    response = client.post(
        "/analyze",
        files={"file": ("example.mxl", score_path.read_bytes(), "application/vnd.recordare.musicxml")},
        data={"band_profile": json.dumps({"Part": 1}), "total_minutes": 30},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["title"] or payload["parts"]


def test_analyze_accepts_compressed_score_named_musicxml(tmp_path):
    score = stream.Score()
    part = stream.Part()
    measure = stream.Measure(number=1)
    measure.append(note.Note("C4", quarterLength=1))
    part.append(measure)
    score.append(part)
    score_path = tmp_path / "compressed.mxl"
    score.write("mxl", fp=score_path)
    mislabeled_path = tmp_path / "compressed.musicxml"
    score_path.rename(mislabeled_path)

    response = client.post(
        "/analyze",
        files={"file": (mislabeled_path.name, mislabeled_path.read_bytes(), "application/xml")},
        data={"band_profile": "{}", "total_minutes": 60},
    )

    assert response.status_code == 200
    assert response.json()["parts"]


def test_analyze_accepts_musicxml_with_xml_extension(tmp_path):
    score = stream.Score()
    part = stream.Part()
    melody = stream.Measure(number=1)
    melody.append(note.Note("C4", quarterLength=1))
    part.append(melody)
    score.append(part)

    score_path = tmp_path / "example.xml"
    score.write("musicxml", fp=score_path)

    response = client.post(
        "/analyze",
        files={"file": ("example.xml", score_path.read_bytes(), "application/xml")},
        data={"band_profile": json.dumps({"Part": 1})},
    )

    assert response.status_code == 200


def test_analyze_rejects_non_musicxml_xml_files():
    response = client.post(
        "/analyze",
        files={"file": ("notes.xml", b"<notes><note>C4</note></notes>", "application/xml")},
    )

    assert response.status_code == 400
    assert "MusicXML" in response.json()["detail"]


def test_the_tab_icon_carries_its_version():
    """2026-10-27: after the new logo was deployed the tab kept the old icon: browsers keep a page's icon apart and
    seldom ask for the same address again. The link carries the icon's version; change it when the icon changes
    (v=3: the arcs in steel, 2026-12-29)."""
    page = client.get("/").text
    assert 'rel="icon" href="/static/brand.svg?v=3"' in page
    assert client.get("/static/brand.svg?v=3").status_code == 200


def test_the_page_is_revalidated_and_the_fingerprinted_assets_are_kept():
    """2026-10-15: after a deploy the browser kept the previous page, whose script still showed «Crear
    campaña» to the demo (the server refused it). The page is always revalidated; the built files carry a
    hash in their name, so they never change and can be kept for a year."""
    page = client.get("/")
    assert page.headers["cache-control"] == "no-cache"
    built = next((Path(__file__).resolve().parents[1] / "app" / "static" / "frontend" / "assets").glob("index-*.js"))
    asset = client.get("/static/frontend/assets/" + built.name)
    assert asset.status_code == 200 and asset.headers["cache-control"] == "public, max-age=31536000, immutable"
    other = client.get("/static/frontend/index.html")
    assert other.headers.get("cache-control") != "public, max-age=31536000, immutable"


def test_only_frames_may_show_a_local_file():
    """The director's own PDF beside the score (2026-11-05) needs blob: in frames; nothing else may load from it."""
    from backend.app.main import CONTENT_SECURITY_POLICY
    rules = dict(rule.split(" ", 1) for rule in CONTENT_SECURITY_POLICY.split("; ") if " " in rule)
    assert "blob:" in rules["frame-src"]
    assert rules["object-src"] == "'none'"
    assert "blob:" not in rules.get("script-src", "") and "blob:" not in rules["default-src"]
