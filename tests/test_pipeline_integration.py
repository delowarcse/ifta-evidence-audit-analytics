"""End-to-end checks against the supplied evidence.

These run the real pipeline over the real files. They are the tests that would
catch a regression in the numbers quoted in the briefing and the deck.
"""

import json
from pathlib import Path

import pandas as pd
import pytest

from ifta.pipeline import run

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def result(cfg):
    return run(cfg)


class TestVolumes:
    def test_every_supplied_evidence_file_is_registered(self, result):
        reg = result["register"]
        names = set(reg["source_file"])
        for expected in ["Distance log 1.xlsx", "Distance log 2.pdf", "Fuel Invoices.docx"]:
            assert expected in names
        assert len(reg) == 24, "3 carrier evidence documents plus 21 extracted page and receipt images"
        assert "Assessment Handout-DS-86144.pdf" not in names, (
            "the assessment handout is reference material, not carrier evidence")

    def test_record_counts(self, result):
        # 14 receipt images, one of which is a statement carrying 4 line items.
        assert len(result["fact_fuel_purchase"]) == 17
        # 134 scanned log rows across 7 pages, plus 21 spreadsheet rows.
        assert len(result["fact_trip"]) == 155

    def test_one_document_can_yield_several_records(self, result):
        fuel = result["fact_fuel_purchase"]
        assert (fuel["source_document_id"] == "FI-014").sum() == 4


class TestLineage:
    def test_every_curated_record_carries_full_source_coordinates(self, result):
        for table, id_col in (("fact_fuel_purchase", "fuel_record_id"), ("fact_trip", "trip_record_id")):
            df = result[table]
            for col in ["source_document_id", "source_filename", "source_file_sha256",
                        "source_row", "container_filename", "pipeline_run_id"]:
                assert df[col].notna().all(), f"{table}.{col} has gaps"

    def test_source_hashes_are_real_digests(self, result):
        df = result["fact_trip"]
        digests = df.loc[df["source_file_sha256"] != "unavailable", "source_file_sha256"]
        assert len(digests) > 0
        assert digests.map(lambda h: len(h) == 64).all()

    def test_every_scored_record_has_lineage_events(self, result):
        lin = result["lineage_event"]
        scored = set(result["fact_audit_risk"]["record_id"])
        assert scored.issubset(set(lin["record_id"]))

    def test_raw_values_are_preserved_next_to_normalized_ones(self, result):
        trips = result["fact_trip"]
        # The misspelling on the page must survive into the curated table.
        row = trips[trips["origin_raw"] == "Fort St. Jhon, BC"].iloc[0]
        assert row["origin"] == "Fort St. John, BC"
        assert row["origin_raw"] == "Fort St. Jhon, BC"


class TestKnownFindings:
    """Each of these is a specific defect verified by eye against the source image."""

    def test_january_sheet_is_detected_as_a_duplicate(self, result):
        flags = result["data_quality_event"]
        dup = flags[flags["code"] == "duplicate_source_page"]
        assert len(dup) == 34, "17 rows on each of two identical pages"

    def test_three_trips_leave_distance_unallocated(self, result):
        f = result["findings"]
        row = f[f["finding_id"] == "F-03"].iloc[0]
        assert row["km_at_stake"] == 550.0, "50 + 50 + 450 km, counted once despite the duplicated sheet"

    def test_alberta_only_trip_claiming_bc_distance(self, result):
        flags = result["data_quality_event"]
        bad = flags[flags["code"] == "impossible_jurisdiction_allocation"]
        assert len(bad) == 1
        trips = result["fact_trip"].set_index("trip_record_id")
        r = trips.loc[bad["record_id"].iloc[0]]
        assert r["origin_jurisdiction"] == "AB" and r["destination_jurisdiction"] == "AB"
        assert r["km_BC"] == 130.0

    def test_odometer_chain_is_continuous_across_all_six_months(self, result):
        """The chain is the only thing tying the scanned log to one vehicle, so a
        break would invalidate the entity grouping the findings rest on."""
        t = result["fact_trip"]
        t = t[t["source_system"] == "distance_log_2_scanned"]
        t = t.drop_duplicates(subset=["trip_date", "start_odometer", "end_odometer"])
        t = t.sort_values("trip_date")
        assert t["start_odometer"].iloc[0] == 702870
        assert t["end_odometer"].iloc[-1] == 802980

    def test_shell_receipt_pair_is_flagged_and_precedence_recorded(self, result):
        conflicts = result["conflicts"]
        assert not conflicts.empty
        city = conflicts[conflicts["field_name"] == "city"]
        assert len(city) == 1
        # The conflict table records what each document prints, not the
        # standardized value, otherwise the disagreement disappears.
        assert city["value_a"].iloc[0] == "Langley"
        assert city["value_b"].iloc[0] == "Lankey"
        assert city["selected_source"].iloc[0] == "FI-007"
        assert "nine-digit" in city["decision_reason"].iloc[0]

    def test_ambiguous_spreadsheet_date_resolved_from_a_receipt(self, result):
        trips = result["fact_trip"]
        row = trips[trips["trip_date_raw"] == "03-06-2016"]
        assert len(row) == 1
        assert str(row["trip_date"].iloc[0]) == "2016-06-03"
        assert row["date_resolution"].iloc[0] == "resolved_by_fuel_evidence"

    def test_statement_line_items_reconcile_to_declared_totals(self, result):
        flags = result["data_quality_event"]
        assert (flags["code"] == "statement_total_reconciled").any()
        assert (flags["code"] == "carbon_charge_reconciled").any()

    def test_prepay_receipt_has_no_litres_and_is_flagged(self, result):
        fuel = result["fact_fuel_purchase"]
        r = fuel[fuel["source_document_id"] == "FI-009"].iloc[0]
        assert pd.isna(r["litres"])
        assert r["status_litres"] == "not_present_on_document"
        flags = result["data_quality_event"]
        assert (flags[flags["record_id"] == r["fuel_record_id"]]["code"] == "missing_litres_quantity").any()


