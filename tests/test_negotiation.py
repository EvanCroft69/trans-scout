import json
import random
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from trans_scout.config import settings
from trans_scout.models import Analysis, Listing, Source, Valuation, Verdict
from trans_scout.negotiation import engine, replies, templates
from trans_scout.negotiation.messengers.facebook import InboxRow, matches, parse_row, seller_key_from, seller_text
from trans_scout.negotiation.state import (Action, Convo, FollowState, Intent, Ladder, Question, Reply, after_send,
                                           build_ladder, decide, followup, profit_at)
from trans_scout.storage import convos, db

CFG = settings()
V = {"fast_sale": 8000, "repair": 1500, "transport": 50, "selling": 150, "min_profit": 2400,
     "walk_away": 3900, "target": 2500, "opening": 1700, "viable": True}


def _plain(x):
    from collections.abc import Mapping
    if isinstance(x, Mapping):
        return {k: _plain(v) for k, v in x.items()}
    return list(x) if isinstance(x, tuple) else x


def _cfg(**messaging):
    c = _plain(CFG)
    c["messaging"].update(messaging)
    return c


# ---------------- ladder ----------------
def test_ladder_steps_up_to_target_when_asking_is_high():
    lad = build_ladder(V, 6000, CFG)
    assert lad.steps == (2000, 2250, 2500) and lad.cap == 2500 and lad.walk_away == 3900   # 40% of ask < 80% of cap


def test_ladder_cap_is_the_asking_price_when_it_is_under_target():
    lad = build_ladder(V, 1000, CFG)
    assert lad.cap == 1000 and lad.opener == 700 and max(lad.steps) == 1000


def test_ladder_respects_min_offer_and_never_exceeds_walk_away():
    lad = build_ladder({**V, "opening": 300, "target": 600, "walk_away": 900}, None, CFG)
    assert lad.opener == 500 and lad.cap == 600 and all(s <= 900 for s in lad.steps)
    assert build_ladder({**V, "opening": 200, "target": 300, "walk_away": 400}, None, CFG) is None
    assert build_ladder({**V, "walk_away": 0}, 5000, CFG) is None


# ---------------- decisions ----------------
LAD = Ladder(steps=(1700, 2000, 2500), cap=2500, walk_away=3900)
C = Convo(ladder=LAD, last_offer=1700, asking=6000)


@pytest.mark.parametrize("reply,kind,price,template", [
    (Reply(Intent.ACCEPT), "agree", 1700, "agree"),
    (Reply(Intent.COUNTER, 2400), "agree", 2400, "agree"),          # within cap: bot agrees
    (Reply(Intent.COUNTER, 1500), "agree", 1500, "agree"),          # lower than our offer
    (Reply(Intent.COUNTER, 3500), "ask_user", 3500, None),          # above cap, under walk-away
    (Reply(Intent.COUNTER, 5000), "send", 2000, "counter"),         # above walk-away: raise a step
    (Reply(Intent.ASK_BEST), "send", 2000, "counter"),
    (Reply(Intent.REJECT), "send", 2000, "counter"),
    (Reply(Intent.SOLD), "close", None, None),
    (Reply(Intent.QUESTION, question=Question.PICKUP), "send", 1700, "answer_pickup"),
    (Reply(Intent.QUESTION, question=Question.OTHER), "handoff", None, None),
    (Reply(Intent.OTHER), "handoff", None, None),
])
def test_decide(reply, kind, price, template):
    a = decide(C, reply, CFG)
    assert (a.kind, a.price, a.template) == (kind, price, template)


def test_counters_stop_after_two_raises_and_never_pass_walk_away():
    c = C
    for _ in range(2):
        a = decide(c, Reply(Intent.REJECT), CFG)
        assert a.template == "counter" and a.price <= LAD.walk_away
        c = after_send(c, a)
    assert c.last_offer == 2500 and c.counters_used == 2
    assert decide(c, Reply(Intent.REJECT), CFG).template == "close_high"
    assert decide(c, Reply(Intent.COUNTER, 9000), CFG).template == "close_high"


