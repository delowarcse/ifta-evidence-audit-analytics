"""Normalization must standardize without inventing, and must refuse to guess."""

import datetime as dt

import pytest

from ifta import normalization as N


class TestNumbers:
    def test_plain_and_thousands(self):
        assert N.normalize_number("266.20").value == 266.20
        assert N.normalize_number("1,189.130").value == 1189.130

    def test_illegible_is_refused_not_guessed(self):
        # A partly read number is worse than a missing one because it looks usable.
        r = N.normalize_number("2022?.04")
        assert r.value is None
        assert "illegible_numeric" in r.flags

    def test_empty_and_garbage(self):
        assert N.normalize_number(None).value is None
        assert N.normalize_number("").value is None
        assert N.normalize_number("n/a").value is None


class TestDates:
    @pytest.mark.parametrize("raw,expected", [
        ("2022/08/10", dt.date(2022, 8, 10)),
        ("2023-06-21", dt.date(2023, 6, 21)),
        ("20220909", dt.date(2022, 9, 9)),
        ("SEP-30-2022", dt.date(2022, 9, 30)),
        ("Jan 7 2023", dt.date(2023, 1, 7)),
        ("2025-11-30 00:00:00", dt.date(2025, 11, 30)),
    ])
    def test_unambiguous_formats(self, raw, expected):
        r = N.normalize_date(raw)
        assert r.value == expected
        assert "ambiguous_date_format" not in r.flags

    def test_two_part_numeric_date_is_flagged_with_both_readings(self):
        r = N.normalize_date("03-06-2016")
        assert "ambiguous_date_format" in r.flags
        assert set(r.candidates) == {dt.date(2016, 3, 6), dt.date(2016, 6, 3)}

    def test_day_above_twelve_is_not_ambiguous(self):
        # 31 cannot be a month, so there is only one valid reading.
        r = N.normalize_date("31/1/22")
        assert r.value == dt.date(2022, 1, 31)
        assert "ambiguous_date_format" not in r.flags

    def test_impossible_date_is_rejected(self):
        assert N.normalize_date("2022-02-30").value is None

    def test_illegible_date_is_not_partially_parsed(self):
        r = N.normalize_date("2022?.04")
        assert r.value is None and "illegible_date" in r.flags


class TestTimes:
    @pytest.mark.parametrize("raw,expected", [
        ("07:46:18", "07:46:18"), ("03:31 PM", "15:31:00"),
        ("12:05 AM", "00:05:00"), ("1848", "18:48:00"),
    ])
    def test_formats(self, raw, expected):
        assert N.normalize_time(raw).value == expected

    def test_invalid_time_rejected(self):
        assert N.normalize_time("99:99").value is None


class TestGazetteer:
    def test_known_misspellings_resolve_and_are_flagged(self, reference):
        g = N.Gazetteer(reference)
        for raw, canonical in [("Lankey", "Langley, BC"),
                               ("Fort St. Jhon, BC", "Fort St. John, BC"),
                               ("Edmanton, AB", "Edmonton, AB"),
                               ("Consart, AB", "Consort, AB")]:
            r = g.resolve(raw)
            assert r.value == canonical
            assert "place_name_standardized" in r.flags, "a changed value must say so"

    def test_unknown_place_is_not_forced_to_a_match(self, reference):
        g = N.Gazetteer(reference)
        r = g.resolve("Nowhereville")
        assert r.value is None and "unresolved_place_name" in r.flags

    def test_compound_route_cell_is_detected(self, reference):
        g = N.Gazetteer(reference)
        out = g.parse_route_cell("nisku to grande prairie")
        assert out["is_compound"] is True
        assert out["place"] == "Nisku, AB"
        assert out["waypoints"] == ["Grande Prairie, AB"]

    def test_jurisdiction_lookup(self, reference):
        g = N.Gazetteer(reference)
        assert g.jurisdiction_of("Nisku, AB") == "AB"
        assert g.jurisdiction_of("Prince George, BC") == "BC"


class TestFuelType:
    @pytest.mark.parametrize("raw,cls", [
        ("DIESEL", "DIESEL"), ("DIESEL CLE", "DIESEL"), ("Regular(87)", "GASOLINE"),
        ("EREG", "GASOLINE"), ("Bronze", "GASOLINE"), ("PLUS", "GASOLINE"),
    ])
    def test_mapping(self, raw, cls, reference):
        assert N.normalize_fuel_type(raw, reference).value == cls

    def test_unmapped_product_is_flagged(self, reference):
        r = N.normalize_fuel_type("ROCKET FUEL", reference)
        assert r.value is None and "unmapped_fuel_type" in r.flags


def test_ontario_code_survives_yaml_parsing(reference):
    # YAML 1.1 turns a bare ON into boolean true. Guard against a silent regression.
    assert "ON" in reference["jurisdictions"]
    assert reference["jurisdictions"]["ON"]["hst_rate"] == 0.13


def test_haversine_is_symmetric_and_sane(reference):
    g = N.Gazetteer(reference)
    a, b = g.coords("Edmonton, AB"), g.coords("Kelowna, BC")
    d1, d2 = N.haversine_km(a, b), N.haversine_km(b, a)
    assert abs(d1 - d2) < 1e-9
    assert 500 < d1 < 700
