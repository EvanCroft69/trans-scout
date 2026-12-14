import pytest

from trans_scout.analysis.fitment import FitmentTable, extract_liters, normalize_model


@pytest.fixture(scope="module")
def table():
    return FitmentTable.load()


@pytest.mark.parametrize(
    "text, model",
    [("2011 Chevrolet Silverado 1500 LT", "silverado 1500"),
     ("2008 GMC Yukon XL Denali", "yukon xl denali"),
     ("2013 chevy tahoe ltz", "tahoe"),
     ("2012 GMC Sierra 1500 SLE crew cab", "sierra 1500"),
     ("2010 Cadillac Escalade ESV", "escalade esv"),
     ("2014 Chevrolet Silverado 2500HD", "silverado 2500hd"),
     ("2005 Honda Accord", None)],
)
def test_normalize_model(text, model):
    assert normalize_model(text) == model


@pytest.mark.parametrize(
    "text, liters",
    [("5.3L 8-Cyl", 5.3), ("has the 5.3 v8", 5.3), ("6.2L V8", 6.2), ("4.8 liter", 4.8),
     ("Vortec 5300", 5.3), ("no engine info", None)],
)
def test_extract_liters(text, liters):
    assert extract_liters(text) == liters


def test_gmt900_2012_silverado_53_is_6l80_with_afm(table):
    f = table.lookup("silverado 1500", 2012, 5.3)
    assert f.platform == "GMT900" and f.trans == "6L80E" and f.afm == "true"


def test_2007_tahoe_53_is_4_speed(table):
    f = table.lookup("tahoe", 2007, 5.3)
    assert f.trans == "4L65E" and f.afm == "true"


def test_gmt800_2003_silverado(table):
    f = table.lookup("silverado 1500", 2003, 5.3)
    assert f.platform == "GMT800" and f.trans == "4L60E" and f.afm == "false"


def test_2016_silverado_62_is_8l90_not_targeted(table):
    assert table.lookup("silverado 1500", 2016, 6.2).trans == "none"


def test_unknown_engine_picks_first_matching_year_rule(table):
    f = table.lookup("tahoe", 2012, None)
    assert f is not None and f.trans == "6L80E"


def test_hd_6l90(table):
    assert table.lookup("silverado 2500hd", 2015, 6.0).trans == "6L90E"


def test_not_in_table(table):
    assert table.lookup("silverado 1500", 1995, 5.7) is None
    assert table.lookup("accord", 2010, 2.4) is None
