"""Offline tests for the optional Gemini translation. The API is never called."""
import json
import logging
import urllib.error
import zipfile
from pathlib import Path

import pytest

from x3daily import build, news, translate

from test_output import NOW, sandbox  # noqa: F401  (pytest fixture)

FX = Path(__file__).parent / "fixtures"
KEY = "test-key-should-never-leak"
RAW = [{"i": 0, "link": "https://example.org/launch", "title": "Google launches a new AI model",
        "summary": "Faster and cheaper.", "source": "Google AI"},
       {"i": 1, "link": "https://example.org/safety", "title": "New AI safety research",
        "summary": "Testing before release.", "source": "MIT"}]


def test_parse_response_from_fixture():
    out = translate.parse_response((FX / "gemini.json").read_bytes())
    assert [e["i"] for e in out] == [0, 1]  # entry with a non-int index dropped
    assert out[0]["t"].startswith("Google ra mắt")


@pytest.mark.parametrize("raw", [b"not json", b'{"candidates": []}',
                                 b'{"candidates":[{"content":{"parts":[{"text":"{}"}]}}]}',
                                 b'{"candidates":[{"content":{"parts":[{"text":"[{\\"i\\":\\"0\\"}]"}]}}]}'])
def test_parse_response_rejects_bad_output(raw):
    with pytest.raises(translate.TranslateError):
        translate.parse_response(raw)


def test_parse_response_caps_long_text():
    text = json.dumps([{"i": 0, "t": "x" * 5000, "s": "y" * 5000}])
    raw = json.dumps({"candidates": [{"content": {"parts": [{"text": text}]}}]}).encode()
    out = translate.parse_response(raw)
    assert len(out[0]["t"]) <= 180 and len(out[0]["s"]) <= 600


def test_request_sends_key_in_header_only(monkeypatch):
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    seen = {}

    def fake_post(req):
        seen["req"] = req
        return (FX / "gemini.json").read_bytes()

    out = translate.translate_items(RAW, KEY, post=fake_post)
    req = seen["req"]
    assert len(out) == 2 and req.get_method() == "POST"
    assert req.full_url.endswith("/models/gemini-3.5-flash-lite:generateContent")
    assert req.get_header("X-goog-api-key") == KEY
    assert KEY not in req.full_url and KEY.encode() not in req.data
    body = json.loads(req.data)
    assert body["generationConfig"]["responseMimeType"] == "application/json"
    prompt_items = json.loads(body["contents"][0]["parts"][0]["text"])
    assert prompt_items[0]["title"].startswith("Google launches")
    assert all("link" not in item for item in prompt_items)


def test_api_key_is_not_forwarded_on_redirect():
    req = translate.build_request(RAW, KEY, "p")
    redirected = translate.urllib.request.HTTPRedirectHandler().redirect_request(
        req, None, 302, "Found", {}, "https://other.example/")
    assert req.get_header("X-goog-api-key") == KEY
    assert not redirected.has_header("X-goog-api-key")


def test_bad_model_name_is_rejected(monkeypatch):
    monkeypatch.setenv("GEMINI_MODEL", "../evil?x=1")
    with pytest.raises(translate.TranslateError):
        translate.build_request(RAW, KEY, "p")


def _work(tmp_path):
    (tmp_path / "news_raw.json").write_text(json.dumps(RAW), encoding="utf-8")
    return tmp_path


def test_run_without_key_skips(tmp_path, monkeypatch):
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    assert translate.run(_work(tmp_path)) == 0
    assert not (tmp_path / "news_vi.json").exists()


def test_run_writes_news_vi(tmp_path, monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", KEY)
    monkeypatch.setattr(translate, "_post", lambda req: (FX / "gemini.json").read_bytes())
    assert translate.run(_work(tmp_path)) == 0
    vi = json.loads((tmp_path / "news_vi.json").read_text(encoding="utf-8"))
    assert [e["link"] for e in vi] == [e["link"] for e in RAW]
    assert vi[1]["t"] == "Nghiên cứu mới về an toàn AI"


def test_run_api_error_fails_without_leaking_key(tmp_path, monkeypatch, caplog):
    def quota(req, timeout=0):
        raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, None)

    monkeypatch.setenv("GOOGLE_API_KEY", KEY)
    monkeypatch.setattr(translate.urllib.request, "urlopen", quota)
    caplog.set_level(logging.DEBUG)
    assert translate.run(_work(tmp_path)) == 1
    assert not (tmp_path / "news_vi.json").exists()
    assert "HTTP 429" in caplog.text and KEY not in caplog.text


