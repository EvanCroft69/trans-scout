from pathlib import Path

import pytest

from trans_scout.collectors.base import BotCheck
from trans_scout.collectors.facebook import check_blocked, is_candidate, parse_card, parse_detail

FIX = Path(__file__).parent / "fixtures" / "facebook"


def cards():
    out = []
    for line in (FIX / "cards.txt").read_text().splitlines():
        href, text = line.split("\t")
        out.append(parse_card(href, text))
    return out


def test_parse_cards():
    yukon, sierra, sierra14, part = cards()
    assert yukon.source_id == "1600695254712775" and yukon.price == 1500 and yukon.year == 2008
    assert yukon.location == "Tooele, UT"
    assert sierra.mileage == 210000 and sierra.price == 4900
    assert part.year is None


def test_candidates_skip_parts():
    assert [is_candidate(c) for c in cards()] == [True, True, True, False]


def test_parse_detail():
    card = cards()[2]
    full = parse_detail((FIX / "detail_sierra.txt").read_text(), card, ("https://scontent/x.jpg",))
    assert full.mileage == 221490
    assert full.title_status == "clean"
    assert full.location == "Hyde Park, UT"
    assert full.description.startswith("Clean title! 2014 GMC Sierra")
    assert "Seller information" not in full.description
    assert full.seller_type == "dealer"


def test_checkpoint_detected():
    with pytest.raises(BotCheck):
        check_blocked("", "https://www.facebook.com/checkpoint/123")
    with pytest.raises(BotCheck):
        check_blocked("You're Temporarily Blocked", "https://www.facebook.com/marketplace/")


@pytest.mark.parametrize("title, ok", [
    ("2007 Chevrolet tahoe LS", True),
    ("2000–2006 Chevy Tahoe / GMC Yukon 3rd Row Cloth Seats – Black (Pair).", False),
    ("2013 Silverado transmission 6l80 4x4", False),
    ("2011 Chevy Silverado wheels and tires", False),
    ("2008 GMC Yukon Denali", True),
])
def test_parts_titles_filtered(title, ok):
    from trans_scout.models import Listing, Source
    assert is_candidate(Listing(Source.FACEBOOK, "1", "u", title, 500, year=int(title[:4]))) is ok


def test_detail_general_item_layout_and_title_kept():
    from trans_scout.models import Listing, Source
    card = Listing(Source.FACEBOOK, "21", "u", "2004 GMC Sierra 1500 4x4", 500, year=2004)
    full = parse_detail((FIX / "detail_nodesc.txt").read_text(), card, ())
    assert full.title == "2004 GMC Sierra 1500 4x4"
    assert full.description.startswith("[Posted in Marketplace's general category")
    assert "front fender" in full.description
    assert "Seller information" not in full.description


def test_detail_vehicle_keeps_card_title_and_strips_see_less():
    card = cards()[2]
    text = (FIX / "detail_sierra.txt").read_text().replace("2014 GMC sierra 1500 slt\n", "3 Unread Chats\n", 1)
    full = parse_detail(text, card, ())
    assert full.title == card.title
    assert not full.description.startswith("[Posted")


@pytest.mark.parametrize("title", ["2006 GMC Sierra OEM Bose stereo system", "2010 silverado front fenders",
                                   "2012 tahoe ECM computer"])
def test_more_parts_titles_rejected(title):
    from trans_scout.models import Listing, Source
    assert not is_candidate(Listing(Source.FACEBOOK, "1", "u", title, 500, year=int(title[:4])))


def test_absurd_price_is_dropped():
    c = parse_card("/marketplace/item/5/", "$123,456,789,012\n2010 Chevrolet Silverado 1500\nProvo, UT")
    assert c is not None and c.price is None


