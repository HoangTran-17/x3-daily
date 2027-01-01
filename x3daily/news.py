"""News sections from RSS 2.0 / Atom feeds (stdlib xml.etree only)."""
import html
import json
import logging
import re
import unicodedata
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse

from . import net, rank
from .config import MERGE_MAX_GAP_HOURS, NEWS_MAX, NEWS_RANK_POOL, NEWS_SECTIONS, NEWS_SUMMARY_MAX, NEWS_TITLE_MAX, NEWS_WINDOW_HOURS
from .vi import truncate

log = logging.getLogger(__name__)

ATOM = "{http://www.w3.org/2005/Atom}"

# Promotional / event-sales posts that feeds mix in with news. The sleep screen only fits
# ~3 headlines, so one ad costs a third of it. Bare "event" or "conference" is deliberately
# absent: real news uses them too.
PROMO_KEYWORDS = (
    "TechCrunch Disrupt", "TC Disrupt", "StrictlyVC", "TC Sessions", "TC All Stage",
    "tickets", "save $", "save up to", "register now", "early bird", "early-bird",
    "sponsored", "partner content", "webinar", "giveaway", "% off",
    "promo code", "discount code",
)


def _keyword_re(words):
    # Boundaries only on edges that are word characters, so "save $" still matches
    # "save $200" and "% off" matches "20% off". A hyphen before the keyword blocks
    # the match so "state-sponsored hackers" stays news.
    parts = []
    for w in words:
        pat = re.escape(w).replace(r"\ ", r"\s+")
        if re.match(r"\w", w):
            pat = r"(?<![\w-])" + pat
        if re.search(r"\w$", w):
            pat += r"(?!\w)"
        parts.append(pat)
    return re.compile("|".join(parts), re.IGNORECASE)


_PROMO_RE = _keyword_re(PROMO_KEYWORDS)


def is_promo(item):
    return bool(_PROMO_RE.search(item.title) or _PROMO_RE.search(item.summary))


_VNX_PAID_RE = re.compile(r"'specialArticle'\s*:\s*'1'")


def is_paid_vnexpress(item):
    """VnExpress paid (PR) articles look like news in the RSS. Only the article page says so,
    in a dataLayer line (checked 21/11/2026: 12 of 169 pages, no false positive). A failed
    fetch keeps the item."""
    if urlparse(item.link).hostname not in ("vnexpress.net", "www.vnexpress.net"):
        return False
    try:
        page = net.get(item.link).decode("utf-8", "replace")
    except net.FetchError:
        log.warning("news: paid-article check failed, item kept: %s", item.title)
        return False
    return bool(_VNX_PAID_RE.search(page))


@dataclass
class Item:
    title: str
    link: str
    published: datetime  # timezone-aware
    source: str
    summary: str = ""
    section: str = NEWS_SECTIONS[0]["file"]
    also: list = field(default_factory=list)  # other outlets that reported the same event


def _text(el):
    return "".join(el.itertext()).strip() if el is not None else ""


def _strip_html(s):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", s or "")).split())


def _parse_date(s):
    s = (s or "").strip()
    if not s:
        return None
    try:
        d = parsedate_to_datetime(s)
    except (TypeError, ValueError):
        try:
            d = datetime.fromisoformat(s)
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d


def parse_feed(raw, source):
    """Parse RSS 2.0 or Atom bytes into Items. Entries without title, link or date are dropped."""
    root = ET.fromstring(raw)
    items = []
    if root.tag == ATOM + "feed":
        for e in root.iter(ATOM + "entry"):
            link = ""
            for l in e.findall(ATOM + "link"):
                if l.get("rel", "alternate") == "alternate":
                    link = l.get("href", "")
                    break
            date = _parse_date(_text(e.find(ATOM + "published")) or _text(e.find(ATOM + "updated")))
            summ = _text(e.find(ATOM + "summary")) or _text(e.find(ATOM + "content"))
            items.append((_text(e.find(ATOM + "title")), link, date, summ))
    else:
        for e in root.iter("item"):
            date = _parse_date(_text(e.find("pubDate")) or _text(e.find("{http://purl.org/dc/elements/1.1/}date")))
            items.append((_text(e.find("title")), _text(e.find("link")), date, _text(e.find("description"))))
    out = []
    for title, link, date, summ in items:
        title = _strip_html(title)
        if title and link.startswith(("http://", "https://")) and date:
            try:
                if not urlparse(link).hostname:
                    continue
            except ValueError:
                continue
            out.append(Item(title, link, date, source, truncate(_strip_html(summ), NEWS_SUMMARY_MAX)))
    return out