def test_translate_items_retries_503_then_succeeds():
    calls, waits = [], []

    def flaky(req):
        calls.append(1)
        if len(calls) < 3:
            raise translate.TranslateError("HTTP 503", transient=True)
        return (FX / "gemini.json").read_bytes()

    out = translate.translate_items([{"title": "a", "summary": "b"}], KEY, post=flaky, sleep=waits.append)
    assert out and len(calls) == 3 and waits == [5, 15]


def test_translate_items_gives_up_after_three_503():
    calls = []

    def down(req):
        calls.append(1)
        raise translate.TranslateError("HTTP 503", transient=True)

    with pytest.raises(translate.TranslateError):
        translate.translate_items([{"title": "a", "summary": "b"}], KEY, post=down, sleep=lambda d: None)
    assert len(calls) == 3


def test_translate_items_does_not_retry_429():
    calls = []

    def quota(req):
        calls.append(1)
        raise translate.TranslateError("HTTP 429")

    with pytest.raises(translate.TranslateError):
        translate.translate_items([{"title": "a", "summary": "b"}], KEY, post=quota, sleep=lambda d: None)
    assert len(calls) == 1


# ---- EPUB shows Vietnamese text, or "(chưa dịch)" when there is no translation ----
def _news_page(sandbox):
    with zipfile.ZipFile(sandbox / "_site" / "bao-sang-20261103.epub") as z:
        # The sandbox serves its RSS fixture as blog.google, which feeds the "Anthropic, Google" page.
        return z.read("OEBPS/hang-ai.xhtml").decode("utf-8")


def test_build_matches_previous_translations_by_article_link(tmp_path, monkeypatch):
    first = news.Item("First story", "https://example.org/first", NOW, "Source", "First summary")
    second = news.Item("Second story", "https://example.org/second", NOW, "Source", "Second summary")
    new = news.Item("New story", "https://example.org/new", NOW, "Source", "New summary")
    monkeypatch.setattr(build, "WORK_DIR", tmp_path)
    monkeypatch.setattr(news, "collect", lambda now: [first, second])
    monkeypatch.setenv("GOOGLE_API_KEY", KEY)
    monkeypatch.setattr(translate, "_post", lambda req: (FX / "gemini.json").read_bytes())
    build.collect_news(NOW)
    assert translate.run(tmp_path) == 0
    translations = translate.parse_response((FX / "gemini.json").read_bytes())

    monkeypatch.setattr(news, "collect", lambda now: [second, new, first])
    build.collect_news(NOW)
    monkeypatch.delenv("GOOGLE_API_KEY")
    assert translate.run(tmp_path) == 0

    assert build._load_news(NOW) == [
        (second, translations[1]["t"], translations[1]["s"], True),
        (new, new.title, new.summary, False),
        (first, translations[0]["t"], translations[0]["s"], True),
    ]


def test_epub_uses_translation_from_fixture(sandbox, monkeypatch):
    work = sandbox / "work"
    build.collect_news(NOW)
    monkeypatch.setenv("GOOGLE_API_KEY", KEY)
    monkeypatch.setattr(translate, "_post", lambda req: (FX / "gemini.json").read_bytes())
    assert translate.run(work) == 0
    build.build(NOW)
    page = _news_page(sandbox)
    assert "Google ra mắt mô hình AI mới cho nhà phát triển" in page
    assert page.count("(chưa dịch)") == max(0, page.count("<h2>") - 2)  # fixture translates items 0 and 1


def test_epub_marks_untranslated_news(sandbox):
    build.build(NOW)
    page = _news_page(sandbox)
    assert page.count("<h2>") >= 1 and page.count("(chưa dịch)") == page.count("<h2>")