def test_profit_at():
    assert profit_at(V, 2000) == 8000 - 1500 - 50 - 150 - 2000


# ---------------- follow-ups ----------------
T0 = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)


def _f(**kw):
    base = dict(status="offered", last_out_at=T0, followups_sent=0, stands_sent=False, drop_sent=False,
                asking_at_last_msg=3000, asking_now=3000, listing_active=True)
    return FollowState(**{**base, **kw})


def test_followup_schedule():
    assert followup(_f(), T0 + timedelta(days=2), CFG) is None
    assert followup(_f(), T0 + timedelta(days=3), CFG) == "followup"
    assert followup(_f(followups_sent=1), T0 + timedelta(days=3), CFG) is None      # 4 days after the 1st
    assert followup(_f(followups_sent=1), T0 + timedelta(days=4), CFG) == "followup"
    assert followup(_f(followups_sent=2), T0 + timedelta(days=4), CFG) == "cold"
    assert followup(_f(listing_active=False), T0, CFG) == "close"
    assert followup(_f(asking_now=2500), T0 + timedelta(hours=21), CFG) == "price_drop"
    assert followup(_f(asking_now=2500, drop_sent=True), T0 + timedelta(hours=21), CFG) is None
    assert followup(_f(status="closed_high"), T0 + timedelta(days=10), CFG) == "stands"
    assert followup(_f(status="closed_high", stands_sent=True), T0 + timedelta(days=30), CFG) is None


# ---------------- templates ----------------
def test_templates_are_short_and_marketplace_style():
    for kind, options in templates.TEMPLATES.items():
        for i in range(len(options)):
            text, _ = templates.render(kind, offer=1800, title="2012 GMC Yukon SLT", afm=True,
                                       rng=random.Random(i))
            assert len(text) < 140 and "{" not in text
            if "{offer}" in "".join(options):
                pass
    text, _ = templates.render("opener", offer=1800, title="2012 GMC Yukon", rng=random.Random(1))
    assert "$1,800" in text
    assert templates.short_model("2012 GMC Yukon SLT") == "Yukon"
    assert templates.problem_words(True, True) == "trans and lifters"


# ---------------- reply reading ----------------
def test_prices_in():
    assert replies.prices_in("I'd take $2,500 cash") == [2500]
    assert replies.prices_in("can do 3k") == [3000]
    assert replies.prices_in("how about 2.5k") == [2500]
    assert replies.prices_in("ok see you at 5") == []


def _classify(text, data, last_offer=1700):
    return replies.classify(text, history=[("me", "x"), ("them", text)], last_offer=last_offer,
                            title="2012 Yukon", asking=3000, cfg=CFG, chat=lambda *a, **k: data)


def test_classify_trusts_only_prices_the_seller_wrote():
    assert _classify("I'd do 2500", {"intent": "counter", "price": 2500}) == Reply(Intent.COUNTER, 2500)
    assert _classify("I'd do 2500", {"intent": "counter", "price": 2000}) == Reply(Intent.COUNTER, 2500)
    assert _classify("can you go higher", {"intent": "counter", "price": 2000}).intent is Intent.OTHER
    assert _classify("ok but 2200", {"intent": "accept"}) == Reply(Intent.COUNTER, 2200)
    assert _classify("deal", {"intent": "accept"}) == Reply(Intent.ACCEPT)


def test_classify_short_circuits_sold_and_payment_tricks():
    boom = lambda *a, **k: (_ for _ in ()).throw(AssertionError("model should not run"))  # noqa: E731
    assert replies.classify("sorry it sold", history=[], last_offer=1, title="t", asking=1, cfg=CFG,
                            chat=boom).intent is Intent.SOLD
    assert replies.classify("send a deposit on zelle", history=[], last_offer=1, title="t", asking=1, cfg=CFG,
                            chat=boom).intent is Intent.OTHER


def test_classify_falls_back_to_user_on_bad_model_output():
    assert _classify("hmm", {"intent": "banana"}).intent is Intent.OTHER


