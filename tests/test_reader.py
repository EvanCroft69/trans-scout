from trans_scout.analysis.reader import analyze, fill, parse_reader
from trans_scout.config import settings
from trans_scout.models import Listing, Source, Verdict

CFG = settings()
L = Listing(Source.KSL, "1", "u", "2007 Chevrolet Suburban", 2500, year=2007, model="suburban",
            description="transmission is bad, will need to be replaced", photos=("http://img/1.jpg",))


def fake_chat(replies):
    calls = []

    def chat(prompt, *, model, cfg, system="", images=None):
        calls.append((model, bool(images), prompt))
        return replies[len(calls) - 1]
    return chat, calls


def test_fill_leaves_json_braces():
    assert fill('{"a": 1} {title}', title="X") == '{"a": 1} X'


def test_parse_reader_sanitizes_untrusted_output():
    f = parse_reader({"trans_failure": "YES", "afm_failure": "bogus", "confidence": 7,
                      "trans_speeds": 5, "title_status": "weird", "symptoms": ["x" * 500]})
    assert f["trans_failure"] == Verdict.YES
    assert f["afm_failure"] == Verdict.MAYBE
    assert f["confidence"] == 1.0
    assert f["trans_speeds"] is None
    assert f["title_status"] == "unknown"
    assert len(f["symptoms"][0]) == 120


def test_failed_listing_gets_vision_grade():
    chat, calls = fake_chat([
        {"trans_failure": "yes", "afm_failure": "no", "confidence": 0.9, "summary": "bad trans"},
        {"grade": "B", "major_damage": False, "trim_badges": "LTZ"},
    ])
    a, is_parts = analyze(L, CFG, chat=chat, fetch_photos=lambda urls: [b"img"])
    assert not is_parts
    assert a.trans_failure == Verdict.YES and a.grade == "B" and a.trim == "LTZ"
    assert calls[1][1] is True  # second call carried images
    assert "will need to be replaced" in calls[0][2]


def test_running_listing_skips_vision():
    chat, calls = fake_chat([{"trans_failure": "no", "afm_failure": "no"}])
    a, _ = analyze(L, CFG, chat=chat, fetch_photos=lambda urls: [b"img"])
    assert a.trans_failure == Verdict.NO and len(calls) == 1


def test_major_damage_from_photos_sets_other_damage():
    chat, _ = fake_chat([{"trans_failure": "yes"}, {"grade": "D", "major_damage": True}])
    a, _ = analyze(L, CFG, chat=chat, fetch_photos=lambda urls: [b"img"])
    assert a.other_damage and a.grade == "D"
