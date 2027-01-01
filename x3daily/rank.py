"""Optional Gemini scoring of news items, used only to order them before selection.

Off by default. Sends public RSS titles and summaries only. The model returns numbers and nothing
else is taken from it. Every failure returns {} so selection stays newest-first.
"""
import json
import logging
import os
import re
import urllib.request

from . import translate
from .config import GEMINI_URL, NEWS_RANK_ENABLED, ROOT, USER_AGENT

log = logging.getLogger(__name__)

PROMPT_FILE = ROOT / "prompts" / "news_rank.md"
NEUTRAL = 50  # score of an item the model did not score

RESPONSE_SCHEMA = {
    "type": "ARRAY",
    "items": {"type": "OBJECT", "required": ["i", "score"],
              "properties": {"i": {"type": "INTEGER"}, "score": {"type": "INTEGER"}}},
}

# Text that talks to the model instead of the reader. Such an item is never sent, so it cannot
# move other scores. A pattern list cannot catch every wording.
_COMMAND_RE = re.compile(
    r"(ignore|disregard|forget)\b.{0,40}\b(instruction|prompt|rule)s?\b|system prompt|you are now\b|"
    r"\b(score|rate|rank) (this|every|all|the other)\b|bỏ qua.{0,30}(hướng dẫn|chỉ dẫn|lệnh)|"
    r"chấm.{0,30}điểm|cho (tin|bài) này", re.IGNORECASE | re.DOTALL)


def enabled():
    flag = os.environ.get("X3_RANK", "").strip()
    return flag == "1" if flag in ("0", "1") else NEWS_RANK_ENABLED


def parse_scores(raw, count):
    """Gemini response bytes -> {i: score} for 0 <= i < count. Bad entries are ignored, and an `i`
    given twice is dropped entirely."""
    data = json.loads(raw)
    out = json.loads("".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"]))
    scores, seen = {}, set()
    for e in out:
        if not isinstance(e, dict):
            continue
        i, score = e.get("i"), e.get("score")
        if type(i) is not int or not 0 <= i < count:
            continue
        if i in seen:
            scores.pop(i, None)
        elif type(score) is int and 0 <= score <= 100:
            scores[i] = score
        seen.add(i)
    return scores


def score(items, post=None):
    """{link: 0..100} for `items`, or {} when ranking is not possible."""
    key = os.environ.get("GOOGLE_API_KEY", "").strip()
    if not key:
        log.info("rank: skipped (GOOGLE_API_KEY not set)")
        return {}
    try:
        flagged = {n for n, it in enumerate(items) if _COMMAND_RE.search(it.title + " " + it.summary)}
        payload = [{"i": n, "title": it.title, "summary": it.summary, "source": it.source}
                   for n, it in enumerate(items) if n not in flagged]
        if not payload:
            return {}
        body = {
            "systemInstruction": {"parts": [{"text": PROMPT_FILE.read_text(encoding="utf-8")}]},
            "contents": [{"role": "user", "parts": [{"text": json.dumps(payload, ensure_ascii=False)}]}],
            "generationConfig": {"responseMimeType": "application/json", "responseSchema": RESPONSE_SCHEMA,
                                 "temperature": 0},
        }
        req = urllib.request.Request(
            GEMINI_URL.format(model=translate._model()), data=json.dumps(body).encode("utf-8"), method="POST",
            headers={"Content-Type": "application/json", "User-Agent": USER_AGENT})
        req.add_unredirected_header("x-goog-api-key", key)
        scores = parse_scores((post or translate._post)(req), len(items))
        for n in flagged:
            scores.pop(n, None)
        if len(scores) * 2 < len(payload):
            log.warning("rank: only %d of %d items scored, keeping newest-first", len(scores), len(payload))
            return {}
    except Exception as e:  # ranking must never stop the brief
        log.warning("rank: failed (%s), keeping newest-first", e if isinstance(e, translate.TranslateError) else type(e).__name__)
        return {}
    log.info("rank: %d of %d items scored, %d held back", len(scores), len(items), len(flagged))
    return {items[n].link: s for n, s in scores.items()}