def test_search_plan_uses_make_pages_and_runs_in_full():
    from trans_scout.collectors.facebook import DEAL_SEARCHES, GENERAL_SEARCHES, MARKET_SEARCHES, plan_searches
    url = DEAL_SEARCHES[0].url()
    assert "/marketplace/category/chevrolet?" in url and "sortBy=price_ascend" in url and "radius=644" in url
    assert {s.target for s in DEAL_SEARCHES} == {"chevrolet", "gmc", "cadillac", "pontiac"}
    assert all(s.sort == "creation_time_descend" for s in MARKET_SEARCHES)
    assert "/search?query=" in GENERAL_SEARCHES[0].url()
    plan = plan_searches()
    from trans_scout.collectors.facebook import FAMILY_SEARCHES
    sweep = plan_searches(True)
    assert set(DEAL_SEARCHES) | set(FAMILY_SEARCHES) | set(GENERAL_SEARCHES) | set(MARKET_SEARCHES) <= set(sweep)
    assert FAMILY_SEARCHES and all(s.max_pages for s in FAMILY_SEARCHES)
    assert plan == plan_searches()          # full scan every time, no rotation


def test_padding_detected_when_other_makes_take_over():
    from trans_scout.collectors.facebook import padded
    chevy = ("chevrolet", "chevy")
    real = ["2010 Chevrolet tahoe"] * 30 + ["2009 Chevy 1500"] * 10
    assert not padded(real, chevy)
    mixed = ["2008 Ford f-150"] * 32 + ["2011 Chevrolet cruze"] * 8          # 20%: normal mixing, keep going
    assert not padded(real + mixed, chevy)
    tail = ["2008 Ford f-150"] * 37 + ["2011 Chevrolet cruze"] * 3           # under 10%: past the make's results
    assert padded(real + tail, chevy)
    assert not padded(["2008 Ford f-150"] * 10, chevy)                       # too few cards to judge
    assert not padded(["2008 Ford f-150"] * 60, ())                          # keyword searches never pad-stop


def test_facebook_short_titles_are_gm_trucks():
    from trans_scout.analysis.fitment import card_in_scope, normalize_model
    assert normalize_model("2007 Chevrolet 1500 extended cab") == "silverado 1500"
    assert normalize_model("2010 GMC 1500 crew cab") == "sierra 1500"
    assert card_in_scope("2012 Chevrolet 1500 regular cab", 2012)[0]


def test_cap_detection_and_follow_up_pages():
    from statistics import median
    from trans_scout.collectors.facebook import DEAL_SEARCHES, next_page, true_count
    band = DEAL_SEARCHES[1]                                   # chevrolet 2007-2014 <= $6,000
    chevy = ["2010 Chevrolet tahoe"] * 100
    other = ["2009 Ford f-150", "2011 Honda civic", "2008 Toyota tacoma", "2012 Dodge ram"] * 5
    prices = list(range(200, 1700, 15))                       # 100 true results up to $1,685 ...
    assert true_count(chevy + other, prices + [200] * 20, band.make_words, 200) == 100   # ... then filler at the floor
    nxt = next_page(band, chevy + other, prices + [200] * 20)
    assert nxt.min_price == int(median(prices[-10:])) and nxt.max_price == band.max_price
    # a pinned card at the top doesn't end the results
    pinned = [9000] + list(range(200, 1690, 15))
    assert true_count(["2018 Chevrolet silverado"] + chevy, pinned, band.make_words, 200) == 101
    assert next_page(band, chevy[:40] + other, list(range(200, 600, 10)) + [200] * 20) is None   # band covered
    assert next_page(band, chevy, list(range(5010, 6010, 10))) is None                          # reached the top


