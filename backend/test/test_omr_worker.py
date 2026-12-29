"""The PDF reader run by GitHub Actions in its private repository (scoremaster-omr; omr/worker.py,
decided 2026-10-27). ScoreMaster sends the job with a one-time token: the reader downloads the PDFs from ScoreMaster with it,
reads them page by page, tells its progress and sends back the work's MusicXML, or why it failed. The reading of a
page and ScoreMaster are faked here: the tests never run copista nor call the network."""
import base64
import gzip
import json
import os
import re
import shutil
import time

import httpx
import pytest

import omr.worker as worker
from backend.test.test_omr_merge import page

TOKEN = "one-time-token-of-the-import"
PDF = b"%PDF-1.7 fake"
BASE = "https://scoremaster.test/omr/imports/7"


def payload(kind="score", names=("obra.pdf",)):
    return {"kind": kind, "title": "Obra", "token": TOKEN, "callback": BASE,
            "files": [{"name": name, "url": f"{BASE}/files/{index}"} for index, name in enumerate(names)]}


@pytest.fixture
def scoremaster():
    """ScoreMaster as the reader sees it: the PDFs to download and what the reader reports."""
    seen = {"progress": [], "result": None, "auth": set(), "files": {}, "folders": [], "pages": {}}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"].add(request.headers.get("authorization"))
        path = request.url.path
        if request.method == "GET" and "/files/" in path:
            return httpx.Response(200, content=seen["files"].get(path, PDF))
        if "/pages/" in path:
            place = tuple(int(number) for number in path.rsplit("/", 2)[1:])
            if request.method == "PUT":
                seen["pages"][place] = request.content
                return httpx.Response(204)
            found = seen["pages"].get(place)
            return httpx.Response(200, content=found) if found else httpx.Response(404)
        if path.endswith("/progress"):
            seen["progress"].append(json.loads(request.content))
            return httpx.Response(204)
        if path.endswith("/result"):
            seen["result"] = json.loads(request.content)
            finished = seen["result"].get("prepared", {}).get("musicxml_gz")
            if finished:
                # What it is once opened: the tests look at the work, sent as it was read or finished here.
                seen["result"]["musicxml"] = gzip.decompress(base64.b64decode(finished)).decode()
            return httpx.Response(202)
        return httpx.Response(404)

    seen["client"] = httpx.Client(transport=httpx.MockTransport(handler))
    return seen


def run(scoremaster, data, fail_on=None, pages=2):
    def read_page(pdf_path, number, out_dir):
        scoremaster["folders"].append(os.path.dirname(pdf_path))
        if fail_on == number:
            raise RuntimeError("copista failed")
        return page(1, 2, "C" if number == 1 else "D")

    return worker.run(data, client=scoremaster["client"], read_page=read_page, count_pages=lambda path: pages)


def test_a_score_is_read_and_sent_back_with_the_one_time_token(scoremaster):
    assert run(scoremaster, payload()) == 0
    assert scoremaster["auth"] == {"Bearer " + TOKEN}
    assert scoremaster["progress"][-1] == {"pages_done": 2, "pages_total": 2, "stage": "joining"}
    assert "<part-name>Parte 1</part-name>" in scoremaster["result"]["musicxml"]
    assert not any(os.path.exists(folder) for folder in scoremaster["folders"]), "the PDFs are deleted"


def test_the_parts_of_several_pdfs_are_named_after_their_files(scoremaster):
    run(scoremaster, payload("parts", ("Flauta 1.pdf", "Trombón 1.pdf")))
    musicxml = scoremaster["result"]["musicxml"]
    assert "<part-name>Flauta 1</part-name>" in musicxml and "<part-name>Trombón 1</part-name>" in musicxml


def test_a_page_without_music_is_skipped_and_nothing_is_kept(scoremaster, capsys):
    """Covers and text pages are common (2026-10-28): the page is skipped and said in the log, the rest is the work."""
    assert run(scoremaster, payload("parts", ("Flauta 1.pdf",)), fail_on=2) == 0
    assert "<part-name>Flauta 1</part-name>" in scoremaster["result"]["musicxml"]
    assert "Archivo 1, página 2 sin música" in capsys.readouterr().out
    assert not any(os.path.exists(folder) for folder in scoremaster["folders"])


def test_what_is_not_a_pdf_or_too_long_is_refused(scoremaster):
    scoremaster["files"][f"/omr/imports/7/files/0"] = b"<score-partwise/>"
    run(scoremaster, payload())
    assert scoremaster["result"] == {"error": "obra.pdf no es un PDF."}
    scoremaster["files"].clear()
    run(scoremaster, payload(), pages=worker.MAX_PAGES + 1)
    assert scoremaster["result"] == {"error": f"Se leen hasta {worker.MAX_PAGES} páginas por obra."}


def test_the_token_never_reaches_the_log_unmasked(scoremaster, capsys):
    run(scoremaster, payload())
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "::add-mask::" + TOKEN, "GitHub hides it in the rest of the log"
    assert not any(TOKEN in line for line in lines[1:])


def test_the_job_is_read_from_github_s_event_file_never_from_the_environment(monkeypatch, tmp_path):
    """GitHub prints every variable of a step in its log: the job, with its token, comes from the event file
    (2026-10-27, the token of a reading showed in the log)."""
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"action": "read-pdf", "client_payload": payload()}))
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.delenv("OMR_PAYLOAD", raising=False)
    assert worker.payload_from_environment() == payload()
    event.write_text(json.dumps({"client_payload": {**payload(), "callback": "http://elsewhere.test/x"}}))
    with pytest.raises(ValueError):
        worker.payload_from_environment()   # only https callbacks


def test_why_copista_failed_reaches_the_log_without_the_token(scoremaster, capsys):
    def read_page(pdf_path, number, out_dir):
        raise worker.PageFailed("Traceback (most recent call last):\n  ...\nValueError: no staves found on the page")

    worker.run(payload("parts", ("Flauta 1.pdf",)), client=scoremaster["client"], read_page=read_page,
               count_pages=lambda path: 1)
    out = capsys.readouterr().out
    assert "ValueError: no staves found on the page" in out
    assert scoremaster["result"] == {"error": "No se encontró música en el PDF."}


# «Detectar solo» (2026-10-28): band PDFs usually bring the score and the parts in one file, in either order. Each page
# is told by its look: many staves per system is the score, one or two a part, none a cover or text page (skipped).
# When there are parts with their instrument named in the PDF's text, the work comes from them (copista reads them
# better and they say their instrument); otherwise from the score.
def run_auto(scoremaster, pages, files=("Paco el barba (Score-parts).pdf",)):
    """pages: (staves, text) of each page of each file; staves 0 is a page copista cannot read."""
    def read_page(pdf_path, number, out_dir):
        staves, _ = pages[number - 1]
        if not staves:
            raise worker.PageFailed("ValueError: no staves found on the page")
        return page(staves, 2, "C")

    return worker.run(payload("auto", files), client=scoremaster["client"], read_page=read_page,
                      count_pages=lambda path: len(pages), page_text=lambda path, number: pages[number - 1][1])


def part_names(musicxml: str) -> list[str]:
    from xml.etree import ElementTree as ET
    return [item.findtext("part-name") for item in ET.fromstring(musicxml.encode()).find("part-list")]


def test_a_pdf_with_score_and_parts_gives_the_work_of_its_score_named_by_its_parts(scoremaster, capsys):
    pages = [(0, "PACO EL BARBA\nPasodoble"), (12, "Paco el barba\nFl.\nCl."), (12, "2\nFl."),
             (1, "Paco el barba\nFlauta 1\nPasodoble"), (1, "Flauta 1    2"), (1, "Paco el barba\nTrombón 1")]
    assert run_auto(scoremaster, pages) == 0
    assert part_names(scoremaster["result"]["musicxml"])[:2] == ["Flauta 1", "Trombón 1"]
    log = capsys.readouterr().out
    assert "La obra se saca de la partitura general (2 páginas), comprobada con 2 particellas." in log
    assert "página 1 sin música" in log


def test_parts_before_the_score_are_found_too(scoremaster):
    pages = [(1, "Clarinete en Si♭ 1"), (1, "Saxofón alto"), (12, "Score"), (12, "")]
    run_auto(scoremaster, pages)
    assert part_names(scoremaster["result"]["musicxml"])[:2] == ["Clarinete en Si♭ 1", "Saxofón alto"]


def test_without_instrument_names_the_score_is_used(scoremaster):
    pages = [(12, ""), (12, ""), (1, ""), (1, "")]
    run_auto(scoremaster, pages)
    assert part_names(scoremaster["result"]["musicxml"]) == [f"Parte {n}" for n in range(1, 13)]


def test_the_list_of_instruments_of_a_score_is_no_part(scoremaster, capsys):
    # «Three movements for an imaginary city», 2026-11-05: the list begins with «Piccolo» and copista finds a staff on
    # the pages around it. The work came out as one part of 4 pages, without its 39 pages of score.
    instruments = "Piccolo\nFlute 1\nOboe 1\nBassoon 1\nClarinet (B♭) 1\nHorn (F) 1\nTrumpet (B♭) 1\nTuba"
    pages = [(1, "Title\nfor Wind Orchestra"), (1, ""), (1, instruments), (1, ""), (1, "A biography"), (1, ""),
             (12, ""), (12, "")]
    run_auto(scoremaster, pages)
    assert scoremaster["result"]["source"] == "score"
    assert len(part_names(scoremaster["result"]["musicxml"])) == 12
    assert "La obra se saca de la partitura general: 2 páginas." in capsys.readouterr().out


def test_a_pdf_with_only_parts_named_in_its_text(scoremaster):
    pages = [(1, "Trompeta en Si♭ 1"), (1, ""), (2, "Percusión\nCaja y bombo")]
    run_auto(scoremaster, pages)
    assert part_names(scoremaster["result"]["musicxml"]) == ["Trompeta en Si♭ 1", "Percusión 1", "Percusión 2"]


def test_with_named_parts_a_page_without_a_name_before_them_is_left_out(scoremaster):
    """A cover with a few notes («Paco el barba», 2026-10-28) is no part when the others say their instrument."""
    pages = [(1, "PACO EL BARBA\nMarxa Mora"), (1, "Tuba"), (1, "Trombone 1")]
    run_auto(scoremaster, pages)
    assert part_names(scoremaster["result"]["musicxml"]) == ["Tuba", "Trombone 1"]


def test_a_pdf_without_music_says_so(scoremaster):
    run_auto(scoremaster, [(0, "Índice"), (0, "Notas")])
    assert scoremaster["result"] == {"error": "No se encontró música en el PDF."}


def test_an_instrument_name_is_the_short_line_that_names_one():
    assert worker.instrument_name("PACO EL BARBA\nPasodoble para banda\nClarinete en Si♭ 2\nJ. Pérez") == "Clarinete en Si♭ 2"
    assert worker.instrument_name("Concierto para clarinete y banda\nFl. 1") == "Fl. 1"
    assert worker.instrument_name("Bb Clarinet 3            2") == "Bb Clarinet 3"
    assert worker.instrument_name("Paco el barba\nPasodoble") is None
    # A PDF printed with PDFCreator (2026-10-28, «Paco el barba»): the name shares its line with other text, far apart.
    assert worker.instrument_name(' Paco " El Barba"\n Horn in F 1                         (Massanassa)') == "Horn in F 1"
    assert worker.instrument_name("Platos                 Capitanía 2011 Filá Ibn Al Abbar") == "Platos"
    assert worker.instrument_name("Timpani            Capitanía 2011") == "Timpani"


# Faster (2026-10-28): with named parts, the score's pages are told by their text and read after the parts. Since
# 2026-11-17 they are always read: the score is the work when its parts agree with it.
def test_with_named_parts_the_score_pages_are_read_after_them(scoremaster):
    read = []
    pages = [(0, "PACO EL BARBA"), (12, "Fl.\nOb.\nCl. 1\nCl. 2\nSax. A.\nTpt. 1\nTbn.\nTuba"), (12, "Fl.\nCl.\nTpt.\nTbn.\nTuba"),
             (1, "Paco el barba\nFlauta 1"), (1, "Trombón 1")]

    def read_page(pdf_path, number, out_dir):
        read.append(number)
        staves, _ = pages[number - 1]
        if not staves:
            raise worker.PageFailed("no staves")
        return page(staves, 2, "C")

    worker.run(payload("auto"), client=scoremaster["client"], read_page=read_page, count_pages=lambda path: len(pages),
               page_text=lambda path, number: pages[number - 1][1])
    assert read == [1, 4, 5, 2, 3], "the score's pages (2 and 3), told by their text, come last"
    assert part_names(scoremaster["result"]["musicxml"])[:2] == ["Flauta 1", "Trombón 1"], "the score, named by its parts"
    assert scoremaster["progress"][-1] == {"pages_done": 5, "pages_total": 5, "stage": "joining"}


def test_a_score_page_is_told_by_the_instruments_written_beside_its_staves():
    assert worker.looks_like_score("Fl.\nOb.\nCl. 1\nCl. 2\nTpt.")
    assert not worker.looks_like_score("Paco el barba\nConcierto para clarinete y banda\nClarinete en Si♭ 1")
    assert not worker.looks_like_score("")


# The reader names the parts with ScoreMaster's catalog and the names the account confirmed (2026-10-28), and the score
# and the parts help each other: the score's staves take the names written beside them, and a part copista cannot read
# comes from its staff in the score.
def catalog_server(scoremaster, learned=("fiscornio",)):
    from backend.domain.instrument_catalog import seed_instruments
    handler = scoremaster["client"]._transport.handler

    def with_catalog(request):
        if request.url.path.endswith("/instruments"):
            return httpx.Response(200, json={"instruments": list(seed_instruments()), "learned": list(learned)})
        return handler(request)

    scoremaster["client"] = httpx.Client(transport=httpx.MockTransport(with_catalog))


def run_pages(scoremaster, pages, kind="auto"):
    read = []

    def read_page(pdf_path, number, out_dir):
        read.append(number)
        staves, _ = pages[number - 1]
        if not staves:
            raise worker.PageFailed("ValueError: no staves found on the page")
        return page(staves, 2, "C")

    worker.run(payload(kind), client=scoremaster["client"], read_page=read_page, count_pages=lambda path: len(pages),
               page_text=lambda path, number: pages[number - 1][1])
    return read


def test_the_parts_are_named_with_the_catalog_and_the_names_the_account_confirmed(scoremaster):
    catalog_server(scoremaster)
    pages = [(1, "Concierto para clarinete y banda\nRequint"), (1, "Fiscornio 1"), (1, "Bombardí")]
    run_pages(scoremaster, pages)
    assert part_names(scoremaster["result"]["musicxml"]) == ["Requint", "Fiscornio 1", "Bombardí"]


