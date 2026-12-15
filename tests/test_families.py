from trans_scout import families as fm


def test_matches_by_model_year_and_engine():
    assert fm.match("2014 Ram 1500 Big Horn", 2014).key == "ram-hemi"
    assert fm.match("2015 Ram 1500 EcoDiesel", 2015) is None          # wrong engine
    assert fm.match("2016 Ram 2500 Cummins", 2016) is None
    assert fm.match("2012 Ford F-150 XLT SuperCrew", 2012).key == "f150"
    assert fm.match("2018 Ford F-150", 2018) is None                   # outside the years
    assert fm.match("2012 Volkswagen GTI", 2012).key == "vw-20t"
    assert fm.match("2012 Volkswagen Jetta 2.5 SE", 2012) is None       # 2.5 five-cylinder, not the 2.0T
    assert fm.match("2008 Subaru Outback", 2008).key == "subaru-25"
    assert fm.match("2008 Subaru Impreza WRX", 2008) is None
    assert fm.match("2010 Chevrolet Traverse LT", 2010).key == "gm-lambda"
    assert fm.match("2013 Dodge Grand Caravan SXT", 2013).key == "minivan"
    assert fm.match("2010 Honda Accord LX", 2010) is None              # 4-cylinder: no V6 in the title
    assert fm.match("2010 Honda Accord EX-L V6", 2010).key == "honda-v6"
    assert fm.match("2012 Chevrolet Silverado 1500", 2012) is None      # GM trucks stay in the GM section
    assert fm.match("2012 Ford F-150", None) is None


def test_reference_value_uses_the_most_specific_model_table():
    vw = fm.load().get("vw-20t")
    assert fm.reference_value(vw, "2012 Volkswagen GTI", 2012) == 6500
    assert fm.reference_value(vw, "2012 Volkswagen Passat", 2012) == 5000
    assert fm.reference_value(vw, "2012 Volkswagen Passat", 2020) is None


def test_repair_parts_adds_the_named_failures_once():
    f150 = fm.load().get("f150")
    assert fm.repair_parts(f150, ["trans"]) == 900
    assert fm.repair_parts(f150, ["trans", "ecoboost_chain", "trans", "bogus"]) == 1900
    assert f150.cheapest_parts == 800


def test_every_family_is_complete():
    fams = fm.load()
    assert len(fams.families) >= 10 and fams.searches and fams.keywords
    for f in fams.families:
        assert f.failures and f.values.get("default"), f.key
        assert all(f.years[0] <= lo <= hi <= f.years[1] for bands in f.values.values() for lo, hi, _ in bands), f.key


def test_messages_name_the_family_vehicle_and_problem():
    from trans_scout.negotiation import templates
    assert templates.short_model("2012 Ford F-150 XLT") == "F-150"
    assert templates.short_model("2012 Volkswagen GTI") == "GTI"
    assert templates.family_problem(["head_gasket"]) == "head gaskets"
    assert templates.family_problem(["trans", "lifters"]) == "transmission and lifters"
    text, _ = templates.render("answer_purpose", offer=900, title="2008 Subaru Outback", problem="head gaskets")
    assert "head gaskets" in text and "900" in text
