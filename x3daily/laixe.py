"""Three driving-theory questions (licence B) per day for the EPUB; answers go on the last page.

Rotation (stable for a given date, see README): day index d = days since LAIXE_EPOCH.
- 2 "điểm liệt" questions: positions 2d and 2d+1 (mod 60) in number order. All 60 come once every 30 days.
- 1 other question: position d (mod pool size) in number order.
"""
import json
import os

from .config import LAIXE_ENABLED, LAIXE_EPOCH, LAIXE_EXCLUDE, LAIXE_FILE


def enabled():
    v = os.environ.get("X3_LAIXE", "").strip().lower()
    if v in ("1", "true", "on"):
        return True
    if v in ("0", "false", "off"):
        return False
    return LAIXE_ENABLED


def load(path=LAIXE_FILE):
    """Return (diem_liet, others), each sorted by question number. Raises ValueError on bad data:
    a wrong answer must never reach the reader, so the whole section is dropped instead."""
    questions = json.loads(path.read_text(encoding="utf-8"))["questions"]
    for q in questions:
        if not isinstance(q.get("de"), str) or not q["de"].strip():
            raise ValueError("question %s: missing text" % q.get("n"))
        if len(q["da"]) < 2 or sum(1 for a in q["da"] if a["ok"] is True) != 1:
            raise ValueError("question %s: needs >= 2 options and exactly one answer" % q.get("n"))
        # The answer page prints the option text only, so its "N. " prefix must be the option number.
        if any(not a["t"].startswith("%d. " % (i + 1)) for i, a in enumerate(q["da"])):
            raise ValueError("question %s: option text must start with its number" % q.get("n"))
    if len({q["n"] for q in questions}) != len(questions):
        raise ValueError("duplicate question number")
    liet = sorted((q for q in questions if q["liet"]), key=lambda q: q["n"])
    others = sorted((q for q in questions if not q["liet"] and q["n"] not in LAIXE_EXCLUDE), key=lambda q: q["n"])
    if len(liet) != 60 or not others:
        raise ValueError("expected 60 diem liet questions and a non-empty pool, got %d/%d" % (len(liet), len(others)))
    return liet, others


def pick(liet, others, day):
    d = (day - LAIXE_EPOCH).days
    n = len(liet)
    return [liet[(2 * d) % n], liet[(2 * d + 1) % n], others[d % len(others)]]


def answer(q):
    """(option number, option text) of the correct answer. Option texts already start with "N. "."""
    k = next(i for i, a in enumerate(q["da"]) if a["ok"] is True)
    return k + 1, q["da"][k]["t"]


def today(day, path=LAIXE_FILE):
    """Questions for `day`, or None when the section is off. Errors propagate to the caller."""
    if not enabled():
        return None
    return pick(*load(path), day)