def test_without_the_catalog_the_reader_keeps_its_own_list(scoremaster):
    pages = [(1, "Flauta 1"), (1, "Requint")]
    run_pages(scoremaster, pages)
    assert part_names(scoremaster["result"]["musicxml"]) == ["Flauta 1"], "«Requint» is not in its short list"


def test_the_score_s_staves_take_the_names_written_beside_them(scoremaster):
    catalog_server(scoremaster)
    run_pages(scoremaster, [(4, "PACO EL BARBA\nFlauta\nRequint\nFiscornio 1\nTuba"), (4, "2")])
    assert part_names(scoremaster["result"]["musicxml"]) == ["Flauta", "Requint", "Fiscornio 1", "Tuba"]
    run_pages(scoremaster, [(4, "Flauta\nTuba"), (4, "")])
    assert part_names(scoremaster["result"]["musicxml"]) == [f"Parte {n}" for n in range(1, 5)], "not one name per staff"


def test_names_repeated_beside_a_score_are_not_one_per_staff(scoremaster):
    """«Arabian Dances» page 4 (2026-11-20): its long names take two lines («E♭ Baritone» and «Saxophone») and its
    percussion lists what each plays, so the names that matched the catalog were as many as its staves by chance."""
    catalog_server(scoremaster)
    run_pages(scoremaster, [(4, "Saxophone\nTimpani\nTuba\nTimpani"), (4, "")])
    assert part_names(scoremaster["result"]["musicxml"]) == [f"Parte {n}" for n in range(1, 5)]


def test_a_part_copista_cannot_read_comes_from_its_staff_in_the_score(scoremaster, capsys):
    catalog_server(scoremaster)
    pages = [(4, "Flauta\nClarinete\nTrompeta 1\nTuba"), (1, "Flauta"), (1, "Clarinete"), (0, "Trompeta 1"), (1, "Tuba")]
    read = run_pages(scoremaster, pages)
    assert read == [2, 3, 4, 5, 1], "the score is read only when a part is missing"
    assert part_names(scoremaster["result"]["musicxml"]) == ["Flauta", "Clarinete", "Trompeta 1", "Tuba"]
    assert "La parte 3 sale de la partitura general" in capsys.readouterr().out


def test_an_unnamed_score_is_named_by_the_parts_read(scoremaster, capsys):
    catalog_server(scoremaster)
    pages = [(4, ""), (1, "Flauta"), (1, "Clarinete"), (0, "Trompeta 1"), (1, "Tuba")]
    run_pages(scoremaster, pages)
    assert part_names(scoremaster["result"]["musicxml"]) == ["Flauta", "Clarinete", "Trompeta 1", "Tuba"], "by position"
    pages = [(5, ""), (1, "Flauta"), (1, "Clarinete"), (0, "Trompeta 1"), (1, "Tuba")]
    run_pages(scoremaster, pages)
    assert part_names(scoremaster["result"]["musicxml"]) == ["Flauta", "Clarinete", "Tuba", "Parte 4", "Parte 5"], \
        "the score is the work: its staves take the names of the parts read, the others keep their number"


# A score may be printed in C (2026-10-29): ScoreMaster transposes the parts, never a score whose page says it is in C.
def test_the_reader_says_where_the_work_came_from_and_whether_the_score_is_in_c(scoremaster):
    run_pages(scoremaster, [(4, "SCORE IN C\nFlauta\nClarinete\nTrompeta 1\nTuba"), (4, "2")])
    assert (scoremaster["result"]["source"], scoremaster["result"]["concert_pitch"]) == ("score", True)
    run_pages(scoremaster, [(4, "Guion\nFlauta\nClarinete\nTrompeta 1\nTuba"), (4, "")])
    assert (scoremaster["result"]["source"], scoremaster["result"]["concert_pitch"]) == ("score", False)
    run_pages(scoremaster, [(4, "Partitura en Do"), (1, "Flauta"), (1, "Trombón 1")])
    assert (scoremaster["result"]["source"], scoremaster["result"]["concert_pitch"]) == ("score", True), "the score first, always"


def test_a_page_in_c_is_told_by_its_text():
    for text in ("Score in C", "C Score", "GUIÓN EN DO", "Partitura en Do", "Concert pitch", "Sonidos reales"):
        assert worker.at_concert_pitch(text), text
    for text in ("Transposed score", "Trumpet in C", "Fl.\nCl. en Do", ""):
        assert not worker.at_concert_pitch(text), text


# copista skips the multi-measure rests of the parts (2026-10-29, «Paco el barba»). Parts of different lengths are the
# sign: the score's pages are read too, and each part gets back its rests from its staff.
def test_with_parts_of_different_lengths_the_score_is_the_work(scoremaster, capsys):
    from backend.test.test_omr_merge import contents, work
    catalog_server(scoremaster)
    score = work(list("rrrrqhqhe"), list("hhhhqqqqh"), list("qqqqqqqqq"), list("eeeeeeeee"))
    pages = {1: (score, "Flauta\nTuba\nClarinete\nTrompeta 1"), 2: (work(list("rqhqhe")), "Flauta"),
             3: (work(list("hhhhqqqqh")), "Tuba")}
    read = []

    def read_page(pdf_path, number, out_dir):
        read.append(number)
        return pages[number][0]

    worker.run(payload("auto"), client=scoremaster["client"], read_page=read_page, count_pages=lambda path: len(pages),
               page_text=lambda path, number: pages[number][1])
    assert read == [2, 3, 1], "the score is read after the parts, because they differ in length"
    musicxml = scoremaster["result"]["musicxml"].encode()
    from omr.merge import staff_of
    assert contents(staff_of(musicxml, 0)) == list("rrrrqhqhe") and contents(staff_of(musicxml, 1)) == list("hhhhqqqqh")
    assert "coinciden en el 100%" in capsys.readouterr().out, "the rests the parts lost are no disagreement"


# copista reads no tempo (2026-11-01, «Paco el barba», a moorish march at crotchet = 50, sounded at the default 120).
# A digital PDF writes it as text: «q = 50» in the music fonts of Finale and Sibelius (q crotchet, h minim, e quaver).
def test_the_tempo_is_read_from_the_page_text():
    assert worker.tempo_from_text("Paco el barba\n      Marxa Mora q = 50\n Piccolo") == (50, 1.0)
    assert worker.tempo_from_text("Allegro ♩= 120") == (120, 1.0)
    assert worker.tempo_from_text("Lento h = 60") == (60, 2.0)
    assert worker.tempo_from_text("q. = 80") == (80, 1.5)
    assert worker.tempo_from_text("e=144") == (144, 0.5)
    for text in ("Capitanía 2011 Filá Ibn Al Abbar", "Tempo = 50", "q = 5", "", "Clarinete 1 = 2"):
        assert worker.tempo_from_text(text) is None, text


def test_the_work_takes_the_tempo_written_on_its_pages(scoremaster):
    from backend.parsers.musicxml_parser import parse_musicxml
    run_pages(scoremaster, [(1, "Paco el barba\nMarxa Mora q = 50\nFlauta"), (1, "Marxa Mora q = 50\nTuba")])
    musicxml = scoremaster["result"]["musicxml"]
    assert musicxml.count('<sound tempo="50"') == 1, "once, at the start of the work"
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".musicxml") as file:
        file.write(musicxml.encode())
        file.flush()
        [mark] = parse_musicxml(file.name).tempo_marks
    assert (mark.measure_number, mark.beats_per_minute, mark.beat_unit_quarters) == (1, 50, 1.0)
    run_pages(scoremaster, [(1, "Flauta"), (1, "Tuba")])
    assert "<sound tempo" not in scoremaster["result"]["musicxml"], "without a tempo written, none is made up"


def test_a_band_pdf_with_its_score_and_every_part_fits():
    """«Arabian Dances» (2026-11-01): score and parts in one PDF of 112 pages were refused at 80; a set of parts of 176
    pages, at 160 (2026-12-01). The parts' pages take about 5 s each (43 in three minutes and a half, 2026-11-26), so 300
    stay well within the job's 60 minutes."""
    assert worker.MAX_PAGES == 300


# The reader's repository is public (2026-11-01): anyone can read the log of a reading, so it says what happened and never
# which work it was. ScoreMaster still gets the names of the files and parts; only the log goes without them.
def test_the_log_names_no_file_nor_part(scoremaster, capsys):
    from backend.test.test_omr_merge import work
    catalog_server(scoremaster)
    score = work(list("rrrrqhqhe"), list("hhhhqqqqh"), list("qqqqqqqqq"), list("eeeeeeeee"))
    pages = {1: (None, "Mi obra secreta\nFlauta\nClarinete\nTrompeta 1\nTuba"), 2: (score, "Flauta\nClarinete\nTrompeta 1\nTuba"),
             3: (work(list("rqhqhe")), "Flauta"), 4: (None, "Trompeta 1"), 5: (work(list("hhhhqqqqh")), "Tuba")}

    def read_page(pdf_path, number, out_dir):
        if pages[number][0] is None:
            raise worker.PageFailed("ValueError: no staves found on the page")
        return pages[number][0]

    data = payload("auto", ("Mi obra secreta (Score-parts).pdf",))
    data["title"] = "Mi obra secreta"
    worker.run(data, client=scoremaster["client"], read_page=read_page, count_pages=lambda path: len(pages),
               page_text=lambda path, number: pages[number][1])
    log = capsys.readouterr().out
    for name in ("Mi obra secreta", "Score-parts", "Flauta", "Clarinete", "Trompeta", "Tuba"):
        assert name not in log, name
    assert "Archivo 1, página 1 sin música" in log and "coinciden en el" in log
    assert {"Flauta", "Tuba"} <= set(part_names(scoremaster["result"]["musicxml"])), "ScoreMaster gets the names"


def test_a_refused_file_is_named_to_scoremaster_and_numbered_in_the_log(scoremaster, capsys):
    scoremaster["files"]["/omr/imports/7/files/0"] = b"<score-partwise/>"
    run(scoremaster, payload("parts", ("Mi obra secreta.pdf",)))
    assert scoremaster["result"] == {"error": "Mi obra secreta.pdf no es un PDF."}
    log = capsys.readouterr().out
    assert "Mi obra secreta" not in log and "El archivo 1 no es un PDF." in log


# «Arabian Dances» (2026-11-01): the first page of each part says «Flute 1» and the next ones carry the header «Arabian
# Dances - Fl. 1», with cues of other instruments («Hn.», «B. Sax.») among the staves. The reader took 65 parts for 33
# and the score pages padded each half with hundreds of rests.
MUSIC = "\n".join("     œ œ œ œ   ˙   w    " for _ in range(10))


def test_the_name_of_a_part_is_in_its_header_without_the_title_before_it():
    assert worker.instrument_name("Arabian Dances - Fl. 1\n" + MUSIC) == "Fl. 1"
    assert worker.instrument_name("Arabian Dances- Perc. 2\n" + MUSIC) == "Perc. 2"
    assert worker.instrument_name("Arabian Dances - B. Cl.\n" + MUSIC + "\n       Hn.") == "B. Cl.", "a cue is no name"
    assert worker.instrument_name("Flute 1\n\n        ARABIAN DANCES\n     BRIAN BALMAGES\n" + MUSIC) == "Flute 1"


def test_the_pages_of_a_part_stay_together_under_its_abbreviated_header():
    for full, short in (("Flute 1", "Arabian Dances - Fl. 1"), ("F Horn 1", "Arabian Dances - Hn. 1"),
                        ("Trombone 2", "Arabian Dances - Tbn. 2"), ("B≤ Trumpet 3", "Arabian Dances - Tpt. 3"),
                        ("E≤ Alto Saxophone 1", "Arabian Dances - A. Sax. 1"), ("Percussion 2", "Arabian Dances- Perc. 2"),
                        ("B≤ Bass Clarinet", "Arabian Dances - B. Cl."), ("Timpani", "Arabian Dances - Timp./Shkr.")):
        assert worker.same_part(full, worker.instrument_name(short + "\n" + MUSIC)), (full, short)
    for left, right in (("Flute 1", "Fl. 2"), ("Flute 1", "Ob. 1"), ("Percussion 1", "Perc. 2"), ("Trombone 1", "Tpt. 1")):
        assert not worker.same_part(left, right), (left, right)


def test_a_part_of_several_pages_is_one_part(scoremaster):
    pages = [(12, "Fl.\nOb.\nCl.\nTpt.\nTbn."), (12, "Fl.\nOb.\nCl.\nTpt.\nTbn."),
             (1, "Flute 1\n\n    ARABIAN DANCES\n" + MUSIC), (1, "Arabian Dances - Fl. 1\n" + MUSIC),
             (1, "F Horn 1\n\n    ARABIAN DANCES\n" + MUSIC),
             (1, "Arabian Dances - Hn. 1\n" + MUSIC + "\n     B. Sax."),
             (1, "Percussion 1\n" + MUSIC), (1, "Arabian Dances - Perc. 1\nSus. Cym.\nTri.\nTamb.\nBass Drum\n" + MUSIC)]
    read = run_pages(scoremaster, pages)
    assert part_names(scoremaster["result"]["musicxml"])[:3] == ["Flute 1", "F Horn 1", "Percussion 1"]
    assert 8 in read, "a part page naming several percussion instruments is no score page among the parts"
    assert read[-2:] == [1, 2], "the score's pages, together, are set apart and read last"


def test_the_first_page_of_a_part_names_it_in_its_first_lines():
    assert worker.instrument_name("E≤ Baritone\nSaxophone\n     ARABIAN DANCES\n" + MUSIC) == "E≤ Baritone Saxophone"
    assert worker.instrument_name("E≤ Contra Alto\nClarinet\n     ARABIAN DANCES\n" + MUSIC) == "E≤ Contra Alto Clarinet"
    assert worker.instrument_name("Percussion 1\n(Marimba, Low Tom,\nFinger Cymbals,\nSuspended Cymbal)   ARABIAN DANCES\n"
                                  + MUSIC) == "Percussion 1", "the instruments it plays are no name"


def test_two_versions_of_one_part_stay_apart(scoremaster):
    """«Baritone/ Euphonium» in bass clef and «Baritone T.C.» in treble clef are two parts of one line: each first page
    starts its part, and the pages after them follow theirs."""
    texts = [("Baritone/\nEuphonium\n    ARABIAN DANCES\n" + MUSIC), ("Arabian Dances - Bar./ Euph.\n" + MUSIC),
             ("Baritone T.C.\n    ARABIAN DANCES\n" + MUSIC), ("Arabian Dances - Bar. T.C.\n" + MUSIC)]
    groups = worker._parts_of([(b"x", text) for text in texts])
    assert [(name, len(found)) for name, found, _ in groups] == [("Baritone/ Euphonium", 2), ("Baritone T.C.", 2)]