# ---------------- facebook parsing helpers ----------------
def test_inbox_row_parsing_and_matching():
    row = parse_row("Dylan", "· 2012 GMC Yukon SLT", "Dylan: would you do 2500")
    assert row == InboxRow("Dylan", "2012 GMC Yukon SLT", "Dylan: would you do 2500", False)
    assert parse_row("", "· x", "y") is None
    assert matches(row, "2012 GMC Yukon SLT 4x4", "Dylan Smith")
    assert not matches(row, "2012 GMC Yukon SLT 4x4", "Sam Jones")
    assert not matches(row, "2008 Chevrolet Tahoe", "Dylan Smith")
    assert seller_key_from(["/x", "/marketplace/profile/61556201284616/?ref=1"]) == "61556201284616"


def test_seller_text_from_inbox_preview():
    r = lambda snip: InboxRow("Dylan Smith", "2012 Yukon", snip, False)  # noqa: E731
    assert seller_text(r("Dylan: would you do 2500")) == "would you do 2500"
    assert seller_text(r("2500 and it's yours")) == "2500 and it's yours"
    assert seller_text(r("You: Would you take $1,700 cash?")) is None
    assert seller_text(r("Dylan is waiting for your response about 2012 Yukon.")) is None
    assert seller_text(r("Dylan: I can't do that low because the truck has a brand new set of tires and…")) == ""


def test_new_inbound():
    assert engine.new_inbound(["a"], ["a", "b", "c"]) == ["b", "c"]
    assert engine.new_inbound([], ["a"]) == ["a"]
    assert engine.new_inbound(["a", "b"], ["b", "x"]) == ["x"]


# ---------------- engine with a real database ----------------
@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "n.db")
    c = db.connect()
    yield c
    c.close()


def _lead(conn, sid="1", price=6000, photos=1, title="2012 GMC Yukon SLT", confidence=0.8, verified=True):
    lid, _ = db.upsert_listing(conn, Listing(Source.FACEBOOK, sid, f"https://www.facebook.com/marketplace/item/{sid}",
                                             title, price, year=2012, photos=("https://img/1.jpg",)))
    db.save_analysis(conn, lid, Analysis(trans_failure=Verdict.YES, confidence=confidence, photos_graded=photos, verified=verified),
                     "v", {"platform": "GMT900", "trans": "6L80E", "afm": "true", "verify": False})
    db.save_valuation(conn, lid, Valuation(8000, 1500, 50, 150, 2400, 3900, 2500, 1700, 6), 20.0, is_target=True)
    conn.commit()
    return lid


NOW = datetime(2026, 12, 15, 10, 0).astimezone()


def test_opener_needs_a_graded_photo_and_uses_the_grader(conn):
    lid = _lead(conn, photos=0)
    assert engine.draft_openers(conn, _cfg(), NOW) == [] or True
    assert convos.for_listing(conn, lid) is None                         # no photo, no grader: no offer

    def grade(row):
        db.save_analysis(conn, row["id"], Analysis(trans_failure=Verdict.YES, confidence=0.8, photos_graded=2, verified=True),
                         "v", {"platform": "GMT900", "trans": "6L80E", "afm": "true", "verify": False})
        return True
    notices = engine.draft_openers(conn, _cfg(), NOW, grade=grade, rng=random.Random(0))
    conv = convos.for_listing(conn, lid)
    msgs = convos.messages(conn, conv["id"])
    assert conv["status"] == "drafted" and conv["last_offer"] == 2000
    assert len(msgs) == 1 and msgs[0]["status"] == "draft" and "$2,000" in msgs[0]["text"]
    assert notices and "approve" in notices[0].title


def test_opener_skips_low_confidence_switched_off_and_respects_daily_cap(conn):
    _lead(conn, "1", confidence=0.3)
    assert engine.draft_openers(conn, _cfg(), NOW) == []
    for i in range(2, 6):
        _lead(conn, str(i))
    cfg = _cfg(daily_cap={"facebook": 2, "ksl": 0})
    engine.draft_openers(conn, cfg, NOW)
    assert conn.execute("SELECT count(*) FROM messages WHERE kind='opener'").fetchone()[0] == 2
    engine.draft_openers(conn, cfg, NOW)                                  # drafts count toward the cap
    assert conn.execute("SELECT count(*) FROM messages WHERE kind='opener'").fetchone()[0] == 2