# ---- Broken translations: real lines from the 20/12, 25/12 and 26/12/2026 issues ----
BROKEN_LINES = [
    "Nhan vien FAA cho rang AI gay bo roi cho kiem soat vien khong luu",
    "Nam 20 ஆண்டுகள் phat trien cua AI va su gia tang cua phan ung trai chieu",
    "Lo hieu nang moi trong plugins sao luu Acronis cPanel bi khai thác",
    "Hoi ban le Scotland nhan manh mua sam dip Giang Sinh muon la rat quan trong",
    "Nexi xac nhận vu ro rỉ du lieu the thanh toan va ma CVV",
    "Adminer sua loi RCV nghiem trọng nhung ban Docker van chua duoc va",
    "Jensen Huang va mat toi cua huyen thoai sang lap Nvidia",
    "Thu thuat mang ung dung YouTube len nhieu dong xe o to hon",
]
GOOD_LINES = [
    "Rabbit R1 tái sinh với bản cập nhật phần mềm OS3",
    "Google Antigravity đặt lại hạn mức Gemini làm quà tặng bất ngờ",
    "Tòa án Hà Lan cấm kính thông minh Meta",
    "Tác nhân ARTEX mạo danh đại tá Không quân để đăng ký trên nền tảng",
    "Google ra Gemini cho Android",  # short, correct without any diacritic
    "OpenAI, Anthropic, Nvidia",  # names only
    "The Verge: What to expect from the da Vinci exhibit",  # English kept as is
    "Chip μ-LED 5 µm",
    "",
]


@pytest.mark.parametrize("line", BROKEN_LINES)
def test_is_broken_flags_real_bad_lines(line):
    assert translate.is_broken(line)


@pytest.mark.parametrize("line", GOOD_LINES)
def test_is_broken_accepts_good_lines(line):
    assert not translate.is_broken(line)


def test_is_broken_accepts_script_present_in_source():
    line = "Hãng 深度 ra mắt mô hình mới"
    assert translate.is_broken(line)
    assert not translate.is_broken(line, "深度 releases a new model")


def _reply(*entries):
    text = json.dumps([{"i": i, "t": t, "s": s} for i, t, s in entries], ensure_ascii=False)
    return json.dumps({"candidates": [{"content": {"parts": [{"text": text}]}}]}).encode()


GOOD = (0, "Rabbit R1 tái sinh với bản cập nhật phần mềm OS3", "Thiết bị AI Rabbit R1 nhận bản cập nhật lớn.")
BAD = (1, BROKEN_LINES[0], "Tóm tắt đủ dấu nhưng tiêu đề bị hỏng.")


def test_broken_entry_is_asked_again_alone():
    replies, sent = [_reply(GOOD, BAD), _reply((1, "Tiêu đề đã có dấu", "Tóm tắt đã có dấu."))], []

    def post(req):
        sent.append([x["i"] for x in json.loads(json.loads(req.data)["contents"][0]["parts"][0]["text"])])
        return replies.pop(0)

    out = translate.translate_items(RAW, KEY, post=post)
    assert sent == [[0, 1], [1]]
    assert [(e["i"], e["t"]) for e in out] == [(0, GOOD[1]), (1, "Tiêu đề đã có dấu")]


def test_retry_cannot_overwrite_an_already_translated_article():
    replies = [_reply(GOOD, BAD), _reply((0, "Tiêu đề của bài khác", "Tóm tắt."))]
    out = translate.translate_items(RAW, KEY, post=lambda req: replies.pop(0))
    assert [(e["i"], e["t"]) for e in out] == [(0, GOOD[1])]


def test_invalid_unicode_does_not_break_translation_file(tmp_path, monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", KEY)
    monkeypatch.setattr(translate, "_post", lambda req: _reply(GOOD, (1, "\ud800", "Broken")))
    assert translate.run(_work(tmp_path)) == 0
    vi = json.loads((tmp_path / "news_vi.json").read_bytes())
    assert [e["link"] for e in vi] == [RAW[0]["link"]]


def test_still_broken_entry_keeps_english_original(tmp_path, monkeypatch):
    calls = []

    def post(req):
        calls.append(1)
        return _reply(GOOD, BAD) if len(calls) == 1 else _reply(BAD)

    monkeypatch.setenv("GOOGLE_API_KEY", KEY)
    monkeypatch.setattr(translate, "_post", post)
    assert translate.run(_work(tmp_path)) == 0
    vi = json.loads((tmp_path / "news_vi.json").read_text(encoding="utf-8"))
    assert len(calls) == 1 + translate.QUALITY_RETRIES
    assert [e["link"] for e in vi] == [RAW[0]["link"]]


def test_failed_quality_retry_keeps_good_entries():
    calls = []

    def post(req):
        calls.append(1)
        if len(calls) > 1:
            raise translate.TranslateError("HTTP 429")
        return _reply(GOOD, BAD)

    assert [e["i"] for e in translate.translate_items(RAW, KEY, post=post)] == [0]
    assert len(calls) == 2
