"""Quality rules must fire on bad data, stay silent on good data, and never repair."""

import pandas as pd
import pytest

from ifta.validation import (CRITICAL, FlagCollector, validate_fuel, validate_trips)


def _fuel_row(**over):
    base = dict(
        fuel_record_id="f1", source_document_id="D1", document_class="fuel_receipt_retail",
        capture_medium="photograph", page_notes="", vendor_name="Test Fuel", city="Nisku, AB",
        jurisdiction="AB", transaction_date=pd.Timestamp("2022-03-01").date(),
        fuel_type="DIESEL", fuel_grade=None, litres=400.0, price_per_litre=1.50, total_cost=600.0,
        tax_gst=None, tax_pst=None, tax_federal=None, tax_provincial=None, tax_fuel_charge=None,
        price_unit_label=None, receipt_marking=None, phone=None, gst_number="123456789",
        vehicle_id="UNIT-1", invoice_number_raw="INV1", transaction_time="10:00:00",
        payment_method="CARD", fuel_amount_dollars=None, other_charges=None,
        ocr_confidence_min=97.0, status_litres="extracted", status_price_per_litre="extracted",
        status_total_cost="extracted", status_vehicle_id="extracted", status_city="extracted",
        doc_declared_diesel_litres=None, doc_declared_diesel_carbon=None, doc_declared_total=None,
    )
    base.update(over)
    return base


def _trip_row(**over):
    base = dict(
        trip_record_id="t1", source_document_id="D1", source_system="distance_log_2_scanned",
        source_page=1, document_class="distance_log_scanned", page_notes="",
        trip_date=pd.Timestamp("2022-03-01").date(), trip_date_raw="01/3/22",
        trip_date_flags=[], trip_date_candidates=[], date_resolution=None,
        origin="Nisku, AB", destination="Prince George, BC",
        origin_raw="Nisku, AB", destination_raw="Prince George, BC",
        origin_jurisdiction="AB", destination_jurisdiction="BC",
        origin_waypoints=[], destination_waypoints=[],
        origin_is_compound=False, destination_is_compound=False,
        start_odometer=100000.0, end_odometer=100800.0, distance_km=800.0,
        km_AB=450.0, km_BC=350.0, km_SK=None, km_MB=None, km_ON=None, km_QC=None, km_YT=None,
        fuel_AB=None, fuel_BC=None, fuel_SK=None, fuel_MB=None, fuel_ON=None, fuel_QC=None,
        has_jurisdiction_detail=True, vehicle_id="UNIT-1", status_vehicle_id="extracted",
        ocr_confidence_min=95.0, cell_confidences={},
    )
    base.update(over)
    return base


def codes(fc):
    return set(fc.frame()["code"]) if not fc.frame().empty else set()