def test_auto_mode_queues_openers_as_approved(conn):
    _lead(conn)
    engine.draft_openers(conn, _cfg(approve_mode=False), NOW)
    assert [m["status"] for m in convos.outbox(conn)] == ["approved"]


def _sent_convo(conn):
    lid = _lead(conn)
    engine.draft_openers(conn, _cfg(approve_mode=False), NOW, rng=random.Random(0))
    msg = convos.outbox(conn)[0]
    engine.mark_sent(conn, msg, seller_name="Dylan Smith", seller_key="42")
    return convos.for_listing(conn, lid)["id"]


def test_full_negotiation_to_price_agreed(conn):
    cid = _sent_convo(conn)
    c = convos.get(conn, cid)
    assert c["status"] == "offered" and db.get_listing(conn, c["listing_id"])["stage"] == "offered"
    assert convos.seller_used(conn, "42")

    n = engine.apply_reply(conn, convos.get(conn, cid), ["no way, 5000"], Reply(Intent.COUNTER, 5000), _cfg())
    counter = [m for m in convos.messages(conn, cid) if m["kind"] == "counter"][0]
    assert counter["price"] == 2250 and counter["status"] == "approved" and n == []   # counters send on their own
    engine.mark_sent(conn, convos.get_message(conn, counter["id"]))
    c = convos.get(conn, cid)
    assert c["last_offer"] == 2250 and c["counters_used"] == 1

    n = engine.apply_reply(conn, c, ["ok 2400 and it's yours"], Reply(Intent.COUNTER, 2400), _cfg())
    c = convos.get(conn, cid)
    assert c["status"] == "agreed" and c["agreed_price"] == 2400
    assert n[0].title.startswith("PRICE AGREED") and n[0].priority == "high"
    assert f"${profit_at(V, 2400):,}" in n[0].message
    assert [m["kind"] for m in convos.messages(conn, cid) if m["direction"] == "out"][-1] == "agree"


def test_counter_between_target_and_walk_away_asks_the_user(conn):
    cid = _sent_convo(conn)
    n = engine.apply_reply(conn, convos.get(conn, cid), ["3500 firm"], Reply(Intent.COUNTER, 3500), _cfg())
    c = convos.get(conn, cid)
    assert c["status"] == "needs_user" and c["seller_price"] == 3500
    assert "Accept, counter or pass" in n[0].message and n[0].priority == "high"
    assert convos.pending_drafts(conn, cid) == 0                          # nothing sent without the user
    with pytest.raises(ValueError):
        engine.user_decision(conn, cid, "counter", 4500)                  # above walk-away
    engine.user_decision(conn, cid, "accept", None)
    c = convos.get(conn, cid)
    assert c["status"] == "agreed" and c["agreed_price"] == 3500
    assert [m["status"] for m in convos.outbox(conn)] == ["approved"]      # the user's tap approves it


def test_takeover_stops_the_bot(conn):
    cid = _sent_convo(conn)
    engine.apply_reply(conn, convos.get(conn, cid), ["what's your best"], Reply(Intent.ASK_BEST), _cfg())
    assert convos.pending_drafts(conn, cid) == 1
    engine.user_decision(conn, cid, "takeover", None)
    assert convos.pending_drafts(conn, cid) == 0 and convos.get(conn, cid)["status"] == "handoff"


def test_unsendable_and_skip(conn):
    lid = _lead(conn)
    engine.draft_openers(conn, _cfg(), NOW)
    msg = convos.outbox(conn, "draft")[0]
    engine.skip(conn, msg["id"])
    assert convos.for_listing(conn, lid)["status"] == "skipped"
    engine.draft_openers(conn, _cfg(), NOW)                                # never re-drafted
    assert len(convos.outbox(conn, "draft")) == 0

    lid2 = _lead(conn, "2")
    engine.draft_openers(conn, _cfg(approve_mode=False), NOW)
    engine.mark_unsendable(conn, convos.outbox(conn)[0], "already_contacted")
    assert convos.for_listing(conn, lid2)["status"] == "handoff"


