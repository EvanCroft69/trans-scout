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


def test_searches_use_vehicle_category_filters():
    from trans_scout.collectors.facebook import DEAL_SEARCHES, plan_searches
    url = DEAL_SEARCHES[0].url()
    assert "/marketplace/saltlakecity/vehicles?" in url
    for part in ("minYear=1999", "maxYear=2006", "maxPrice=3500", "minPrice=400", "radius=644", "sortBy=price_ascend"):
        assert part in url
    shallow, deep = plan_searches(False), plan_searches(True)
    assert len(deep) > len(shallow) > len(DEAL_SEARCHES)
    assert all(s.sort == "creation_time_descend" for s in deep[len(DEAL_SEARCHES):])


def test_absurd_price_is_dropped():
    c = parse_card("/marketplace/item/5/", "$123,456,789,012\n2010 Chevrolet Silverado 1500\nProvo, UT")
    assert c is not None and c.price is None


def test_general_marketplace_searches_included():
    from trans_scout.collectors.facebook import general_search, plan_searches
    url = general_search("tahoe needs transmission").url()
    assert "/marketplace/saltlakecity/search?" in url and "minYear" not in url and "radius=644" in url
    assert any(not s.vehicles_only for s in plan_searches(False))