def test_a_part_whose_pages_name_it_in_another_way_stays_one_part():
    """«Diabolus» (2026-12-01): the first page says «Clarinete 2º» and the others «Clarinete en Sib 2», each at its top as a
    first page does. They were two parts starting together, and the second sounded over the first."""
    from backend.domain.instrument_catalog import seed_instruments
    saved = worker.catalog
    worker.catalog = worker.Catalog({"instruments": list(seed_instruments()), "learned": []})
    try:
        texts = ["Clarinete 2º\n      DIABOLUS\n" + MUSIC, "Clarinete en Sib 2\n2\n" + MUSIC, "Clarinete en Sib 2\n" + MUSIC]
        groups = worker._parts_of([(b"x", text) for text in texts])
        assert [(name, len(found)) for name, found, _ in groups] == [("Clarinete 2º", 3)]
        others = ["Clarinete en Sib 1\n" + MUSIC, "Clarinete en Sib 2\n" + MUSIC, "Flauta 1ª\n" + MUSIC, "Flautas 1 2\n" + MUSIC]
        assert len(worker._parts_of([(b"x", text) for text in others])) == 4, "another player or another staff: its own part"
        keys = ["Bombardino in C\n" + MUSIC, "Bombardino Bb\n" + MUSIC, "Tuba in Bb\n" + MUSIC, "Tuba in Eb\n" + MUSIC]
        assert len(worker._parts_of([(b"x", text) for text in keys])) == 4, "another key: its own part"
        baritones = [("Baritone/\nEuphonium\n    ARABIAN DANCES\n" + MUSIC), ("Baritone T.C.\n    ARABIAN DANCES\n" + MUSIC)]
        assert len(worker._parts_of([(b"x", text) for text in baritones])) == 2
    finally:
        worker.catalog = saved


def test_with_the_catalog_the_flat_of_finale_s_font_is_read():
    from backend.domain.instrument_catalog import seed_instruments
    saved = worker.catalog
    worker.catalog = worker.Catalog({"instruments": list(seed_instruments()), "learned": []})
    try:
        assert worker.instrument_name("B≤ Clarinet 1\n    ARABIAN DANCES\n" + MUSIC) == "B≤ Clarinet 1"
        assert worker.instrument_name("Percussion 2\n(Suspended Cymbal,\nFrame Drum)\n" + MUSIC) == "Percussion 2"
        assert worker.same_part("B≤ Clarinet 1", "Cl. 1") and not worker.same_part("B≤ Clarinet 1", "Cl. 2")
    finally:
        worker.catalog = saved


def test_a_part_is_named_with_the_flat_sign():
    groups = worker._parts_of([(b"x", "B≤ Clarinet 1\n    ARABIAN DANCES\n" + MUSIC), (b"x", "Arabian Dances - Cl. 1\n" + MUSIC)])
    assert [(name, len(found)) for name, found, _ in groups] == [("B♭ Clarinet 1", 2)]


# The instrumentation page of a band PDF lists what each percussion part plays (2026-11-02, «Arabian Dances»), in two
# columns whose lines interleave; another page says how many players each needs.
INSTRUMENTATION = "\n".join([
    "                         Instrumentation",
    "    1 - Conductor's Score                 2 - Trombone 1",
    "    4 - Flute 1                           2 - Baritone/",
    "    1 - Oboe 1                                Euphonium",
    "    1 - Bassoon 1                         2 - Timpani/Shaker",
    "    4 - B≤ Clarinet 1                     2 - Percussion 1",
    "                                              Marimba",
    "    4 - B≤ Clarinet 2",
    "                                              Low Tom",
    "    2 - B≤ Bass Clarinet                      Suspended Cymbal",
    "    1 - E≤ Alto Saxophone 1               2 - Percussion 2",
    "                                              Suspended Cymbal",
    "    3 - B≤ Trumpet 1                          Frame Drum",
    "    Extra Parts: $3.50"])
PLAYERS = "Percussion is set up to work with 5 players.\nTimpani/Shaker — 1 player\nPercussion 1 — 1 player\nPercussion 2 — 2 players"


def test_the_percussion_of_each_part_is_read_from_the_instrumentation_page():
    assert worker.percussion_plan([INSTRUMENTATION, PLAYERS]) == {
        "Timpani/Shaker": {"instruments": ["Timpani", "Shaker"], "players": 1},
        "Percussion 1": {"instruments": ["Marimba", "Low Tom", "Suspended Cymbal"], "players": 1},
        "Percussion 2": {"instruments": ["Suspended Cymbal", "Frame Drum"], "players": 2}}
    assert worker.percussion_plan(["Flauta 1", "Percusión"]) == {}, "without the page, nothing is made up"


def test_the_work_declares_the_instruments_and_players_of_its_percussion(scoremaster):
    from backend.parsers.musicxml_parser import read_part_metadata
    pages = [(0, INSTRUMENTATION), (0, PLAYERS), (1, "Percussion 1\n" + MUSIC), (1, "Percussion 2\n" + MUSIC),
             (1, "Flute 1\n" + MUSIC)]
    run_pages(scoremaster, pages)
    metadata = {item.part_name: item for item in read_part_metadata(scoremaster["result"]["musicxml"].encode()).values()}
    assert metadata["Percussion 2"].players == 2
    assert {"Suspended Cymbal", "Frame Drum"} <= set(metadata["Percussion 2"].instrument_names)
    assert metadata["Percussion 1"].players == 1 and "Marimba" in metadata["Percussion 1"].instrument_names
    assert metadata["Flute 1"].players is None, "only the percussion it lists"


SCORE_PAGE = "\n".join([
    "                      2",
    "        Timp.",
    "                     ? b ..      œ œ œ",
    "        Shkr.",
    "                                   F",
    "       Perc. 1       & b ..      œ œ",
    "                                   p",
    "       Perc. 2       ÷   ..      ∑",
    "                     ÷   ..      œ",
    "       Perc. 3",
    "                     ÷   ..      ∑",
    "        Timp.",
    "                     ? b ..      œ œ",
    "       Perc. 1       & b ..      œ",
    "       Perc. 2       ÷   ..      ∑",
    "       Perc. 3       ÷   ..      ∑",
    "       Perc. 4       ÷   ..      ∑"])


def test_each_staff_of_a_score_page_takes_the_name_beside_it():
    """A name over two lines around its staff («Timp.» / «Shkr.») is one; the systems after the first repeat them; a
    staff of a group with one name for several («Tbns.») has none of its own; the percussion clef «÷» is no name."""
    assert worker.staff_labels(SCORE_PAGE, 5) == ["Timp. Shkr.", "Perc. 1", "Perc. 2", None, "Perc. 3"]
    assert worker.staff_labels(SCORE_PAGE, 7) is None, "the clefs of the page are not its staves"
    assert worker.staff_labels("Flauta\nClarinete", 2) is None


# Faster (2026-11-03): copista reads a page on one processor and GitHub's machine for public repositories has four, so
# the pages are read by several processes at once. Each reading keeps its page; a page copista cannot read stays failed.
def read_in_another_process(pdf_path, number, out_dir):
    if number == 3:
        raise worker.PageFailed("no staves")
    return f"<page {number} of {os.path.basename(pdf_path)}/>".encode()


def test_pages_are_read_by_several_processes_and_each_keeps_its_page():
    done = []
    pages = [("Obra", "/tmp/a.pdf", number) for number in range(1, 7)]
    read = worker.read_pages(pages, read_in_another_process, {"/tmp/a.pdf": "/tmp"}, workers=3,
                             on_done=lambda: done.append(1))
    assert [read[page] for page in pages if page[2] != 3] == [f"<page {n} of a.pdf/>".encode() for n in (1, 2, 4, 5, 6)]
    assert isinstance(read[pages[2]], worker.PageFailed) and "no staves" in str(read[pages[2]])
    assert len(done) == 6, "the progress is told after every page"
    assert worker.read_pages(pages, read_in_another_process, {"/tmp/a.pdf": "/tmp"}, workers=1, on_done=lambda: None) \
        .keys() == read.keys(), "one process reads the same"


def test_the_number_of_processes_fits_the_machine(monkeypatch):
    monkeypatch.delenv("OMR_PAGE_WORKERS", raising=False)
    monkeypatch.setattr(os, "cpu_count", lambda: 4)
    assert worker.page_workers() == 4, "one process of one processor each: the fastest on GitHub's four"
    monkeypatch.setattr(os, "cpu_count", lambda: 8)
    assert worker.page_workers() == 4, "never more than four models of copista in memory"
    monkeypatch.setattr(os, "cpu_count", lambda: 2)
    assert worker.page_workers() == 2
    monkeypatch.setenv("OMR_PAGE_WORKERS", "1")
    assert worker.page_workers() == 1


def die_on_two(pdf_path, number, out_dir):
    if number == 2 and os.environ.get("OMR_TEST_PARENT") != str(os.getpid()):
        os._exit(1)   # as the system kills a process out of memory
    return f"<page {number}/>".encode()


def test_a_process_that_dies_leaves_its_pages_to_be_read_one_after_another(monkeypatch, capsys):
    monkeypatch.setenv("OMR_TEST_PARENT", str(os.getpid()))
    pages = [("Obra", "/tmp/a.pdf", number) for number in range(1, 5)]
    read = worker.read_pages(pages, die_on_two, {"/tmp/a.pdf": "/tmp"}, workers=2, on_done=lambda: None)
    assert read[pages[1]] == b"<page 2/>", "read again in this process"
    assert len(read) == 4 and "se leen de una en una" in capsys.readouterr().out


# --- the work is prepared here (2026-11-04), so that Render does not read it again with its tenth of a CPU --------------

FINAL = b"<score-partwise>as ScoreMaster keeps it</score-partwise>"


@pytest.fixture
def ready_catalog():
    from backend.domain.instrument_catalog import seed_instruments, use_catalog
    worker.catalog = worker.Catalog({"instruments": list(seed_instruments()), "learned": []})
    yield worker.catalog
    worker.catalog = worker.Catalog()
    use_catalog(None)


def preparing_reader(final=httpx.Response(200, json={"musicxml": FINAL.decode()})):
    """What the reader says to ScoreMaster when it prepares the work."""
    seen = {"final": [], "result": None}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/final"):
            seen["final"].append(json.loads(request.content))
            return final
        seen["result"] = json.loads(request.content)
        return httpx.Response(202)

    seen["client"] = httpx.Client(transport=httpx.MockTransport(handler))
    return seen


BODY = {"musicxml": "<score-partwise/>", "source": "score", "concert_pitch": False}


def test_the_work_is_finished_and_prepared_here_without_asking_scoremaster(ready_catalog, monkeypatch):
    # Render's 512 MB (2026-11-06): it ran out of memory opening a MusicXML of 12 MB. Compressed it is 347 KB.
    seen, asked = preparing_reader(), []
    monkeypatch.setattr("backend.parsers.prepare.finish_reading",
                        lambda *arguments: asked.append(arguments) or {"sha256": "a", "musicxml_gz": "x"})
    worker.catalog.learned_instruments = {"fiscornio": "flugelhorn.bb"}
    assert worker.prepared_work(seen["client"], BASE, BODY) == {"sha256": "a", "musicxml_gz": "x"}
    assert seen["final"] == [], "nothing goes to Render to be worked out"
    assert asked == [(BODY["musicxml"].encode(), {"fiscornio": "flugelhorn.bb"}, False, "score")]


def test_a_finished_work_goes_without_its_uncompressed_copy(monkeypatch):
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(202)
    monkeypatch.setattr(worker, "prepared_work", lambda client, callback, body: {"sha256": "a", "musicxml_gz": "x"})
    worker.send_result(httpx.Client(transport=httpx.MockTransport(handler)), BASE, BODY)
    assert sent == [{"source": "score", "concert_pitch": False, "prepared": {"sha256": "a", "musicxml_gz": "x"}}]


def test_a_finished_work_refused_is_sent_as_before(monkeypatch):
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(422 if "prepared" in sent[-1] else 202)
    monkeypatch.setattr(worker, "prepared_work", lambda client, callback, body: {"sha256": "a", "musicxml_gz": "x"})
    worker.send_result(httpx.Client(transport=httpx.MockTransport(handler)), BASE, BODY)
    assert sent[-1] == BODY


def test_without_scoremaster_s_catalog_nothing_is_prepared():
    """The audio depends on the catalog: prepared with another one it would not be what Render would prepare."""
    seen = preparing_reader()
    worker.catalog = worker.Catalog()
    assert worker.prepared_work(seen["client"], BASE, BODY) is None
    assert seen["final"] == []


def test_a_failed_preparation_is_told_without_its_message_and_stops_nothing(ready_catalog, monkeypatch, capsys):
    """The message of an error may carry a part's name, and the log is public."""
    def fail(*_):
        raise ValueError("Flauta de la obra secreta")
    monkeypatch.setattr("backend.parsers.prepare.finish_reading", fail)
    assert worker.prepared_work(preparing_reader()["client"], BASE, BODY) is None
    out = capsys.readouterr().out
    assert "ValueError" in out and "secreta" not in out


def test_an_older_workflow_without_the_parsers_reads_as_before(ready_catalog, monkeypatch):
    """Until the workflow is deployed again, its checkout brings only omr/ and backend/domain."""
    import sys
    monkeypatch.setitem(sys.modules, "backend.parsers.prepare", None)
    assert worker.prepared_work(preparing_reader()["client"], BASE, BODY) is None


def test_the_result_carries_what_was_prepared(scoremaster, monkeypatch):
    monkeypatch.setattr(worker, "prepared_work", lambda client, callback, body: {"sha256": "a"})
    assert run(scoremaster, payload()) == 0
    assert scoremaster["result"]["prepared"] == {"sha256": "a"}
    assert "musicxml" in scoremaster["result"]


def test_the_result_says_nothing_of_a_preparation_that_did_not_happen(scoremaster):
    assert run(scoremaster, payload()) == 0
    assert "prepared" not in scoremaster["result"]


def test_a_result_refused_with_what_was_prepared_is_sent_again_without_it(monkeypatch):
    """A reading of minutes must not be lost because of its preparation."""
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(413 if "prepared" in sent[-1] else 202)

    monkeypatch.setattr(worker, "prepared_work", lambda client, callback, body: {"sha256": "a"})
    worker.send_result(httpx.Client(transport=httpx.MockTransport(handler)), BASE, BODY)
    assert sent == [{**BODY, "prepared": {"sha256": "a"}}, BODY]


