from pathlib import Path

import pytest

from trans_scout.collectors.base import BotCheck
from trans_scout.collectors.facebook import check_blocked, is_candidate, parse_card, parse_detail, search_url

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


def test_search_url_is_newest_first_400mi():
    u = search_url("needs transmission")
    assert "radius=644" in u and "sortBy=creation_time_descend" in u and "needs%20transmission" in u


def test_checkpoint_detected():
    with pytest.raises(BotCheck):
        check_blocked("", "https://www.facebook.com/checkpoint/123")
    with pytest.raises(BotCheck):
        check_blocked("You're Temporarily Blocked", "https://www.facebook.com/marketplace/")


def _card(sid, title, price):
    from trans_scout.models import Listing, Source
    return Listing(Source.FACEBOOK, sid, f"u{sid}", title, price, year=int(title[:4]))


def test_cheapest_for_model_opened_first_and_out_of_scope_skipped():
    from trans_scout.collectors.facebook import pick_for_detail
    base = {"GMT800": 4000, "GMT900": 6000, "K2XX": 11000}
    cards = [
        _card("a", "2012 Chevrolet Silverado 1500", 5000),   # 0.83
        _card("b", "2008 Chevrolet Tahoe", 1500),            # 0.25
        _card("c", "2017 Chevrolet Silverado 1500", 4000),   # 0.36 (K2XX)
        _card("d", "2011 Chevrolet Silverado 1500", 9000),   # 1.5 -> skipped, likely running
        _card("e", "2005 Chevrolet Tahoe", 1200),            # 0.30
    ]
    picked, rest = pick_for_detail(cards, lambda sid: None, base, budget=3)
    assert [c.source_id for c in picked] == ["b", "e", "c"]
    assert {c.source_id for c in rest} == {"a", "d"}


def test_unchanged_known_cards_not_reopened():
    from trans_scout.collectors.facebook import pick_for_detail
    cards = [_card("b", "2008 Chevrolet Tahoe", 1500)]
    picked, rest = pick_for_detail(cards, lambda sid: 1500, {"GMT900": 6000}, budget=3)
    assert picked == [] and len(rest) == 1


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
    assert full.description.startswith("[Posted as a general item, not as a vehicle]")
    assert "front fender" in full.description
    assert "Seller information" not in full.description


def test_detail_vehicle_keeps_card_title_and_strips_see_less():
    card = cards()[2]
    text = (FIX / "detail_sierra.txt").read_text().replace("2014 GMC sierra 1500 slt\n", "3 Unread Chats\n", 1)
    full = parse_detail(text, card, ())
    assert full.title == card.title
    assert not full.description.startswith("[Posted")
