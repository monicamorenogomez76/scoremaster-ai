"""PDF reader of ScoreMaster, run by GitHub Actions in its private repository (scoremaster-omr; decided
2026-10-27: Hugging Face no longer runs code for free). ScoreMaster starts the workflow with a job: the PDFs to download
from it, the kind of work (found out from the pages, one score, or the parts of a work with one PDF per
instrument) and a one-time token. The
reader downloads the PDFs with that token, reads them page by page with copista-2m, tells ScoreMaster how far it got
and sends back the work's MusicXML, already prepared when it can (2026-11-04), or why it failed. The PDFs live in a temporary folder deleted at the end, and the
token is masked in the log. The job is read from GitHub's event file, never from a variable of the step, which GitHub
prints in the log (2026-10-27)."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from difflib import SequenceMatcher
import html
import json
import os
import re
from collections import Counter
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree import ElementTree
from xml.sax.saxutils import escape

import httpx

from omr.margin import PageText, Word, names_at, names_by_staff, one_system, tempo_marks, page_words, split_capitals, words_of
from omr.merge import add_instrumentation, add_rests, add_tempo, check_with_parts, combine_parts, drop_empty_measures, fill_lost_rests, join_pages, measure_count, number_by_movement, resting_measures, shorten_upbeat, silent_page, staff_of
from omr.ocr import ScanWords, placed_words

try:
    # ScoreMaster's instrument catalog (2026-10-28), checked out with the reader; an older workflow brings only omr/.
    from backend.domain.instrument_catalog import instrument_name_key, match_instrument_name, use_catalog, written_key
except ImportError:
    use_catalog = None

MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_FILES = 40
MAX_PAGES = 300
PAGE_TIMEOUT_SECONDS = 300
# copisteria finds its weights in models/ of its own folder (the workflow prepares it).
COPISTERIA_DIR = Path(os.environ.get("COPISTERIA_DIR", "copisteria"))


class Refused(Exception):
    """A reason to tell ScoreMaster, in Spanish. The reader's repository is public (2026-11-01), so the log gets its own
    text when the reason names a file: anyone can read the log, and it never says which work was read."""

    def __init__(self, reason: str, logged: str | None = None):
        super().__init__(reason)
        self.logged = logged or reason


class PageFailed(Exception):
    """copista could not read a page; the message is the end of its error, for the log only."""


class _Copista:
    """copista-2m loaded once for the whole job (2026-10-28: a process per page loaded PyTorch and the model again
    for every page)."""
    model = None
    systems = None

    @classmethod
    def read(cls, pdf_path: str, number: int, out_dir: str, detector: str = "2m") -> bytes:
        os.environ["COPISTERIA_DETECTOR"] = detector
        from copisteria import read
        from copisteria.paths import EVIDENCE
        from copisteria.pipeline import transcribe
        from copisteria.vision.page.scan import from_pdf
        if cls.model is None:
            cls.model = read.load_model(str(EVIDENCE), "cpu")
        import copisteria.front as front
        if cls.systems is None:
            cls.systems = front._systems
        # The staves of a page named one by one are one system (2026-11-21, «1812»), and each staff read takes the name
        # beside it: copisteria misses those resting, and by clef and key alone three clarinets are alike.
        # A scan has no text: its words are read with OCR (2026-12-29).
        words = placed_words(pdf_path, number)
        found: list = []

        def alone(staves) -> bool:
            if one_system([(staff.y0 / PIXELS_PER_POINT, staff.y1 / PIXELS_PER_POINT, staff.x0 / PIXELS_PER_POINT)
                           for staff in staves], words):
                found[:] = staves
                return True
            return False
        # Where each measure of the first staff starts, for the tempo marks over them (2026-11-22).
        starts: list[float] = []
        # And of every staff, with its top and left, for the long rests of a part (2026-12-01).
        lines: list[tuple[float, float, list[float]]] = []

        def measures_of(syms, staves) -> None:
            if staves:
                starts[:] = sorted(syms[index].box[0] / PIXELS_PER_POINT for index in staves[0].bars)
            lines[:] = [(staff.y0 / PIXELS_PER_POINT, staff.x0 / PIXELS_PER_POINT,
                         sorted(syms[index].box[0] / PIXELS_PER_POINT for index in staff.bars)) for staff in staves]
        # A scanned part names one instrument at its top: each of its lines is a system (2026-11-23).
        single = one_part_scan(pdf_path, number)
        front._systems = whole_systems(front, alone, original=cls.systems, seen=measures_of, apart=lambda staves: single)
        png = page_image(pdf_path, number, out_dir, extract=lambda *place: from_pdf(place[0], place[1], Path(place[2])))
        xml = transcribe(png, cls.model).encode("utf-8")
        if lines:
            joined, kept = without_doubled_staves(xml, [top for top, _, _ in lines])
            if joined is not xml:
                print(f"Página {number}: {len(lines) - len(kept)} pentagramas vistos dos veces se unen.", flush=True)
                xml = joined
                if len(found) == len(lines):
                    found[:] = [found[index] for index in kept]
                lines[:] = [lines[index] for index in kept]
        if found and staves(xml) == len(found):
            xml = with_names(xml, names_at(words, [(staff.y0 + staff.y1) / 2 / PIXELS_PER_POINT for staff in found],
                                           min(staff.x0 for staff in found) / PIXELS_PER_POINT))
        if not words:
            return xml
        # Its tempo marks, but not its long rests: the numbers OCR reads over a scanned part are not sure enough.
        if isinstance(words, ScanWords):
            return with_page_tempos(xml, starts, lines, words)
        following = next_page_number(page_words(pdf_path, number + 1), lines[0][1]) if lines else None
        return with_long_rests(with_page_tempos(xml, starts, lines, words), lines, words, following)


# copisteria draws a digital PDF's page at 300 ppi; pdftotext places its words in points.
PIXELS_PER_POINT = 300 / 72


def whole_systems(front, alone, original=None, seen=None, apart=lambda staves: False):
    """copisteria's grouping of staves into systems, with every staff joined to the one above it on a page where
    alone(staves) says they are one system: the bar lines of a band score break between the families (woodwinds,
    brass, percussion), and copisteria took each family for a system of its own. Where apart(staves) says the page is
    one part, each staff is a system of its own (2026-11-23, «The Ride of the Valkyries»: the eight lines of an engraved
    part read as one system of eight staves)."""
    original = original or front._systems

    def systems(syms, staves, *args, **kwargs):
        if apart(staves):
            saved = front._ink_links, front._braced, front._opening_line, front._pale_line
            front._ink_links = lambda *_: (0.0, 0.0)
            front._braced = lambda *_: False
            front._opening_line = lambda *_: 0.0
            front._pale_line = lambda *_: 0.0
            try:
                found = original(syms, staves, *args, **kwargs)
            finally:
                front._ink_links, front._braced, front._opening_line, front._pale_line = saved
        elif not alone(staves):
            found = original(syms, staves, *args, **kwargs)
        else:
            saved = front._ink_links, front._braced
            front._ink_links = lambda *_: (front.INK_LINK + 1, 1.0)
            front._braced = lambda *_: True
            try:
                found = original(syms, staves, *args, **kwargs)
            finally:
                front._ink_links, front._braced = saved
        if seen:
            seen(syms, staves)
        return found
    return systems


# A tempo mark starts a little after its barline (a rehearsal letter's box, the first note): this far before a measure,
# in points, it is still that measure's.
TEMPO_SLACK = 8.0


def with_tempos(xml: bytes, starts: list[float], marks: list[tuple[float, int, float]]) -> bytes:
    """The page with each tempo mark in the measure it is over (2026-11-22, «1812»), by where the measures start
    (points); nothing when those are not the page's measures."""
    if not marks or len(starts) != measure_count(xml):
        return xml
    for left, beats_per_minute, beat_quarters in marks:
        measure = max((index for index, start in enumerate(starts) if start <= left + TEMPO_SLACK), default=0)
        xml = add_tempo(xml, beats_per_minute, beat_quarters, measure)
    return xml


# A long rest of a part (2026-12-01, «Diabolus»: 258 measures read of 352): copista reads «5 measures of rest» as one, or
# misses it when it does not see its barline. The number printed over it, a little above the staff, says how long it is,
# and the measure number printed at the start of each line checks it. Both are this far above the staff's top, in points
# (13 and 15 in «Diabolus»); a triplet's 3 over the notes is closer (6).
LINE_NUMBER_RISE = (9.0, 20.0)
# The measure number of a line is printed where the staff starts, up to this far after it, in points (0 in «Diabolus», 9 in
# «Poble de foc»); the number of a rest is printed over its measure, further on.
LINE_NUMBER_SLACK = 15.0


# Two staves found this close, in points, are one staff seen twice (2026-12-29, «Parade of the Charioteers»: on a tilted
# scan copisteria found five staves of each page of its score twice, a point apart, and each copy read part of the
# measures). The staves of a score are some 35 points apart.
DOUBLED_STAFF = 4.0


def without_doubled_staves(xml: bytes, tops: list[float]) -> tuple[bytes, list[int]]:
    """The page with each staff copisteria saw twice as one: a measure where the first copy only rests takes the second
    copy's. tops: the top of each staff, in points, top to bottom. On a part's page, whose lines are systems of one staff,
    copisteria writes a line seen twice as a second staff of the whole page (2026-12-29, «Parade»): its staves become
    one. Returns the page and the staves (lines) kept, by their place; the page as read when its staves and the places
    do not agree."""
    doubled = {index for index in range(1, len(tops)) if tops[index] - tops[index - 1] <= DOUBLED_STAFF}
    counts = _staff_counts(xml)
    every = list(range(len(counts)))
    kept = [index for index in range(len(tops)) if index not in doubled]
    if not doubled or counts != [1] * len(counts):
        return xml, every
    if len(counts) == len(tops):
        into = {index: max(at for at in kept if at < index) for index in doubled}
    elif 1 < len(counts) <= 1 + len(doubled) and len(counts) < len(kept):
        into = {index: 0 for index in range(1, len(counts))}
    else:
        return xml, every
    root = ElementTree.fromstring(xml)
    parts, entries = root.findall("part"), root.find("part-list").findall("score-part")

    def sounds(measure) -> bool:
        return any(item.find("rest") is None for item in measure.findall("note"))
    for index, own in sorted(into.items()):
        for measure, copy in zip(parts[own].findall("measure"), parts[index].findall("measure")):
            if sounds(copy) and not sounds(measure):
                for item in [item for item in measure if item.tag in ("note", "backup", "forward")]:
                    measure.remove(item)
                at = next((place for place, item in enumerate(measure) if item.tag == "barline" and item.get("location") != "left"),
                          len(measure))
                for item in [item for item in copy if item.tag in ("note", "backup", "forward")]:
                    measure.insert(at, item)
                    at += 1
        root.remove(parts[index])
        root.find("part-list").remove(entries[index])
    return ElementTree.tostring(root, encoding="utf-8", xml_declaration=True), kept


def next_page_number(words: list[Word], left: float) -> int | None:
    """The measure number printed at the start of the first line of a page, where the lines start (in points)."""
    found = sorted((word for word in words if word.text.isdigit() and abs(word.left - left) <= LINE_NUMBER_SLACK),
                   key=lambda word: word.middle)
    return int(found[0].text) if found else None


def with_long_rests(xml: bytes, lines: list[tuple[float, float, list[float]]], words: list[Word],
                    following: int | None = None) -> bytes:
    """The page of one part, each staff a line of its own, with its long rests as many measures as they last. lines: the
    top, left and measure starts of each staff, in points, top to bottom; following: the number of the next page's first
    line. A rest is lengthened only when the printed measure numbers of its line and the next one confirm the count
    (2026-12-29, «Poble de foc»: unchecked, a metronome mark or a rehearsal number over a rest made pages of 400 measures)."""
    resting = resting_measures(xml)
    if not lines or sum(len(starts) for _, _, starts in lines) != len(resting) or _staff_counts(xml) != [1]:
        return xml
    plan, at = [], 0
    for top, left, starts in lines:
        above = [word for word in words if word.text.isdigit()
                 and top - LINE_NUMBER_RISE[1] <= word.middle <= top - LINE_NUMBER_RISE[0]]
        at_start = lambda word: -LINE_NUMBER_SLACK <= word.left - left <= LINE_NUMBER_SLACK
        printed = next((int(word.text) for word in above if at_start(word)), None)
        rests = []
        for word in above:
            if not at_start(word) and int(word.text) >= 2:
                centre = (word.left + word.right) / 2
                index = at + max((place for place, start in enumerate(starts) if start <= centre), default=0)
                rests.append((index, int(word.text), resting[index]))
        plan.append((printed, len(starts), rests))
        at += len(starts)
    chosen = []
    for here, (printed, count, rests) in enumerate(plan):
        after = plan[here + 1][0] if here + 1 < len(plan) else following
        if printed is not None and after is not None and after > printed:
            if after - printed == count + sum(length - 1 if read_as_one else length for _, length, read_as_one in rests):
                chosen += rests
    return add_rests(xml, chosen) if chosen else xml