def test_make_pages_mix_in_other_makes_without_ending():
    """Live page (2026-12-14): Facebook's Chevrolet page from $1,500 is ~50-75% Chevrolets the whole way and
    loads 84 cards up to ~$2,200. The old check stopped at 55 and never asked for the $2,200+ page."""
    import json, re
    from pathlib import Path
    from trans_scout.collectors.facebook import DEAL_SEARCHES, next_page, true_count
    from dataclasses import replace
    seq = json.loads((Path(__file__).parent / "fixtures/facebook/seq_chevy_2007_1500up.json").read_text())
    prices = [int(m.group(1).replace(",", "")) if (m := re.search(r"\$([\d,]+)", t)) else None for t in seq]
    titles = [t.split(" | ")[1] if " | " in t else t for t in seq]
    band = replace(DEAL_SEARCHES[1], min_price=1500)
    assert true_count(titles, prices, band.make_words, 1500) == len(seq)          # no false end
    nxt = next_page(band, titles, prices)
    assert nxt is not None and 2000 <= nxt.min_price <= 2300                      # carries on from ~$2,100


def test_daily_sweep_then_fresh_scans():
    from trans_scout.collectors.facebook import (DEAL_SEARCHES, FAMILY_SEARCHES, FRESH_SEARCHES, GENERAL_SEARCHES,
                                                 plan_searches)
    sweep, fresh = plan_searches(True), plan_searches(False)
    assert set(DEAL_SEARCHES) <= set(sweep) and set(FAMILY_SEARCHES) <= set(sweep)
    assert all(s.sort == "creation_time_descend" and s.kind == "deal" for s in FRESH_SEARCHES)
    assert len(FRESH_SEARCHES) == len(DEAL_SEARCHES) + len(FAMILY_SEARCHES)
    assert set(FRESH_SEARCHES) <= set(fresh) and set(GENERAL_SEARCHES) <= set(fresh)
    assert not set(DEAL_SEARCHES) & set(fresh)                # cheapest-first sweep once a day
def test_family_vehicles_are_candidates_and_parts_are_not():
    from trans_scout.collectors.facebook import is_candidate
    from trans_scout.models import Listing, Source
    card = lambda t, y: Listing(Source.FACEBOOK, "1", "u", t, 1500, year=y)  # noqa: E731
    assert is_candidate(card("2012 Ford F-150 XLT", 2012))
    assert is_candidate(card("2008 Subaru Outback", 2008))
    assert not is_candidate(card("2012 Ford F-150 tailgate", 2012))
    assert not is_candidate(card("2016 Honda Civic", 2016))


def test_family_market_sample_runs_once_a_day():
    from trans_scout.collectors.facebook import FAMILY_MARKET_SEARCHES, plan_searches
    assert FAMILY_MARKET_SEARCHES and all(s.kind == "market" and s.max_price == 40000 for s in FAMILY_MARKET_SEARCHES)
    assert set(FAMILY_MARKET_SEARCHES) <= set(plan_searches(True))
    assert not set(FAMILY_MARKET_SEARCHES) & set(plan_searches(False))


# ---- browser tab crashes are not Facebook throttling ----
import asyncio as _asyncio
from trans_scout.models import Listing, Source
from trans_scout.collectors import facebook as _fb


class _Ctx:
    def __init__(self):
        self.opened = 0

    async def new_page(self):
        self.opened += 1
        return _Page(self)


class _Page:
    def __init__(self, ctx, crashed=False):
        self.context, self.crashed, self.closed = ctx, crashed, False

    async def close(self):
        self.closed = True


def _run_search(monkeypatch, crash_at, empty_after=None):
    """Fake _search: the page crashes on the given call numbers; a crashed page fails every later call."""
    calls = {"n": 0}

    async def fake_search(self, page, search):
        calls["n"] += 1
        if page.crashed or calls["n"] in crash_at:
            page.crashed = True
            raise RuntimeError("Page.goto: Target crashed")
        if empty_after is not None and calls["n"] > empty_after:
            return []
        return [Listing(Source.FACEBOOK, str(calls["n"]), "u", "2010 GMC Yukon SLT", 3000, year=2010)]

    async def no_pause(*a):
        return None

    monkeypatch.setattr(_fb.FacebookCollector, "_search", fake_search)
    monkeypatch.setattr(_fb, "pause", no_pause)
    monkeypatch.setattr(_fb, "next_page", lambda *a: None)
    ctx = _Ctx()
    first = _Page(ctx)
    col = _fb.FacebookCollector(empty_streak=3)
    errors = []
    cards = _asyncio.run(col.search(first, lambda s, f, t, e: errors.append(e)))
    return col, first, ctx, cards, errors, calls