def _norm(title):
    # Unicode aware: Vietnamese letters must survive ("giá vàng" is not "gi v ng").
    return " ".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFC", title).lower()))


_STOPWORDS = frozenset("""the a an of to in for on and with as by from is are at its it be has have that this after
into over""".split())
# Never count as a name when matching two outlets.
_FILLER = frozenset("new how why what will can now says say just more than biggest best first year years".split())
_NUMBER_RE = re.compile(r"\d+(?:[./,:-]\d+)*")  # keeps dates, scores and CVE numbers whole


def _publisher(source):
    return source.split()[0]  # "VnExpress Số hóa" and "VnExpress" are one newsroom


def same_event(a, b):
    """Strict match for merging two items: a missed duplicate is better than a lost story."""
    if a.link == b.link:
        return True
    if abs(a.published - b.published) > timedelta(hours=MERGE_MAX_GAP_HOURS):
        return False
    # Different dates, scores, amounts: "giá vàng 1/1" is not "giá vàng 2/1".
    na, nb = set(_NUMBER_RE.findall(a.title)), set(_NUMBER_RE.findall(b.title))
    if na and nb and not (na <= nb or nb <= na):
        return False
    wa, wb = set(_norm(a.title).split()) - _STOPWORDS, set(_norm(b.title).split()) - _STOPWORDS
    if not wa or not wb:
        return False
    ratio = len(wa & wb) / len(wa | wb)
    if wa <= wb or wb <= wa:
        return ratio >= 0.7
    # Both titles have their own words. Nearly the same sentence with a swapped word is usually
    # another match, price or company; one newsroom rarely reports one event twice.
    if ratio >= 0.6 or _publisher(a.source) == _publisher(b.source) or is_vietnamese(a) or is_vietnamese(b):
        return False
    names = {w for w in wa & wb if len(w) > 2 and not w.isdigit()} - _GENERIC - _FILLER
    return len(names) >= 3 and ratio >= 0.27


# Words that many unrelated headlines share. A story match needs names (vendor, product, CVE number).
_GENERIC = frozenset("""the a an of to in for on and with as by from is are at new how that this after into over says
say its it be has have than more his her their flaw flaws vulnerability vulnerabilities critical security patch
patches patched hackers hacker zero day data breach exploit exploited exploits attack attacks cve 2026 rce bug bugs
fix fixes update updates including warns malware ransomware cyberattack million customers code execution remote""".split())


def _same_story(a, b):
    """Looser than `_similar`, for sections where many outlets cover the same stories: two names
    in common, or one name plus two more shared words."""
    wa, wb = set(_norm(a).split()), set(_norm(b).split())
    shared = {w for w in wa & wb if len(w) > 2}
    names = shared - _GENERIC
    return len(names) >= 2 or (len(names) >= 1 and len(shared) >= 3)


def _fresh(items, now, window_hours):
    """Items from the last `window_hours` without ads, newest first."""
    cutoff = now - timedelta(hours=window_hours)
    fresh = []
    for i in items:
        if not cutoff <= i.published <= now + timedelta(hours=1):
            continue
        if is_promo(i):
            log.info("news: promo dropped: %s", i.title)
            continue
        fresh.append(i)
    fresh.sort(key=lambda i: i.published, reverse=True)
    return fresh


def _note_source(kept, dup):
    if _publisher(dup.source) != _publisher(kept.source) and dup.source not in kept.also:
        kept.also.append(dup.source)
        log.info("news: merged [%s] %s -> [%s] %s", dup.source, dup.title, kept.source, kept.title)