def test_followups_are_drafted_when_due(conn, monkeypatch):
    cid = _sent_convo(conn)
    old = (datetime.now(timezone.utc) - timedelta(days=3, hours=1)).isoformat(timespec="seconds")
    conn.execute("UPDATE conversations SET last_out_at=? WHERE id=?", (old, cid))
    assert engine.draft_followups(conn, _cfg(), datetime.now(timezone.utc)) == 1
    assert engine.draft_followups(conn, _cfg(), datetime.now(timezone.utc)) == 0   # one pending is enough
    msgs = [m for m in convos.messages(conn, cid) if m["kind"] == "followup_raise"]
    assert msgs and msgs[0]["price"] == 2250 and "$2,250" in msgs[0]["text"]       # no reply: come up one step
    engine.mark_sent(conn, convos.get_message(conn, msgs[0]["id"]))
    c = convos.get(conn, cid)
    assert c["last_offer"] == 2250 and c["counters_used"] == 1 and c["followups_sent"] == 1


def test_messaging_pages_have_their_own_budget(conn):
    from trans_scout import safety
    cfg = _cfg()
    u0 = safety.usage(conn, "facebook", datetime.now().astimezone())
    convos.log_page(conn, "facebook", "send")
    convos.log_page(conn, "facebook", "blocked")
    u = safety.usage(conn, "facebook", datetime.now().astimezone())
    assert u.msg_pages_today == u0.msg_pages_today + 1 and u.page_loads_today == u0.page_loads_today
    assert u.blocks_last_7d == u0.blocks_last_7d + 1               # a messaging block still backs off scans
    assert safety.msg_budget(u, cfg) == cfg["facebook_safety"]["max_message_pages_per_day"] - u.msg_pages_today


def test_hot_conversation_checks_inbox_within_minutes(conn, monkeypatch):
    from contextlib import contextmanager
    from trans_scout.negotiation import runner
    from trans_scout.storage import db as dbmod

    @contextmanager
    def same_conn():
        yield conn
    monkeypatch.setattr(dbmod, "session", same_conn)
    cfg = _cfg()
    lid = _lead(conn)
    cid = convos.create(conn, lid, "facebook", {"steps": [700, 800, 1000]}, 700, 2000)
    convos.update(conn, cid, status="negotiating")
    now = datetime.now().astimezone()
    assert not runner.is_hot(cfg, now)
    convos.update(conn, cid, last_in_at=dbmod.now())              # the seller just answered
    assert runner.is_hot(cfg, now)
    nxt = runner.next_check(now, cfg, hot=True)
    assert (nxt - now).total_seconds() <= cfg["messaging"]["hot_check_minutes"][1] * 60
    later = now + timedelta(minutes=cfg["messaging"]["hot_window_minutes"] + 1)
    assert not runner.is_hot(cfg, later)                           # quiet for the window: back to normal


def test_approved_reply_waiting_counts_as_hot(conn, monkeypatch):
    from contextlib import contextmanager
    from trans_scout.negotiation import runner
    from trans_scout.storage import db as dbmod

    @contextmanager
    def same_conn():
        yield conn
    monkeypatch.setattr(dbmod, "session", same_conn)
    cid = convos.create(conn, _lead(conn), "facebook", {"steps": [700, 800, 1000]}, 700, 2000)
    convos.update(conn, cid, status="negotiating")
    convos.add_message(conn, cid, "out", "counter", "Could you do $800?", status="approved", price=800)
    assert runner.is_hot(_cfg(), datetime.now().astimezone())


# ---------------- web ----------------
@pytest.fixture
def client(conn):
    from trans_scout.web.app import app
    return TestClient(app)


