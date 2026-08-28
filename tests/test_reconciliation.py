"""Conflicting and ambiguous evidence must be resolved from evidence or left open."""

import datetime as dt

import pandas as pd
import pytest

from ifta.lineage import LineageRecorder
from ifta.reconciliation import (cross_source_support, detect_fuel_conflicts,
                                 match_fuel_to_trips, resolve_ambiguous_trip_dates)
from test_validation import _fuel_row, _trip_row


@pytest.fixture
def rec():
    return LineageRecorder("run-test")


class TestAmbiguousDates:
    def _trips(self):
        return pd.DataFrame([_trip_row(
            trip_record_id="t1", trip_date=dt.date(2016, 3, 6), trip_date_raw="03-06-2016",
            trip_date_flags=["ambiguous_date_format"],
            trip_date_candidates=[dt.date(2016, 3, 6), dt.date(2016, 6, 3)],
            origin="Edmonton, AB", destination="Kelowna, BC",
            origin_jurisdiction="AB", destination_jurisdiction="BC")])

    def test_resolved_when_exactly_one_candidate_is_corroborated(self, cfg, rec):
        trips = self._trips()
        fuel = pd.DataFrame([_fuel_row(transaction_date=dt.date(2016, 6, 3),
                                       jurisdiction="AB", city="Edmonton, AB")])
        conflicts = resolve_ambiguous_trip_dates(trips, fuel, cfg, rec)
        assert trips.loc[0, "trip_date"] == dt.date(2016, 6, 3)
        assert trips.loc[0, "date_resolution"] == "resolved_by_fuel_evidence"
        c = conflicts[0]
        assert c.selected_value == "2016-06-03"
        assert c.decision_method == "corroboration_by_independent_document"
        assert c.decision_reason, "a resolution must carry a written reason"

    def test_left_unresolved_when_nothing_corroborates(self, cfg, rec):
        trips = self._trips()
        fuel = pd.DataFrame([_fuel_row(transaction_date=dt.date(2019, 1, 1), jurisdiction="MB")])
        conflicts = resolve_ambiguous_trip_dates(trips, fuel, cfg, rec)
        assert conflicts[0].decision_method == "left_unresolved"
        assert conflicts[0].selected_value is None
        assert trips.loc[0, "date_resolution"] is None

    def test_left_unresolved_when_both_candidates_are_corroborated(self, cfg, rec):
        trips = self._trips()
        fuel = pd.DataFrame([
            _fuel_row(fuel_record_id="f1", transaction_date=dt.date(2016, 3, 6), jurisdiction="AB"),
            _fuel_row(fuel_record_id="f2", transaction_date=dt.date(2016, 6, 3), jurisdiction="AB"),
        ])
        conflicts = resolve_ambiguous_trip_dates(trips, fuel, cfg, rec)
        assert conflicts[0].decision_method == "left_unresolved"


class TestSourcePrecedence:
    def test_valid_tax_number_wins_and_both_values_are_kept(self, cfg, rec):
        good = _fuel_row(fuel_record_id="f1", source_document_id="FI-007",
                         vendor_name="Shell Canada", city="Langley, BC",
                         gst_number="137400032RT", phone="(604) 513-9420",
                         transaction_date=dt.date(2016, 5, 4),
                         litres=29.230, price_per_litre=1.129, total_cost=33.00)
        bad = _fuel_row(fuel_record_id="f2", source_document_id="FI-005",
                        vendor_name="SShell Canada", city="Lankey",
                        gst_number="62165364653", phone="(678) 899-8989",
                        transaction_date=dt.date(2020, 8, 23),
                        litres=29.230, price_per_litre=1.129, total_cost=33.00)
        fuel = pd.DataFrame([good, bad])
        flags = pd.DataFrame([
            {"record_id": "f1", "code": "near_duplicate_transaction"},
            {"record_id": "f2", "code": "near_duplicate_transaction"},
        ])
        conflicts = detect_fuel_conflicts(fuel, flags, cfg, rec)
        assert conflicts, "a disagreement between the pair must be recorded"
        by_field = {c.field_name: c for c in conflicts}
        c = by_field["city"]
        assert c.selected_source == "FI-007"
        assert c.value_a == "Langley, BC" and c.value_b == "Lankey"
        assert "nine-digit" in c.decision_reason
        assert c.decision_confidence == "high"

    def test_losing_value_is_never_erased_from_the_source_frame(self, cfg, rec):
        fuel = pd.DataFrame([
            _fuel_row(fuel_record_id="f1", source_document_id="A", city="Langley, BC",
                      gst_number="137400032RT", transaction_date=dt.date(2016, 5, 4)),
            _fuel_row(fuel_record_id="f2", source_document_id="B", city="Lankey",
                      gst_number="62165364653", transaction_date=dt.date(2020, 8, 23)),
        ])
        flags = pd.DataFrame([{"record_id": "f1", "code": "near_duplicate_transaction"},
                              {"record_id": "f2", "code": "near_duplicate_transaction"}])
        detect_fuel_conflicts(fuel, flags, cfg, rec)
        assert fuel.loc[fuel.fuel_record_id == "f2", "city"].iloc[0] == "Lankey"


class TestMatching:
    def test_match_within_window_and_jurisdiction(self, cfg):
        fuel = pd.DataFrame([_fuel_row(transaction_date=dt.date(2022, 3, 1), jurisdiction="AB")])
        trips = pd.DataFrame([_trip_row(trip_date=dt.date(2022, 3, 1))])
        out = match_fuel_to_trips(fuel, trips, cfg)
        assert out["match_status"].iloc[0] == "matched"
        assert out["day_offset"].iloc[0] == 0

    def test_no_match_outside_window(self, cfg):
        fuel = pd.DataFrame([_fuel_row(transaction_date=dt.date(2022, 3, 1), jurisdiction="AB")])
        trips = pd.DataFrame([_trip_row(trip_date=dt.date(2022, 9, 1))])
        assert match_fuel_to_trips(fuel, trips, cfg)["match_status"].iloc[0] == "no_matching_trip"

    def test_undated_fuel_is_reported_as_unmatchable_not_unmatched(self, cfg):
        fuel = pd.DataFrame([_fuel_row(transaction_date=None)])
        trips = pd.DataFrame([_trip_row()])
        assert match_fuel_to_trips(fuel, trips, cfg)["match_status"].iloc[0] == "unmatchable_no_date"

    def test_empty_trip_set_does_not_raise(self, cfg):
        fuel = pd.DataFrame([_fuel_row()])
        trips = pd.DataFrame(columns=list(_trip_row().keys()))
        out = match_fuel_to_trips(fuel, trips, cfg)
        assert len(out) == 1


class TestCrossSourceSupport:
    def test_contradicted_records_score_lowest(self, cfg):
        fuel = pd.DataFrame([_fuel_row(fuel_record_id="f1")])
        trips = pd.DataFrame([_trip_row()])
        matches = pd.DataFrame([{"fuel_record_id": "f1", "trip_record_id": "t1",
                                 "match_status": "matched", "day_offset": 0}])
        flags = pd.DataFrame([{"record_id": "f1", "code": "near_duplicate_transaction"}])
        out = cross_source_support(fuel, trips, matches, flags)
        assert out.loc[out.record_id == "f1", "cross_source_support"].iloc[0] <= 15
