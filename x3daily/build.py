"""Orchestration: `python -m x3daily collect-news` and `python -m x3daily build`."""
import argparse
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from . import brief, calendar_ics, epub, fuel, fx, gold, laixe, news, opds, quotes, translate, weather
from .config import NEWS_HEADLINE_SECTION, DEFAULT_BASE_URL, DEFAULT_DEVICE_BASE_URL, DEVICE_HREF_SUFFIX, GOLD_CSV, PRIVATE_DIR, QUOTES_FILE, SITE_DIR, VN, WORK_DIR

log = logging.getLogger("x3daily")


def collect_news(now):
    WORK_DIR.mkdir(exist_ok=True)
    items = news.collect(now)
    news.save_items(WORK_DIR / "news.json", items)
    (WORK_DIR / "news_raw.json").write_text(news.dump_raw(items), encoding="utf-8")
    log.info("news: %d items collected", len(items))


def _load_news(now):
    path = WORK_DIR / "news.json"
    try:
        items = news.load_items(path) if path.exists() else news.collect(now)
    except Exception as e:
        log.warning("news: skipped (%s)", type(e).__name__)
        return []
    vi = None
    vi_path = WORK_DIR / "news_vi.json"
    if vi_path.exists():
        try:
            vi = json.loads(vi_path.read_text(encoding="utf-8"))
        except Exception:
            log.warning("news: news_vi.json is not valid JSON, using original titles")
    return [(it, *vi_item) for it, vi_item in zip(items, news.apply_vi(items, vi))]


def _run_x3book(raw, out):
    """tune + check. Returns True only when both pass."""
    for args in (["tune", str(raw), str(out)], ["check", str(out)]):
        r = subprocess.run([sys.executable, "-m", "x3book", *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode != 0:
            log.warning("x3book %s failed (exit %d): %s", args[0], r.returncode, (r.stderr or r.stdout)[-300:])
            return False
    return True


def build(now):
    today = now.date()
    base_url = os.environ.get("PAGES_BASE_URL", DEFAULT_BASE_URL)
    if not base_url.endswith("/"):
        base_url += "/"
    for d in (SITE_DIR, PRIVATE_DIR):
        if d.exists():
            shutil.rmtree(d)
    SITE_DIR.mkdir()
    WORK_DIR.mkdir(exist_ok=True)

    wx = weather.fetch_all()

    price, hist, block, can_save = None, {}, None, True
    try:
        hist = gold.load_history(GOLD_CSV)
    except Exception as e:
        log.warning("gold: history unreadable, file left untouched (%s)", type(e).__name__)
        can_save = False
    try:
        price = gold.fetch_price()
        hist[today] = price
        block = gold.gold_block(price, hist, today)
    except Exception as e:
        log.warning("gold: skipped (%s)", type(e).__name__)
    if block and can_save:
        try:
            gold.save_history(GOLD_CSV, hist)
        except Exception as e:
            log.warning("gold: history not saved (%s)", type(e).__name__)

    items = _load_news(now)
    try:
        quote = quotes.pick(quotes.load(QUOTES_FILE), today)
    except (OSError, UnicodeError) as e:
        log.warning("quotes: skipped (%s)", type(e).__name__)
        quote = None
    headlines = [t for it, t, _, _ in items if it.section == NEWS_HEADLINE_SECTION]

    full = brief.build_brief(now, wx, block, headlines, quote)
    public = brief.public_version(full)
    (SITE_DIR / "brief.json").write_bytes(brief.fit(public))

    ics_url = os.environ.get("GCAL_ICS_URL", "").strip()
    if ics_url:
        events = calendar_ics.fetch_events(ics_url, today)
        full = brief.build_brief(now, wx, block, headlines, quote, events)
        # Written even with no events so the gist never keeps yesterday's calendar.
        PRIVATE_DIR.mkdir()
        (PRIVATE_DIR / "brief.json").write_bytes(brief.fit(full))
        log.info("calendar: %d events written to the private brief", len(events))

    build_epub(now, wx, price, hist, block, items, quote, base_url, fx.fetch(today), fuel.fetch(), _load_quiz(today))
    (SITE_DIR / ".nojekyll").write_text("", encoding="utf-8")
    (SITE_DIR / "index.html").write_text(
        '<!doctype html><meta charset="utf-8"><title>x3-daily</title>'
        '<p><a href="brief.json">brief.json</a> | <a href="opds.xml">opds.xml</a></p>\n', encoding="utf-8")


def _load_quiz(today):
    try:
        return laixe.today(today)
    except Exception as e:
        log.warning("laixe: skipped (%s)", type(e).__name__)
        return None


def build_epub(now, wx, price, hist, block, items, quote, base_url, rates=None, fuel_price=None, quiz=None):
    today = now.date()
    raw = WORK_DIR / "raw.epub"
    name = opds.epub_name(today)
    try:
        epub.build(raw, today, wx, price, hist, block or {}, items, quote, rates, fuel_price, quiz)
        with tempfile.TemporaryDirectory(dir=WORK_DIR) as staging:
            candidate = Path(staging) / name
            if _run_x3book(raw, candidate):
                candidate.replace(SITE_DIR / name)
                log.info("epub: %s written", name)
            else:
                log.warning("epub: today's issue skipped")
    except Exception as e:
        log.warning("epub: today's issue skipped (%s)", type(e).__name__)
    opds.restore_previous(base_url, SITE_DIR)
    names = opds.prune(SITE_DIR)
    (SITE_DIR / "opds.xml").write_text(opds.build_feed(base_url, SITE_DIR, names, now), encoding="utf-8")
    device_base = os.environ.get("DEVICE_BASE_URL", DEFAULT_DEVICE_BASE_URL)
    if not device_base.endswith("/"):
        device_base += "/"
    (SITE_DIR / "opds-api.xml").write_text(
        opds.build_feed(device_base, SITE_DIR, names, now, DEVICE_HREF_SUFFIX, "opds-api.xml"), encoding="utf-8")
    log.info("opds: %d issues", len(names))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="x3daily")
    ap.add_argument("command", choices=["collect-news", "translate-news", "build", "backfill-gold"])
    ap.add_argument("--days", type=int, default=372, help="backfill-gold: days back from today")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    now = datetime.now(VN)
    if args.command == "translate-news":
        sys.exit(translate.run(WORK_DIR))
    if args.command == "backfill-gold":
        hist = gold.load_history(GOLD_CSV)
        added = gold.backfill(hist, now.date() - timedelta(days=args.days), now.date() - timedelta(days=1))
        gold.save_history(GOLD_CSV, hist)
        log.info("gold backfill: %d rows added", added)
        return
    {"collect-news": collect_news, "build": build}[args.command](now)
