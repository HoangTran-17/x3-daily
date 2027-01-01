"""Driving-theory quiz: data correctness, daily rotation, EPUB placement of the answers."""
import difflib
import json
import re
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, timedelta
from pathlib import Path
from xml.sax.saxutils import escape

import pytest

from x3daily import build, epub, laixe
from x3daily.config import LAIXE_FILE

from test_output import NOW, sandbox  # noqa: F401  (sandbox is a fixture)

FX = Path(__file__).parent / "fixtures"
REF = json.loads((FX / "diem_liet_60.json").read_text(encoding="utf-8"))["cau"]
DATA = json.loads(LAIXE_FILE.read_text(encoding="utf-8"))["questions"]
BY_N = {q["n"]: q for q in DATA}
VAULT_MD = Path(r"D:\01_System_Profiles\My Drive\SoTay\10-Projects\hoc-lai-xe-b\60-cau-diem-liet.md")
NS_O = "{http://www.idpf.org/2007/opf}"


def _norm(s):
    return re.sub(r"[\s.;,:]+", " ", re.sub(r"^\d+\.\s*", "", s)).strip().lower()


# ---- (a) the 60 "điểm liệt" questions match the reference note ----
def test_diem_liet_numbers_match_reference():
    ref = sorted(r["n"] for r in REF)
    assert len(ref) == 60 and len(set(ref)) == 60
    assert sorted(q["n"] for q in DATA if q["liet"]) == ref


@pytest.mark.parametrize("ref", REF, ids=lambda r: "cau%d" % r["n"])
def test_diem_liet_answer_matches_reference(ref):
    # The note shortens some answers, so the check is: the reference text is closest to the
    # option marked correct, and clearly closer than to any other option.
    q = BY_N[ref["n"]]
    scores = [difflib.SequenceMatcher(None, _norm(ref["answer"]), _norm(a["t"])).ratio() for a in q["da"]]
    k = laixe.answer(q)[0] - 1
    assert scores[k] >= 0.6, (ref, q["da"][k]["t"])
    assert all(scores[k] > s for i, s in enumerate(scores) if i != k), (ref, scores)


@pytest.mark.skipif(not VAULT_MD.exists(), reason="vault note only on the author's PC")
def test_reference_fixture_is_current_with_vault_note():
    from scripts.import_lai_xe import parse_md
    assert parse_md(VAULT_MD.read_text(encoding="utf-8")) == REF


# ---- (b) every question has exactly one answer among its options ----
def test_every_question_has_exactly_one_answer():
    assert len(DATA) == len(BY_N)
    for q in DATA:
        assert len(q["da"]) >= 2, q["n"]
        assert [a["ok"] for a in q["da"]].count(True) == 1, q["n"]
        assert all(isinstance(a["ok"], bool) for a in q["da"]), q["n"]
        k, text = laixe.answer(q)
        assert 1 <= k <= len(q["da"]) and text == q["da"][k - 1]["t"] and text.startswith("%d. " % k)


def _write(tmp_path, questions):
    p = tmp_path / "q.json"
    p.write_text(json.dumps({"questions": questions}, ensure_ascii=False), encoding="utf-8")
    return p


@pytest.mark.parametrize("oks", [(False, False), (True, True)])
def test_load_rejects_zero_or_two_answers(tmp_path, oks):
    bad = json.loads(json.dumps(DATA))
    bad[0]["da"] = [{"t": "%d. x" % (i + 1), "ok": ok} for i, ok in enumerate(oks)]
    with pytest.raises(ValueError):
        laixe.load(_write(tmp_path, bad))


def test_load_rejects_missing_question_text(tmp_path):
    bad = json.loads(json.dumps(DATA))
    del bad[0]["de"]
    with pytest.raises(ValueError):
        laixe.load(_write(tmp_path, bad))


def test_load_rejects_option_without_its_number(tmp_path):
    bad = json.loads(json.dumps(DATA))
    bad[0]["da"][1]["t"] = "Khác."
    with pytest.raises(ValueError):
        laixe.load(_write(tmp_path, bad))


# ---- (c) rotation: stable per date, all 60 per cycle, no repeat on consecutive days ----
def test_pick_is_stable_and_two_liet_plus_one_other():
    liet, others = laixe.load()
    day = date(2027, 3, 15)
    a, b = laixe.pick(liet, others, day), laixe.pick(liet, others, day)
    assert [q["n"] for q in a] == [q["n"] for q in b]
    assert [q["liet"] for q in a] == [True, True, False]


@pytest.mark.parametrize("start", [date(2026, 12, 7), date(2026, 1, 1), date(2027, 6, 30)])
def test_cycle_covers_all_60_liet_once(start):
    liet, others = laixe.load()
    seen = [q["n"] for i in range(30) for q in laixe.pick(liet, others, start + timedelta(i))[:2]]
    assert sorted(seen) == sorted(q["n"] for q in liet)