def select(items, now, limit=NEWS_MAX, window_hours=NEWS_WINDOW_HOURS, reject=None, same_story=False,
           prior=(), scores=None):
    """Newest first, only items from the last `window_hours`, without ads or duplicate events.
    `reject(item)` is a costly check, called only for items that would otherwise be chosen.
    An item about the same event (see `same_event`) as a chosen one, or as one in `prior` (earlier
    sections), is merged into it: its source is added to `also`.
    `same_story` also drops, without merging, an item that looks like the story of a chosen one
    (see `_same_story`). `scores` {link: number} ranks higher scores first."""
    fresh = _fresh(items, now, window_hours)
    if scores:
        fresh.sort(key=lambda i: scores.get(i.link, rank.NEUTRAL), reverse=True)  # stable: ties stay newest first
    chosen = []
    for it in fresh:
        kept = next((c for c in [*prior, *chosen] if same_event(it, c)), None)
        if kept:
            _note_source(kept, it)
            continue
        # A full section still walks the rest of the list to find other sources of chosen items.
        if len(chosen) >= limit or (same_story and any(_same_story(it.title, c.title) for c in chosen)):
            continue
        if reject and reject(it):
            log.info("news: paid article dropped: %s", it.title)
            continue
        chosen.append(it)
    return chosen


def is_vietnamese(item):
    return any(s["lang"] == "vi" for s in NEWS_SECTIONS if s["file"] == item.section)


def collect(now):
    """Fetch every configured feed, section by section; a failing feed is skipped."""
    fetched = []
    for sec in NEWS_SECTIONS:
        items = []
        for f in sec["feeds"]:
            try:
                got = parse_feed(net.get(f["url"]), f["source"])
            except Exception as e:
                log.warning("news %s: skipped (%s)", f["source"], type(e).__name__)
                continue
            if f.get("date_only"):
                # A date without a time parses as 00:00 UTC. Treat it as the end of that day so
                # each post lands in exactly one issue (the next one), never in two or none.
                got = [replace(i, published=i.published + timedelta(days=1)) for i in got
                       if i.published.date() < datetime.max.date()]
            items += [replace(i, section=sec["file"]) for i in got]
        fetched.append((sec, items))
    scores = {}
    if rank.enabled():
        scores = rank.score([i for _, items in fetched for i in _fresh(items, now, NEWS_WINDOW_HOURS)[:NEWS_RANK_POOL]])
    chosen = []
    for sec, items in fetched:
        chosen += select(items, now, sec["max"], reject=is_paid_vnexpress,
                         same_story=sec.get("same_story", False), prior=chosen, scores=scores)
    return chosen


def dump_raw(items):
    """JSON handed to the optional translation step: article link, index and English text.
    Vietnamese items are left out but keep their index in `items`."""
    return json.dumps([{"i": n, "link": it.link, "title": it.title, "summary": it.summary, "source": it.source}
                       for n, it in enumerate(items) if not is_vietnamese(it)], ensure_ascii=False, indent=1)


def save_items(path, items):
    data = [dict(asdict(it), published=it.published.isoformat()) for it in items]
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def load_items(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    return [Item(d["title"], d["link"], datetime.fromisoformat(d["published"]), d["source"], d.get("summary", ""),
                 d.get("section", NEWS_SECTIONS[0]["file"]), d.get("also", [])) for d in data]


def apply_vi(items, vi_data):
    """Merge optional translation output [{"link": str, "t": str, "s": str}] into items as
    (title, summary, translated) triples.

    The output (Gemini or Claude) is untrusted data: wrong types are ignored, lengths are capped,
    and a bad entry falls back to the original English text with translated=False.
    """
    by_link = {}
    if isinstance(vi_data, list):
        for e in vi_data:
            if isinstance(e, dict) and isinstance(e.get("link"), str) and e["link"].strip():
                by_link[e["link"]] = e
    out = []
    for it in items:
        if is_vietnamese(it):
            out.append((truncate(_clean(it.title), NEWS_TITLE_MAX), truncate(_clean(it.summary), NEWS_SUMMARY_MAX), True))
            continue
        e = by_link.get(it.link, {})
        ok_t = isinstance(e.get("t"), str) and bool(e["t"].strip())
        ok_s = isinstance(e.get("s"), str) and bool(e["s"].strip())
        t = e["t"] if ok_t else it.title
        s = e["s"] if ok_s else it.summary
        translated = ok_t and (ok_s or not it.summary)
        out.append((truncate(_clean(t), NEWS_TITLE_MAX), truncate(_clean(s), NEWS_SUMMARY_MAX), translated))
    return out


def _clean(s):
    return re.sub(r"[\x00-\x1f\x7f]", " ", s)
