"""Record reliability scoring.

This answers one question: how much should an auditor trust the values in this
record. It is deliberately not the same question as "does this record look
suspicious", which is what risk_scoring.py handles. A perfectly legible,
internally consistent receipt can describe blatantly improper behaviour, and a
barely readable receipt can describe an entirely ordinary purchase.

Five components, weighted in config/config.yaml:

  ocr_confidence       can the characters be read at all
  completeness         are the elements IFTA actually requires present
  schema_validity      do the values parse and sit in a legal range
  internal_consistency does the document agree with itself
  cross_source_support does anything independent back it up

One design decision is worth calling out. `internal_consistency` treats
"could not be checked" as materially worse than "checked and passed", but better
than "checked and failed". A cardlock slip that prints litres with no price
offers nothing to verify the litre figure against, and a scoring model that gave
it full marks would be telling auditors that an unverifiable number is as good as
a verified one.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Set

import pandas as pd

log = logging.getLogger(__name__)

# Flags that indicate the value could not be parsed or is outside a legal range.
SCHEMA_FAIL_CODES = {
    "illegible_transaction_date", "illegible_litres", "illegible_vendor_name",
    "illegible_jurisdiction", "illegible_fuel_type",
    "missing_trip_date", "ambiguous_date_format",
    "price_out_of_range", "implausible_fuel_volume",
    "non_positive_distance", "end_odometer_below_start",
    "distance_below_geographic_minimum",
}

# Flags raised by a check that compared two numbers on the same document and
# found they disagree.
CONSISTENCY_FAIL_CODES = {
    "arithmetic_mismatch_total", "tax_reconciliation_mismatch",
    "odometer_distance_mismatch", "jurisdiction_sum_mismatch",
    "statement_total_mismatch", "carbon_charge_mismatch",
    "unit_label_inconsistent", "impossible_jurisdiction_allocation",
    "missing_jurisdiction_segment",
}

CONSISTENCY_PASS_CODES = {"statement_total_reconciled", "carbon_charge_reconciled"}


def _fuel_checkable(r: pd.Series) -> List[str]:
    """Which internal consistency checks this record actually permits."""
    checks = []
    if pd.notna(r.get("litres")) and pd.notna(r.get("price_per_litre")) and pd.notna(r.get("total_cost")):
        checks.append("price_times_volume")
    if pd.notna(r.get("total_cost")) and any(
            pd.notna(r.get(k)) for k in ("tax_gst", "tax_federal", "tax_provincial")):
        checks.append("tax_reconciliation")
    if pd.notna(r.get("doc_declared_diesel_litres")):
        checks.append("statement_totals")
    return checks


def _trip_checkable(r: pd.Series) -> List[str]:
    checks = []
    if pd.notna(r.get("start_odometer")) and pd.notna(r.get("end_odometer")) and pd.notna(r.get("distance_km")):
        checks.append("odometer_span")
    if r.get("has_jurisdiction_detail"):
        checks.append("jurisdiction_sum")
    return checks


def _consistency_score(checkable: List[str], failed: int, corroborated: bool) -> float:
    """Three states, deliberately ordered.

        checked and passed    the document's own numbers agree with each other
        nothing to check      no information either way, so the midpoint
        checked and failed    positive evidence that a printed number is wrong

    "Checked and failed" must score below "nothing to check". A receipt whose
    litres, price and total do not multiply out has told us something is wrong;
    a cardlock slip that prints no price has told us nothing. Treating the second
    as worse would penalise a document for the format its vendor uses.
    """
    if not checkable:
        return 50.0
    if failed:
        return max(0.0, 40.0 - 15.0 * (failed - 1))
    return 100.0 if (corroborated or len(checkable) > 1) else 85.0


def _completeness(present: int, total: int) -> float:
    return 100.0 * present / total if total else 0.0


def score_fuel_confidence(fuel: pd.DataFrame, flags: pd.DataFrame,
                          support: pd.DataFrame, cfg) -> pd.DataFrame:
    w = cfg["confidence"]["weights"]
    crit = cfg["extraction"]["fuel_critical_fields"]
    desirable = cfg["extraction"]["fuel_desirable_fields"]
    bands = cfg["confidence"]["bands"]
    codes = flags.groupby("record_id")["code"].apply(set).to_dict() if not flags.empty else {}
    sup = support.set_index("record_id")["cross_source_support"].to_dict()
    sup_note = support.set_index("record_id")["cross_source_note"].to_dict()

    col_for = {"transaction_date": "transaction_date", "vendor_name": "vendor_name",
               "jurisdiction": "jurisdiction", "fuel_type": "fuel_type", "litres": "litres",
               "invoice_number": "invoice_number_raw", "transaction_time": "transaction_time",
               "city": "city", "price_per_litre": "price_per_litre", "total_cost": "total_cost",
               "payment_method": "payment_method", "vehicle_id": "vehicle_id"}

    rows: List[Dict[str, Any]] = []
    for _, r in fuel.iterrows():
        rid = r["fuel_record_id"]
        c: Set[str] = codes.get(rid, set())

        ocr = r.get("ocr_confidence_min")
        c1 = float(ocr) if pd.notna(ocr) else 50.0

        crit_present = sum(1 for f in crit if pd.notna(r.get(col_for[f])))
        des_present = sum(1 for f in desirable if pd.notna(r.get(col_for.get(f, f)))) if desirable else 0
        c2 = 0.8 * _completeness(crit_present, len(crit)) + 0.2 * _completeness(des_present, len(desirable))

        c3 = max(0.0, 100.0 - 25.0 * len(c & SCHEMA_FAIL_CODES))

        checkable = _fuel_checkable(r)
        failed = len(c & CONSISTENCY_FAIL_CODES)
        c4 = _consistency_score(checkable, failed,
                                bool(c & CONSISTENCY_PASS_CODES))

        c5 = float(sup.get(rid, 30.0))

        total = (w["ocr_confidence"] * c1 + w["completeness"] * c2 + w["schema_validity"] * c3
                 + w["internal_consistency"] * c4 + w["cross_source_support"] * c5) / 100.0
        band = ("high" if total >= bands["high"] else
                "moderate" if total >= bands["moderate"] else "manual_verification_required")

        rows.append({
            "record_id": rid, "record_kind": "fuel_purchase",
            "conf_ocr": round(c1, 1), "conf_completeness": round(c2, 1),
            "conf_schema": round(c3, 1), "conf_internal_consistency": round(c4, 1),
            "conf_cross_source": round(c5, 1),
            "confidence_score": round(total, 1), "confidence_band": band,
            "checks_available": ",".join(checkable) or "none",
            "checks_failed": failed,
            "confidence_note": sup_note.get(rid, ""),
        })
    return pd.DataFrame(rows)


def score_trip_confidence(trips: pd.DataFrame, flags: pd.DataFrame,
                          support: pd.DataFrame, cfg) -> pd.DataFrame:
    w = cfg["confidence"]["weights"]
    crit = cfg["extraction"]["trip_critical_fields"]
    desirable = cfg["extraction"]["trip_desirable_fields"]
    bands = cfg["confidence"]["bands"]
    codes = flags.groupby("record_id")["code"].apply(set).to_dict() if not flags.empty else {}
    sup = support.set_index("record_id")["cross_source_support"].to_dict()
    sup_note = support.set_index("record_id")["cross_source_note"].to_dict()

    col_for = {"trip_date": "trip_date", "origin": "origin", "destination": "destination",
               "distance_km": "distance_km", "start_odometer": "start_odometer",
               "end_odometer": "end_odometer", "vehicle_id": "vehicle_id",
               "jurisdiction_km": "jurisdiction_km_total"}

    rows: List[Dict[str, Any]] = []
    for _, r in trips.iterrows():
        rid = r["trip_record_id"]
        c: Set[str] = codes.get(rid, set())

        ocr = r.get("ocr_confidence_min")
        c1 = float(ocr) if pd.notna(ocr) else 50.0

        crit_present = sum(1 for f in crit if pd.notna(r.get(col_for[f])))
        des_present = sum(1 for f in desirable if pd.notna(r.get(col_for[f])))
        c2 = 0.8 * _completeness(crit_present, len(crit)) + 0.2 * _completeness(des_present, len(desirable))

        c3 = max(0.0, 100.0 - 25.0 * len(c & SCHEMA_FAIL_CODES))

        checkable = _trip_checkable(r)
        failed = len(c & CONSISTENCY_FAIL_CODES)
        c4 = _consistency_score(checkable, failed, False)

        c5 = float(sup.get(rid, 30.0))

        total = (w["ocr_confidence"] * c1 + w["completeness"] * c2 + w["schema_validity"] * c3
                 + w["internal_consistency"] * c4 + w["cross_source_support"] * c5) / 100.0
        band = ("high" if total >= bands["high"] else
                "moderate" if total >= bands["moderate"] else "manual_verification_required")

        rows.append({
            "record_id": rid, "record_kind": "trip",
            "conf_ocr": round(c1, 1), "conf_completeness": round(c2, 1),
            "conf_schema": round(c3, 1), "conf_internal_consistency": round(c4, 1),
            "conf_cross_source": round(c5, 1),
            "confidence_score": round(total, 1), "confidence_band": band,
            "checks_available": ",".join(checkable) or "none",
            "checks_failed": failed,
            "confidence_note": sup_note.get(rid, ""),
        })
    return pd.DataFrame(rows)