# --- a scanned score (2026-11-05, «The Lion King»): its OCR names «Oboe» beside the staves, no part exists -------------

MARGIN = "Fl.\nOb.\nCl.\nTpt.\nTbn."


def scanned_score(scoremaster, texts):
    """Pages of three staves, each with its own first note, as copista reads a score."""
    letters = "CDEFGAB"
    seen = []

    def read_page(pdf_path, number, out_dir):
        seen.append(number)
        return page(3, 1, letters[number - 1])

    data = payload("auto")
    worker.run(data, client=scoremaster["client"], read_page=read_page, count_pages=lambda path: len(texts),
               page_text=lambda path, number: texts[number - 1])
    return seen


def first_notes(musicxml):
    import re
    first_part = musicxml[musicxml.index("<part "):musicxml.index("</part>")]
    return re.findall(r"<step>([A-G])</step>", first_part)


def test_a_score_mistaken_for_parts_keeps_all_its_pages_in_their_order(scoremaster):
    texts = [MARGIN, "Oboe\n" + MUSIC, MARGIN, MARGIN, "", MARGIN]
    seen = scanned_score(scoremaster, texts)
    assert sorted(seen) == [1, 2, 3, 4, 5, 6], "the pages set apart are read when no part appears"
    assert first_notes(scoremaster["result"]["musicxml"]) == list("CDEFGA"), "each page where it was printed"
    assert scoremaster["result"]["source"] == "score"


def test_progress_ends_with_the_pages_set_apart_when_they_are_read(scoremaster):
    scanned_score(scoremaster, [MARGIN, "Oboe\n" + MUSIC, MARGIN])
    assert {"pages_done": 3, "pages_total": 3} in scoremaster["progress"]


def test_after_its_last_page_the_reader_tells_it_is_joining_the_work(scoremaster):
    """2026-11-21, «1812»: 34 minutes rereading and joining with no news, and ScoreMaster gave the reading up."""
    scanned_score(scoremaster, [MARGIN, "Oboe\n" + MUSIC, MARGIN])
    assert scoremaster["progress"][-1] == {"pages_done": 3, "pages_total": 3, "stage": "joining"}


def test_the_reader_keeps_saying_so_while_it_joins_the_work():
    told = []
    with worker.keep_telling(lambda: told.append(1), every=0.01):
        time.sleep(0.1)
    after = len(told)
    time.sleep(0.05)
    assert after >= 3, "it tells ScoreMaster again and again while the work is joined"
    assert len(told) == after, "and stops when it is done"


def test_the_score_pages_kept_for_the_parts_are_in_their_order_too(scoremaster):
    """The parts check the score measure by measure: its pages must be read from the first to the last."""
    letters = "CDEFGAB"
    pages_seen = {}

    def read_page(pdf_path, number, out_dir):
        return page(3, 2, letters[number - 1]) if number <= 3 else page(1, number - 3)

    texts = [MARGIN, "Tuba\n" + MUSIC, MARGIN, "Flute 1\n" + MUSIC, "Trombone 1\n" + MUSIC]
    original = worker.check_with_parts

    def spy(score, files, title, same=None):
        pages_seen["score"] = score
        return original(score, files, title, same)

    worker.check_with_parts = spy
    try:
        worker.run(payload("auto"), client=scoremaster["client"], read_page=read_page, count_pages=lambda path: 5,
                   page_text=lambda path, number: texts[number - 1])
    finally:
        worker.check_with_parts = original
    assert first_notes(pages_seen["score"].decode())[::2][:3] == list("CDE")


# --- the names of a scanned score (2026-11-05, «The Lion King»): its OCR is nearly right, and the catalog wants exact names

@pytest.fixture
def full_catalog():
    from backend.domain.instrument_catalog import seed_instruments, use_catalog
    worker.catalog = worker.Catalog({"instruments": list(seed_instruments()), "learned": []})
    yield worker.catalog
    worker.catalog = worker.Catalog()
    use_catalog(None)


SCANNED_MARGIN = """     (From the film)
                              THE WORK
     Flute/Piccolo      tV  r r
     Oboe               tV
     Bassoon            :
     Clarinet 1         tV
     Clarinet 2, 3      tV
     Bari, Sax.         tV
     B'Trumpetl         tV
     FHornl,2           tV
     Baritone           :
     Tuba               :
     (String Bass)      :
     Percussion I
     Timpani            :
     The Work -
"""


@pytest.mark.parametrize("read, name", [("Clarinet 1", "Clarinet 1"), ("B'Trumpetl", "Trumpet 1"), ("FHornl,2", "Horn 1,2"),
                                        ("Bari, Sax.", "Bari, Sax."), ("Percussion I", "Percussion I")])
def test_what_ocr_writes_is_corrected_only_into_a_name_of_the_catalog(full_catalog, read, name):
    assert worker.catalog.names(worker.ocr_name(read))
    assert worker.ocr_name(read) == name


@pytest.mark.parametrize("read", ["Ba{", "lert.2", "Xyzzyl"])
def test_what_ocr_garbled_stays_as_written_for_the_director_to_confirm(full_catalog, read):
    assert worker.ocr_name(read) == read
    assert not worker.catalog.names(read)


def test_the_margin_of_a_scanned_score_names_its_staves(full_catalog):
    names = worker.margin_names(SCANNED_MARGIN, 12)
    assert names == ["Flute/Piccolo", "Oboe", "Bassoon", "Clarinet 1", "Clarinet 2, 3", "Bari, Sax.", "Trumpet 1", "Horn 1,2",
                     "Baritone Horn", "Tuba", "Percussion I", "Timpani"]
    assert "(String Bass)" not in names, "what shares a staff in brackets is no staff"
    assert "The Work -" not in names, "the foot of the page is no staff"


def test_a_margin_that_does_not_match_the_staves_names_nothing(full_catalog):
    assert worker.margin_names(SCANNED_MARGIN, 8) is None
    assert worker.margin_names(SCANNED_MARGIN, 30) is None


def test_a_margin_the_catalog_barely_knows_names_nothing(full_catalog):
    noise = "\n".join(f"     Xq{letter}zz.    tV" for letter in "abcdef") + "\n     Oboe   tV\n"
    assert worker.margin_names(noise, 7) is None


def test_the_score_takes_the_first_margin_that_fits_its_staves(full_catalog):
    pages = [(page(12, 1, "C"), "   barely\n   any text\n"), (page(12, 1, "D"), SCANNED_MARGIN)]
    _, named = worker._score(pages, "Obra")
    assert named and named[0] == "Flute/Piccolo" and named[-1] == "Timpani"


def test_a_baritone_among_the_brass_is_the_horn_and_not_the_saxophone(full_catalog):
    """«Baritone» alone names the saxophone in the catalog: between trombone and tuba it is the brass one."""
    margin = "\n".join(f"     {name}    tV" for name in ("Oboe", "Bari Sax.", "Trombone 1,2", "Baritone", "Tuba"))
    assert worker.margin_names(margin, 5) == ["Oboe", "Bari Sax.", "Trombone 1,2", "Baritone Horn", "Tuba"]
    among_woodwinds = "\n".join(f"     {name}    tV" for name in ("Oboe", "Alto Sax.", "Tenor Sax.", "Baritone", "Trumpet"))
    assert worker.margin_names(among_woodwinds, 5)[3] == "Baritone"


def test_a_page_the_margin_shows_was_misread_leaves_rests_and_says_so(full_catalog, capsys):
    """Copista saw 8 staves where the margin names 20 («The Lion King»): placed by their clef, a clarinet took a bass
    line and the grade rose to 6. Its measures stay, silent, and the log says which."""
    margin = "\n".join(f"     {name}    tV" for name in ("Oboe", "Bassoon", "Clarinet 1", "Trumpet 1", "Tuba"))
    pages = [(page(5, 2, "C"), margin), (page(3, 2, "D"), margin), (page(5, 2, "E"), margin)]
    joined, named = worker._score(pages, "Obra")
    steps = re.findall(r"<step>([A-G])</step>", joined.decode())
    assert set(steps) == {"C", "E"}, "the notes of the misread page are not placed"
    from omr.merge import measure_count
    assert measure_count(joined) == 6, "its measures stay"
    assert "Página de partitura mal leída: 3 de 5 pentagramas, 2 compases." in capsys.readouterr().out


def test_a_page_of_a_scan_without_text_and_few_staves_leaves_rests(full_catalog):
    margin = "\n".join(f"     {name}    tV" for name in ("Oboe", "Bassoon", "Clarinet 1", "Trumpet 1", "Tuba"))
    joined, _ = worker._score([(page(5, 2, "C"), margin), (page(3, 2, "D"), "")], "Obra")
    assert "D" not in re.findall(r"<step>([A-G])</step>", joined.decode())


def test_the_margin_of_a_misread_page_counts_even_if_its_abbreviations_are_unknown(full_catalog):
    margin = "\n".join(f"     {name}    tV" for name in ("Oboe", "Bassoon", "Clarinet 1", "Trumpet 1", "Tuba"))
    garbled = "\n".join(f"     {name}    tV" for name in ("FUP;cc", "Obo.", "CI.1", "Tpl.1", "Tba."))
    joined, _ = worker._score([(page(5, 2, "C"), margin), (page(3, 2, "D"), garbled)], "Obra")
    assert "D" not in re.findall(r"<step>([A-G])</step>", joined.decode())


def test_a_page_with_one_staff_less_keeps_its_notes(full_catalog):
    """«Arabian Dances» (2026-11-20): copista read 23 of the 24 staves of pages 5, 7, 11, 32 and 35, and each was silenced
    whole, so the band was silent some 26 measures for one staff. Placed by clef and key, only that staff rests."""
    margin = "\n".join(f"     {name}    tV" for name in ("Oboe", "Bassoon", "Clarinet 1", "Trumpet 1", "Tuba"))
    pages = [(page(5, 2, "C"), margin), (page(4, 2, "D"), margin), (page(5, 2, "E"), margin)]
    joined, _ = worker._score(pages, "Obra")
    from omr.merge import measure_count
    assert "D" in re.findall(r"<step>([A-G])</step>", joined.decode()) and measure_count(joined) == 6

def test_a_page_with_few_staves_and_no_margin_to_tell_is_placed_as_before(full_catalog):
    """A section printed alone (the percussion of «Arabian Dances») is no misreading."""
    margin = "\n".join(f"     {name}    tV" for name in ("Oboe", "Bassoon", "Clarinet 1", "Trumpet 1", "Tuba"))
    pages = [(page(5, 2, "C"), margin), (page(2, 2, "D"), "     Timpani   tV\n")]
    joined, _ = worker._score(pages, "Obra")
    assert "D" in re.findall(r"<step>([A-G])</step>", joined.decode())



def test_a_section_printed_alone_in_several_systems_keeps_its_notes_and_measures(full_catalog):
    """«Arabian Dances» prints measures 95-147 for the percussion alone, five staves in several systems a page (2026-11-20):
    its margin, as long as the score's, and its many measures made it a misread page, so the percussion was silenced and
    those measures cut to a few. Its margin names only the staves read, system after system."""
    margin = "\n".join(f"     {name}    &" for name in ("Oboe", "Bassoon", "Clarinet 1", "Trumpet 1", "Tuba"))
    # «Shkr.» is printed under «Timp.», on the same staff.
    alone = "\n".join(f"     Timp.    ÷\n     Shkr.\n     Perc. 1    ÷" for _ in range(3))
    from omr.merge import measure_count
    # Its second page also had a line of notes in the margin («÷ œœ œœ œœ»), which is no name.
    for text in (alone, alone + "\n÷ œœ œœ œœ"):
        pages = [(page(5, 5, "C"), margin), (page(2, 15, "D"), text), (page(5, 5, "E"), margin)]
        joined, _ = worker._score(pages, "Obra")
        assert "D" in re.findall(r"<step>([A-G])</step>", joined.decode()), "the percussion plays"
        assert measure_count(joined) == 25, "and keeps its measures"

# --- ScoreMaster restarting (2026-11-05: a deploy answered 503 and a reading of minutes was lost) -----------------------

def answering(*answers):
    """ScoreMaster answering each request in turn; a string is a connection that fails."""
    sent, pending = [], list(answers)

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        answer = pending.pop(0)
        if isinstance(answer, str):
            raise httpx.ConnectError(answer)
        return httpx.Response(answer)

    return httpx.Client(transport=httpx.MockTransport(handler)), sent


@pytest.fixture
def no_waiting(monkeypatch):
    waits = []
    monkeypatch.setattr(worker.time, "sleep", waits.append)
    monkeypatch.setattr(worker, "prepared_work", lambda client, callback, body: None)
    return waits


@pytest.mark.parametrize("first", [503, 502, 500, 429, "connection refused"])
def test_a_result_waits_for_a_scoremaster_that_is_restarting(no_waiting, first):
    client, sent = answering(first, first, 202)
    worker.send_result(client, BASE, BODY)
    assert sent == [BODY, BODY, BODY]
    assert len(no_waiting) == 2 and no_waiting[1] > no_waiting[0], "each time a little longer"


def test_the_wait_has_an_end(no_waiting):
    client, sent = answering(*[503] * (len(worker.RESULT_WAITS) + 1))
    with pytest.raises(httpx.HTTPStatusError):
        worker.send_result(client, BASE, BODY)
    assert len(sent) == len(worker.RESULT_WAITS) + 1
    assert sum(worker.RESULT_WAITS) >= 8 * 60, "enough for a deploy on the free plan"


def test_a_refused_result_is_not_sent_again_and_again(no_waiting):
    client, sent = answering(422)
    with pytest.raises(httpx.HTTPStatusError):
        worker.send_result(client, BASE, BODY)
    assert sent == [BODY] and no_waiting == []


def test_a_result_received_while_the_answer_was_lost_is_done(no_waiting):
    """The answer did not arrive but the result did: the token is spent, and that is no failure."""
    client, sent = answering("connection reset", 401)
    worker.send_result(client, BASE, BODY)
    assert len(sent) == 2


def test_a_token_refused_at_the_first_attempt_is_a_failure(no_waiting):
    client, _ = answering(401)
    with pytest.raises(httpx.HTTPStatusError):
        worker.send_result(client, BASE, BODY)


def test_what_was_prepared_waits_too_and_is_dropped_only_when_refused(no_waiting, monkeypatch):
    monkeypatch.setattr(worker, "prepared_work", lambda client, callback, body: {"sha256": "a"})
    client, sent = answering(503, 202)
    worker.send_result(client, BASE, BODY)
    assert sent == [{**BODY, "prepared": {"sha256": "a"}}] * 2