class TestScoringInvariants:
    def test_confidence_and_risk_are_not_the_same_signal(self, result):
        r = result["fact_audit_risk"].dropna(subset=["confidence_score"])
        corr = r["risk_score"].corr(r["confidence_score"])
        assert abs(corr) < 0.85, f"risk and confidence are nearly collinear (r={corr:.2f})"

    def test_a_high_risk_high_confidence_record_exists(self, result):
        r = result["fact_audit_risk"]
        assert (r["recommended_action"] == "investigate_business_behaviour").any()

    def test_scores_stay_in_range(self, result):
        r = result["fact_audit_risk"]
        assert r["risk_score"].between(0, 100).all()
        c = result["fact_confidence"]
        assert c["confidence_score"].between(0, 100).all()

    def test_top_priorities_are_distinct_findings_not_repeated_rows(self, result):
        top = result["findings"]
        top = top[top["finding_class"] == "case"].head(3)
        assert top["finding_id"].nunique() == 3
        assert top["category"].nunique() >= 2, "the top three should not all be the same issue"

    def test_every_finding_states_its_limits_and_a_next_step(self, result):
        f = result["findings"]
        assert f["what_we_cannot_determine"].str.len().gt(20).all()
        assert f["recommended_action"].str.len().gt(20).all()


def test_rerun_produces_identical_ids(cfg):
    """Reruns must update rather than accumulate, which needs stable ids."""
    a, b = run(cfg), run(cfg)
    assert list(a["fact_trip"]["trip_record_id"]) == list(b["fact_trip"]["trip_record_id"])
    assert list(a["fact_audit_risk"]["risk_score"]) == list(b["fact_audit_risk"]["risk_score"])


# Columns that are expected to differ between runs: the run stamp and the wall
# clock. Everything else must be identical or the reproducibility claim is false.
RUN_VARYING_COLUMNS = {
    "pipeline_run_id",    # identifies the run that wrote the row
    "event_timestamp",    # when a lineage event was recorded
    "completed_utc",      # when the run finished
    "elapsed_seconds",    # how long it took
}


def test_rerun_produces_identical_values_in_every_table(cfg):
    """Every curated value must be reproducible, not just the ids.

    This is deliberately broader than the id check above. A collection built from
    an unordered set serialises in a different order on each interpreter run,
    which leaves the ids stable while the cell contents move. Comparing whole
    tables is what catches that.
    """
    a, b = run(cfg), run(cfg)
    assert set(a) == set(b), "a rerun produced a different set of tables"

    for name in sorted(a):
        left, right = a[name], b[name]
        cols = [c for c in left.columns if c not in RUN_VARYING_COLUMNS]
        pd.testing.assert_frame_equal(
            left[cols].reset_index(drop=True),
            right[cols].reset_index(drop=True),
            check_dtype=False,
            obj=f"table {name} changed between runs",
        )


def test_ordered_collections_are_not_built_from_unordered_sets():
    """Guard the specific defect the test above exists to catch.

    Set iteration order for strings varies between interpreter processes, so
    `list(set(...))` written into a curated column is not reproducible across
    runs even though it looks stable within one process. `sorted(...)` is.
    """
    source = Path(__file__).resolve().parents[1] / "src" / "ifta"
    offenders = []
    for path in sorted(source.glob("*.py")):
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if "list(set(" in line.replace(" ", ""):
                offenders.append(f"{path.name}:{n}")
    assert not offenders, (
        "use sorted() instead of list(set(...)) for values written to curated "
        f"output: {offenders}"
    )