class TestFuelRules:
    def test_clean_record_raises_no_critical_flags(self, cfg):
        fc = FlagCollector()
        validate_fuel(pd.DataFrame([_fuel_row()]), cfg, fc)
        crit = [f for f in fc.flags if f.severity == CRITICAL]
        assert crit == [], f"clean record should not be flagged critical: {[c.code for c in crit]}"

    def test_arithmetic_mismatch_detected(self, cfg):
        fc = FlagCollector()
        validate_fuel(pd.DataFrame([_fuel_row(total_cost=999.0)]), cfg, fc)
        assert "arithmetic_mismatch_total" in codes(fc)

    def test_tax_inclusive_total_is_not_a_false_positive(self, cfg):
        # An account statement prices net of GST and adds tax on its own line.
        fc = FlagCollector()
        validate_fuel(pd.DataFrame([_fuel_row(
            litres=564.030, price_per_litre=1.6170, total_cost=957.64, tax_gst=45.60)]), cfg, fc)
        assert "arithmetic_mismatch_total" not in codes(fc)

    def test_volume_beyond_any_tank_is_flagged(self, cfg):
        fc = FlagCollector()
        validate_fuel(pd.DataFrame([_fuel_row(litres=5000.0, total_cost=7500.0)]), cfg, fc)
        assert "implausible_fuel_volume" in codes(fc)

    def test_missing_litres_blocks_a_credit(self, cfg):
        fc = FlagCollector()
        validate_fuel(pd.DataFrame([_fuel_row(
            litres=None, price_per_litre=None, status_litres="not_present_on_document")]), cfg, fc)
        assert "missing_litres_quantity" in codes(fc)

    def test_duplicate_marking_and_preauth(self, cfg):
        fc = FlagCollector()
        validate_fuel(pd.DataFrame([_fuel_row(receipt_marking="DUPLICATE")]), cfg, fc)
        assert "duplicate_receipt_marking" in codes(fc)
        fc2 = FlagCollector()
        validate_fuel(pd.DataFrame([_fuel_row(receipt_marking="PREAUTH RECEIPT ONLY")]), cfg, fc2)
        assert "preauth_only_evidence" in codes(fc2)

    def test_gallon_label_on_litre_volume(self, cfg):
        fc = FlagCollector()
        validate_fuel(pd.DataFrame([_fuel_row(price_unit_label="PRICE/G")]), cfg, fc)
        assert "unit_label_inconsistent" in codes(fc)

    def test_near_duplicate_transactions_on_different_dates(self, cfg):
        a = _fuel_row(fuel_record_id="f1", source_document_id="D1",
                      transaction_date=pd.Timestamp("2016-05-04").date())
        b = _fuel_row(fuel_record_id="f2", source_document_id="D2",
                      transaction_date=pd.Timestamp("2020-08-23").date())
        fc = FlagCollector()
        validate_fuel(pd.DataFrame([a, b]), cfg, fc)
        assert "near_duplicate_transaction" in codes(fc)

    def test_malformed_vendor_tax_number_flagged(self, cfg):
        a = _fuel_row(fuel_record_id="f1", vendor_name="Shell Canada", gst_number="137400032RT",
                      transaction_date=pd.Timestamp("2016-05-04").date())
        b = _fuel_row(fuel_record_id="f2", vendor_name="SShell Canada", gst_number="62165364653",
                      transaction_date=pd.Timestamp("2020-08-23").date())
        fc = FlagCollector()
        validate_fuel(pd.DataFrame([a, b]), cfg, fc)
        bad = [f for f in fc.flags if f.code == "vendor_identifier_conflict"]
        assert len(bad) == 1 and bad[0].record_id == "f2", "only the malformed number should be flagged"

    def test_division_by_zero_does_not_raise(self, cfg):
        fc = FlagCollector()
        validate_fuel(pd.DataFrame([_fuel_row(litres=0.0, total_cost=0.0, price_per_litre=0.0)]), cfg, fc)
        assert isinstance(fc.frame(), pd.DataFrame)


