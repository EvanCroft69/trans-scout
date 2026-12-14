from pathlib import Path

import pytest

from trans_scout.collectors.base import BotCheck
from trans_scout.collectors.ksl import check_blocked, parse_listing, parse_search

FIX = Path(__file__).parent / "fixtures" / "ksl"


def test_parse_search_cards():
    cards = parse_search((FIX / "search.html").read_text())
    assert len(cards) == 16
    c = cards[0]
    assert c.source_id == "10638182"
    assert c.title == "2012 Chevrolet Silverado 1500 LT"
    assert c.year == 2012 and c.mileage == 258891 and c.price == 5594
    assert c.location == "Pinedale, WY"
    assert c.seller_type == "dealer"          # price followed by "*"
    assert c.photos and c.photos[0].startswith("https://image.ksldigital.com/")


def test_parse_listing_detail():
    card = parse_search((FIX / "search.html").read_text())[0]
    full = parse_listing((FIX / "listing.html").read_text(), card)
    assert full.description.startswith("This truck runs and drives GREAT")
    assert full.engine == "5.3L 8-Cylinders"
    assert full.title_status == "clean"
    assert full.seller_type == "dealer"
    assert full.trim == "LT"
    assert len(full.photos) > 3


def test_bot_check_detected():
    with pytest.raises(BotCheck):
        check_blocked("<html>Press & Hold to confirm you are a human</html>")
    check_blocked("<html>normal</html>")