def test_a_scoremaster_restarting_does_not_stop_the_reading_of_the_pages(scoremaster):
    """Progress is only information: losing it must not lose the pages read."""
    original = scoremaster["client"].post
    calls = []

    def post(url, **kwargs):
        if url.endswith("/progress"):
            calls.append(url)
            if len(calls) > 1:
                raise httpx.ConnectError("restarting")
        return original(url, **kwargs)

    scoremaster["client"].post = post
    assert run(scoremaster, payload()) == 0
    assert scoremaster["result"]["musicxml"]



# Pages copista-2m takes apart (2026-11-07, «The Lion King»): a page of three measures came out as three short systems, 12
# staves and 12 measures instead of 20 and 3, and every later measure moved. copista-28m reads them whole.
def test_a_short_page_of_a_score_is_read_again_and_keeps_the_better_reading(capsys):
    found = [((1, 1), page(5, 2, "C"), ""), ((1, 2), page(3, 8, "D"), ""), ((1, 3), page(5, 2, "E"), "")]
    asked = []

    def read_again(pages):
        asked.extend(pages)
        return {("obra.pdf", 2): page(5, 2, "F")}

    better = worker.read_short_pages_again(found, {1: "obra.pdf"}, read_again)
    assert asked == [("obra.pdf", 2)], "only the short page"
    assert [xml for _, xml, _ in better] == [found[0][1], page(5, 2, "F"), found[2][1]]
    assert "Archivo 1, página 2: de 3 a 5 pentagramas." in capsys.readouterr().out


@pytest.mark.parametrize("second", [page(2, 2, "F"), worker.PageFailed("no")])
def test_a_second_reading_that_is_no_better_changes_nothing(second):
    found = [((1, 1), page(5, 2, "C"), ""), ((1, 2), page(3, 8, "D"), "")]
    assert worker.read_short_pages_again(found, {1: "obra.pdf"}, lambda pages: {pages[0]: second}) == found


def test_a_second_reading_with_as_many_staves_is_kept_for_its_measures():
    """The big model counts measures better: with the same staves, its reading is the page's."""
    found = [((1, 1), page(5, 2, "C"), ""), ((1, 2), page(3, 8, "D"), "")]
    better = worker.read_short_pages_again(found, {1: "obra.pdf"}, lambda pages: {pages[0]: page(3, 2, "F")})
    assert worker.measure_count(better[1][1]) == 2


def test_the_second_model_failing_altogether_changes_nothing():
    found = [((1, 1), page(5, 2, "C"), ""), ((1, 2), page(3, 8, "D"), "")]

    def read_again(pages):
        raise OSError("the weights could not be downloaded")

    assert worker.read_short_pages_again(found, {1: "obra.pdf"}, read_again) == found


def test_parts_and_pages_copista_could_not_read_are_not_read_again():
    found = [((1, 1), page(5, 2, "C"), ""), ((1, 2), page(1, 2, "D"), ""), ((1, 3), page(2, 2, "E"), ""),
             ((1, 4), None, "")]

    def read_again(pages):
        raise AssertionError(f"read again: {pages}")

    assert worker.read_short_pages_again(found, {1: "obra.pdf"}, read_again) == found


def test_second_readings_are_limited():
    found = [((1, 1), page(5, 2, "C"), "")] + [((1, number), page(3, 2, "D"), "") for number in range(2, 100)]
    asked = []

    def read_again(pages):
        asked.extend(pages)
        return {}

    worker.read_short_pages_again(found, {1: "obra.pdf"}, read_again)
    assert asked == [("obra.pdf", number) for number in range(2, 2 + worker.MAX_SECOND_READINGS)]


def test_a_reading_uses_the_second_reading_of_its_short_page(scoremaster):
    counts = {1: 5, 2: 3, 3: 5}
    asked = []

    def read_again(pages):
        asked.extend(pages)
        return {found: page(5, 2, "F") for found in pages if found[1] == 2}

    worker.run(payload("score"), client=scoremaster["client"], count_pages=lambda path: 3, page_text=lambda path, number: "",
               read_page=lambda path, number, out_dir: page(counts[number], 8 if number == 2 else 2, "C"), read_again=read_again)
    assert [number for _, number in asked] == [2]
    from omr.merge import measure_count
    assert measure_count(scoremaster["result"]["musicxml"].encode()) == 6, "the measures of the page as it is printed"


def test_the_second_reading_uses_the_big_detector_at_its_pinned_revision(monkeypatch):
    fetched, read = [], []
    monkeypatch.setattr(worker, "_fetch_big_detector", lambda: fetched.append(1))
    monkeypatch.setattr(worker._Copista, "read",
                        classmethod(lambda cls, pdf, number, out_dir, detector="2m": read.append(detector) or b"<xml/>"))
    assert worker.read_page_big("obra.pdf", 4, "dir") == b"<xml/>"
    assert fetched == [1] and read == ["28m"]
    assert re.fullmatch(r"[0-9a-f]{40}", worker.BIG_DETECTOR_REVISION)


def test_the_big_model_reads_on_every_processor_of_the_machine(monkeypatch):
    """2026-11-21, «1812»: 40 pages reread at 46 s each. PyTorch takes by default the physical cores, half the
    processors GitHub gives; the big model reads alone, so it may take them all."""
    for name in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
        monkeypatch.setenv(name, "1")
    monkeypatch.setattr(worker.os, "cpu_count", lambda: 4)
    asked = []
    worker._all_processors(set_threads=asked.append)
    assert asked == [4]
    assert worker.os.environ["OMP_NUM_THREADS"] == "4" and worker.os.environ["MKL_NUM_THREADS"] == "4"


# «Pirates of the Caribbean» (2026-11-17): every page of a part prints its name, and the scan's text reads it differently
# from page to page («~b ALTO CLARINET», «EL ALTO CLARINET»; «TROMBONE l»; a page of the tuba read «B. Sax»). Each variant
# opened a part of its own: 41 parts for some 30. Between consecutive pages, a misreading of the same name is the same part.
def grouped(*names: str) -> list[tuple[str, int]]:
    return [(name, len(found)) for name, found, _ in worker._parts_of([(page(1, 2, "C"), text + "\n" + MUSIC) for text in names])]


def test_a_name_misread_on_the_next_page_is_the_same_part(full_catalog):
    assert grouped("~b ALTO CLARINET", "EL ALTO CLARINET", "~b ALTO CLARINET") == [("~b ALTO CLARINET", 3)]
    assert grouped("TROMBONE 1", "TROMBONE l", "TROMBONE 1", "TROMBONE 2") == [("TROMBONE 1", 3), ("TROMBONE 2", 1)]
    assert grouped("~b BASS CLARINET", "~b BASS CLARTNET") == [("~b BASS CLARINET", 2)]
    assert grouped("~b BARITONE SAXOPHONE", "Eb BARITONE SAXOPHONE") == [("~b BARITONE SAXOPHONE", 2)]


def test_a_page_named_otherwise_between_two_of_one_part_is_that_parts(full_catalog):
    assert grouped("TUBA", "TUBA", "B. Sax", "TUBA", "STRING BASS") == [("TUBA", 4), ("STRING BASS", 1)]


def test_names_that_differ_in_earnest_stay_apart(full_catalog):
    assert grouped("BARITONE B.C.", "BARITONE T.C.") == [("BARITONE B.C.", 1), ("BARITONE T.C.", 1)]
    assert grouped("~b ALTO SAXOPHONE 1", "EC ALTO SAXOPHONE 2") == [("~b ALTO SAXOPHONE 1", 1), ("EC ALTO SAXOPHONE 2", 1)]
    assert grouped("FLUTE 1", "FLUTE 2", "FLUTE 1") == [("FLUTE 1", 1), ("FLUTE 2", 1), ("FLUTE 1", 1)]


def test_a_first_page_names_its_part_under_the_title_even_with_its_key_misread(full_catalog):
    """«EC ALTO SAXOPHONE 2»: the scan read the E♭ as «EC», the catalog knew no such name and the saxophone 2 was added
    to the saxophone 1 (2026-11-17, «Pirates of the Caribbean»)."""
    text = ("     From Walt Disney Pictures' PIRATES OF THE CARIBBEAN: THE CURSE OF THE BLACK PEARL\n"
            "                  PIRATES OF THE CARIBBEAN\n                       (Symphonic Suite)\n"
            "EC ALTO SAXOPHONE 2                                         Music by KLAUS BADELT\n" + MUSIC)
    assert worker.part_header(text) == ("ALTO SAXOPHONE 2", False)
    assert worker.part_header(text.replace("EC ALTO SAXOPHONE 2", "~b TRUMPET 1")) == ("TRUMPET 1", False)
    assert worker._without_key_reading("B. Sax") == "B. Sax"
    mallets = text.replace("EC ALTO SAXOPHONE 2", "MALLET PERCUSSION").replace(MUSIC, "(Tambourine, Bells, Chimes, Gong)\n" + MUSIC)
    assert worker.part_header(mallets) == ("MALLET PERCUSSION", False), "the instruments it plays are no name"


def test_a_name_with_its_numbers_written_together_is_the_same_part(full_catalog):
    assert grouped("F HORN 1 , 2", "F HORN 1,2") == [("F HORN 1 , 2", 2)]


# Scanned parts without text (2026-11-17, «Pirates of the Caribbean»: the clarinets 2 and 3, nine pages): nothing names
# them and they were added to the clarinet 1. A part's first page prints the work's title block, like the first pages
# whose text gives the credits («Music by», «Arranged by»): it starts a part, named by the next page that names it, or
# «Parte N».
def grouped_pages(*pages: tuple[str, bool]) -> list[tuple[str, int]]:
    found = [(page(1, 2, "C"), (text + "\n" + MUSIC) if text else "", first) for text, first in pages]
    return [(name, len(xmls)) for name, xmls, _ in worker._parts_of(found)]


def test_a_first_page_without_text_starts_a_part(full_catalog):
    assert grouped_pages(("~b CLARINET 1", False), ("~b CLARINET 1", False), ("", True), ("", False), ("", True), ("", False),
                         ("ALTO CLARINET", False)) == [("~b CLARINET 1", 2), ("Parte 2", 2), ("Parte 3", 2), ("ALTO CLARINET", 1)]


def test_a_first_page_without_a_name_takes_the_name_of_the_next(full_catalog):
    assert grouped_pages(("FLUTE 2", False), ("", True), ("OBOE", False), ("", False)) == [("FLUTE 2", 1), ("OBOE", 3)]


# Poppler draws the pages, as in the reader's workflow; the CI machine has none.
@pytest.mark.skipif(shutil.which("pdftoppm") is None, reason="needs poppler-utils")
def test_a_page_without_text_like_the_first_pages_is_a_first_page(tmp_path):
    from PIL import Image, ImageDraw

    def sheet(title: bool) -> Image.Image:
        image = Image.new("L", (850, 1100), 255)
        draw = ImageDraw.Draw(image)
        if title:
            draw.rectangle((150, 30, 700, 120), fill=0)
        for top in range(200 if title else 80, 1000, 120):
            for line in range(5):
                draw.line((60, top + line * 10, 800, top + line * 10), fill=0, width=2)
        return image

    pdf = tmp_path / "parts.pdf"
    first, *rest = [sheet(title) for title in (True, False, True, False)]
    first.save(pdf, save_all=True, append_images=rest)
    assert worker.title_pages(str(pdf), [2, 3, 4], references=[1]) == {3}
    assert worker.title_pages(str(pdf), [2, 3, 4], references=[]) == set()


@pytest.mark.skipif(shutil.which("pdftoppm") is None, reason="needs poppler-utils")
def test_a_scanned_first_page_whose_ocr_names_no_instrument_is_a_first_page(tmp_path, full_catalog):
    # «Parade of the Charioteers» (2026-12-29): the OCR of the bass clarinet's first page read the title and no name, and
    # the page went to the clarinet 3; the first pages of four trumpets, all to the trumpet 1 (345 measures).
    from PIL import Image, ImageDraw

    def sheet(title: bool) -> Image.Image:
        image = Image.new("L", (850, 1100), 255)
        draw = ImageDraw.Draw(image)
        if title:
            draw.rectangle((150, 30, 700, 120), fill=0)
        for top in range(200 if title else 80, 1000, 120):
            for line in range(5):
                draw.line((60, top + line * 10, 800, top + line * 10), fill=0, width=2)
        return image

    pdf = tmp_path / "parts.pdf"
    first, *rest = [sheet(title) for title in (True, False, True, False, True, False)]
    first.save(pdf, save_all=True, append_images=rest)
    path = str(pdf)
    texts = {(path, 1): "PARADE OF THE CHARIOTEERS\nBb Clarinet 3\nArranged by Marco", (path, 2): "- Bb Clarinet 3 -",
             (path, 3): "CIIARIOTEERS\nPARADEOF THE\"BEN\nfr ttu9l(6lr", (path, 4): "- Bass Clarinet' -",
             (path, 5): "PARADE OF THE\nArranged by Marco", (path, 6): "- Bb Trumpet 2 -"}
    found = worker._first_pages([("parts.pdf", path)], [6], texts, {path: 1})
    assert found == {(1, 3), (1, 5)}, "the named first page needs nothing: its name starts the part"


# The score first (2026-11-17): the work is the score's when its parts agree with it, named after them.
def test_a_score_its_parts_agree_with_is_the_work(capsys):
    from backend.test.test_omr_merge import work
    score = [(work(list("hhqq"), list("qqhh")), "")]
    musicxml, source, _, _ = worker._checked_score(score, [("Flauta", work(list("hhqq"))), ("Tuba", work(list("qqhh")))], "Obra")
    assert source == "score" and part_names(musicxml.decode()) == ["Flauta", "Tuba"]
    assert "coinciden en el 100% de 8 compases" in capsys.readouterr().out


def test_a_score_is_the_work_even_when_its_parts_disagree_with_it():
    """The score first, always (2026-11-18): the parts are asked only for the measures where the readings differ."""
    from backend.test.test_omr_merge import work
    score = [(work(list("hhqq"), list("qqhh")), "")]
    musicxml, source, _, _ = worker._checked_score(score, [("Flauta", work(list("eeee"))), ("Tuba", work(list("qqhh")))], "Obra")
    assert source == "score"
    assert worker._checked_score([], [("Flauta", work(list("hhqq")))], "Obra") is None