def with_page_tempos(xml: bytes, starts: list[float], lines: list[tuple[float, float, list[float]]],
                     words: list[Word]) -> bytes:
    """The page with its tempo marks. On a part's page, each line a staff of its own, each mark goes to the measure of the
    line under it (2026-12-01, «Diabolus»: only the first staff's measures were known, and the part's pages kept no
    tempo); elsewhere by the first staff's measures, those of the score's system."""
    if not lines or _staff_counts(xml) != [1] or sum(len(found) for _, _, found in lines) != measure_count(xml):
        return with_tempos(xml, starts, tempo_marks(words))
    at, above = 0, float("-inf")
    for top, _, found in lines:
        # A tempo mark is printed over its line: between the line above and this one.
        for left, beats_per_minute, beat_quarters in tempo_marks([word for word in words if above < word.middle <= top]):
            measure = max((index for index, start in enumerate(found) if start <= left + TEMPO_SLACK), default=0)
            xml = add_tempo(xml, beats_per_minute, beat_quarters, at + measure)
        at, above = at + len(found), top
    return xml


_GENERIC_PART = re.compile(r"Part \d+")
# The names of the staves of one part, when copisteria wrote several in one (the cymbals and the chimes of «1812»).
STAFF_NAMES_JOIN = " / "


def _staff_counts(xml: bytes) -> list[int]:
    return [max([int(item.text) for item in part.iter("staves") if (item.text or "").isdigit()], default=1)
            for part in ElementTree.fromstring(xml).findall("part")]


def with_names(xml: bytes, names: list[str | None]) -> bytes:
    """The page with each part named after the names of its staves, given one per staff in order; a part without one
    keeps copisteria's «Part n»."""
    found, at = [], 0
    for count in _staff_counts(xml):
        own = names[at:at + count]
        at += count
        found.append(STAFF_NAMES_JOIN.join(name or "" for name in own) if any(own) else None)
    parts = iter(found)

    def named(match: re.Match) -> str:
        name = next(parts, None)
        return f"<part-name>{escape(name)}</part-name>" if name else match.group(0)
    return re.sub(r"<part-name>[^<]*</part-name>", named, xml.decode("utf-8")).encode("utf-8")


def names_in(xml: bytes) -> list[str | None] | None:
    """The name of each staff of a page given by with_names, None for a staff without; None when none has one."""
    names: list[str | None] = []
    for count, name in zip(_staff_counts(xml), re.findall(r"<part-name>([^<]*)</part-name>", xml.decode("utf-8"))):
        own = [None] * count if _GENERIC_PART.fullmatch(name) else html.unescape(name).split(STAFF_NAMES_JOIN)
        names += [item or None for item in own] if len(own) == count else [html.unescape(name)] * count
    return names if any(names) else None


# Narrower than any page of music: at copisteria's 300 ppi an A4 page is 2480 pixels wide, a scan at 150 ppi 1240.
WHOLE_PAGE_PIXELS = 1000


def _drawn(pdf_path: str, number: int, out_dir: str) -> Path:
    """The page drawn whole at 300 ppi in grey, as copisteria draws a page without one embedded scan."""
    prefix = Path(out_dir) / f"whole-{number}"
    subprocess.run(["pdftoppm", "-f", str(number), "-l", str(number), "-r", "300", "-gray", "-png", "-singlefile",
                    pdf_path, str(prefix)], check=True)
    return prefix.with_suffix(".png")


def page_image(pdf_path: str, number: int, out_dir: str, extract, render=_drawn) -> Path:
    """The image copista reads of a page. copisteria takes a page with one embedded image for a scan and reads that image
    (2026-11-20, «Arabian Dances» page 4: the code of «Hear and download» at its foot, 90 × 61 pixels, so the first page
    of the score had no staves); an image smaller than any page is not the page, which is then drawn whole."""
    page = extract(pdf_path, number, out_dir)
    return render(pdf_path, number, out_dir) if min(page.size) < WHOLE_PAGE_PIXELS else page.path


def _timed_out(signum, frame):
    raise TimeoutError


def read_page(pdf_path: str, number: int, out_dir: str, detector: str = "2m") -> bytes:
    """One page read by copista-2m, or the detector given, at most PAGE_TIMEOUT_SECONDS."""
    import signal
    import traceback
    previous = signal.signal(signal.SIGALRM, _timed_out)
    signal.alarm(PAGE_TIMEOUT_SECONDS)
    try:
        return _Copista.read(pdf_path, number, out_dir, detector)
    except TimeoutError:
        raise PageFailed(f"More than {PAGE_TIMEOUT_SECONDS} s on one page.") from None
    except Exception:
        raise PageFailed("\n".join(traceback.format_exc().strip().splitlines()[-6:])) from None
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


DEFAULT_READ_PAGE = read_page
# copista-2m may take a page of a score apart into short systems (2026-11-07, «The Lion King»: a page of three measures came
# out with 12 staves of 20 and 12 measures, and every later measure moved); copista-28m read those pages whole. It is slower
# and its weights weigh 115 MB, so only the pages left short are read with it, and they are downloaded only then.
BIG_DETECTOR_REPOSITORY = "kobimusic/copista-28m"
BIG_DETECTOR_REVISION = "44464d11234a22ba23634ec8eb1e31e3b012021a"
BIG_DETECTOR_FILE = "small/v7_obj-recall-30m_best.pt"
MAX_SECOND_READINGS = 40
# After the last page, how often the reader tells ScoreMaster it is still joining the work, in seconds: ScoreMaster
# gives a reading up after 30 minutes with no news (2026-11-21, «1812» took 34 minutes rereading and joining).
JOINING_NEWS_EVERY = 300
SUSPICIOUS_MEASURES = 2
# Several processes of one processor each read faster than one process with all of them (2026-11-03, 12 pages on four
# processors: 54 s one after another, 43 s with four threads, 29 s two by two, 22 s four processes of one). GitHub's
# machine for public repositories has four processors and 16 GB. OMR_PAGE_WORKERS changes it.
MAX_PAGE_WORKERS = 4


def page_workers() -> int:
    try:
        configured = int(os.environ.get("OMR_PAGE_WORKERS", "0"))
    except ValueError:
        configured = 0
    return max(1, configured) if configured else max(1, min(MAX_PAGE_WORKERS, os.cpu_count() or 1))


def _one_thread() -> None:
    """Each process reads on one processor, so that they do not fight over them."""
    for name in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
        os.environ[name] = "1"


def _torch_threads(count: int) -> None:
    import torch
    torch.set_num_threads(count)


def _all_processors(set_threads=None) -> None:
    """The big model reads alone in its process: on every processor of the machine. PyTorch takes by default only the
    physical cores, half the processors of GitHub's machines (2026-11-21, «1812»: 46 s a page)."""
    count = os.cpu_count() or 1
    for name in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
        os.environ[name] = str(count)
    (set_threads or _torch_threads)(count)


def _read_one(read_page, pdf_path: str, number: int, out_dir: str):
    """The page read, or why it could not be (an exception returned, so that it crosses between processes)."""
    try:
        return read_page(pdf_path, number, out_dir)
    except Exception as error:
        return error


def read_pages(pages: list[tuple[str, str, int]], read_page, out_dirs: dict, workers: int, on_done) -> dict:
    """{(name, path, number): MusicXML or the exception} of every page, read by `workers` processes at once; on_done is
    called after each page, in the order they finish."""
    results = {}
    if workers <= 1 or len(pages) <= 1:
        for page in pages:
            results[page] = _read_one(read_page, page[1], page[2], out_dirs[page[1]])
            on_done()
        return results
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor, as_completed
    from concurrent.futures.process import BrokenProcessPool
    try:
        with ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context("fork"),
                                 initializer=_one_thread) as pool:
            futures = {pool.submit(_read_one, read_page, page[1], page[2], out_dirs[page[1]]): page for page in pages}
            for future in as_completed(futures):
                results[futures[future]] = future.result()
                on_done()
    except BrokenProcessPool:
        # A process died (out of memory): the pages left are read one after another.
        print(f"Un lector se detuvo; se leen de una en una las {len(pages) - len(results)} páginas que faltan.", flush=True)
        left = [page for page in pages if page not in results]
        results.update(read_pages(left, read_page, out_dirs, 1, on_done))
    return results


def count_pages(pdf_path: str) -> int:
    output = subprocess.run(["pdfinfo", pdf_path], check=True, capture_output=True, text=True, timeout=30).stdout
    return next(int(line.split()[1]) for line in output.splitlines() if line.startswith("Pages:"))


def payload_from_environment() -> dict:
    """The job as ScoreMaster sent it. Its addresses must be ScoreMaster's, over https (http only on this machine)."""
    data = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())["client_payload"]
    callback = urlsplit(data["callback"])
    local = callback.hostname in ("127.0.0.1", "localhost")
    if callback.scheme != "https" and not local:
        raise ValueError("The callback must be https.")
    if any(urlsplit(item["url"]).netloc != callback.netloc for item in data["files"]):
        raise ValueError("The PDFs must come from ScoreMaster.")
    if data.get("kind") not in ("auto", "score", "parts") or not data["files"] or len(data["files"]) > MAX_FILES:
        raise ValueError("Unknown job.")
    return data


def _download(client: httpx.Client, folder: str, files: list[dict]) -> list[tuple[str, str]]:
    saved = []
    for index, item in enumerate(files):
        name = os.path.basename(item["name"]) or f"{index + 1}.pdf"
        content = client.get(item["url"]).raise_for_status().content
        if len(content) > MAX_FILE_BYTES:
            raise Refused(f"{name} supera {MAX_FILE_BYTES // (1024 * 1024)} MB.",
                          f"El archivo {index + 1} supera {MAX_FILE_BYTES // (1024 * 1024)} MB.")
        if not content.startswith(b"%PDF"):
            raise Refused(f"{name} no es un PDF.", f"El archivo {index + 1} no es un PDF.")
        path = os.path.join(folder, f"{index:02d}.pdf")
        Path(path).write_bytes(content)
        saved.append((name, path))
    return saved


# «Detectar solo» (2026-10-28): band PDFs usually bring the score and the parts in one file, in either order. A page
# with three or more staves is the score, one with one or two a part, and one copista cannot read (a cover, a text
# page) is skipped. A part's instrument is the short line of the page's text that names one; a page without it
# continues the part before. With named parts the work comes from them (copista reads them better and they say their
# instrument); without, from the score.
SCORE_STAVES = 3
INSTRUMENT_WORDS = re.compile(
    r"\b(flaut\w*|flute|fl[öo]te|piccolo|ottavino|oboe|hautbois|corno ingl\w*|english horn|fagot\w*|bassoon|basson|"
    r"clarin\w*|klarinette|requinto|sax\w*|trompet\w*|trumpet|tromba|cornet\w*|fliscorno|flugel\w*|trompa|horn|corno|"
    r"trombo\w*|tromb[óo]n|posaune|bombardino|euphonium|bar[íi]tono|baritone|tuba|contrabaj\w*|bass|bajo|percu\w*|"
    r"timbal\w*|timpani|caja|snare|bombo|platillos?|platos?|cymbals?|xil[óo]fono|xylophone|glockenspiel|lira|campanas|piano|"
    r"arpa|harp|violonchelo|cello|viola|viol[íi]n|violin|guitarra|guitar|"
    r"fl|ob|fg|cl|tpt|tp|trp|tbn|tb|hn|cr|tba|perc|timp|euph|bomb)\b\.?", re.IGNORECASE)