class TestTripRules:
    def test_clean_trip_raises_no_critical_flags(self, cfg):
        fc = FlagCollector()
        validate_trips(pd.DataFrame([_trip_row()]), cfg, fc)
        crit = [f for f in fc.flags if f.severity == CRITICAL]
        assert crit == [], f"clean trip should not be flagged critical: {[c.code for c in crit]}"

    def test_odometer_span_disagrees_with_reported_distance(self, cfg):
        fc = FlagCollector()
        validate_trips(pd.DataFrame([_trip_row(
            start_odometer=106212.0, end_odometer=106837.0, distance_km=1625.0,
            km_AB=None, km_BC=None, has_jurisdiction_detail=False,
            origin="Thunder Bay, ON", destination="Kingston, ON",
            origin_jurisdiction="ON", destination_jurisdiction="ON")]), cfg, fc)
        assert "odometer_distance_mismatch" in codes(fc)

    def test_end_odometer_below_start(self, cfg):
        fc = FlagCollector()
        validate_trips(pd.DataFrame([_trip_row(start_odometer=200.0, end_odometer=100.0)]), cfg, fc)
        assert "end_odometer_below_start" in codes(fc)

    def test_negative_distance(self, cfg):
        fc = FlagCollector()
        validate_trips(pd.DataFrame([_trip_row(
            start_odometer=None, end_odometer=None, distance_km=-5.0)]), cfg, fc)
        assert "non_positive_distance" in codes(fc)

    def test_jurisdiction_sum_mismatch_with_a_blank_cell(self, cfg):
        # The blank AB cell must not silently turn the comparison into NaN.
        fc = FlagCollector()
        validate_trips(pd.DataFrame([_trip_row(
            start_odometer=787270.0, end_odometer=787800.0, distance_km=530.0,
            km_AB=None, km_BC=80.0, origin="Valemount, BC", destination="Nisku, AB",
            origin_jurisdiction="BC", destination_jurisdiction="AB")]), cfg, fc)
        assert "jurisdiction_sum_mismatch" in codes(fc)

    def test_distance_claimed_in_a_province_never_entered(self, cfg):
        fc = FlagCollector()
        validate_trips(pd.DataFrame([_trip_row(
            origin="Grande Prairie, AB", destination="Nisku, AB",
            origin_jurisdiction="AB", destination_jurisdiction="AB",
            start_odometer=720050.0, end_odometer=720580.0, distance_km=530.0,
            km_AB=400.0, km_BC=130.0)]), cfg, fc)
        assert "impossible_jurisdiction_allocation" in codes(fc)

    def test_blank_jurisdiction_cells_do_not_produce_phantom_flags(self, cfg):
        # Regression: NaN is truthy, so an untested blank fired this rule on every row.
        fc = FlagCollector()
        validate_trips(pd.DataFrame([_trip_row(
            origin="Abbotsford, BC", destination="Valemount, BC",
            origin_jurisdiction="BC", destination_jurisdiction="BC",
            distance_km=735.0, start_odometer=771515.0, end_odometer=772250.0,
            km_AB=None, km_BC=735.0)]), cfg, fc)
        assert "impossible_jurisdiction_allocation" not in codes(fc)

    def test_missing_jurisdiction_detail(self, cfg):
        fc = FlagCollector()
        validate_trips(pd.DataFrame([_trip_row(
            has_jurisdiction_detail=False, km_AB=None, km_BC=None)]), cfg, fc)
        assert "missing_jurisdiction_detail" in codes(fc)

    def test_missing_vehicle_id(self, cfg):
        fc = FlagCollector()
        validate_trips(pd.DataFrame([_trip_row(
            vehicle_id=None, status_vehicle_id="not_present_on_document")]), cfg, fc)
        assert "missing_vehicle_id" in codes(fc)

    def test_duplicate_trip_detected_across_documents(self, cfg):
        a = _trip_row(trip_record_id="t1", source_document_id="P5")
        b = _trip_row(trip_record_id="t2", source_document_id="P6")
        fc = FlagCollector()
        validate_trips(pd.DataFrame([a, b]), cfg, fc)
        assert "duplicate_trip" in codes(fc)

    def test_whole_duplicated_sheet_detected(self, cfg):
        rows = []
        for page in ("P5", "P6"):
            for i in range(3):
                rows.append(_trip_row(trip_record_id=f"{page}-{i}", source_document_id=page,
                                      start_odometer=100000.0 + i * 1000,
                                      end_odometer=100800.0 + i * 1000))
        fc = FlagCollector()
        validate_trips(pd.DataFrame(rows), cfg, fc)
        assert "duplicate_source_page" in codes(fc)

    def test_reported_distance_shorter_than_straight_line(self, cfg):
        fc = FlagCollector()
        validate_trips(pd.DataFrame([_trip_row(
            origin="Edmonton, AB", destination="Kelowna, BC",
            origin_jurisdiction="AB", destination_jurisdiction="BC",
            start_odometer=92604.0, end_odometer=93179.0, distance_km=575.0,
            km_AB=None, km_BC=None, has_jurisdiction_detail=False)]), cfg, fc)
        assert "distance_below_geographic_minimum" in codes(fc)


def test_rules_never_mutate_the_input_frame(cfg):
    """The pipeline flags problems, it does not repair them."""
    fuel = pd.DataFrame([_fuel_row(total_cost=999.0)])
    trips = pd.DataFrame([_trip_row(distance_km=1625.0)])
    fuel_before, trips_before = fuel.copy(deep=True), trips.copy(deep=True)
    fc = FlagCollector()
    validate_fuel(fuel, cfg, fc)
    validate_trips(trips, cfg, fc)
    pd.testing.assert_frame_equal(fuel, fuel_before)
    pd.testing.assert_frame_equal(trips, trips_before)
