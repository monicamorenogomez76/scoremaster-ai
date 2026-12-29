"""The words of a scanned page with their place, read with OCR when the PDF has no text (2026-12-29, «The Ride of the
Valkyries»: 74 of its 76 pages are only images).

The reader places a page's tempo marks and the names beside its staves with the words of the page and their place
(`margin.page_words`, from `pdftotext -bbox`). A scan has no text, so neither worked on it. Here the page is read with
tesseract (installed with poppler by the workflow) and its words come out as `Word`s, as pdftotext gives them, in the
frame the reader gives copista's staves: copista reads a scan at the resolution of its image (400 ppi in «The Ride of
the Valkyries») and the reader takes 300 of its pixels for an inch (`worker.PIXELS_PER_POINT`). The page is drawn at that
same resolution and each pixel of it is 72/300 of a point, so the words land where copista's staves are.

A page of music read with OCR gives noise as well as words: noteheads, slurs and clefs read as letters and signs. Only
the words tesseract is sure of with a letter or a digit are kept. A metronome mark is the exception: its note is no
letter («♩ = 84» is read «(J = ca. 84)», little sure of its signs), so it is found among all the words of its line and
written as the reader knows it, «(q = 84)». The numbers are kept for the names («Tpt.» «1»), not for the long rests
(see ScanWords)."""
from __future__ import annotations

import os
import re
import subprocess

from omr.margin import Word, page_words

# A scan of one image is drawn at that image's resolution, as copista reads it; a page without one at copisteria's 300.
RENDER_PPI = 300
POINTS_PER_PIXEL = 72 / 300
# Below this confidence (0 to 100) a word of a page of music is mostly noise: «ann!», «joe» for a run of sixteenths.
# The names in the margin, the measure numbers and the numbers over long rests are read above 60, most above 85.
MIN_CONFIDENCE = 60
_LETTER_OR_DIGIT = re.compile(r"[^\W_]")
# A metronome mark as tesseract reads it: the quarter note as «J» (or ♩), maybe dotted, «=», maybe «ca.», the number.
# The half note has no reading of its own (it comes out «d», «J» or nothing), so only the quarter is taken.
_OCR_METRONOME = re.compile(r"\(?([Jj\u2669])(\.?)\s*=\s*(?:c(?:a|irca)?\.?\s*)?(\d{2,3})\)?")
METRONOME_WORDS = 4
# Seconds for one page: a page of music at 400 ppi takes three to eight.
OCR_TIMEOUT = 120


def resolution(listing: str) -> int:
    """The resolution of the image copista reads of a page, from `pdfimages -list`: its scan's when the page is one
    image, RENDER_PPI when copisteria draws it."""
    images = [line.split() for line in listing.splitlines()[2:] if len(line.split()) > 13 and line.split()[2] == "image"]
    if len(images) != 1:
        return RENDER_PPI
    try:
        return int(images[0][12])
    except ValueError:
        return RENDER_PPI


def _rows(tsv: str) -> list[tuple[tuple[str, str, str], Word, float]]:
    """tesseract's words: (its line, the word placed, its confidence)."""
    found = []
    for row in tsv.splitlines()[1:]:
        cells = row.split("\t")
        if len(cells) < 12 or cells[0] != "5" or not cells[11].strip():
            continue
        try:
            left, top, width, height = (int(cell) for cell in cells[6:10])
            confidence = float(cells[10])
        except ValueError:
            continue
        word = Word(cells[11].strip(), left * POINTS_PER_PIXEL, (left + width) * POINTS_PER_PIXEL,
                    (top + height / 2) * POINTS_PER_PIXEL, height * POINTS_PER_PIXEL)
        found.append(((cells[2], cells[3], cells[4]), word, confidence))
    return found


def _metronome(words: list[Word]) -> Word | None:
    mark = _OCR_METRONOME.fullmatch(" ".join(word.text for word in words))
    if not mark:
        return None
    return Word(f"(q{mark.group(2)} = {mark.group(3)})", words[0].left, words[-1].right,
                sum(word.middle for word in words) / len(words), max(word.height for word in words))


def words_from_tsv(tsv: str) -> list[Word]:
    """The words of tesseract's TSV the reader can use, placed in points: those it is sure of with a letter or a digit,
    and each metronome mark as one word «(q = 84)»."""
    lines: dict[tuple[str, str, str], list[tuple[Word, float]]] = {}
    for line, word, confidence in _rows(tsv):
        lines.setdefault(line, []).append((word, confidence))
    found = []
    for line in lines.values():
        line.sort(key=lambda item: item[0].left)
        index = 0
        while index < len(line):
            for span in range(1, METRONOME_WORDS + 1):
                mark = index + span <= len(line) and _metronome([word for word, _ in line[index:index + span]])
                if mark:
                    found.append(mark)
                    index += span
                    break
            else:
                word, confidence = line[index]
                if confidence >= MIN_CONFIDENCE and _LETTER_OR_DIGIT.search(word.text):
                    found.append(word)
                index += 1
    return found


def page_tsv(pdf_path: str, number: int) -> str:
    """tesseract's TSV of a page drawn at the resolution copista reads it; empty without poppler or tesseract, or when
    they fail."""
    pages = ["-f", str(number), "-l", str(number)]
    try:
        listing = subprocess.run(["pdfimages", "-list", *pages, pdf_path], check=True, capture_output=True, text=True,
                                 timeout=30).stdout
        image = subprocess.run(["pdftoppm", "-r", str(resolution(listing)), *pages, "-gray", "-singlefile", "-png",
                                pdf_path], check=True, capture_output=True, timeout=60).stdout
        # Several pages are read at once, one process each: tesseract on one thread.
        tsv = subprocess.run(["tesseract", "-", "-", "--psm", "11", "tsv"], input=image, check=True, capture_output=True,
                             timeout=OCR_TIMEOUT, env={**os.environ, "OMP_THREAD_LIMIT": "1"}).stdout.decode("utf-8", "replace")
    except (subprocess.SubprocessError, OSError, ValueError):
        return ""
    return tsv


class ScanWords(list):
    """The words of a scanned page read with OCR. Its numbers are not sure enough for the long rests of a part
    (2026-12-29, «Pirates of the Caribbean», scanned parts): OCR missed the «10» over a long rest and read the boxed
    rehearsal numbers («108», «113», «121») as rests of that many measures, and a page of 63 measures came out with 183."""


def placed_words(pdf_path: str, number: int) -> list[Word]:
    """The words of a page with their place: the PDF's text, or OCR when the page has none (a scan)."""
    return page_words(pdf_path, number) or ScanWords(words_from_tsv(page_tsv(pdf_path, number)))