class Catalog:
    """ScoreMaster's catalog and the part names the account confirmed before (2026-10-28): a piece of text names an
    instrument when the catalog recognises it. Without them the reader keeps its short list of instrument words."""

    def __init__(self, document: dict | None = None):
        self.ready = bool(use_catalog and document and document.get("instruments"))
        self.learned = set(document.get("learned") or []) if self.ready else set()
        self.learned_instruments = dict(document.get("learned_instruments") or {}) if self.ready else {}
        if self.ready:
            use_catalog(document["instruments"])

    def names(self, piece: str) -> bool:
        piece = _flats(piece)
        if not self.ready:
            return bool(INSTRUMENT_WORDS.search(piece))
        return match_instrument_name(piece).identity is not None or instrument_name_key(piece) in self.learned

    def same(self, left: str, right: str) -> bool:
        """Two names of the same instrument and players («Tpt. 1» and «Trompeta en Sib 1»)."""
        if self.ready:
            first, second = match_instrument_name(_flats(left)), match_instrument_name(_flats(right))
            if first.identity and second.identity:
                if first.identity.canonical_id != second.identity.canonical_id:
                    return False
                # A part and the staff it shares under a brace (2026-11-21): «Flute 1» plays on «Fls. 1 2».
                numbers = [set(first.part_numbers), set(second.part_numbers)]
                return numbers[0] == numbers[1] or (all(numbers) and (numbers[0] <= numbers[1] or numbers[1] <= numbers[0]))
        return " ".join(left.casefold().split()) == " ".join(right.casefold().split())

    def same_players(self, left: str, right: str) -> bool:
        """The same instrument with the same part numbers for the catalog: «Flute 1» is not «Fls. 1 2» here. The clef and the
        key the names give must agree: «Bombardino in C» and «Bombardino Bb», «Tuba in Bb» and «Tuba in Eb» are two parts."""
        if not self.ready:
            return False
        left, right = _flats(left), _flats(right)
        first, second = match_instrument_name(left), match_instrument_name(right)
        keys = {written_key(left), written_key(right)} - {None}
        return bool(first.identity and second.identity and first.identity.canonical_id == second.identity.canonical_id
                    and set(first.part_numbers) == set(second.part_numbers) and _clefs(left) == _clefs(right)
                    and len(keys) <= 1)


catalog = Catalog()

# The clef a name gives: «Baritone T.C.» and «Baritone B.C.» are two parts of one instrument (treble and bass clef).
_CLEF_MARK = re.compile(r"\b([tb])\.?\s*c\b\.?|\b(treble|bass)\s+clef\b|\bclave\s+de\s+(sol|fa)\b", re.IGNORECASE)


def _clefs(name: str) -> set[str]:
    """«t» or «b» for each clef the name gives."""
    return {"t" if (mark.group(1) or "").lower() == "t" or (mark.group(2) or "").lower() == "treble"
            or (mark.group(3) or "").lower() == "sol" else "b" for mark in _CLEF_MARK.finditer(name)}


def _flats(text: str) -> str:
    """«≤» is how Finale's music font writes the flat in a PDF's text («B≤ Clarinet», «E≤ Alto Saxophone»)."""
    return text.replace("≤", "♭")


def _load_catalog(client: httpx.Client, callback: str) -> Catalog:
    try:
        return Catalog(client.get(callback + "/instruments").raise_for_status().json())
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        print("Sin el catálogo de ScoreMaster: los instrumentos se buscan con la lista corta del lector.", flush=True)
        return Catalog()


def mend_split_capitals(text: str, pairs: set[tuple[str, str]]) -> str:
    """The text with each (capital, rest) printed apart on its page written whole («F l. 1» is «Fl. 1»)."""
    for capital, rest in pairs:
        text = re.sub(rf"(?<!\S){re.escape(capital)} {re.escape(rest)}(?!\S)", capital + rest, text)
    return text


def page_text(pdf_path: str, number: int) -> str:
    """The text of a digital PDF's page (instrument names, titles); empty for a scan. A name whose capital was printed
    apart is written whole (2026-11-21, «1812»)."""
    try:
        text = subprocess.run(["pdftotext", "-f", str(number), "-l", str(number), "-layout", pdf_path, "-"],
                              check=True, capture_output=True, text=True, timeout=30).stdout
    except (subprocess.SubprocessError, OSError):
        return ""
    if not text.strip():
        return scan_header(pdf_path, number)
    pairs = split_capitals(page_words(pdf_path, number, joined=False)) if text.strip() else set()
    return mend_split_capitals(text, pairs) if pairs else text


# A scan without text (2026-11-23, «The Ride of the Valkyries», 76 pages of parts engraved a century ago): the name of
# each part is printed at the top of its pages, so the top of the page is read with OCR (tesseract) when the PDF has no
# text. Words far apart are written three spaces apart, as pdftotext -layout does: «Flute.» and «from R. Wagner's Music
# Drama:» on one line are two pieces.
SCAN_HEADER_SHARE = 0.15
SCAN_HEADER_DPI = 300