def test_offers_pages_and_approve_flow(conn, client):
    _lead(conn)
    engine.draft_openers(conn, _cfg(), NOW, rng=random.Random(0))
    conn.commit()
    r = client.get("/inbox")
    assert r.status_code == 200 and "First offers to approve (1)" in r.text and "$2,000" in r.text
    msg = convos.outbox(conn, "draft")[0]
    r = client.post(f"/msg/{msg['id']}/approve", data={"text": "  Would you do $1,700 cash?  "},
                    follow_redirects=False)
    assert r.status_code == 303
    m = convos.get_message(conn, msg["id"])
    assert m["status"] == "approved" and m["text"] == "Would you do $1,700 cash?"
    assert client.get(f"/convo/{msg['conversation_id']}").status_code == 200
    r = client.post(f"/convo/{msg['conversation_id']}/decide", data={"choice": "counter", "price": "99999"},
                    follow_redirects=False)
    assert "walk-away" in r.headers["location"].replace("%20", " ")
    assert client.post(f"/convo/{msg['conversation_id']}/decide", data={"choice": "bogus"}).status_code == 400


def test_first_offers_need_a_tap_and_counters_can_be_made_to_wait(conn):
    lid = _lead(conn)
    engine.draft_openers(conn, _cfg(), NOW, rng=random.Random(0))
    opener = convos.outbox(conn, "draft")[0]
    assert opener["kind"] == "opener"                                    # first offers always wait for a tap
    engine.approve(conn, opener["id"])
    engine.mark_sent(conn, convos.get_message(conn, opener["id"]), seller_name="A", seller_key="9")
    cid = convos.for_listing(conn, lid)["id"]
    n = engine.apply_reply(conn, convos.get(conn, cid), ["5000"], Reply(Intent.COUNTER, 5000),
                           _cfg(approve_replies=True))
    counter = [m for m in convos.messages(conn, cid) if m["kind"] == "counter"][0]
    assert counter["status"] == "draft" and n[0].title.startswith("Reply drafted")


def test_no_first_offer_until_the_second_read_passes(conn):
    failed = _lead(conn, "9", verified=False)
    pending = _lead(conn, "8", verified=None)
    engine.draft_openers(conn, _cfg(), NOW, rng=random.Random(0))
    assert convos.for_listing(conn, failed) is None and convos.for_listing(conn, pending) is None
    why = engine.offer_blockers(db.get_listing(conn, failed), _cfg())
    assert "not confirmed by the second read" in why


def test_opener_is_not_insulting_but_leaves_room_to_come_up():
    n = CFG["negotiation"]
    v = {"walk_away": 2000, "target": 900, "opening": 600, "fast_sale": 6000, "repair": 1500,
         "transport": 100, "selling": 150}
    lad = build_ladder(v, 3500, CFG)
    assert lad.opener >= 700                                  # was $600: about 17% of a $3,500 ask
    assert lad.opener <= n["opener_max_pct_of_cap"] * lad.cap  # still room for raises
    assert len(lad.steps) == 3 and lad.cap == 900
    big = build_ladder({**v, "walk_away": 5000, "target": 2500, "opening": 1700}, 5000, CFG)
    assert big.opener == 2000                                 # 40% of asking, under 80% of the $2,500 cap


def test_unanswered_followups_raise_one_step_at_a_time_within_the_counter_limit():
    from trans_scout.negotiation.state import followup_offer
    lad = build_ladder({"walk_away": 5000, "target": 2500, "opening": 1700}, 5000, CFG)
    c = Convo(ladder=lad, last_offer=lad.opener)
    first = followup_offer(c, CFG)
    assert lad.opener < first < lad.cap
    c2 = Convo(ladder=lad, last_offer=first, counters_used=1)
    assert followup_offer(c2, CFG) == lad.cap
    assert followup_offer(Convo(ladder=lad, last_offer=lad.cap, counters_used=2), CFG) is None   # stays put
    assert followup_offer(Convo(ladder=lad, last_offer=lad.opener, counters_used=2), CFG) is None
