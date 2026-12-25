from trans_scout import hauler as h
from trans_scout.config import settings

CFG = settings()


def test_recognizes_haulers_and_skips_other_trailers():
    for t in ("2018 Big Tex 20ft car hauler", "Car trailer 18' 7k", "10k flatbed trailer",
              "PJ 20' tilt deck trailer", "Equipment trailer 22ft", "Deckover 24ft 14k"):
        assert h.is_hauler(t), t
    for t in ("Tow dolly", "Utility trailer 5x10", "Toy hauler camper", "Car hauler ramps only",
              "Enclosed cargo trailer", "Wanted: car hauler", "Car hauler for rent", "Boat trailer",
              "2 Place Tilt Trailer"):
        assert not h.is_hauler(t), t


def test_reads_length_and_rating():
    assert h.deck_ft("7x20 car hauler") == 20
    assert h.deck_ft("83\" x 18 with 2' dovetail") == 18
    assert h.deck_ft("22 ft deck") == 22
    assert h.deck_ft("great trailer") is None
    assert h.deck_ft("2021 5'5 x 12' flatbed trailer") == 12
    assert h.deck_ft("6x18 car hauler") == 18
    assert h.deck_ft("18x8 deck over trailer") == 18
    assert h.deck_ft("6x8 flatbed trailer") == 8
    assert h.deck_ft("2027 Workhorse 7'x18\" tandem") == 18
    assert h.gvwr("10k car hauler") == 10000
    assert h.gvwr("9,990 GVW") == 9990
    assert h.gvwr("two 5200 lb axles") == 10400
    assert h.gvwr("3500 lb axles") == 7000
    assert h.gvwr("tires are all good axles are 3500lb each") == 7000
    assert h.gvwr("2 6000 pound axles 12k total") == 12000
    assert h.width_in("6x18 car hauler") == 72
    assert h.width_in("7'x20' car hauler") == 84
    assert h.width_in("81\"x18' car hauler") == 81
    assert h.width_in("18x8 deck over") == 96
    assert h.gvwr("only 50k miles on tires") is None
    assert h.gvwr("20ft 10k car hauler with 8k winch") == 10000
    assert h.gvwr("car hauler, 9.5k lb winch") is None


def test_fit_for_a_suburban():
    assert h.fit("20ft 10k car hauler", CFG)[0] == "fits"
    assert h.fit("18' 7k car hauler", CFG)[0] == "small"
    assert h.fit("16ft 10k trailer", CFG)[0] == "small"
    assert h.fit("car hauler, ramps, brakes", CFG)[0] == "check"
    assert h.fit("6x18 car hauler 10k", CFG)[0] == "small"


def test_features_and_no_brakes():
    keys = [k for k, _, _ in h.features("electric brakes, slide in ramps, 8k winch")]
    assert keys == ["brakes", "ramps", "winch"]
    keys = [k for k, _, _ in h.features("no brakes, tilt")]
    assert "brakes" not in keys and "no_brakes" in keys and "tilt" in keys


def test_decide_and_junk():
    assert h.decide("20ft 10k car hauler", 3500, 50, CFG) == (True, "hauler")
    assert not h.decide("18ft 7k car hauler", 2000, 50, CFG)[0]
    assert not h.decide("car hauler", 300, 50, CFG)[0]
    assert not h.decide("car hauler", 9000, 50, CFG)[0]
    assert not h.decide("car hauler", 3000, 450, CFG)[0]
    assert h.is_junk("Car hauler for rent, $75 per day")
    assert not h.is_junk("20ft car hauler with brakes")
    assert h.priority("20ft 10k car hauler", 3500, CFG) > h.priority("car hauler", 3500, CFG)
    assert h.priority("car hauler", 3800, CFG) > h.priority("car hauler", 1000, CFG)
    assert not h.decide("2021 5'5 x 12' flatbed trailer", 1500, 50, CFG)[0]
