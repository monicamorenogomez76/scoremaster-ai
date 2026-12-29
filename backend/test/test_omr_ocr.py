"""The words of a scanned page with their place, read with OCR (tesseract) when the PDF has no text (2026-12-29, «The
Ride of the Valkyries»: 74 of its 76 pages are images). The reader places the tempo marks and the names beside the staves
with the words of the page; a scan had none. tesseract and poppler are faked here: the tests never run
them."""
import subprocess

import pytest

import omr.ocr as ocr
from omr.margin import Word, tempo_marks
import omr.worker as worker

TSV_HEADER = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"


def tsv_word(left, top, width, height, text, conf=90, line=1, block=1):
    return f"5\t1\t{block}\t1\t{line}\t1\t{left}\t{top}\t{width}\t{height}\t{conf}\t{text}"


def tsv(*rows):
    return "\n".join([TSV_HEADER, *rows])


def test_the_words_read_with_ocr_are_placed_as_the_reader_places_copista_s_pixels():
    """copista reads the scan at its own pixels and the reader takes 300 of them for an inch (PIXELS_PER_POINT): the
    words read with OCR on that same image are placed alike, so «10» over a long rest stays over its staff."""
    words = ocr.words_from_tsv(tsv(tsv_word(2483, 2628, 60, 44, "10", conf=97)))
    [word] = words
    assert word.text == "10"
    assert (word.left, word.right, word.middle, word.height) == pytest.approx((595.92, 610.32, 636.0, 10.56))


def test_the_ocr_of_a_page_of_music_keeps_only_the_words_it_is_sure_of():
    """Noteheads, slurs and clefs come out as words with letters or signs: those with little confidence, or without a
    letter or a digit, are noise."""
    words = ocr.words_from_tsv(tsv(tsv_word(100, 100, 30, 20, "Oboe", conf=96), tsv_word(200, 100, 30, 20, "ann!", conf=41),
                                   tsv_word(300, 100, 30, 20, "&", conf=93), tsv_word(400, 100, 30, 20, "—", conf=95),
                                   tsv_word(500, 100, 30, 20, " ", conf=95)))
    assert [word.text for word in words] == ["Oboe"]


def test_a_metronome_mark_read_with_ocr_is_the_mark_the_reader_knows():
    """«Maestoso (♩ = ca. 84)» read by tesseract as «(J = ca. 84)», with little confidence in its signs: one word
    «(q = 84)» where the mark is, which tempo_marks reads as it reads a digital PDF's."""
    words = ocr.words_from_tsv(tsv(tsv_word(513, 355, 150, 24, "Maestoso", conf=86), tsv_word(660, 350, 30, 32, "(J", conf=34),
                                   tsv_word(690, 365, 20, 9, "=", conf=29), tsv_word(718, 362, 35, 17, "ca.", conf=29),
                                   tsv_word(768, 359, 40, 28, "84)", conf=97)))
    assert [word.text for word in words] == ["Maestoso", "(q = 84)"]
    assert tempo_marks(words) == [(pytest.approx(123.12), 84, 1.0)]


@pytest.mark.parametrize("read, mark", [("J=120", "(q = 120)"), ("J. = 72", "(q. = 72)"), ("♩ = 96", "(q = 96)")])
def test_the_metronome_marks_read_with_ocr_in_one_or_several_words(read, mark):
    rows = [tsv_word(100 + 60 * index, 100, 50, 20, piece, conf=30) for index, piece in enumerate(read.split())]
    assert [word.text for word in ocr.words_from_tsv(tsv(*rows))] == [mark]


def test_a_number_and_an_equal_sign_without_the_note_are_no_tempo():
    rows = [tsv_word(100, 100, 50, 20, "=", conf=30), tsv_word(160, 100, 50, 20, "84", conf=95)]
    assert [word.text for word in ocr.words_from_tsv(tsv(*rows))] == ["84"]


def test_the_image_read_is_the_scan_at_its_own_resolution():
    one_scan = ("page   num  type   width height color comp bpc  enc interp  object ID x-ppi y-ppi size ratio\n"
                "-----\n   1     0 image    3720  5099  gray    1   1  jbig2  no       598  0   400   400  115K 5.0%\n")
    assert ocr.resolution(one_scan) == 400
    assert ocr.resolution(one_scan.splitlines()[0] + "\n-----\n") == 300, "a page without one scan is drawn at 300 ppi"
    assert ocr.resolution(one_scan + one_scan.splitlines()[2] + "\n") == 300


@pytest.fixture
def poppler_and_tesseract(monkeypatch):
    """pdfimages, pdftoppm and tesseract faked: what each was asked, and a page read with «10» on it."""
    calls = []

    def run(command, **kwargs):
        calls.append(command[0])
        if command[0] == "pdfimages":
            return subprocess.CompletedProcess(command, 0, stdout="header\n-----\n   1 0 image 3720 5099 gray 1 1 jbig2 no 598 0 400 400 115K 5%\n")
        if command[0] == "pdftoppm":
            assert command[command.index("-r") + 1] == "400"
            return subprocess.CompletedProcess(command, 0, stdout=b"png")
        if command[0] == "tesseract":
            return subprocess.CompletedProcess(command, 0, stdout=tsv(tsv_word(2483, 2628, 60, 44, "10", conf=97)).encode())
        raise AssertionError(command)
    monkeypatch.setattr(ocr.subprocess, "run", run)
    return calls


def test_a_page_without_text_takes_its_words_from_the_ocr(tmp_path, monkeypatch, poppler_and_tesseract):
    monkeypatch.setattr(ocr, "page_words", lambda pdf_path, number: [])
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"%PDF")
    words = ocr.placed_words(str(pdf), 2)
    assert [word.text for word in words] == ["10"] and isinstance(words, ocr.ScanWords)
    assert poppler_and_tesseract == ["pdfimages", "pdftoppm", "tesseract"]


def test_a_page_with_text_keeps_its_words_and_is_not_read_with_ocr(tmp_path, monkeypatch, poppler_and_tesseract):
    printed = [Word("Flute", 10, 40, 20, 8)]
    monkeypatch.setattr(ocr, "page_words", lambda pdf_path, number: printed)
    words = ocr.placed_words(str(tmp_path / "digital.pdf"), 1)
    assert words == printed and not isinstance(words, ocr.ScanWords)
    assert poppler_and_tesseract == []


def test_without_tesseract_a_scan_has_no_words(tmp_path, monkeypatch):
    def missing(command, **kwargs):
        raise FileNotFoundError(command[0])
    monkeypatch.setattr(ocr.subprocess, "run", missing)
    monkeypatch.setattr(ocr, "page_words", lambda pdf_path, number: [])
    assert ocr.placed_words(str(tmp_path / "scan.pdf"), 1) == []


def test_the_reader_places_the_words_of_a_scanned_page_with_ocr_but_not_its_long_rests():
    """copista's page takes its tempo marks and staff names from the words of the page: from OCR on a scan. Its long
    rests are left as read (2026-12-29, «Pirates of the Caribbean»: the boxed rehearsal numbers «108», «113» and «121»
    read as rests of that many measures, and a page of 63 measures came out with 183)."""
    import inspect
    source = inspect.getsource(worker._Copista.read)
    assert worker.placed_words is ocr.placed_words
    assert "words = placed_words(pdf_path, number)" in source
    scanned = source.index("if isinstance(words, ScanWords):")
    assert source.index("with_page_tempos", scanned) < source.index("with_long_rests", scanned)
    assert "next_page_number(page_words(pdf_path, number + 1)" in source