def laid_out(tsv: str) -> str:
    """tesseract's words with their place, as lines of text; words further apart than twice their height are pieces."""
    lines: dict[tuple, list[tuple[int, int, int, str]]] = {}
    for row in tsv.splitlines()[1:]:
        cells = row.split("\t")
        if len(cells) < 12 or cells[0] != "5" or not cells[11].strip():
            continue
        try:
            left, width, height = int(cells[6]), int(cells[8]), int(cells[9])
        except ValueError:
            continue
        lines.setdefault((cells[2], cells[3], cells[4]), []).append((left, width, height, cells[11].strip()))
    found = []
    for words in lines.values():
        words.sort()
        height = sorted(word[2] for word in words)[len(words) // 2]
        text, end = "", None
        for left, width, _, word in words:
            text += ("" if end is None else "   " if left - end > 2 * height else " ") + word
            end = left + width
        found.append(text)
    return "\n".join(found)


class ScanText(str):
    """The text of a scanned page read with OCR: its parts are told by their credits, its names have OCR slips."""


def scan_header(pdf_path: str, number: int) -> str:
    """The top of a scanned page read with OCR, laid out; empty without tesseract or when it fails."""
    try:
        info = subprocess.run(["pdfinfo", "-f", str(number), "-l", str(number), pdf_path], check=True,
                              capture_output=True, text=True, timeout=30).stdout
        size = re.search(r"size:\s*([\d.]+) x ([\d.]+) pts", info)
        if not size:
            return ScanText("")
        width, height = (float(value) * SCAN_HEADER_DPI / 72 for value in size.groups())
        image = subprocess.run(["pdftoppm", "-r", str(SCAN_HEADER_DPI), "-f", str(number), "-l", str(number), "-gray",
                                "-singlefile", "-x", "0", "-y", "0", "-W", str(int(width)),
                                "-H", str(int(height * SCAN_HEADER_SHARE)), "-png", pdf_path],
                               check=True, capture_output=True, timeout=60).stdout
        tsv = subprocess.run(["tesseract", "-", "-", "--psm", "6", "tsv"], input=image, check=True, capture_output=True,
                             timeout=60).stdout.decode("utf-8", "replace")
    except (subprocess.SubprocessError, OSError, ValueError):
        return ScanText("")
    return ScanText(laid_out(tsv))


# OCR slips in the names of old engraved parts (2026-11-23): the ordinal («1ST» read «457», «45T», «187»; «2ND» read
# «287», «2NP»; «3RD» read «38D», «32D») and the flat after the key («Bb» read «B>», «B)», «Bd», «Bp», «Br»; «E♭» read «Ep»,
# «Kb»).
_OCR_KEY = re.compile(r"^([A-GK])[b>)}\]|♭dpry]$", re.IGNORECASE)


def _ocr_ordinal(token: str) -> str | None:
    found = token.upper().strip(".,)°’'`_|")
    if not found or len(found) > 5 or not re.search(r"\d", found + ("1" if found.endswith(("ST", "ND", "RD", "TH")) else "")):
        return None
    if "TH" in found:
        return "4th"
    if re.search(r"N[DPB]|^2", found):
        return "2nd"
    if re.search(r"R[DP]|^3|^SR|8D|2D", found):
        return "3rd"
    if re.search(r"(S|5)(T|7)$|^1|87$|57$|^4", found):
        return "1st"
    return None


def ocr_part_name(read: str) -> str:
    """A part's name as an old engraved part prints it, from its OCR: the ordinal and the flat put right."""
    # «€» is how OCR reads the «&» between two ordinals; one stuck to a word is a word apart.
    words = [word for word in re.split(r"\s+", re.sub(r"[€&]+", " & ", re.sub(r"[|_“”\"]", " ", read))) if word]
    fixed = []
    for at, word in enumerate(words):
        key = _OCR_KEY.match(word.rstrip(".,"))
        ordinal = _ocr_ordinal(word) if at == 0 or (fixed and fixed[-1] == "&") else None
        if ordinal:
            fixed.append(ordinal)
        elif key and at + 1 < len(words):
            fixed.append(("E" if key.group(1).upper() == "K" else key.group(1).upper()) + "♭")
        else:
            fixed.append(word)
    # The clef printed after the name («Baritone 𝄢») read as «9:», «6.» or «$».
    while len(fixed) > 1 and re.fullmatch(r"[$§][.:]?|[69][:.]", fixed[-1]):
        fixed.pop()
    return _without_misread_key(" ".join(fixed).strip(" .,:;"))


def one_part_scan(pdf_path: str, number: int) -> bool:
    """A scanned page whose top names one part (2026-11-23): its lines are read one by one."""
    text = page_text(pdf_path, number)
    return isinstance(text, ScanText) and not looks_like_score(text)


def _pieces(text: str) -> list[str]:
    """The pieces of each line, cut where words stand far apart (2026-10-28: a PDF printed the name on the line of the
    dedication), which also leaves out the page number printed beside it."""
    return [piece.strip() for line in (text or "").splitlines() for piece in re.split(r"\s{3,}", line) if piece.strip()]


def looks_like_score(text: str) -> bool:
    """A score page names many instruments beside its staves; a part page one, maybe in its title too."""
    named = sum(1 for piece in _pieces(text) if len(piece) <= 40 and catalog.names(piece))
    return max(named, len(INSTRUMENT_WORDS.findall(text or ""))) >= 4


# The name of a part is in the header of its pages (2026-11-01, «Arabian Dances»): below it, the cues of other
# instruments («Hn.», «B. Sax.») among the staves are no names. Its first lines are enough for a title, a dedication and
# the name, as in «Paco el barba».
HEADER_LINES = 8
# «Arabian Dances - Fl. 1»: the title of the work before the part's name, on the pages after the first.
_TITLE_BEFORE = re.compile(r"^(.+?)\s*-\s+(\S.*)$")


def _header(text: str) -> str:
    return "\n".join([line for line in (text or "").splitlines() if line.strip()][:HEADER_LINES])


def _without_key_reading(piece: str) -> str:
    """A name without the key a scan's text misread before it («EC ALTO SAXOPHONE 2»: the E♭), which the catalog does not
    know (2026-11-17)."""
    words = piece.split()
    # «B.» before a name abbreviates it («B. Sax»): only a key read with a «~» or as two letters goes.
    while len(words) > 1 and (words[0].startswith("~") or words[0].upper() in _KEY_READINGS - {"B", "E", "F"}):
        words = words[1:]
    return " ".join(words)


# A scan's OCR reads the 1 of the players beside a staff as a letter (2026-12-29, «Parade of the Charioteers»: «Tpts. l-2»,
# «A. Sax t-2»), and a part may number them in Roman («Flute I»).
_OCR_ONE = re.compile(r"(?<![^\W\d])[lIt](?=\s*-\s*\d)|(?<=\d-)[lI](?![^\W\d])|(?<=\s)I$")


def _ocr_numbers(piece: str) -> str:
    return _OCR_ONE.sub("1", piece.strip())


def _without_title(piece: str) -> str:
    found = _TITLE_BEFORE.match(piece)
    return found.group(2).strip() if found else piece


# Signs no instrument name has: the noise of a scan's OCR («.'f Cl|ri.{F^», 2026-12-29, «Parade of the Charioteers»). An
# OCR writes the flat as «>» or «~b» and a rule as «|».
_OCR_NOISE = re.compile(r"[{}^@*\\]")


def _a_name(piece: str) -> bool:
    """A short piece naming an instrument, by the catalog or by the reader's list («Percussion 1» is in neither the
    catalog nor a part of it)."""
    return 0 < len(piece) <= 40 and not _OCR_NOISE.search(piece) and len(piece.split()) <= 4 and (catalog.names(piece) or bool(INSTRUMENT_WORDS.search(piece)))


def _spaced(text: str) -> str:
    """The words a scan's OCR ran together apart: «BbTrumpet3» is «Bb Trumpet 3», «SnareDrum» «Snare Drum» (2026-12-29,
    «Parade of the Charioteers»); a capital keeps its number («Cymbal A2»)."""
    text = re.sub(r"(?<=[a-zà-ÿ])(?=[A-Z\d])", " ", text)
    # And an instrument run into the «in» of its key: «Trumpetin Eb», «Hornin F».
    return re.sub(r"(?i)\b(trumpet|horn|clarinet|cornet|saxophone|flugelhorn|tuba|trombone)(in)(?=\s)", r"\1 \2", text)


def _trimmed(piece: str, quotes: str = "") -> str:
    """The piece without the dashes, and the quotes given, a scan's OCR leaves around a name («- Tuba'-», 2026-12-29).
    A quote is only taken off the name found: «fL'» is noise, not «Fl»."""
    return piece.strip().strip("- " + quotes).strip() or piece.strip()


def part_header(text: str) -> tuple[str | None, bool]:
    """(the part's name, whether the page continues a part). The pages after the first start with «Title - name»; a first
    page starts with its name, maybe over two lines («E♭ Baritone» / «Saxophone»), above the title in capitals and the
    instruments in brackets (2026-11-01, «Arabian Dances»). Otherwise, as in «Paco el barba», the shortest piece of the
    header that names an instrument."""
    text = _spaced(text or "")
    lines = [_trimmed(re.split(r"\s{3,}", line.strip())[0]) for line in text.splitlines() if _trimmed(line)]
    if lines:
        titled = _TITLE_BEFORE.match(lines[0])
        if titled and _a_name(titled.group(2).strip()):
            return titled.group(2).strip(), True
        second = lines[1] if len(lines) > 1 else ""
        # The rest of a name split over two lines is one word («Saxophone»); a list of instruments («Caja y bombo») is not.
        if second and len(second.split()) == 1 and not second.isupper() and not second.startswith("(") \
                and not re.search(r"\d", second):
            joined = lines[0] + " " + second
            if _a_name(joined) and (_a_name(second) or not _a_name(lines[0])):
                return joined, False
        if _a_name(lines[0]):
            return lines[0], False
    # «MALLET PERCUSSION» is in no catalog: the reader's list of instrument words names it too (2026-11-17).
    named = [name for name in (_trimmed(_without_key_reading(_without_title(piece))) for piece in _outside_brackets(_pieces(_header(text))))
             if len(name) <= 40 and (catalog.names(name) or _a_name(name)) and not name.startswith("(")]
    return (min(named, key=len) if named else None), False


def _bracket_lists(text: str) -> list[str]:
    """What the header of a part's first page lists in brackets: «( B.D., Cymbal A2, Splash Cymbal.12" … )»."""
    return [" ".join(found.split()).casefold() for found in re.findall(r"\(([^()]*)\)", _header(text))]


def _listed(name: str, lists: list[str]) -> bool:
    """A name found in one of the lists: «Cymbal A2» in «b.d., cymbal a2, splash cymbal.12"…»."""
    wanted = " ".join(name.split()).casefold()
    return any(wanted in found for found in lists)


def _outside_brackets(pieces: list[str]) -> list[str]:
    """The pieces not inside brackets opened on an earlier line: «Percussion 2 (1 player)» and then «( S.D., 3 Toms»,
    «Ocean Drum, W. Machine», «Susp.Cymbal, Congas) )», the instruments it plays (2026-12-29, «Poble de foc»)."""
    found, depth = [], 0
    for piece in pieces:
        if depth == 0:
            found.append(piece)
        depth = max(0, depth + piece.count("(") - piece.count(")"))
    # A bracket never closed is no list: the noise of a scan's text (2026-12-29, «Parade of the Charioteers»).
    return found if depth == 0 else pieces


def instrument_name(text: str) -> str | None:
    """The name of the part on the page, or None; without the dashes and quotes a scan's OCR leaves around it («- Tuba'-»,
    2026-12-29, «Parade of the Charioteers»)."""
    name = part_header(text)[0]
    return _without_misread_key(_trimmed(name, "'‘’")) if name else None


def _without_misread_key(name: str) -> str:
    """The name without a key the OCR could not read («Trumpet in e #»): a musician reads «Trumpet» better than a wrong
    key. A key starts with its note in capitals («in F 1», «in B b 2», «in Bb & F»); a note followed by an «O» is its
    flat as a scan's OCR reads it («Trumpet in eO», 2026-12-29, «Parade of the Charioteers»: the trumpet in E♭)."""
    found = re.fullmatch(r"(.+?)\s+in\s+(.+)", name)
    if not found or re.match(r"[A-G](?![a-z]{2})", found.group(2).strip()):
        return name
    flat = re.fullmatch(r"([a-gA-G])\s?[O0o]", found.group(2).strip())
    return f"{found.group(1)} in {flat.group(1).upper()}♭" if flat else found.group(1)


def _words(name: str) -> list[str]:
    """The words of a name, before any «/» («Timp./Shkr.»: the timpani, then the shaker); «≤» is the flat of Finale's font."""
    return re.findall(r"[^\W\d_]+", name.split("/")[0].replace("≤", "b").casefold())


def _in_order(letters: str, word: str) -> bool:
    found = iter(word)
    return all(letter in found for letter in letters)


def same_part(left: str, right: str) -> bool:
    """Two names of one part: the same part number and one name shortening the other («Flute 1» and «Fl. 1»), or the
    same instrument and players for the catalog."""
    left, right = _ocr_numbers(_without_title(left)), _ocr_numbers(_without_title(right))
    if catalog.same(left, right):
        return True
    if re.findall(r"\d+", left) != re.findall(r"\d+", right):
        return False
    first, second = _words(left), _words(right)
    if not first or not second:
        return False
    return _first_word_shortens(first, second) or _first_word_shortens(second, first)


def _first_word_shortens(short: list[str], full: list[str]) -> bool:
    """Every word of the short name shortens a word of the full one, in order: «Fl.» «Flute», «Hn.» «F Horn», «A. Sax.»
    «E♭ Alto Saxophone»; never «F Horn» «Flute»."""
    at = 0
    for word in short:
        while at < len(full) and not (full[at][0] == word[0] and _in_order(word, full[at])):
            at += 1
        if at == len(full):
            return False
        at += 1
    return True


# The instrumentation page of a band PDF (2026-11-02, «Arabian Dances»): «2 - Percussion 1» and, indented below it in its
# column, «Marimba», «Low Tom»…; elsewhere «Percussion 2 — 2 players».
_INSTRUMENTATION = re.compile(r"(?im)^\s*(instrumentation|instrumentaci[oó]n|instrumentaci[oó]|plantilla)\s*$")
_ENTRY = re.compile(r"^\d+\s*[-–—]\s+(\S.*)$")
_PLAYERS = re.compile(r"(?im)^\s*(\S[^—–\n]*?)\s*[—–]\s*(\d+)\s+(?:players?|m[uú]sicos?|percusionistas?|int[eé]rpretes?)\b")
_PERCUSSION = re.compile(r"perc|timp|drum|bater|schlag", re.IGNORECASE)


def percussion_plan(texts: list[str]) -> dict[str, dict]:
    """What each percussion part plays and how many players it needs, as the PDF's text says; {} when it does not."""
    plan: dict[str, dict] = {}
    for text in texts:
        if not _INSTRUMENTATION.search(text or ""):
            continue
        entries: list[tuple[int, str, list[str]]] = []
        for line in text.splitlines():
            for found in re.finditer(r"\S(?:.*?\S)?(?=\s{3,}|$)", line):
                at, piece = found.start(), found.group()
                entry = _ENTRY.match(piece)
                if entry:
                    entries.append((at, _flats(entry.group(1).strip()), []))
                    continue
                # An item belongs to the last entry of its column: the one further right among those it is indented from.
                owners = [index for index, (start, _, _) in enumerate(entries) if start < at]
                if owners:
                    entries[max(owners, key=lambda index: (entries[index][0], index))][2].append(piece)
        for _, name, items in entries:
            if _PERCUSSION.search(name):
                plan[name] = {"instruments": items or [part.strip() for part in name.split("/") if part.strip()],
                              "players": None}
    for text in texts:
        for name, players in _PLAYERS.findall(text or ""):
            name = _flats(name.strip())
            if _PERCUSSION.search(name):
                plan.setdefault(name, {"instruments": [], "players": None})["players"] = int(players)
    return plan


# The staves of a score page in its text (2026-11-02, «Arabian Dances»): each staff starts with its clef in the left
# margin («&» treble, «?» bass, «÷» percussion in the music fonts of Finale and Sibelius) and the instrument's name
# beside it, sometimes over two lines around the staff («Timp.» / «Shkr.»).
_CLEF_GLYPH = re.compile(r"(?<!\S)[&?÷](?=\s|$)")
_MARGIN_NAME = re.compile(r"^\s{0,16}([A-Za-zÀ-ÖØ-öø-ÿ][^\s&?÷œ∑]*(?: [^\s&?÷œ∑]+)*)(?=\s{2,}|$)")


def staff_labels(text: str, count: int) -> list[str | None] | None:
    """The name of each of the page's `count` staves, None for a staff of a group that has one name for several; None
    when the clefs of the page are not those staves (one system of them, or several repeating them)."""
    clefs, names = [], []
    for index, line in enumerate((text or "").splitlines()):
        found = _MARGIN_NAME.match(line)
        if found and len(found.group(1)) <= 20 and re.search(r"[^\W\d_]{2}", found.group(1)):
            names.append((index, found.group(1)))
        clef = _CLEF_GLYPH.search(line[:45])
        if clef and (not clefs or abs(clef.start() - clefs[0][1]) <= 3):
            clefs.append((index, clef.start()))
    if not count or not clefs or len(clefs) % count:
        return None
    lines = [index for index, _ in clefs]
    staff_names: list[list[str]] = [[] for _ in range(count)]
    for at, name in names:
        # The nearest staff; between two, the one below (a name is printed above or beside its staff).
        nearest = min(range(len(lines)), key=lambda staff: (abs(lines[staff] - at), -staff))
        if nearest < count:
            staff_names[nearest].append(name)
    return [" ".join(found) if found else None for found in staff_names]


def score_names(text: str) -> list[str]:
    """The instruments written beside the staves of a score's page, top to bottom."""
    return [piece for piece in _pieces(text) if len(piece) <= 40 and catalog.names(piece)]


# OCR of a scanned score (2026-11-05, «The Lion King»): the margin of its first page of music has every name, nearly right.
# Only these slips are corrected, and only into a name the catalog knows: a wrong instrument gives a wrong transposition.
_MARGIN_LINE = re.compile(r"^\s{0,12}(\S.*?)(?=\s{2,}|$)")
MARGIN_KNOWN_SHARE = 0.6
BRASS_BARITONE = "Baritone Horn"


def _is_brass(name: str) -> bool:
    found = match_instrument_name(name).identity if use_catalog else None
    return bool(found) and found.section == "brass"


def ocr_name(read: str) -> str:
    """The catalog's reading of a name from OCR, or the name as written."""
    number_at_end = re.sub(r"(?<=[a-z])[lI](?=[,\s]|$)", " 1", read)
    no_key = re.sub(r"^[A-G][\'.,]?\s*(?=[A-Z][a-z])", "", number_at_end)
    for reading in (read, number_at_end, no_key):
        if catalog.names(reading):
            return reading
    return read


def _margin_lines(text: str) -> list[str]:
    """What may be a staff's name in a scanned page's margin: enough letters, no brackets, no heading in capitals."""
    lines = [found.group(1).strip() for found in map(_MARGIN_LINE.match, (text or "").splitlines()) if found]
    return [line for line in lines if len(re.findall(r"[^\W\d_]", line)) >= 3 and not line.startswith("(")
            and len(line) <= 20 and not line.isupper()]


def margin_names(text: str, count: int) -> list[str] | None:
    """The name beside each of a scanned page's `count` staves; None when the margin does not have one name per staff or
    the catalog knows too few of them to trust it. A name in brackets shares a staff («(String Bass)»), and the last
    line the catalog does not know is the foot of the page."""
    readings = [ocr_name(name) for name in _margin_lines(text)]
    # What the catalog does not know at either end, beyond one name per staff: the foot of the page, a heading.
    while len(readings) > count and not catalog.names(readings[-1]):
        readings.pop()
    while len(readings) > count and not catalog.names(readings[0]):
        readings.pop(0)
    known = sum(1 for reading in readings if catalog.names(reading))
    if len(readings) != count or known < MARGIN_KNOWN_SHARE * count:
        return None
    # «Baritone» alone names the saxophone in the catalog: after the brass, it is the brass one.
    return [BRASS_BARITONE if reading.casefold().rstrip(".") in ("baritone", "bar") and at and _is_brass(readings[at - 1])
            else reading for at, reading in enumerate(readings)]


CONCERT_PITCH = re.compile(r"\b(?:full\s+score|score|partitura(?:\s+general)?|gui[oó]n)\s+(?:in|en)\s+(?:c|do)\b|"
                           r"\bc\s+score\b|\bconcert\s+pitch\b|\bsonidos?\s+reales?\b|\bsons\s+r[ée]els\b",
                           re.IGNORECASE)


def at_concert_pitch(text: str) -> bool:
    """The page says the score is in C, at sounding pitch («Score in C», «Guion en Do»; 2026-10-29)."""
    return bool(CONCERT_PITCH.search(text or ""))


# A tempo as the music fonts of Finale and Sibelius write it in a PDF's text (2026-11-01): «q = 50» is crotchet = 50
# (h minim, e quaver, a dot after the note dotted); or with the Unicode notes.
_TEMPO = re.compile(r"(?<![\w.])([qhe\u2669\u266a])(\.?)\s*=\s*(\d{2,3})(?!\d)")
_TEMPO_BEATS = {"q": 1.0, "\u2669": 1.0, "h": 2.0, "e": 0.5, "\u266a": 0.5}


def tempo_from_text(text: str) -> tuple[int, float] | None:
    """(beats per minute, beat in quarters) of the first tempo written in the text, or None."""
    found = _TEMPO.search(text or "")
    if not found or not 20 <= int(found.group(3)) <= 300:
        return None
    return int(found.group(3)), _TEMPO_BEATS[found.group(1)] * (1.5 if found.group(2) else 1)


def staves(xml: bytes) -> int:
    """Staves of a page as copista wrote it: each part with its own count of staves."""
    from xml.etree import ElementTree as ET
    total = 0
    for part in ET.fromstring(xml).findall("part"):
        counts = [int(item.text) for item in part.iter("staves") if (item.text or "").isdigit()]
        total += max(counts, default=1)
    return total


# How a scan's text reads the key before a name: «B♭», «E♭», «F» and their misreadings («~b», «EL», «BC»).
_KEY_READINGS = {"B", "BB", "BL", "BC", "E", "EB", "EL", "EC", "F", "AB", "DB", "GB"}


def _name_words(name: str) -> list[str]:
    """The words of a part's name as a scan's text may misread them: the key before it goes («~b», «EL», «Bb»: the flat
    read as letters), and an «l» or «I» alone is a 1."""
    words = [re.sub(r"[^\w]", "", word).upper() for word in name.replace(",", " ").split()]
    words = ["1" if word in ("L", "I") else word for word in words if word]
    while words and words[0] in _KEY_READINGS:
        words = words[1:]
    return words


def _misread_alike(left: str, right: str) -> bool:
    """One name read twice: the same words, the short ones and the numbers exactly, the long ones but for a letter or two
    («CLARTNET»). «B.C.» and «T.C.», or «1» and «2», are different parts."""
    first, second = _name_words(left), _name_words(right)
    # Abbreviations alone («Fl. 1», «Hn. 1») say too little to forgive a letter.
    if not first or len(first) != len(second) or not any(len(word) > 3 for word in first):
        return first == second and bool(first)
    return all(a == b if len(a) <= 3 or len(b) <= 3 or a.isdigit() else SequenceMatcher(None, a, b).ratio() >= 0.8
               for a, b in zip(first, second))


def _instrument_words(name: str) -> list[str]:
    return [word for word in _name_words(name) if not word.isdigit()]


def _page_names(pages: list[tuple]) -> list[tuple[str | None, bool]]:
    """The name and continuation of each page; a page naming another instrument between two pages of one part is theirs
    (2026-11-17: a page of the tuba read «B. Sax»). Another number of the same instrument («Flute 2») is a part of its own."""
    found = [part_header(page[1]) for page in pages]
    found = [(_without_misread_key(_flats(name)) if name else name, continues) for name, continues in found]
    for at in range(1, len(found) - 1):
        before, here, after = found[at - 1][0], found[at][0], found[at + 1][0]
        if before and here and after and _one_part(before, after) and not _one_part(before, here) \
                and _instrument_words(before) != _instrument_words(here):
            found[at] = (before, True)
    return found


def _one_part(left: str, right: str) -> bool:
    """Two first pages of one part: the same name, or a misreading of it. A shortened name is not enough here: «Baritone T.C.»
    after «Baritone/ Euphonium» is another part. The same instrument and players for the catalog is one part, named in
    another way («Clarinete 2º» and «Clarinete en Sib 2», «Diabolus», 2026-12-01)."""
    return left == right or _misread_alike(left, right) or catalog.same_players(left, right)


# The title of the work is printed on the first page of each part (2026-11-23): its words are those found on several
# pages but not on most, that name no instrument («Valkyries», «Wagner», «Drama», «Laurendeau»). Two of them start a part:
# OCR misses «arr. by» on some first pages.
TITLE_WORD = re.compile(r"[^\W\d_]{5,}")
TITLE_WORDS_SHARE = 0.6
TITLE_WORDS_ON_PAGE = 2
SCAN_SHARE = 0.8


def _page_words(text: str) -> set[str]:
    return {word.casefold() for word in TITLE_WORD.findall(text) if not INSTRUMENT_WORDS.search(word)}


def _title_words(texts: list[str]) -> set[str]:
    counted = Counter(word for text in texts for word in _page_words(text))
    return {word for word, count in counted.items() if 3 <= count <= TITLE_WORDS_SHARE * len(texts)}


# The names of old band parts the catalog may not know (2026-11-23): the alto and tenor horns, the basses, the timpani.
_OLD_BAND_WORDS = re.compile(r"\b(altos?|tenors?|basses|drums|timpan\w*)\b", re.IGNORECASE)


def _printed_name(text: str, title: set[str]) -> str | None:
    """The name a part prints at its top when the catalog does not know it («Basses.», «3rd & 4th Altos.»): the first
    short piece of the header naming an instrument, with no word of the title."""
    for piece in _pieces(_header(text)):
        letters = re.findall(r"[^\W\d_]{3,}", piece)
        if (len(piece) <= 30 and not any(word.casefold() in title for word in letters) and not CREDITS.search(piece)
                and (INSTRUMENT_WORDS.search(piece) or _OLD_BAND_WORDS.search(piece))):
            return piece
    return None


def scan_part_starts(texts: list[str]) -> list[int] | None:
    """Where each part of a scan read with OCR starts: its pages with the credits or the title. None when the pages are
    not such a scan, or a page names several instruments as a score does."""
    # A page or two may carry a line of text someone added («3rd Trombone»): most pages are scans.
    scanned = sum(isinstance(text, ScanText) for text in texts)
    if len(texts) < 2 or scanned < SCAN_SHARE * len(texts) or any(map(looks_like_score, texts)):
        return None
    words = [_page_words(text) for text in texts]
    counted = Counter(word for found in words for word in found)
    title = _title_words(texts)
    # The word of the title found most often («valkyries») starts a part alone: OCR may read nothing else there.
    main = max(title, key=lambda word: counted[word], default=None)
    starts = [index for index, text in enumerate(texts)
              if CREDITS.search(text) or len(words[index] & title) >= TITLE_WORDS_ON_PAGE or (main and main in words[index])]
    if len(starts) < 2:
        return None
    return starts if starts[0] == 0 else [0, *starts]


def one_line(xml: bytes) -> bytes:
    """A part's page that copista read as a system of several staves (each written as a part): its lines one after
    another, as the part prints them."""
    from xml.etree import ElementTree as ET
    root = ET.fromstring(xml)
    parts = root.findall("part")
    if len(parts) < 2:
        return xml
    first = parts[0]
    for other in parts[1:]:
        for measure in other.findall("measure"):
            first.append(measure)
        root.remove(other)
    part_list = root.find("part-list")
    if part_list is not None:
        for item in part_list.findall("score-part")[1:]:
            part_list.remove(item)
    for number, measure in enumerate(first.findall("measure"), 1):
        measure.set("number", str(number))
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _scan_parts(pages: list[tuple]) -> list[tuple[str, list[bytes], bool]] | None:
    """The parts of a scan read with OCR, each from a page with its credits to the next (2026-11-23): its pages name it
    with OCR slips, so it takes the name most of them give. None when the pages are not such a scan."""
    starts = scan_part_starts([page[1] for page in pages]) if pages else None
    if starts is None:
        return None
    title_words = _title_words([page[1] for page in pages])
    groups = []
    for start, end in zip(starts, starts[1:] + [len(pages)]):
        # The name most of its pages give, then one the catalog knows: «D♭ Piccolo» twice is not «Piccolo» once. A
        # name of two letters is a slip («Sd» for «2nd Alto» is the snare drum's abbreviation).
        names = Counter(name for name in (ocr_part_name(read) for read in (part_header(page[1])[0]
                                                                            or _printed_name(page[1], title_words)
                                                                            for page in pages[start:end]) if read)
                        if len(re.findall(r"[^\W\d_]", name)) >= 3)
        ranked = sorted(names, key=lambda name: (names[name], bool(catalog.names(name)), len(name)), reverse=True)
        name = ranked[0] if ranked else f"Parte {len(groups) + 1}"
        found = [page[0] for page in pages[start:end] if page[0] is not None]
        groups.append((name, found, any(page[0] is None for page in pages[start:end])))
    return groups


def _parts_of(pages: list[tuple]) -> list[tuple[str, list[bytes], bool]]:
    """Consecutive part pages grouped by the instrument their text names: (name, pages read, had pages copista could
    not read). A page copista could not read has no music (None) but still says its instrument. A page (xml, text, True)
    is a part's first page by its look: without a name it starts a part, which the next page naming one names."""
    scanned = _scan_parts(pages)
    if scanned is not None:
        return scanned
    groups: list[tuple[str, list[bytes], bool]] = []
    unnamed = False   # the last part was started by a first page without a name
    listed: list[str] = []   # the instruments the last part plays, as its first page lists them in brackets
    for page, (name, continues) in zip(pages, _page_names(pages)):
        xml, first = page[0], len(page) > 2 and page[2]
        if first and not name:
            groups.append((f"Parte {len(groups) + 1}", [], False))
            unnamed = True
        elif unnamed and name and not continues and not first and len(groups[-1][1]) + groups[-1][2] == 1:
            # Right after the first page: the credits page whose name the text missed. Later, it is another part.
            groups[-1] = (name, *groups[-1][1:])
            unnamed = False
        # A first page starts its part unless it repeats the name, as the scan's text may misread it; a page after it follows
        # it while it names the same part.
        # An instrument the part plays, written in its music («Cymbal A2» in Percussion 3), is no part of its own
        # (2026-12-29, «Poble de foc»).
        elif not groups or (name and (not same_part(groups[-1][0], name) if continues else not _one_part(groups[-1][0], name))
                            and not (not continues and _listed(name, listed))):
            groups.append((name or f"Parte {len(groups) + 1}", [], False))
            unnamed = False
            listed = _bracket_lists(page[1])
        found_name, found, failed = groups[-1]
        groups[-1] = (found_name, found + ([xml] if xml is not None else []), failed or xml is None)
    return groups


# A part's first page prints the work's title block (2026-11-17): a page without text whose top is like that of the first
# pages the text tells (they give the credits) starts a part. Measured on «Pirates of the Caribbean»: 0.60 and 0.73 for the
# first pages without text, never above 0.18 for the others.
CREDITS = re.compile(r"music\s+b[yv]|arrang|compos|\barr\.?\s*b[yv]\b", re.IGNORECASE)
TITLE_LIKE = 0.4


def _top_band(pdf_path: str, number: int):
    import numpy as np
    from PIL import Image
    with tempfile.TemporaryDirectory() as folder:
        subprocess.run(["pdftoppm", "-f", str(number), "-l", str(number), "-r", "40", "-gray", "-png", "-singlefile",
                        pdf_path, f"{folder}/top"], check=True, capture_output=True, timeout=60)
        image = Image.open(f"{folder}/top.png").convert("L")
    width, height = image.size
    return np.asarray(image.crop((0, 0, width, int(height * 0.16))).resize((64, 12))) < 200


def title_pages(pdf_path: str, numbers: list[int], references: list[int]) -> set[int]:
    """Of the pages numbers (without text), those whose top is like that of a first page among references."""
    if not references or not numbers:
        return set()
    known = [_top_band(pdf_path, number) for number in references]
    found = set()
    for number in numbers:
        band = _top_band(pdf_path, number)
        if max((band & other).sum() / max(1, (band | other).sum()) for other in known) >= TITLE_LIKE:
            found.add(number)
    return found


# A page with fewer staves and this many times the measures of the full ones was taken apart into blocks (2026-11-18,
# «Pirates of the Caribbean» pages 35 and 40: 10 and 11 measures for 5); a page that shows fewer staves has its own.
SPLIT_MEASURES = 1.8


def _printed_alone(xml: bytes, text: str) -> bool:
    """A section printed alone (2026-11-20, «Arabian Dances»: measures 95-147 for the percussion, five staves in several
    systems a page): its margin names each staff read and no other, system after system (a staff may carry two names,
    «Timp.» and «Shkr.»). A misread page leaves names of the margin without a staff."""
    count = staves(xml)
    labels = staff_labels(text, count)
    # A line of notes in the margin («÷ œœ œœ», 2026-11-20) is no name.
    names = {line for line in _margin_lines(text) if not re.search(r"[÷œ∑&?]", line)}
    return bool(labels) and all(labels) and len(names) <= count + 1


def _misread(xml: bytes, text: str, joined: int, typical: float = 0) -> bool:
    """Copista saw fewer staves than the margin of the page has lines (2026-11-05, «The Lion King», 8 of 20): placed by
    their clefs, a clarinet took a bass line and the grade rose to 6. A page of a scan without text cannot say otherwise,
    nor a page whose measures came out in blocks."""
    if staves(xml) >= joined or _printed_alone(xml, text):
        return False
    if typical and measure_count(xml) >= SPLIT_MEASURES * typical:
        return True
    # One staff less is no misreading (2026-11-20, «Arabian Dances»: 23 of 24 staves on six pages, each silenced whole):
    # placed by clef and key, only that staff rests.
    if staves(xml) == joined - 1:
        return False
    # One line more than staves: the foot of the page. OCR may miss a line or two.
    return not (text or "").strip() or joined - 2 <= len(_margin_lines(text)) <= joined + 1


def true_measures(count: int, empty: int, typical: float) -> int:
    """The measures of a misread page, which repeats them in blocks (2026-11-18): «Pirates of the Caribbean» page 35, two
    blocks of five; page 40, five, an empty one and five; «The Lion King» page 4, three blocks of an empty one and three.
    Without the empty ones and divided by the blocks, the count nearest the pages read well; as read when nothing divides."""
    best = count
    for blocks in (2, 3, 4):
        if count - empty > 0 and (count - empty) % blocks == 0:
            found = (count - empty) // blocks
            if abs(found - typical) < abs(best - typical):
                best = found
    return best


def _empty_measures(xml: bytes) -> int:
    """Measures with no note on any staff."""
    parts = [[sum(1 for item in measure.iter("note") if item.find("rest") is None) for measure in part.iter("measure")]
             for part in ElementTree.fromstring(xml).iter("part")]
    longest = max((len(part) for part in parts), default=0)
    return sum(1 for at in range(longest) if not any(part[at] for part in parts if at < len(part)))


def _silent(xml: bytes, joined: int, typical: float) -> bytes:
    """A misread page keeps its true measures with rests on every staff: its notes cannot be placed."""
    measures = true_measures(measure_count(xml), _empty_measures(xml), typical)
    print(f"Página de partitura mal leída: {staves(xml)} de {joined} pentagramas, {measures} compases.", flush=True)
    return silent_page(xml, joined, measures)


def _all_known(names: list[str]) -> bool:
    """Every staff named with an instrument of the catalog («Fls. 1 2», «Timp./Shkr.»)."""
    return catalog.ready and all(catalog.names(name) for name in names)


def _one_each(names: list[str]) -> bool:
    """A name written twice is no list of one name per staff (2026-11-20, «Arabian Dances» page 4: names over two lines
    and the instruments of each percussion part made as many names as staves by chance)."""
    return len(set(names)) == len(names)


def _score(pages: list[tuple[bytes, str]], title: str) -> tuple[bytes, list[str] | None]:
    """The score's pages joined, its staves named after the instruments written beside them on its first page when
    there is one name per staff."""
    # A cadenza cut by dashed barlines is one measure; a time signature after a page's last barline, none (2026-12-29).
    pages = [(drop_empty_measures(xml), text) for xml, text in pages]
    # The name beside each staff, read with its place (2026-11-21): a name under a brace covers several staves; on a page
    # without clefs in its text, the names copisteria's staves took from their place («1812»).
    beside = [names_by_staff(words_of(text), staves(xml)) or names_in(xml) for xml, text in pages]
    # The fullest page named, when there is one: a page with one staff more than those is misread («1812» page 41).
    named_widths = [staves(xml) for (xml, _), found in zip(pages, beside) if found]
    joined = max(named_widths or [staves(xml) for xml, _ in pages] or [0])
    full = sorted(measure_count(xml) for xml, _ in pages if staves(xml) == joined)
    typical = full[len(full) // 2] if full else 0

    def misread(xml: bytes, text: str, found) -> bool:
        """A page with more staves than the score, or whose measures came out in blocks; one with fewer staves only when
        they have no names to place them."""
        if staves(xml) > joined or (found and typical and measure_count(xml) >= SPLIT_MEASURES * typical):
            return True
        return not found and _misread(xml, text, joined, typical)
    pages = [(_silent(xml, joined, typical) if misread(xml, text, found) else shorten_upbeat(xml, printed_measures(text)), text)
             for (xml, text), found in zip(pages, beside)]
    count = staves(pages[0][0]) if pages else 0
    names = score_names(pages[0][1]) if pages else []
    named = next((found for found, (xml, _) in zip(beside, pages)
                  if found and len(found) == joined == staves(xml) and _all_known(found)), None)
    if named is None:
        named = names if names and len(names) == joined == count and _one_each(names) else None
    if named is None and catalog.ready:
        # A scan's text: the first page of music whose margin has every staff.
        named = next((found for found in (margin_names(text, joined) for xml, text in pages if staves(xml) == joined)
                      if found and _one_each(found)), None)
    # The names beside the staves place the staves of a page that shows fewer of them (2026-11-02).
    labels = [found or staff_labels(text, staves(xml)) for found, (xml, text) in zip(beside, pages)]
    joined_xml = join_pages([xml for xml, _ in pages], title, named, labels, same_part)
    # A score in movements numbers each one from 1 again: ScoreMaster shows that number with its movement (2026-12-29).
    counts = [max((part.count(b"<measure") for part in xml.split(b"<part ")[1:]), default=0) for xml, _ in pages]
    return number_by_movement(joined_xml, movement_starts([text for _, text in pages], counts)), named


# «2. Melancholy», «III. Finale»: a line of its own heading a movement (2026-12-29).
MOVEMENT_HEADING = re.compile(r"^[ \t]*(\d{1,2}|[IVX]{1,4})[ \t]*[.\-–][ \t]*([^\W\d_][^\n]{1,58})$", re.MULTILINE)
# Where a page's heading goes: among its first lines with text.
HEADING_LINES = 8
# Words for the players beside a staff, never a movement: «3. solo», «2. straight mute».
PLAYING = re.compile(r"\b(solo|soli|tutti|a ?2|a ?3|unis|div|mute|sord|muta|play|players?|open|senza|con)\b", re.IGNORECASE)
ROMAN = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6, "VII": 7, "VIII": 8, "IX": 9, "X": 10}


def movement_heading(text: str) -> int | None:
    """The number of the movement a page starts, by the heading written among its first lines («2. Melancholy»); None
    without one. A line that names instruments or how they play («3. solo») is no heading."""
    top = "\n".join([line for line in (text or "").splitlines() if line.strip()][:HEADING_LINES])
    for found in MOVEMENT_HEADING.finditer(top):
        title = found.group(2).strip()
        if instrument_name(title) or PLAYING.search(title) or len(title.split()) > 8:
            continue
        number = found.group(1)
        return int(number) if number.isdigit() else ROMAN.get(number)
    return None


def movement_starts(texts: list[str], counts: list[int]) -> list[int]:
    """The first measure of each movement of a score, counting the work on, from its pages' text and how many measures
    each page has: the pages headed 2, 3… in order (1 may be the first page, headed or not). Empty for a work of one
    movement or headings out of order."""
    starts, at, expected = [], 1, 1
    for text, count in zip(texts, counts):
        number = movement_heading(text)
        if number is not None:
            if number == expected:
                starts.append(at)
                expected += 1
            elif number == 2 and expected == 1 and starts == [] and at > 1:
                starts += [1, at]
                expected = 3
            else:
                return []
        at += count
    if starts and starts[0] != 1:
        return []
    return starts if len(starts) > 1 else []


def printed_measures(text: str) -> int | None:
    """How many bars the page numbers one by one («88 89 90 …», as at the foot of «1812»); None when it does not."""
    rows = [[int(number) for number in line.split()] for line in text.splitlines() if re.fullmatch(r"\s*\d{1,4}(?:\s+\d{1,4})+\s*", line)]
    rows = [row for row in rows if len(row) >= 3 and all(after == before + 1 for before, after in zip(row, row[1:]))]
    return len(max(rows, key=lambda row: (len(row), row[0]))) if rows else None


def _first_pages(saved: list[tuple[str, str]], pages: list[int], texts: dict, numbered: dict) -> frozenset:
    """The places of the parts' first pages whose text names no instrument, by their title block (2026-11-17: pages
    without text; 2026-12-29, «Parade of the Charioteers»: a scan's OCR read the title and missed the name). Only a help:
    nothing on failure."""
    found = set()
    try:
        for (_, path), count in zip(saved, pages):
            references = [number for number in range(1, count + 1) if CREDITS.search(texts.get((path, number)) or "")]
            unnamed = [number for number in range(1, count + 1) if not instrument_name(texts.get((path, number)) or "")]
            found |= {(numbered[path], number) for number in title_pages(path, unnamed, references)}
    except Exception as error:
        print(f"No se pudieron buscar las primeras páginas sin nombre: {type(error).__name__}.", flush=True)
        return frozenset()
    if found:
        print(f"{len(found)} primeras páginas de particella sin nombre, por su título.", flush=True)
    return frozenset(found)


def _auto(read: list[tuple[str, list[tuple[tuple[int, int], bytes | None, str]]]], title: str,
          read_score=lambda: [], first_pages: frozenset = frozenset()) -> tuple[bytes, str, bool, list[dict]]:
    """read: the pages of each file by their place in the upload, None where copista could not read the page. read_score
    reads the score's pages that were set apart, when a part needs them or no part appears. Returns the work, where it
    came from (parts or score) and whether the score says it is in C."""
    score, parts = [], []
    # A scan of parts read with OCR has no score (2026-11-23): a page where copista saw several staves is a part's.
    scanned_parts = scan_part_starts([text for _, pages in read for _, _, text in pages]) is not None
    for _, pages in read:
        for place, xml, text in pages:
            if scanned_parts:
                parts.append((one_line(xml) if xml is not None else None, text, place in first_pages))
            elif xml is None:
                if not looks_like_score(text):
                    parts.append((None, text, place in first_pages))
            elif staves(xml) >= SCORE_STAVES:
                score.append((place, xml, text))
            else:
                parts.append((xml, text, place in first_pages))
    read_pages = []

    def score_pages() -> list[tuple[bytes, str]]:
        """The score's pages in the order they were printed, the ones set apart read only once."""
        if not read_pages:
            read_pages.append([(xml, text) for _, xml, text in sorted(score + read_score(), key=lambda found: found[0])])
        return read_pages[0]

    groups = _parts_of(parts) if parts else []
    named = any(instrument_name(text) and not looks_like_score(text) for _, text, _ in parts)
    if named:
        # A cover or a page of notes before the named parts is no part (2026-10-28); a part without a name among them is
        # (2026-11-17: scanned pages without text).
        first_named = next((index for index, group in enumerate(groups) if not group[0].startswith("Parte ")), len(groups))
        groups = groups[first_named:]
    if groups and (named or not score):
        missing = [name for name, found, _ in groups if not found]
        from_score = _from_score(missing, [name for name, _, _ in groups], score_pages(), title) if missing else {}
        files = [(name, join_pages(found, name) if found else from_score[name]) for name, found, _ in groups
                 if found or name in from_score]
        checked = _checked_score(score_pages(), files, title)
        if checked is not None:
            return checked
        # Parts of different lengths: copista skipped multi-measure rests (2026-10-29); the score keeps every measure.
        if len({measure_count(xml) for _, xml in files}) > 1 and score_pages() \
                and not _too_short(_score(score_pages(), title)[0], files):
            files = fill_lost_rests(files, _score(score_pages(), title)[0], same_part)
        pages_of_parts = sum(len(found) for _, found, _ in groups)
        print(f"La obra se saca de {len(files)} particellas ({pages_of_parts} {'página' if pages_of_parts == 1 else 'páginas'}).",
              flush=True)
        return combine_parts(files, title), "parts", False, []
    # A scan's OCR names «Oboe» beside the staves and no part appears (2026-11-05): the pages set apart are the work's.
    pages = score_pages()
    print(f"La obra se saca de la partitura general: {len(pages)} páginas.", flush=True)
    return _score(pages, title)[0], "score", any(at_concert_pitch(text) for _, text in pages), []


# The doubts sent with a work, at most (2026-11-21): «Pirates of the Caribbean» had 865.
MAX_DOUBTS = 5000


def _doubts(musicxml: bytes, dubious: list[tuple[int, int]]) -> list[dict]:
    """The measures taken from a part, or where a shared staff and its parts differ, by the name of their staff: the
    director checks them against the PDF in ScoreMaster (2026-11-21)."""
    names = [item.findtext("part-name") or f"Parte {number}"
             for number, item in enumerate(ElementTree.fromstring(musicxml).iter("score-part"), 1)]
    return [{"part": names[staff], "measure": measure} for staff, measure in dubious if staff < len(names)][:MAX_DOUBTS]


def _checked_score(pages: list[tuple[bytes, str]], files: list[tuple[str, bytes]], title: str) -> tuple[bytes, str, bool, list[dict]] | None:
    """The score checked with its parts, or None when there is no score. With a score the work is the score's (2026-11-18),
    each staff playing its own parts (2026-12-02): the score orders and aligns them and fills what they lack. The log
    numbers the staves: it never says which work was read."""
    if not pages:
        return None
    joined, _ = _score(pages, title)
    if _too_short(joined, files):
        print(f"Las páginas de varios pentagramas ({len(pages)}) no son la partitura general: tienen muchos menos compases que "
              "las particellas.", flush=True)
        return None
    checked = check_with_parts(joined, files, title, same_part)
    if checked.agreement is None:
        print("La partitura general no se pudo comparar con las particellas.", flush=True)
        return checked.musicxml, "score", any(at_concert_pitch(text) for _, text in pages), []
    print(f"Partitura general y particellas coinciden en el {checked.agreement:.0%} de {checked.compared} compases; "
          f"cada pentagrama suena con sus particellas; {len(checked.dubious)} compases que solo toca la partitura general son dudosos"
          + (f"; {checked.unmatched} particellas no se parecen a ningún pentagrama." if checked.unmatched else "."), flush=True)
    print(f"La obra se saca de la partitura general ({len(pages)} páginas), comprobada con {len(files)} particellas.", flush=True)
    return (checked.musicxml, "score", any(at_concert_pitch(text) for _, text in pages),
            _doubts(checked.musicxml, checked.dubious))


def _too_short(score: bytes, files: list[tuple[str, bytes]]) -> bool:
    """A score with less than half the measures of its parts is no score (2026-11-25): one page of several staves among the
    brass and percussion parts of «1812» gave the work 5 measures and left out its 19 parts. The parts' usual length (the
    median) decides, not the longest: one part read far too long threw away the score of «Poble de foc» (2026-12-03)."""
    counts = sorted(measure_count(xml) for _, xml in files)
    usual = counts[len(counts) // 2] if counts else 0
    return measure_count(score) * 2 < usual


def _from_score(missing: list[str], order: list[str], score: list[tuple[bytes, str]], title: str) -> dict[str, bytes]:
    """The staff of each part copista could not read, taken from the score (2026-10-28): the staff named like the part,
    or the one in the part's place when the score has one staff per part. Otherwise the part is left out and said."""
    joined, names = _score(score, title) if score else (None, None)
    count = max((staves(xml) for xml, _ in score), default=0)
    found = {}
    for name in missing:
        if names:
            index = next((at for at, written in enumerate(names) if catalog.same(written, name)), None)
        else:
            index = order.index(name) if count == len(order) else None
        if joined is None or index is None:
            print(f"No se pudo completar la parte {order.index(name) + 1}: ninguna página suya se leyó y la partitura general no dice qué "
                  "pentagrama es el suyo.", flush=True)
            continue
        print(f"La parte {order.index(name) + 1} sale de la partitura general (pentagrama {index + 1}).", flush=True)
        found[name] = staff_of(joined, index)
    return found


def prepared_work(client: httpx.Client, callback: str, body: dict) -> dict | None:
    """The work finished and prepared here (2026-11-04, 2026-11-06): this machine does with music21 in seconds what takes Render
    minutes, and Render ran out of memory opening a MusicXML of 12 MB. Only a help: on any failure ScoreMaster does it itself.
    Without its catalog the audio would not be what it prepares."""
    if not catalog.ready:
        return None
    try:
        # Imported here: the processes that read the pages do not load music21, and an older workflow does not bring it.
        from backend.parsers.prepare import finish_reading
        return finish_reading(body["musicxml"].encode("utf-8"), catalog.learned_instruments, body["concert_pitch"], body["source"])
    except Exception as error:
        # The kind of error, without its message (it may carry a part's name).
        print(f"ScoreMaster preparará la obra: {type(error).__name__}.", flush=True)
        return None


# ScoreMaster restarting (a deploy, or asleep on Render's free plan, 2026-11-05) or reading a work of its startup, minutes on
# its tenth of a CPU (2026-11-06), must not lose a reading of minutes.
RESULT_WAITS = (15, 30, 60, 120, 120, 180, 300, 300)
RESTARTING = {429, 500, 502, 503, 504}


def _post_result(client: httpx.Client, callback: str, body: dict) -> None:
    """Sends the result, waiting while ScoreMaster restarts. A token refused after a lost answer means it arrived."""
    answer_lost = False
    for wait in (*RESULT_WAITS, None):
        try:
            answer = client.post(callback + "/result", json=body)
        except httpx.TransportError as error:
            if wait is None:
                raise
            answer_lost = True
            print(f"ScoreMaster no responde ({type(error).__name__}): se reintenta en {wait} s.", flush=True)
        else:
            if answer.status_code == 401 and answer_lost:
                return
            if answer.status_code not in RESTARTING or wait is None:
                answer.raise_for_status()
                return
            print(f"ScoreMaster responde {answer.status_code}: se reintenta en {wait} s.", flush=True)
        time.sleep(wait)


def send_result(client: httpx.Client, callback: str, body: dict) -> None:
    prepared = prepared_work(client, callback, body)
    if prepared:
        try:
            # Finished here, the work travels compressed inside what was prepared.
            light = {key: value for key, value in body.items() if key != "musicxml"} if "musicxml_gz" in prepared else body
            _post_result(client, callback, {**light, "prepared": prepared})
            print("Obra preparada para ScoreMaster.", flush=True)
            return
        except httpx.HTTPError as error:
            # A reading is worth more than its preparation: sent again without it.
            print(f"No se pudo enviar la obra preparada: {type(error).__name__}.", flush=True)
    _post_result(client, callback, body)


def _fetch_big_detector() -> None:
    from copisteria.paths import MODELS
    from huggingface_hub import hf_hub_download
    hf_hub_download(BIG_DETECTOR_REPOSITORY, BIG_DETECTOR_FILE, revision=BIG_DETECTOR_REVISION, local_dir=MODELS)


def read_page_big(pdf_path: str, number: int, out_dir: str) -> bytes:
    _fetch_big_detector()
    return read_page(pdf_path, number, out_dir, "28m")


def read_with_big_detector(pages: list[tuple[str, int]], on_read=None) -> dict:
    """{(path, number): MusicXML or the exception}, in a new process: copisteria keeps the first detector it loads.
    on_read(page, result) is called as each page is read, in order."""
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor
    started = time.monotonic()
    with tempfile.TemporaryDirectory() as out_dir, ProcessPoolExecutor(
            max_workers=1, mp_context=multiprocessing.get_context("spawn"), initializer=_all_processors) as pool:
        futures = {page: pool.submit(_read_one, read_page_big, page[0], page[1], out_dir) for page in pages}
        found = {}
        for page, future in futures.items():
            found[page] = future.result()
            if on_read:
                on_read(page, found[page])
    print(f"Releídas {len(pages)} páginas en {time.monotonic() - started:.0f} s con {os.cpu_count()} procesadores.", flush=True)
    return found


# --- several machines read one work (2026-11-21, «1812»: its 40 pages of score reread with the big model, one after
# another, took half an hour). The workflow starts several machines with the same job: the first one (0) reads the
# whole work as before; the others reread with the big model, beforehand, their share of the pages that look like the
# score and leave them in ScoreMaster, with the job's token (GitHub's artifacts and logs are public). The main machine
# takes from there the pages of the others' share that it has to read again.
MAX_MACHINES = 8
# The main machine waits this long, in seconds, with no page coming from the others before reading the rest itself.
HELPER_PATIENCE = 300
HELPER_POLL_EVERY = 15


def machine_from_environment() -> tuple[int, int]:
    """(this machine, how many) from OMR_MACHINE, «1/4»; (0, 1) without it: one machine reads it all."""
    found = re.fullmatch(r"(\d+)/(\d+)", os.environ.get("OMR_MACHINE", ""))
    if not found:
        return 0, 1
    machine, machines = int(found[1]), int(found[2])
    return (machine, machines) if 0 <= machine < machines <= MAX_MACHINES else (0, 1)


def shared_pages(places: list[tuple[int, int]], texts: dict, kind: str, machine: int, machines: int) -> list[tuple[int, int]]:
    """The pages (file, number) machine `machine` of `machines` rereads beforehand: its turn among those that look like
    the score, or among all of them in a scan without text. A part's page is never read again (one or two staves)."""
    if kind == "parts":
        return []
    if any(texts.get(place) for place in places):
        places = [place for place in places if looks_like_score(texts.get(place) or "")]
    return places[machine::machines]


def shared_reading(read_again, fetch, helping: set, patience: float = HELPER_PATIENCE, every: float = HELPER_POLL_EVERY):
    """read_again for the main machine: its own pages read here, those of the others' share taken from ScoreMaster
    (fetch(page) gives the MusicXML or None) while they keep coming; what they never send is read here."""
    def reading(pages: list[tuple[str, int]]) -> dict:
        own = [page for page in pages if page not in helping]
        found = dict(read_again(own)) if own else {}
        waiting = [page for page in pages if page in helping]
        news = time.monotonic()
        while waiting:
            for page in list(waiting):
                content = fetch(page)
                if content:
                    found[page] = content
                    waiting.remove(page)
                    news = time.monotonic()
            if not waiting or time.monotonic() - news > patience:
                break
            time.sleep(every)
        if waiting:
            print(f"Las otras máquinas no enviaron {len(waiting)} páginas: se releen aquí.", flush=True)
            found.update(read_again(waiting))
        else:
            print(f"Tomadas de las otras máquinas {sum(page in helping for page in pages)} páginas releídas.", flush=True)
        return found
    return reading


def _page_texts(saved: list[tuple[str, str]], pages: list[int], kind: str, page_text) -> dict:
    """The text of each page, by (path, number); none when the job is only parts."""
    return {(path, number): page_text(path, number) if kind in ("auto", "score") else ""
            for (_, path), count in zip(saved, pages) for number in range(1, count + 1)}


def help_read(data: dict, client: httpx.Client, machine: int, machines: int, read_again=None, count_pages=count_pages,
              page_text=page_text) -> int:
    """A helping machine: rereads its share of the score's pages with the big model and leaves them in ScoreMaster.
    It never reports nor fails the reading: the main machine reads itself whatever does not arrive."""
    print("::add-mask::" + data["token"], flush=True)
    client.headers["Authorization"] = "Bearer " + data["token"]
    callback = data["callback"].rstrip("/")
    folder = tempfile.mkdtemp(prefix="omr-")
    try:
        saved = _download(client, folder, data["files"])
        pages = [count_pages(path) for _, path in saved]
        if sum(pages) > MAX_PAGES:
            print("La obra pasa del límite de páginas: no se lee.", flush=True)
            return 0
        numbered = {path: number for number, (_, path) in enumerate(saved, 1)}
        texts = {(numbered[path], number): text for (path, number), text in
                 _page_texts(saved, pages, data["kind"], page_text).items()}
        mine = shared_pages(list(texts), texts, data["kind"], machine, machines)
        print(f"Esta máquina relee {len(mine)} páginas.", flush=True)
        if not mine:
            return 0
        paths = {number: path for path, number in numbered.items()}
        sent = set()

        def send(page: tuple[str, int], result) -> None:
            if isinstance(result, bytes) and page not in sent:
                client.put(f"{callback}/pages/{numbered[page[0]]}/{page[1]}", content=result).raise_for_status()
                sent.add(page)
        read_again = read_again or (lambda chosen: read_with_big_detector(chosen, on_read=send))
        for page, result in read_again([(paths[file_number], number) for file_number, number in mine]).items():
            send(page, result)
        print(f"Enviadas {len(sent)} páginas releídas.", flush=True)
    except (httpx.HTTPError, Refused):
        # The main machine finished (the token is gone) or ScoreMaster does not answer: it reads what is missing.
        print("La máquina principal ya terminó o ScoreMaster no responde.", flush=True)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return 0


def read_short_pages_again(found: list, paths: dict, read_again) -> list:
    """The pages (place, MusicXML, text) with fewer staves than the fullest, read again, keep the second reading when it
    has more. The score's pages with SUSPICIOUS_MEASURES measures more than most too: the big model counts measures better,
    and its reading is kept unless it sees fewer staves (2026-11-18, «Pirates of the Caribbean»: 240 measures rereading 21
    pages, 237 rereading all 43, the work has 237; all of them took 10 minutes more). One or two staves are a part's;
    whatever fails leaves the first reading."""
    # The fullest page whose staves are named, when there is one: a page with more staves than it is misread (2026-11-21,
    # «1812» page 41: 31 of 30, and the other 40 pages looked short beside it).
    named = [staves(xml) for _, xml, _ in found if xml is not None and names_in(xml)]
    widest = max(named or [staves(xml) for _, xml, _ in found if xml is not None] or [0])
    full = sorted(measure_count(xml) for _, xml, _ in found if xml is not None and staves(xml) == widest >= SCORE_STAVES)
    typical = full[len(full) // 2] if full else 0
    short = [place for place, xml, _ in found
             if xml is not None and 3 <= staves(xml)
             and (staves(xml) != widest or (typical and staves(xml) >= SCORE_STAVES and measure_count(xml) >= typical + SUSPICIOUS_MEASURES))][:MAX_SECOND_READINGS]
    if not short:
        return found
    print(f"Se releen con el modelo grande {len(short)} páginas con menos pentagramas o más compases que las demás.", flush=True)
    try:
        again = read_again([(paths[file_number], number) for file_number, number in short])
    except Exception as error:
        print(f"No se pudieron releer: {type(error).__name__}.", flush=True)
        return found
    better = []
    for place, xml, text in found:
        second = again.get((paths[place[0]], place[1])) if place in short else None
        if isinstance(second, bytes) and staves(second) > staves(xml):
            print(f"Archivo {place[0]}, página {place[1]}: de {staves(xml)} a {staves(second)} pentagramas.", flush=True)
            xml = second
        elif isinstance(second, bytes) and staves(second) == staves(xml) >= SCORE_STAVES:
            xml = second
        elif isinstance(second, bytes) and staves(second) >= SCORE_STAVES and names_in(second) and not names_in(xml):
            print(f"Archivo {place[0]}, página {place[1]}: {staves(second)} pentagramas con nombre.", flush=True)
            xml = second
        better.append((place, xml, text))
    return better


@contextmanager
def keep_telling(tell, every: float = JOINING_NEWS_EVERY):
    """Calls `tell` every `every` seconds in the background until the block ends."""
    stop = threading.Event()

    def loop():
        while not stop.wait(every):
            tell()
    thread = threading.Thread(target=loop, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


def run(data: dict, client: httpx.Client, read_page=read_page, count_pages=count_pages, page_text=page_text,
        read_again=None, machines: int = 1) -> int:
    """Reads the job and reports to ScoreMaster. 0 when the work was sent back, 1 when the failure was."""
    print("::add-mask::" + data["token"], flush=True)
    client.headers["Authorization"] = "Bearer " + data["token"]
    callback = data["callback"].rstrip("/")
    folder = tempfile.mkdtemp(prefix="omr-")
    # The news while the work is joined, stopped before it is sent: news after it would undo its «analysing».
    background = ExitStack()
    global catalog
    catalog = _load_catalog(client, callback)
    try:
        saved = _download(client, folder, data["files"])
        pages = [count_pages(path) for _, path in saved]
        total = sum(pages)
        if total > MAX_PAGES:
            raise Refused(f"Se leen hasta {MAX_PAGES} páginas por obra.")
        # «Detectar solo»: with parts named in the PDF's text, the score's pages are never read.
        texts = _page_texts(saved, pages, data["kind"], page_text)
        named_parts = any(instrument_name(text) and not looks_like_score(text) for text in texts.values())
        score_like = {key: looks_like_score(text) for key, text in texts.items()}
        # A score's page keeps its words with their place: the name beside each staff (2026-11-21).
        texts = {key: PageText(text, page_words(*key)) if score_like[key] else text for key, text in texts.items()}

        def set_apart(path: str, number: int) -> bool:
            """A page naming several instruments between two part pages is a part's, not the score's (the percussion of
            «Arabian Dances», 2026-11-01)."""
            between_parts = score_like.get((path, number - 1)) is False and score_like.get((path, number + 1)) is False
            return named_parts and score_like[(path, number)] and not between_parts

        plan = [(name, path, number) for (name, path), count in zip(saved, pages) for number in range(1, count + 1)
                if not set_apart(path, number)]
        if len(plan) < total:
            print(f"Las {total - len(plan)} páginas de partitura general se leen después de las particellas.", flush=True)
        done, read, by_file, failed = 0, [], {}, {}
        client.post(callback + "/progress", json={"pages_done": 0, "pages_total": len(plan)})
        out_dirs = {path: tempfile.mkdtemp(dir=folder) for _, path in saved}
        # The log numbers the files: it never says which work was read (2026-11-01).
        numbered = {path: number for number, (_, path) in enumerate(saved, 1)}
        paths = {number: path for path, number in numbered.items()}
        if read_again is None:
            read_again = read_with_big_detector if read_page is DEFAULT_READ_PAGE else lambda pages: {}
        if machines > 1:
            by_place = {(numbered[path], number): text for (path, number), text in texts.items()}
            helping = {(paths[file_number], number) for other in range(1, machines)
                       for file_number, number in shared_pages(list(by_place), by_place, data["kind"], other, machines)}

            def fetch(page: tuple[str, int]):
                try:
                    found = client.get(f"{callback}/pages/{numbered[page[0]]}/{page[1]}")
                except httpx.HTTPError:
                    return None
                return found.content if found.status_code == 200 else None
            read_again = shared_reading(read_again, fetch, helping)
        # The real copista reads several pages at once; a reading given by the tests, one after another.
        workers = page_workers() if read_page is DEFAULT_READ_PAGE else 1

        # Reading pages, or joining the work once its pages are read: rereading the incomplete ones with the big model
        # and putting them together, which can take half an hour with no page to count.
        now = {"total": len(plan), "stage": "reading"}

        def tell():
            stage = {"stage": "joining"} if now["stage"] == "joining" else {}
            try:
                client.post(callback + "/progress", json={"pages_done": done, "pages_total": now["total"], **stage})
            except httpx.HTTPError:
                pass   # only information: the pages read are worth more

        def joining():
            now["stage"] = "joining"
            tell()

        def page_done(total: int):
            now["total"], now["stage"] = total, "reading"

            def one_more():
                nonlocal done
                done += 1
                tell()
            return one_more

        results = read_pages(plan, read_page, out_dirs, workers, page_done(len(plan)))
        joining()
        background.enter_context(keep_telling(tell))
        for name, path, number in plan:
            outcome = results[(name, path, number)]
            if isinstance(outcome, Exception):
                # A cover or a text page: skipped. Why copista failed goes to the log, never the PDF nor the token.
                print(f"Archivo {numbered[path]}, página {number} sin música, se salta:\n{outcome}", flush=True)
                failed.setdefault((name, path), []).append(((numbered[path], number), None, texts[(path, number)]))
            else:
                by_file.setdefault((name, path), []).append(((numbered[path], number), outcome, texts[(path, number)]))
        set_apart = [(name, path, number) for (name, path), count in zip(saved, pages) for number in range(1, count + 1)
                     if (name, path, number) not in plan]

        def read_score() -> list[tuple[tuple[int, int], bytes, str]]:
            """The score's pages set apart with their place in the upload, read when a part needs its staff or no part
            appears."""
            found = []
            results = read_pages(set_apart, read_page, out_dirs, workers, page_done(len(plan) + len(set_apart)))
            joining()
            for name, path, number in set_apart:
                outcome = results[(name, path, number)]
                if isinstance(outcome, Exception):
                    print(f"Archivo {numbered[path]}, página {number} sin música, se salta:\n{outcome}", flush=True)
                else:
                    found.append(((numbered[path], number), outcome, texts[(path, number)]))
            return read_short_pages_again(found, paths, read_again)

        if not by_file:
            raise Refused("No se encontró música en el PDF.")
        by_file = {key: read_short_pages_again(sorted(pages_read, key=lambda found: found[0]), paths, read_again)
                   for key, pages_read in by_file.items()}
        read = [(name, sorted(by_file.get((name, path), []) + failed.get((name, path), []), key=lambda page: page[0]))
                for name, path in saved if (name, path) in by_file or (name, path) in failed]
        doubts: list[dict] = []
        try:
            if data["kind"] == "auto":
                musicxml, source, concert_pitch, doubts = _auto(read, data["title"], read_score, _first_pages(saved, pages, texts, numbered))
            elif data["kind"] == "score":
                pages_read = [(xml, text) for _, pages_xml in read for _, xml, text in pages_xml if xml is not None]
                musicxml, source = _score(pages_read, data["title"])[0], "score"
                concert_pitch = any(at_concert_pitch(text) for _, text in pages_read)
            else:
                source, concert_pitch = "parts", False
                musicxml = combine_parts([(name, join_pages([xml for _, xml, _ in pages_xml if xml is not None], name))
                                          for name, pages_xml in read if any(xml for _, xml, _ in pages_xml)],
                                         data["title"])
        except Exception:
            import traceback
            # Where it failed and the kind of error, without its message (it may carry a part's name).
            kind, _, stack = sys.exc_info()
            print("".join(traceback.format_tb(stack)[-3:]) + kind.__name__, flush=True)
            raise Refused("No se pudo unir lo leído en una obra.") from None
        # What each percussion part plays and its players, from the PDF's instrumentation page (2026-11-02).
        percussion = percussion_plan(list(texts.values()))
        if percussion:
            musicxml = add_instrumentation(musicxml, percussion, same_part)
            print(f"Percusión leída de la plantilla del PDF: {len(percussion)} particellas.", flush=True)
        # copista reads no tempo: the first one written in the pages' text, at the start of the work (2026-11-01).
        tempo = next((found for found in (tempo_from_text(texts[(path, number)]) for _, path, number in plan) if found), None)
        if tempo and b"<metronome" not in musicxml:
            musicxml = add_tempo(musicxml, *tempo)
            print(f"Tempo leído del texto del PDF: {tempo[0]} por minuto.", flush=True)
        background.close()
        # ScoreMaster adds the transposition of each instrument, never to a score in C (2026-10-29).
        send_result(client, callback, {"musicxml": musicxml.decode("utf-8"), "source": source,
                                       "concert_pitch": concert_pitch, "doubts": doubts})
        print(f"Leídas {total} páginas.", flush=True)
        return 0
    except Refused as reason:
        client.post(callback + "/result", json={"error": str(reason)})
        print(reason.logged, flush=True)
        return 1
    finally:
        background.close()
        catalog = Catalog()
        shutil.rmtree(folder, ignore_errors=True)


def main() -> int:
    data = payload_from_environment()
    machine, machines = machine_from_environment()
    with httpx.Client(timeout=httpx.Timeout(120.0), follow_redirects=False) as client:
        if machine:
            return help_read(data, client, machine, machines)
        try:
            return run(data, client, machines=machines)
        except httpx.HTTPError:
            print("No se pudo hablar con ScoreMaster.", flush=True)
            return 1


if __name__ == "__main__":
    sys.exit(main())