def test_no_question_repeats_on_consecutive_days():
    liet, others = laixe.load()
    prev = None
    for i in range(500):
        cur = {q["n"] for q in laixe.pick(liet, others, date(2026, 12, 1) + timedelta(i))}
        assert len(cur) == 3
        assert prev is None or not cur & prev
        prev = cur


def test_others_pool_cycles_through_every_question():
    liet, others = laixe.load()
    seen = {laixe.pick(liet, others, date(2026, 12, 7) + timedelta(i))[2]["n"] for i in range(len(others))}
    assert seen == {q["n"] for q in others}


def test_flag(monkeypatch):
    monkeypatch.setenv("X3_LAIXE", "0")
    assert laixe.today(date(2026, 12, 7)) is None
    monkeypatch.setenv("X3_LAIXE", "1")
    assert len(laixe.today(date(2026, 12, 7))) == 3


# ---- (d) EPUB: questions in the body, answers on the very last page ----
def _spine(z):
    opf = ET.fromstring(z.read("OEBPS/content.opf"))
    href = {i.get("id"): i.get("href") for i in opf.iter(NS_O + "item")}
    return [href[r.get("idref")] for r in opf.iter(NS_O + "itemref")]


def _quiz_epub(path):
    liet, others = laixe.load()
    quiz = laixe.pick(liet, others, date(2026, 12, 7))
    epub.build(path, date(2026, 12, 7), [], None, {}, {}, [], {"text": "Q"}, quiz=quiz)
    return quiz


def test_epub_answers_are_after_every_other_page(tmp_path):
    p = tmp_path / "x.epub"
    quiz = _quiz_epub(p)
    with zipfile.ZipFile(p) as z:
        spine = _spine(z)
        for n in z.namelist():
            if n.endswith((".xhtml", ".opf", ".ncx")):
                ET.fromstring(z.read(n))
        questions = z.read("OEBPS/lai-xe.xhtml").decode("utf-8")
        answers = z.read("OEBPS/dap-an-lai-xe.xhtml").decode("utf-8")
        ncx = z.read("OEBPS/toc.ncx").decode("utf-8")
    assert spine[-1] == "dap-an-lai-xe.xhtml" and spine.index("lai-xe.xhtml") < spine.index("cham-ngon.xhtml")
    assert ncx.count("<navPoint") == 12 and ncx.rindex("dap-an-lai-xe.xhtml") > ncx.rindex("cham-ngon.xhtml")
    for q in quiz:
        assert "Câu %d" % q["n"] in questions
        assert "<b>Câu %d:</b> %s" % (q["n"], escape(laixe.answer(q)[1])) in answers
    assert questions.count("(ĐIỂM LIỆT)") == 2
    assert "Đáp án lái xe" not in questions.split("<body>", 1)[1]


def test_epub_without_quiz_has_no_quiz_pages(tmp_path):
    p = tmp_path / "x.epub"
    epub.build(p, date(2026, 12, 7), [], None, {}, {}, [], None)
    with zipfile.ZipFile(p) as z:
        assert not any("lai-xe" in n for n in z.namelist())


def test_quiz_epub_passes_x3book_check(tmp_path):
    pytest.importorskip("x3book")
    from x3book.check import check
    from x3book.tune import tune
    raw, out = tmp_path / "raw.epub", tmp_path / "tuned.epub"
    _quiz_epub(raw)
    tune(str(raw), str(out), log=lambda *_: None)
    assert check(str(out), log=lambda *_: None) == []
    with zipfile.ZipFile(out) as z:
        assert _spine(z)[-1].endswith("dap-an-lai-xe.xhtml")


# ---- build: flag on/off, bad data drops only this section ----
def _site_epub_names(sandbox):
    with zipfile.ZipFile(sandbox / "_site" / "bao-sang-20261103.epub") as z:
        return z.namelist()


def test_build_with_flag_on_adds_quiz(sandbox, monkeypatch):  # noqa: F811
    monkeypatch.setenv("X3_LAIXE", "1")
    build.build(NOW)
    assert "OEBPS/dap-an-lai-xe.xhtml" in _site_epub_names(sandbox)


def test_build_with_flag_off_has_no_quiz(sandbox, monkeypatch):  # noqa: F811
    monkeypatch.setenv("X3_LAIXE", "0")
    build.build(NOW)
    assert not any("lai-xe" in n for n in _site_epub_names(sandbox))


def test_build_with_bad_quiz_data_still_writes_the_issue(sandbox, monkeypatch):  # noqa: F811
    monkeypatch.setenv("X3_LAIXE", "1")
    bad = sandbox / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(laixe, "LAIXE_FILE", bad)
    monkeypatch.setattr(laixe.today, "__defaults__", (bad,))
    build.build(NOW)
    names = _site_epub_names(sandbox)
    assert "OEBPS/hom-nay.xhtml" in names and not any("lai-xe" in n for n in names)