def test_crashed_tab_is_replaced_and_the_search_retried(monkeypatch):
    col, first, ctx, cards, errors, calls = _run_search(monkeypatch, crash_at={3})
    assert first.closed and ctx.opened == 1 and col.page is not first
    plan = _fb.plan_searches(False)
    assert calls["n"] == len(plan) + 1                    # every search ran, the crashed one twice
    assert sum(e is not None for e in errors) == 1


def test_crashes_never_look_like_throttling(monkeypatch):
    """Three crashes in a row used to raise 'quiet throttling' and back the bot off for hours."""
    col, first, ctx, cards, errors, calls = _run_search(monkeypatch, crash_at={2, 3, 4, 5, 6, 7})
    assert ctx.opened >= 3                                # no BotCheck raised


def test_real_empty_results_still_stop_the_scan(monkeypatch):
    with pytest.raises(BotCheck):
        _run_search(monkeypatch, crash_at=set(), empty_after=2)


def _paging_run(monkeypatch, resume=None, sweep=True, max_pages=3):
    """Every cheapest-first deal page comes back full, so each band keeps paging until its page cap."""
    seen = []

    async def fake_search(self, page, search):
        seen.append(search)
        return [Listing(Source.FACEBOOK, str(len(seen)), "u", "2010 GMC Yukon SLT", 3000, year=2010)]

    async def no_pause(*a):
        return None

    def always_more(search, titles, prices):
        if search.kind != "deal" or search.sort != "price_ascend":
            return None
        return _fb.replace(search, min_price=search.min_price + 100)

    monkeypatch.setattr(_fb.FacebookCollector, "_search", fake_search)
    monkeypatch.setattr(_fb, "pause", no_pause)
    monkeypatch.setattr(_fb, "next_page", always_more)
    monkeypatch.setattr(_fb, "MAX_PAGES_PER_BAND", max_pages)
    monkeypatch.setattr(_fb, "FAMILY_SEARCHES", ())
    monkeypatch.setattr(_fb, "FRESH_SEARCHES", ())
    col = _fb.FacebookCollector(empty_streak=3)
    _asyncio.run(col.search(_Page(_Ctx()), None, sweep=sweep, resume=resume))
    return col, seen


def test_bands_cut_off_by_the_page_cap_are_remembered(monkeypatch):
    col, seen = _paging_run(monkeypatch)
    deal_bands = {(s.target, s.min_year) for s in _fb.DEAL_SEARCHES}
    assert {(s.target, s.min_year) for s in col.cut_offs} == deal_bands
    first = next(s for s in col.cut_offs if (s.target, s.min_year) == (_fb.DEAL_SEARCHES[0].target,
                                                                       _fb.DEAL_SEARCHES[0].min_year))
    assert first.min_price == _fb.DEAL_SEARCHES[0].min_price + 300     # three pages in, it picks up from there


def test_a_later_scan_finishes_the_cut_off_bands_first(monkeypatch):
    left = _fb.replace(_fb.DEAL_SEARCHES[0], min_price=4901)
    col, seen = _paging_run(monkeypatch, resume=[left], sweep=False, max_pages=2)
    assert seen[0] == left and seen[1].min_price == 5001                # continues cheapest-first from $4,901
    assert [s for s in col.cut_offs if s.target == left.target and s.min_price == 5101]


def test_no_cut_offs_when_every_band_reaches_its_top_price(monkeypatch):
    monkeypatch.setattr(_fb, "MAX_PAGES_PER_BAND", 20)
    col, first, ctx, cards, errors, calls = _run_search(monkeypatch, crash_at=set())
    assert col.cut_offs == []