# A PDF of parts with one page of several staves (2026-11-25, the brass and percussion of «1812»: 5 measures for parts of
# 300): that page is no score, and the work is its parts'.
def test_a_page_with_far_fewer_measures_than_the_parts_is_no_score(capsys):
    from backend.test.test_omr_merge import work
    score = [(work(list("hh"), list("qq")), "")]
    parts = [("Flauta", work(list("hhqqhhqq"))), ("Tuba", work(list("qqhhqqhh")))]
    assert worker._checked_score(score, parts, "Obra") is None
    assert "no son la partitura general" in capsys.readouterr().out


def test_one_part_read_far_too_long_does_not_throw_the_score_away(capsys):
    """«Poble de foc» (2026-12-03): one part came out with more than twice the score's 270 measures, and the whole work was
    taken from the parts. The parts' usual length decides, not the longest one."""
    from backend.test.test_omr_merge import work
    score = [(work(list("hhqq"), list("qqhh"), list("hhhh")), "")]
    parts = [("Flauta", work(list("hhqq"))), ("Tuba", work(list("qqhh"))), ("Caja", work(list("hhhh") * 3))]
    musicxml, source, _, _ = worker._checked_score(score, parts, "Obra")
    assert source == "score"


def test_parts_with_one_page_of_several_staves_give_the_work_of_the_parts(capsys):
    from backend.test.test_omr_merge import work
    flute, tuba = work(list("hhqqhhqq")), work(list("qqhhqqhh"))
    read = [("parts.pdf", [((1, 1), flute, "Flauta"), ((1, 2), work(list("hh"), list("qq"), list("hq")), ""),
                           ((1, 3), tuba, "Tuba")])]
    musicxml, source, _, _ = worker._auto(read, "Obra")
    assert source == "parts" and worker.measure_count(musicxml) == 8


# A misread page repeats its measures in blocks (2026-11-18, «Pirates of the Caribbean» page 35: ten measures for five;
# page 40: five, an empty one and five; «The Lion King» page 4: three blocks of an empty one and three). Its true measures
# are what is left without the empty ones, divided by the blocks: the count nearest the pages read well.
def test_the_measures_of_a_misread_page_are_counted_by_its_blocks():
    assert worker.true_measures(10, 0, typical=5) == 5
    assert worker.true_measures(11, 1, typical=5) == 5
    assert worker.true_measures(12, 3, typical=5) == 3
    assert worker.true_measures(7, 0, typical=5) == 7, "nothing divides it: kept as read"


def test_a_misread_page_keeps_its_true_measures(full_catalog):
    good = page(5, 5, "C")
    split = page(3, 10, "D")
    margin = "\n".join(f"     {name}    tV" for name in ("Oboe", "Bassoon", "Clarinet 1", "Trumpet 1", "Tuba"))
    joined, _ = worker._score([(good, margin), (split, margin), (good, margin)], "Obra")
    from omr.merge import measure_count
    assert measure_count(joined) == 15


def test_a_score_page_with_too_many_measures_is_read_again_with_the_big_model():
    """The big model counts the measures of a score better (2026-11-18, «Pirates of the Caribbean»): a page with two
    measures more than most is read again, and the reading kept unless it sees fewer staves."""
    found = [((1, number), page(5, 5, "C"), "") for number in range(1, 4)] + [((1, 4), page(5, 8, "C"), ""),
                                                                            ((1, 5), page(5, 7, "C"), ""), ((1, 6), page(1, 9, "C"), "")]
    asked = []

    def read_again(pages):
        asked.extend(pages)
        return {("obra.pdf", 4): page(5, 5, "D"), ("obra.pdf", 5): page(4, 5, "D")}

    better = worker.read_short_pages_again(found, {1: "obra.pdf"}, read_again)
    assert asked == [("obra.pdf", 4), ("obra.pdf", 5)], "the pages with too many measures; a part's page is not"
    assert [worker.measure_count(xml) for _, xml, _ in better][3:5] == [5, 7], "a reading with fewer staves is not kept"


def test_a_page_with_fewer_staves_and_its_measures_in_blocks_is_misread(full_catalog):
    """Its margin's text did not say so (2026-11-18, «Pirates of the Caribbean» pages 35 and 40)."""
    good = page(5, 5, "C")
    joined, _ = worker._score([(good, "texto"), (page(3, 10, "D"), "texto"), (good, "texto")], "Obra")
    from omr.merge import measure_count
    assert measure_count(joined) == 15 and "D" not in re.findall(r"<step>([A-G])</step>", joined.decode())
    joined, _ = worker._score([(good, "texto"), (page(3, 5, "D"), "texto"), (good, "texto")], "Obra")
    assert "D" in re.findall(r"<step>([A-G])</step>", joined.decode()), "a page that shows fewer staves keeps its notes"


# --- a page of drawings with one small picture (2026-11-20, «Arabian Dances» page 4, the first of its score) ----------
# copisteria takes a page with a single embedded image for a scan and reads that image: the code of «Hear and download»
# at its foot, 90 × 61 pixels. The page came out without staves and measures 1-6 were lost.

class _Page:
    def __init__(self, path, size):
        self.path, self.size = path, size


def test_a_page_whose_only_picture_is_small_is_drawn_whole(tmp_path):
    drawn = []

    def render(pdf_path, number, out_dir):
        drawn.append(number)
        return tmp_path / "whole.png"

    found = worker.page_image("obra.pdf", 4, str(tmp_path), extract=lambda *_: _Page(tmp_path / "qr.png", (90, 61)),
                              render=render)
    assert found == tmp_path / "whole.png" and drawn == [4]


def test_a_scanned_page_keeps_its_scan(tmp_path):
    def render(*_):
        raise AssertionError("a scan is never drawn again")

    found = worker.page_image("obra.pdf", 5, str(tmp_path), extract=lambda *_: _Page(tmp_path / "scan.png", (2480, 3509)),
                              render=render)
    assert found == tmp_path / "scan.png"


# The name beside each staff, read with its place (2026-11-21, «Arabian Dances»): one name under a brace covers several
# staves, and the numbers beside a staff say which parts play it.

def test_a_part_belongs_to_the_staff_it_shares(full_catalog):
    assert worker.same_part("Flute 1", "Fls. 1 2") and worker.same_part("Flute 2", "Fls. 1 2")
    assert not worker.same_part("Flute 1", "Flute 2") and not worker.same_part("Flute 3", "Fls. 1 2")


def test_a_scan_s_ocr_that_runs_the_words_of_a_name_together_still_names_the_part(full_catalog):
    # «Parade of the Charioteers» (2026-12-29): the OCR of its parts reads «- Bb Trumpet2 -», «- BbTrumpét3 -» and
    # «SnareDrum»; the trumpets 2 and 3 came out as «Parte 22» and «Parte 23».
    assert worker.instrument_name("- Bb Trumpet2 -\n(Parade of Charioteers)\n" + MUSIC) == "Bb Trumpet 2"
    assert worker.instrument_name("- Tuba'-\n(Parade of Charioteers)\n" + MUSIC) == "Tuba", "without the scan's dashes"
    assert worker.same_part(worker.instrument_name("- BbTrumpet3 -\n(Parade of Charioteers)\n" + MUSIC), "Bb Trumpet 3")
    assert worker.instrument_name("Cymbal A2\n" + MUSIC) == "Cymbal A2", "a capital and its number stay together"


def test_a_scan_s_ocr_that_runs_an_instrument_into_its_key_still_names_the_part(full_catalog):
    # «Parade of the Charioteers» (2026-12-29): the OCR reads «- Trumpetin eO -» on the second page of the trumpet in E♭,
    # and its first page names nothing; the part came out as «Parte 22».
    assert worker.instrument_name("'\n- Trumpetin eO -\n(Parade of Charioteers)\n" + MUSIC) == "Trumpet in E♭", "its flat read as «O»"
    assert worker.instrument_name("Trumpet in e #\n" + MUSIC) == "Trumpet", "without a key misread"
    assert worker.instrument_name("Trumpetin Eb\n" + MUSIC) == "Trumpet in Eb"
    assert worker.ocr_part_name("Trumpet in e O") == "Trumpet in E♭", "the part is named with its key too"
    assert worker.ocr_part_name("Trumpet in e #") == "Trumpet"
    assert worker.ocr_part_name("Horn in F 1") == "Horn in F 1"
    assert worker._page_names([(None, "- Trumpetin eO -\n" + MUSIC)])[0][0] == "Trumpet in E♭"
    assert worker.instrument_name("Hornin F\n" + MUSIC) == "Horn in F"
    assert worker.instrument_name("Violin I\n" + MUSIC) == "Violin I", "a violin is no «Viol in»"


def test_the_noise_of_a_scan_s_ocr_names_no_instrument(full_catalog):
    # «Parade of the Charioteers» (2026-12-29): «2 - l'aÉdc .'f Cl|ri.{F^», the second page of the alto saxophone 2, was
    # a part of its own named «.'f Cl|ri.{F^».
    assert worker.instrument_name("3   > r )   A , >\npoco tratt...\nwKYlfr)|,\n2 - l'aÉdc   .'f Cl|ri.{F^\n" + MUSIC) is None


def test_a_scan_s_ocr_of_the_numbers_beside_a_staff_names_the_same_parts(full_catalog):
    # «Parade of the Charioteers» (2026-12-29): the OCR of a scan reads «Tpts. l-2» and «A. Sax t-2», and a part «Flute I»;
    # the trumpet 1 took the staff of the trumpet 3.
    assert worker.same_part("Bb Trumpet 1", "Tpts. l-2") and worker.same_part("Horn 2", "Hns. l-2")
    assert worker.same_part("Flute I", "Fls. l-2") and worker.same_part("Alto Saxophone 1", "A. Sax t-2")
    assert not worker.same_part("Bb Trumpet 1", "Tpt.3") and not worker.same_part("Flute 3", "Fls. l-2")


def test_the_staves_of_a_score_take_the_names_beside_them_with_their_place(full_catalog):
    from omr.margin import PageText, Word

    def word(text, left, middle):
        return Word(text, left, left + 8, middle)

    words = [word("&", 69, 60), word("&", 69, 90), word("&", 69, 120),
             word("Fls.", 44, 60), word("1", 58, 56), word("2", 58, 64),
             word("Cls.", 43, 105), word("1", 57, 90), word("2", 56, 116), word("3", 56, 124)]
    joined, named = worker._score([(page(3, 2, "C"), PageText("Fls.\nCls.", words))], "Obra")
    assert named == ["Fls. 1 2", "Cls. 1", "Cls. 2 3"]


# --- several machines read one work (2026-11-21, «1812»: 40 pages of the score reread with the big model, one after
# another, took half an hour). The pages that look like the score are shared out the same way by every machine.
SCORE_TEXTS = [MARGIN, MARGIN, MARGIN, "Oboe\n" + MUSIC, MARGIN, MARGIN, MARGIN]


def test_the_score_pages_are_shared_out_among_the_machines():
    places = [(1, number) for number in range(1, 8)]
    texts = dict(zip(places, SCORE_TEXTS))
    assert worker.shared_pages(places, texts, "auto", 0, 3) == [(1, 1), (1, 5)]
    assert worker.shared_pages(places, texts, "auto", 1, 3) == [(1, 2), (1, 6)]
    assert worker.shared_pages(places, texts, "auto", 2, 3) == [(1, 3), (1, 7)]
    assert worker.shared_pages(places, texts, "parts", 1, 3) == [], "a part's page is never read again"
    assert worker.shared_pages(places, {place: "" for place in places}, "score", 1, 3) == [(1, 2), (1, 5)], \
        "a scan without text: every page"


def test_a_helping_machine_leaves_its_pages_read_in_scoremaster(scoremaster):
    read = []

    def read_again(pages):
        read.extend(number for _, number in pages)
        return {page: f"<page {page[1]}/>".encode() for page in pages}

    assert worker.help_read(payload("auto"), scoremaster["client"], 1, 3, read_again=read_again,
                            count_pages=lambda path: 7, page_text=lambda path, number: SCORE_TEXTS[number - 1]) == 0
    assert read == [2, 6]
    assert scoremaster["pages"] == {(1, 2): b"<page 2/>", (1, 6): b"<page 6/>"}
    assert scoremaster["result"] is None and scoremaster["progress"] == [], "only the main machine reports"


def test_a_helping_machine_stops_when_the_work_is_too_long(scoremaster):
    """2026-12-01: the main machine refused a PDF over the limit, and the other three reread pages for ten minutes."""
    read = []
    assert worker.help_read(payload("auto"), scoremaster["client"], 1, 3, read_again=lambda pages: read.extend(pages) or {},
                            count_pages=lambda path: worker.MAX_PAGES + 1,
                            page_text=lambda path, number: SCORE_TEXTS[0]) == 0
    assert read == [] and scoremaster["pages"] == {}


def test_the_main_machine_takes_the_pages_the_helping_ones_read():
    asked = []

    def read_again(pages):
        asked.extend(pages)
        return {page: b"own" for page in pages}

    helped = {("b.pdf", 2): b"helped"}
    reading = worker.shared_reading(read_again, fetch=lambda page: helped.get(page),
                                    helping={("b.pdf", 2), ("b.pdf", 3)}, patience=0.05, every=0.01)
    helped[("b.pdf", 3)] = b"late"
    found = reading([("b.pdf", 1), ("b.pdf", 2), ("b.pdf", 3)])
    assert found == {("b.pdf", 1): b"own", ("b.pdf", 2): b"helped", ("b.pdf", 3): b"late"}
    assert asked == [("b.pdf", 1)], "only its own pages"


def test_the_main_machine_reads_itself_what_a_helping_one_never_sent():
    asked = []

    def read_again(pages):
        asked.extend(pages)
        return {page: b"own" for page in pages}

    reading = worker.shared_reading(read_again, fetch=lambda page: None, helping={("b.pdf", 2)}, patience=0.05,
                                    every=0.01)
    assert reading([("b.pdf", 2)]) == {("b.pdf", 2): b"own"}
    assert asked == [("b.pdf", 2)]


def test_the_machine_comes_from_the_workflow(monkeypatch):
    monkeypatch.setenv("OMR_MACHINE", "2/4")
    assert worker.machine_from_environment() == (2, 4)
    monkeypatch.delenv("OMR_MACHINE")
    assert worker.machine_from_environment() == (0, 1), "one machine, as before"



def test_the_main_machine_joins_the_page_a_helping_one_reread(scoremaster):
    counts = {1: 5, 2: 3, 3: 5}
    asked = []

    def read_again(pages):
        asked.extend(pages)
        return {}

    scoremaster["pages"][(1, 2)] = page(5, 2, "E")
    worker.run(payload("score"), client=scoremaster["client"], count_pages=lambda path: 3, page_text=lambda path, number: "",
               read_page=lambda path, number, out_dir: page(counts[number], 2, "C"), read_again=read_again, machines=2)
    assert asked == [], "page 2 is the other machine's"
    assert scoremaster["result"]["musicxml"].count("<step>E</step>") > 0, "its reading is in the work"


def test_a_page_s_text_has_its_names_whole_when_the_capital_was_printed_apart():
    text = "       F l. 1\n      H n. 1\n   P iccolo\n  Flute 1     F lat"
    assert worker.mend_split_capitals(text, {("F", "l."), ("H", "n."), ("P", "iccolo")}) == \
        "       Fl. 1\n      Hn. 1\n   Piccolo\n  Flute 1     F lat"


def test_copisteria_keeps_the_staves_of_a_page_named_as_one_system_together():
    """The wrapper makes every staff join the one above it while copisteria groups them, only on such a page."""
    import types
    front = types.SimpleNamespace(INK_LINK=0.85, _ink_links=lambda *args: (0.0, 0.0), _braced=lambda *args: False)

    def systems(syms, staves, gray=None):
        return [front._ink_links(None, syms, a, b, 0) for a, b in zip(staves, staves[1:])]
    front._systems = systems
    wrapped = worker.whole_systems(front, lambda staves: len(staves) == 3)
    assert wrapped([], [1, 2, 3]) == [(1.85, 1.0), (1.85, 1.0)]
    assert wrapped([], [1, 2]) == [(0.0, 0.0)], "another page, as copisteria reads it"
    assert front._ink_links(None, [], 1, 2, 0) == (0.0, 0.0)


def test_the_staves_of_a_page_carry_the_names_beside_them():
    named = worker.with_names(page(2, 1), ["Fl. 1", None])
    assert worker.names_in(named) == ["Fl. 1", None]
    assert worker.names_in(page(2, 1)) is None, "copisteria's «Part 1» names nothing"



def test_a_part_of_two_staves_keeps_the_name_of_each():
    """«1812» page 1: copisteria wrote the cymbals and the chimes as one part of two staves."""
    two = page(2, 1).decode().replace("</time>", "</time><staves>2</staves>", 1).encode()
    assert worker.names_in(worker.with_names(two, ["Cym.", "Chim.", "Fl. 1"])) == ["Cym.", "Chim.", "Fl. 1"]
    assert worker.names_in(worker.with_names(two, ["Cym.", None, None])) == ["Cym.", None, None]


def test_the_staves_read_are_placed_by_their_names_and_a_page_with_one_more_is_silenced(full_catalog):
    """«1812»: the staves resting were missing from most pages; placed by their names, not by clef."""
    from backend.test.test_omr_merge import contents
    full = worker.with_names(page(4, 1, "C"), ["Fl. 1", "Fl. 2", "Cl. 1", "Cl. 2"])
    fewer = worker.with_names(page(2, 1, "E"), ["Fl. 1", "Cl. 2"])
    more = page(5, 1, "G")
    joined, names = worker._score([(full, ""), (fewer, ""), (more, "")], "Obra")
    assert names == ["Fl. 1", "Fl. 2", "Cl. 1", "Cl. 2"]
    staves = [re.findall(r"<step>([A-G])</step>|<rest", part) for part in
              re.findall(r"<part id=.*?</part>", joined.decode(), re.S)]
    assert [[found or "r" for found in staff] for staff in staves] == [
        ["C", "E", "r"], ["C", "r", "r"], ["C", "r", "r"], ["C", "E", "r"]]


def test_a_second_reading_with_its_staves_named_is_kept_over_one_without():
    """«1812» page 41: copista-2m saw 35 staves (the ledger lines of the piccolo's top notes) and two systems, 31 staves
    and 21 measures; copista-28m read its 30 staves, named, and 9 measures."""
    names = ["Fl.", "Ob.", "Cl.", "Tpt.", "Tba."]
    found = [((1, number), worker.with_names(page(5, 5, "C"), names), "") for number in range(1, 4)] + [
        ((1, 4), page(6, 8, "C"), "")]

    def read_again(pages):
        return {("obra.pdf", 4): worker.with_names(page(5, 5, "D"), names)}

    better = worker.read_short_pages_again(found, {1: "obra.pdf"}, read_again)
    assert worker.measure_count(better[3][1]) == 5 and worker.names_in(better[3][1]) == names


def test_each_tempo_of_a_page_goes_to_the_measure_it_is_over():
    """Measures starting at 74, 260 and 582 pt; «Allegro giusto» starts at 607, over the third one."""
    xml = worker.with_tempos(page(2, 3), [74.0, 260.0, 582.0], [(607.3, 132, 1.0), (80.0, 60, 1.0)])
    from backend.test.test_omr_merge import parts_of
    _, _, measures = parts_of(xml)
    assert [bar.findtext("direction/sound/[@tempo]") is not None and bar.find("direction/sound").get("tempo")
            for bar in measures[0]] == ["60", False, "132"]
    assert worker.with_tempos(page(2, 3), [74.0, 260.0], [(607.3, 132, 1.0)]) == page(2, 3), \
        "measures that are not those of the page: no tempo is placed"


def test_the_first_tempo_of_the_text_is_added_only_when_no_page_placed_one(scoremaster):
    scanned_score(scoremaster, [MARGIN, "Oboe\nAllegro (q = 120)\n" + MUSIC, MARGIN])
    assert scoremaster["result"]["musicxml"].count("<metronome") == 1

# The doubts of the reader reach ScoreMaster (2026-11-21): the measures it took from a part because the score's staff
# attacked elsewhere were only in the log, so the director could not check them against the PDF.

def _part_resting_in_its_last_measure() -> bytes:
    """One staff of four measures: three half notes, then a rest where the score has a half note."""
    half = '<note><pitch><step>C</step><octave>5</octave></pitch><duration>4</duration><type>half</type></note>'
    rest = '<note><rest measure="yes"/><duration>4</duration></note>'
    measures = ''.join(f'<measure number="{number}">{half if number < 4 else rest}</measure>' for number in range(2, 5))
    return ('<?xml version="1.0" encoding="UTF-8"?><score-partwise version="4.0"><part-list><score-part id="P1">'
            '<part-name>Part 1</part-name></score-part></part-list><part id="P1"><measure number="1"><attributes>'
            '<divisions>2</divisions><key><fifths>0</fifths></key><time><beats>2</beats><beat-type>4</beat-type></time>'
            '<clef><sign>G</sign><line>2</line></clef></attributes>' + half + '</measure>' + measures
            + '</part></score-partwise>').encode()


def test_the_measures_only_the_score_plays_are_sent_as_doubts(scoremaster):
    catalog_server(scoremaster)
    texts = ["Flauta\nClarinete\nTuba", "Paco el barba\nFlauta 1"]

    def read_page(pdf_path, number, out_dir):
        return page(3, 4, "C") if number == 1 else _part_resting_in_its_last_measure()

    assert worker.run(payload("auto", ("obra.pdf",)), client=scoremaster["client"], read_page=read_page,
                      count_pages=lambda path: 2, page_text=lambda path, number: texts[number - 1]) == 0
    doubts = scoremaster["result"]["doubts"]
    assert {"part": part_names(scoremaster["result"]["musicxml"])[0], "measure": 4} in doubts


# --- A scan without text (2026-11-23, «The Ride of the Valkyries»: 76 pages of parts engraved a century ago). The top of
# each page is read with OCR; its parts start where the credits are printed, and each is named as most of its pages read.

TSV_HEADER = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"


def tsv_word(line, left, width, text, height=50):
    return f"5\t1\t1\t1\t{line}\t1\t{left}\t{line * 100}\t{width}\t{height}\t90\t{text}"


def test_the_ocr_of_a_scanned_header_keeps_apart_what_is_printed_apart():
    tsv = "\n".join([TSV_HEADER, tsv_word(1, 742, 200, "The"), tsv_word(1, 970, 250, "Ride"),
                     tsv_word(2, 170, 120, "Flute."), tsv_word(2, 960, 100, "from"), tsv_word(2, 1080, 300, "R.Wagner's")])
    assert worker.laid_out(tsv) == "The Ride\nFlute.   from R.Wagner's"


@pytest.mark.parametrize("read, name", [
    ("457 Bb Clarinet.", "1st B♭ Clarinet"), ("45T Bb Clarinet.", "1st B♭ Clarinet"), ("187 Bd Clarinet.", "1st B♭ Clarinet"),
    ("287 Br Clarinet,", "2nd B♭ Clarinet"), ("2NP Bd Clarinet.", "2nd B♭ Clarinet"), ("38D B> Clarinet.", "3rd B♭ Clarinet"),
    ("32D Bb Clarinet.", "3rd B♭ Clarinet"), ("D> Piccolo. |", "D♭ Piccolo"), ("Kp Clarinet", "E♭ Clarinet"),
    ("Ep Clarinet.", "E♭ Clarinet"), ("_ Bassoons.", "Bassoons"), ("45ST & 2ND Trombones.", "1st & 2nd Trombones"),
    ("Solo Bb Clarinet,", "Solo B♭ Clarinet"), ("Bp Tenor Saxophone.", "B♭ Tenor Saxophone"), ("Flute.", "Flute"),
])
def test_a_name_read_with_ocr_has_its_ordinal_and_its_flat(read, name):
    assert worker.ocr_part_name(read) == name


def test_the_parts_of_a_scan_start_at_their_credits_and_take_the_name_most_pages_give():
    texts = ["The Ride of the Valkyries\n457 Bb Clarinet.   arr. by L.P. Laurendeau", "45T Bb Clarinet.", "187 Bd Clarinet.",
             "The Ride of the Valkyries\n287 Br Clarinet,   arr. by L.P. Laurendeau", "2ND Bb Clarinet.", "2NP Bd Clarinet.",
             "The Ride of the Valkyries\nnoise   arr. by L.P. Laurendeau", "Alto Saxophone."]
    pages = [(f"<page{index}/>".encode(), worker.ScanText(text), False) for index, text in enumerate(texts)]
    groups = worker._parts_of(pages)
    assert [(name, len(found)) for name, found, _ in groups] == [
        ("1st B♭ Clarinet", 3), ("2nd B♭ Clarinet", 3), ("Alto Saxophone", 2)]


def test_copisteria_reads_each_line_of_a_scanned_part_as_a_system_of_its_own():
    """«The Ride of the Valkyries» page 30: the eight lines of one part read as one system of eight staves, ten measures
    made up; each line alone, 41 measures of one staff."""
    import types
    front = types.SimpleNamespace(INK_LINK=0.85, _ink_links=lambda *args: (1.0, 1.0), _braced=lambda *args: True,
                                  _opening_line=lambda *args: 1.0, _pale_line=lambda *args: 1.0)

    def systems(syms, staves, gray=None):
        return [(front._ink_links(), front._braced(), front._opening_line(), front._pale_line()) for _ in staves[1:]]
    front._systems = systems
    wrapped = worker.whole_systems(front, lambda staves: False, apart=lambda staves: True)
    assert wrapped([], [1, 2, 3]) == [((0.0, 0.0), False, 0.0, 0.0)] * 2
    assert front._braced() is True, "copisteria's own afterwards"


def test_a_scanned_page_naming_one_part_is_read_line_by_line(monkeypatch):
    monkeypatch.setattr(worker, "page_text", lambda *_: worker.ScanText("The Ride of the Valkyries\nFlute.   arr. by L.P."))
    assert worker.one_part_scan("obra.pdf", 4)
    monkeypatch.setattr(worker, "page_text", lambda *_: worker.ScanText("Oboe\nClarinet\nTrumpet\nTuba"))
    assert not worker.one_part_scan("obra.pdf", 4), "a scanned score names many"
    monkeypatch.setattr(worker, "page_text", lambda *_: "Flute 1")
    assert not worker.one_part_scan("obra.pdf", 4), "a digital page reads its systems as copisteria does"


@pytest.mark.parametrize("read, name", [
    ("4S7& 2 Trombones.", "1st & 2nd Trombones"), ("DdRD € ATH Altos.", "3rd & 4th Altos"),
    ("AST €& QZND Tenors 6. |", "1st & 2nd Tenors"), ("Baritone $.", "Baritone"), ("Baritone 9:", "Baritone"),
    ("2ND & 3B Bb Cornets.", "2nd & 3rd B♭ Cornets"), ("Timpany in Bb & F", "Timpany in B♭ & F"),
])
def test_the_ampersand_and_the_clef_of_an_old_part_are_read_as_printed(read, name):
    assert worker.ocr_part_name(read) == name


def test_a_scan_of_parts_has_no_score_even_where_copista_saw_several_staves(full_catalog):
    """«The Ride of the Valkyries»: six pages read as systems of three to eight staves made a score of the work."""
    texts = ["The Ride of the Valkyries\nFlute.   arr. by L.P. Laurendeau", "Flute.",
             "The Ride of the Valkyries\nOboes.   arr. by L.P. Laurendeau", "Oboes."]
    read = [("obra.pdf", [((0, number), page(8 if number == 1 else 1, 2, "C"), worker.ScanText(text))
                          for number, text in enumerate(texts)])]
    musicxml, source, _, _ = worker._auto(read, "Obra")
    assert source == "parts" and part_names(musicxml.decode()) == ["Flute", "Oboes"]


def test_a_scan_of_parts_may_have_a_page_with_a_line_of_text():
    """Pages 69 and 70 of «The Ride of the Valkyries» carry «The Ride of the Valkyries» and «3rd Trombone» as text."""
    texts = [worker.ScanText("The Ride of the Valkyries\nFlute.   arr. by L.P."), worker.ScanText("Flute."),
             worker.ScanText("The Ride of the Valkyries\nOboes.   arr. by L.P."), worker.ScanText("Oboes."),
             worker.ScanText("Oboes."), worker.ScanText("Oboes."), worker.ScanText("Oboes."), worker.ScanText("Oboes."),
             worker.ScanText("Oboes."), '"The Ride of the Valkyries"', "3rd Trombone"]
    assert worker.scan_part_starts(texts) == [0, 2, 9]
    assert worker.scan_part_starts(["Flute 1", "Flute 1", "Oboe"]) is None, "a digital PDF keeps its own grouping"


def test_the_numbers_printed_at_the_foot_of_a_page_count_its_bars():
    from omr.worker import printed_measures
    assert printed_measures("Picc.\n   3    3    3\n  88   89   90   91  92   93 94   95  96\nv. 2, May 2015") == 9
    assert printed_measures("  2  3  4\n  2  3  4\n  71  72  73  74  75\n") == 5, "the row of the bars, not the repeated counts"
    assert printed_measures("Flute 1\n120 bpm\n") is None
    assert printed_measures(" 5  9  13  17 ") is None, "one number a line is not one a bar"


# --- long rests of a part ---------------------------------------------------------------------------------------------
def _part_page(resting: set[int], count: int) -> bytes:
    """A page of one part in 4/4 (divisions 2): a whole rest in the measures given, a whole note in the others."""
    measures = []
    for index in range(count):
        attributes = ('<attributes><divisions>2</divisions><key><fifths>0</fifths></key><time><beats>4</beats>'
                      '<beat-type>4</beat-type></time><clef><sign>G</sign><line>2</line></clef></attributes>'
                      if index == 0 else "")
        sound = '<rest/>' if index in resting else '<pitch><step>C</step><octave>5</octave></pitch>'
        measures.append(f'<measure number="{index + 1}">{attributes}<note>{sound}<duration>8</duration>'
                        f'<type>whole</type></note></measure>')
    return ('<?xml version="1.0" encoding="UTF-8"?><score-partwise version="4.0"><part-list><score-part id="P1">'
            '<part-name>Part 1</part-name></score-part></part-list><part id="P1">' + "".join(measures)
            + '</part></score-partwise>').encode()


def _rests_of(xml: bytes) -> list[bool]:
    from xml.etree import ElementTree as ET
    return [all(item.find("rest") is not None for item in measure.findall("note"))
            for measure in ET.fromstring(xml).find("part").findall("measure")]


# «Diabolus» (2026-12-01), page 1: three lines of one part, each its own staff. Line 2 (measures 16-24) has a rest of 5
# measures that copista read as one; line 3 (25-40) one of 13 it missed, its barline unseen, joined to the next measure.
DIABOLUS_LINES = [(201.0, 53.0, [53.0, 145.0, 200.0, 305.0, 428.0]), (281.0, 53.0, [53.0, 325.0, 439.0]),
                  (360.0, 53.0, [53.0, 274.0])]


def _diabolus_words(after_thirteen: str = "41"):
    Word = worker.Word
    return [Word("16", 53.0, 64.0, 186.0, 11.0), Word("5", 245.0, 251.0, 188.0, 11.0), Word("3", 400.0, 406.0, 230.0, 11.0),
            Word("25", 53.0, 64.0, 266.0, 11.0), Word("13", 139.0, 151.0, 268.0, 11.0),
            Word(after_thirteen, 53.0, 64.0, 345.0, 11.0)]


def test_a_long_rest_of_a_part_lasts_the_measures_printed_over_it():
    triplet = worker.Word("3", 470.0, 476.0, 195.0, 11.0)   # over the notes of line 2, closer to the staff
    xml = worker.with_long_rests(_part_page({2}, 10), DIABOLUS_LINES, _diabolus_words() + [triplet])
    rests = _rests_of(xml)
    assert len(rests) == 9 + 16 + 2, "the numbers printed at the start of the lines: 25 - 16 and 41 - 25"
    assert rests[:9] == [False, False, True, True, True, True, True, False, False], "the rest read as one is five"
    assert rests[9:25] == [True] * 13 + [False] * 3, "the rest copista missed comes before the measure it was joined to"
    from xml.etree import ElementTree as ET
    numbers = [measure.get("number") for measure in ET.fromstring(xml).find("part").findall("measure")]
    assert numbers == [str(number) for number in range(1, 28)]


def test_a_long_rest_the_printed_numbers_disprove_is_left_as_read():
    xml = worker.with_long_rests(_part_page({2}, 10), DIABOLUS_LINES, _diabolus_words(after_thirteen="40"))
    assert len(_rests_of(xml)) == 9 + 3 + 2, "16 + 9 is 25, but 25 + 3 + 13 is not 40: the third line stays as read"


def test_without_the_next_line_s_number_no_rest_is_lengthened():
    """«Poble de foc» (2026-12-29): a number over a rest that no printed measure number checks (a metronome mark, a rehearsal
    number) made rests of 60 and 70 measures, and pages of 400. Unchecked, nothing changes."""
    Word = worker.Word
    lines = [(201.0, 53.0, [53.0, 200.0, 305.0]), (281.0, 53.0, [53.0, 325.0])]
    words = [Word("8", 245.0, 251.0, 188.0, 11.0), Word("13", 139.0, 151.0, 268.0, 11.0)]
    assert len(_rests_of(worker.with_long_rests(_part_page({1}, 5), lines, words))) == 5


def test_the_measure_number_of_a_line_is_read_a_little_after_where_the_staff_starts():
    """«Poble de foc», page 83: the measure numbers are printed 9 points after the staff's start; taken for the number of a
    rest, the «214» of the first line made a rest of 214 measures."""
    Word = worker.Word
    lines = [(66.0, 36.0, [36.0, 120.0, 200.0]), (132.0, 36.0, [36.0, 250.0])]
    words = [Word("214", 45.0, 60.0, 57.0, 11.0), Word("60", 427.0, 439.0, 114.0, 11.0), Word("222", 45.0, 60.0, 123.0, 11.0)]
    assert len(_rests_of(worker.with_long_rests(_part_page({0, 3}, 5), lines, words, 224))) == 5


def test_a_score_page_is_left_as_read():
    xml = page(2, 4, "C")
    assert worker.with_long_rests(xml, DIABOLUS_LINES, _diabolus_words()) == xml


def test_the_last_line_is_checked_with_the_first_number_of_the_next_page():
    Word = worker.Word
    lines = [(201.0, 53.0, [53.0, 200.0, 305.0])]
    words = [Word("185", 53.0, 70.0, 186.0, 11.0), Word("8", 139.0, 145.0, 188.0, 11.0)]
    following = [Word("3", 300.0, 306.0, 40.0, 11.0), Word("195", 53.0, 70.0, 80.0, 11.0), Word("200", 53.0, 70.0, 160.0, 11.0)]
    assert worker.next_page_number(following, 53.0) == 195, "the page number is not where the lines start"
    assert len(_rests_of(worker.with_long_rests(_part_page(set(), 3), lines, words, 196))) == 3 + 8, "185 + 11 is 196"
    assert len(_rests_of(worker.with_long_rests(_part_page(set(), 3), lines, words, 195))) == 3, "185 + 11 is not 195"


def test_each_tempo_of_a_part_goes_to_the_measure_of_its_line_it_is_over():
    """«Diabolus» (2026-12-01): only the first staff's measures were known, so a part's page, of several lines, had more
    measures than those and kept no tempo; the work went on at the Largo's ♩ = 50."""
    Word = worker.Word
    lines = [(82.0, 53.0, [53.0, 200.0, 300.0]), (166.0, 53.0, [53.0, 250.0])]
    words = [Word("Allegretto", 210.0, 267.0, 64.6, 11.9), Word("q=", 270.0, 282.0, 63.0, 11.9),
             Word("100", 286.0, 305.0, 64.6, 11.9),
             Word("Allegretto", 115.0, 172.0, 150.0, 11.9), Word("q.=66", 176.0, 203.0, 150.0, 11.9)]
    xml = worker.with_page_tempos(_part_page(set(), 5), [53.0, 200.0, 300.0], lines, words)
    from xml.etree import ElementTree as ET
    tempos = [(index, sound.get("tempo")) for index, measure in enumerate(ET.fromstring(xml).find("part").findall("measure"))
              for sound in measure.iter("sound")]
    assert tempos == [(1, "100"), (3, "99")]


def _staves_page(plays: list[set[int]], count: int) -> bytes:
    """A page of one staff per part, in 4/4: each part sounds a whole note in the measures given and rests in the others."""
    part_list, body = "", ""
    for number, sounding in enumerate(plays, 1):
        part_list += f'<score-part id="P{number}"><part-name>Part {number}</part-name></score-part>'
        measures = []
        for index in range(count):
            attributes = ('<attributes><divisions>2</divisions><key><fifths>0</fifths></key><time><beats>4</beats>'
                          '<beat-type>4</beat-type></time><clef><sign>G</sign><line>2</line></clef></attributes>'
                          if index == 0 else "")
            sound = f'<pitch><step>{"CDEFGAB"[number % 7]}</step><octave>5</octave></pitch>' if index in sounding else '<rest/>'
            measures.append(f'<measure number="{index + 1}">{attributes}<note>{sound}<duration>8</duration>'
                            f'<type>whole</type></note></measure>')
        body += f'<part id="P{number}">{"".join(measures)}</part>'
    return (f'<?xml version="1.0" encoding="UTF-8"?><score-partwise version="4.0"><part-list>{part_list}</part-list>'
            f'{body}</score-partwise>').encode()


def _sounding(xml: bytes) -> list[list[str | None]]:
    from xml.etree import ElementTree as ET
    return [[measure.findtext("note/pitch/step") for measure in part.findall("measure")]
            for part in ET.fromstring(xml).findall("part")]


def test_a_staff_copisteria_saw_twice_is_one_staff_again():
    # «Parade of the Charioteers» (2026-12-29), a tilted scan: copisteria found the trumpets' staff twice, a point apart,
    # and each copy read part of its measures; the work came out with staves «Parte 11», «Parte 13»… among the brass.
    xml = _staves_page([{0, 1, 2, 3}, {0, 1}, {2, 3}, {0, 1, 2, 3}], 4)
    joined, kept = worker.without_doubled_staves(xml, [100.0, 140.0, 141.0, 180.0])
    assert kept == [0, 1, 3]
    assert _sounding(joined) == [["D"] * 4, ["E", "E", "F", "F"], ["G"] * 4]
    assert worker.staves(joined) == 3


def test_staves_far_apart_are_left_as_they_are():
    xml = _staves_page([{0, 1}, {2, 3}], 4)
    assert worker.without_doubled_staves(xml, [100.0, 140.0]) == (xml, [0, 1])
    assert worker.without_doubled_staves(xml, [100.0]) == (xml, [0, 1]), "staves and places that do not agree"


def test_a_line_of_a_part_copisteria_saw_twice_does_not_make_two_staves():
    # «Parade of the Charioteers» (2026-12-29): on a scanned part the first line was found twice, and copisteria wrote the
    # page as two staves, the second with that line's first measures; the whole bassoon part was left out as a score.
    xml = _staves_page([{2, 3, 4, 5}, {0, 1}], 6)
    joined, kept = worker.without_doubled_staves(xml, [87.3, 88.9, 175.8, 263.3])
    assert kept == [0, 2, 3]
    assert worker.staves(joined) == 1
    assert _sounding(joined) == [["E", "E", "D", "D", "D", "D"]]


def test_a_part_page_of_two_staves_without_a_line_seen_twice_is_left_as_it_is():
    xml = _staves_page([{2, 3, 4, 5}, {0, 1}], 6)
    assert worker.without_doubled_staves(xml, [87.3, 175.8, 263.3]) == (xml, [0, 1])


def test_the_percussion_parts_are_named_by_their_part_not_by_what_they_play():
    """«Poble de foc» (2026-12-29): below the title, «Percussion 2 (1 player)» and then the instruments it plays in brackets
    over three lines; the shortest piece naming an instrument was «Susp.Cymbal, Congas) )», and the third page of
    Percussion 3, with «Cymbal A2» written in its music, started a part of its own. Percussion 1 and 2 became one part like
    no staff of the score."""
    from backend.domain.instrument_catalog import seed_instruments
    saved = worker.catalog
    worker.catalog = worker.Catalog({"instruments": list(seed_instruments()), "learned": []})
    try:
        first = ("Poble de Foc\nEstampes Simfòniques\nPercussion 2 (1 player)\n( S.D., 3 Toms\nOcean Drum, W. Machine\n"
                 "Susp.Cymbal, Congas) )\nFesta d'Interés Turístic Local\n" + MUSIC)
        assert worker.instrument_name(first) == "Percussion 2 (1 player)"
        third = "Poble de foc\n3\nb                         ˙.                      ˙.\nCymbal A2\n" + MUSIC
        texts = ["Poble de Foc\nPercussion 3 (2 player)\n( B.D., Cymbal A2,\nSplash Cymbal.12\"\nBongos, Tam-Tam )\n" + MUSIC,
                 "Poble de foc\n2\n" + MUSIC, third, "Poble de foc\n4\n" + MUSIC, first, "Poble de foc\n2\n" + MUSIC]
        groups = worker._parts_of([(b"x", text) for text in texts])
        assert [(name, len(found)) for name, found, _ in groups] == [("Percussion 3 (2 player)", 4), ("Percussion 2 (1 player)", 2)]
    finally:
        worker.catalog = saved


def test_a_staff_changes_instrument_only_between_two_mallet_instruments():
    """«Three Movements for an Imaginary City» (2026-12-29): the soloist's staff says «Mar.» and, in movement II, «Vib.».
    Another name beside a wind's staff is a misread, never a change of instrument."""
    from backend.domain.instrument_catalog import seed_instruments
    saved = worker.catalog
    worker.catalog = worker.Catalog({"instruments": list(seed_instruments()), "learned": []})
    try:
        assert worker.changes_instrument("Mar.", "Vib.") and worker.changes_instrument("Vibraphone", "Marimba")
        assert not worker.changes_instrument("Mar.", "Marimba"), "the same instrument"
        assert not worker.changes_instrument("Fl.", "Ob."), "a misread wind name"
        assert not worker.changes_instrument("Perc. 1", "Perc. 2"), "two percussion parts without a pitch"
    finally:
        worker.catalog = saved


def test_a_staff_of_two_players_named_twice_is_the_staff_of_both():
    """«Three Movements for an Imaginary City» (2026-12-29): where both bassoons play one staff, Dorico names it «Bsn.1 Bsn. 2»
    or «Bassoon 1 Bassoon 2», and «1 Euph. 2» the euphoniums'. Those names matched no staff of the fullest page: its pages
    were placed by clef, one staff off, and the soloist's marimba was joined to the tenor saxophones."""
    from backend.domain.instrument_catalog import seed_instruments
    saved = worker.catalog
    worker.catalog = worker.Catalog({"instruments": list(seed_instruments()), "learned": []})
    try:
        assert worker.same_part("Bsn.1 Bsn. 2", "Bsn.1") and worker.same_part("Bassoon 1 Bassoon 2", "Bsn.1")
        assert worker.same_part("1 Euph. 2", "Euph. 1") and worker.same_part("Trombone 1.2", "Tbn. 1 Tbn. 2")
        assert not worker.same_part("Bsn.1 Bsn. 2", "Cl. in B♭ 1"), "another instrument"
        assert not worker.same_part("Tbn. 1 Tbn. 2", "Tbn. 3"), "other players"
    finally:
        worker.catalog = saved
