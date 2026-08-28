"""Data quality rules.

The assessment is explicit that issues must be flagged, not silently corrected.
So every rule here does exactly one thing: it attaches a flag to a record. No
rule alters a value, drops a row, or fills a blank.

Each flag carries the rule id, a severity, the observed value and what was
expected. That triple is what lets an auditor decide whether they agree with the
system, rather than having to take the flag on faith.

Severity drives weighting downstream:
  critical  the record cannot support an IFTA conclusion as it stands
  warning   the record is usable but something needs explaining
  info      worth recording, not worth acting on alone
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from dataclasses import dataclass, asdict
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from .normalization import Gazetteer, haversine_km

log = logging.getLogger(__name__)

CRITICAL, WARNING, INFO = "critical", "warning", "info"


@dataclass
class QualityFlag:
    record_id: str
    record_kind: str
    rule_id: str
    code: str
    severity: str
    field_name: Optional[str] = None
    message: str = ""
    observed: Optional[str] = None
    expected: Optional[str] = None

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


class FlagCollector:
    def __init__(self) -> None:
        self.flags: List[QualityFlag] = []

    def add(self, record_id: str, kind: str, rule_id: str, code: str, severity: str,
            field_name: Optional[str] = None, message: str = "",
            observed: Any = None, expected: Any = None) -> None:
        self.flags.append(QualityFlag(
            record_id=record_id, record_kind=kind, rule_id=rule_id, code=code,
            severity=severity, field_name=field_name, message=message,
            observed=None if observed is None else str(observed),
            expected=None if expected is None else str(expected)))

    def frame(self) -> pd.DataFrame:
        if not self.flags:
            return pd.DataFrame(columns=[f.name for f in QualityFlag.__dataclass_fields__.values()])
        return pd.DataFrame([f.as_dict() for f in self.flags])

    def by_record(self) -> Dict[str, List[QualityFlag]]:
        out: Dict[str, List[QualityFlag]] = defaultdict(list)
        for f in self.flags:
            out[f.record_id].append(f)
        return out


def _close(a: float, b: float, abs_tol: float, rel_tol: float) -> bool:
    return abs(a - b) <= max(abs_tol, rel_tol * max(abs(a), abs(b)))


def _num(value, default: float = 0.0) -> float:
    """Coerce a possibly-blank cell to a number.

    `value or 0` reads as if it does this and does not: pandas represents a blank
    numeric cell as NaN, NaN is truthy, so it passes through `or` untouched and
    turns every sum it reaches into NaN. A NaN then fails every comparison
    silently, so the rule stops firing instead of raising.
    """
    return float(value) if pd.notna(value) else default


# ==========================================================================
# fuel purchase rules
# ==========================================================================

def validate_fuel(fuel: pd.DataFrame, cfg, fc: FlagCollector) -> None:
    v = cfg["validation"]
    tol = v["tolerance"]
    heavy, light = v["heavy_truck"], v["light_vehicle"]
    crit = cfg["extraction"]["fuel_critical_fields"]
    conf_floor = cfg["confidence"]["bands"]["moderate"]
    ref = cfg.reference

    for _, r in fuel.iterrows():
        rid, kind = r["fuel_record_id"], "fuel_purchase"

        # --- completeness -------------------------------------------------
        for field in crit:
            col = {"jurisdiction": "jurisdiction", "fuel_type": "fuel_type",
                   "transaction_date": "transaction_date", "vendor_name": "vendor_name",
                   "litres": "litres"}[field]
            if pd.isna(r.get(col)) or r.get(col) is None:
                status = r.get(f"status_{col}", "extracted")
                if status == "not_present_on_document":
                    fc.add(rid, kind, "FQ001b", f"missing_{field}_document_format", WARNING, col,
                           "Required IFTA element is absent from this document type", "absent", "present")
                elif status == "illegible":
                    fc.add(rid, kind, "FQ003", f"illegible_{field}", CRITICAL, col,
                           "Field is printed on the document but could not be read", "illegible", "readable")
                else:
                    fc.add(rid, kind, "FQ001", f"missing_{field}", CRITICAL, col,
                           "Required IFTA element is missing", None, "present")

        if pd.isna(r.get("litres")) and r.get("status_litres") == "not_present_on_document":
            fc.add(rid, kind, "FQ014", "missing_litres_quantity", CRITICAL, "litres",
                   "Receipt records a dollar amount only. IFTA fuel tax credit requires litres purchased",
                   r.get("total_cost"), "litre quantity")

        if pd.isna(r.get("vehicle_id")):
            sev = WARNING if r.get("status_vehicle_id") == "not_present_on_document" else CRITICAL
            fc.add(rid, kind, "FQ015", "missing_vehicle_id", sev, "vehicle_id",
                   "Purchase cannot be attributed to a specific qualified vehicle",
                   r.get("status_vehicle_id"), "vehicle or unit number")

        # --- extraction quality -------------------------------------------
        oc = r.get("ocr_confidence_min")
        if oc is not None and not pd.isna(oc) and oc < conf_floor:
            fc.add(rid, kind, "FQ002", "low_extraction_confidence", CRITICAL, None,
                   "Lowest confidence across required fields is below the review threshold",
                   round(float(oc), 1), f">= {conf_floor}")

        # --- arithmetic ---------------------------------------------------
        litres, ppl, total = r.get("litres"), r.get("price_per_litre"), r.get("total_cost")
        if all(x is not None and not pd.isna(x) for x in (litres, ppl, total)):
            # Retail slips print a tax-inclusive total; account statements print the
            # unit price net of GST and add tax on a separate line. Both are correct,
            # so the record only fails if neither reading reconciles.
            implied = litres * ppl
            printed_tax = sum(x for x in (r.get("tax_gst"), r.get("tax_federal"),
                                          r.get("tax_provincial")) if pd.notna(x))
            reconciles = (_close(implied, total, tol["money_abs"], tol["money_rel"])
                          or _close(implied + printed_tax, total, tol["money_abs"], tol["money_rel"]))
            if not reconciles:
                fc.add(rid, kind, "FQ004", "arithmetic_mismatch_total", CRITICAL, "total_cost",
                       "Litres multiplied by unit price does not reconcile to the printed total, "
                       "with or without the printed tax",
                       f"{litres} x {ppl} = {implied:.2f}", f"printed total {total:.2f}")

        # Tax lines are an independent check on the same numbers: if the printed
        # tax reconciles to the printed total, two separate parts of the document
        # agree and the reading is corroborated from within the page itself.
        jur = r.get("jurisdiction")
        gst = r.get("tax_gst")
        fed, prov = r.get("tax_federal"), r.get("tax_provincial")
        if total is not None and not pd.isna(total) and jur in (ref.get("jurisdictions") or {}):
            jinfo = ref["jurisdictions"][jur]
            if jinfo.get("hst_rate") and fed is not None and prov is not None and not pd.isna(fed):
                rate = jinfo["hst_rate"]
                implied_tax = total - total / (1 + rate)
                printed = _num(fed) + _num(prov)
                if not _close(implied_tax, printed, 0.03, 0.02):
                    fc.add(rid, kind, "FQ005", "tax_reconciliation_mismatch", WARNING, "tax_total",
                           f"Printed HST does not reconcile to the total at {rate:.0%}",
                           f"printed {printed:.2f}", f"implied {implied_tax:.2f}")
            elif jinfo.get("gst_rate") and gst is not None and not pd.isna(gst):
                base = r.get("fuel_amount_dollars")
                amount = base if base is not None and not pd.isna(base) else total
                rate = jinfo["gst_rate"]
                implied_tax = amount - amount / (1 + rate)
                if not _close(implied_tax, gst, 0.03, 0.02):
                    fc.add(rid, kind, "FQ005", "tax_reconciliation_mismatch", WARNING, "tax_gst",
                           f"Printed GST does not reconcile at {rate:.0%}",
                           f"printed {gst:.2f}", f"implied {implied_tax:.2f}")

        # --- physical plausibility ----------------------------------------
        if litres is not None and not pd.isna(litres):
            if litres > heavy["single_fill_l_max"]:
                fc.add(rid, kind, "FQ006", "implausible_fuel_volume", CRITICAL, "litres",
                       "Volume exceeds the largest plausible single fill for a Class 8 tractor",
                       litres, f"<= {heavy['single_fill_l_max']} L")
            elif litres <= light["tank_capacity_l_max"] and r.get("fuel_type") == "GASOLINE":
                fc.add(rid, kind, "FQ019", "volume_consistent_with_light_vehicle", WARNING, "litres",
                       "Gasoline fill of a size consistent with a passenger vehicle, not a qualified motor vehicle",
                       f"{litres} L {r.get('fuel_type')}", f"> {light['tank_capacity_l_max']} L diesel")

        if r.get("fuel_type") == "GASOLINE":
            fc.add(rid, kind, "FQ016", "fuel_type_atypical_for_qualified_vehicle", WARNING, "fuel_type",
                   "Gasoline purchase on a commercial distance log; IFTA qualified tractors are normally diesel",
                   r.get("fuel_type_raw"), "DIESEL")

        if ppl is not None and not pd.isna(ppl):
            lo, hi = v["price_per_litre"]["min"], v["price_per_litre"]["max"]
            if not (lo <= ppl <= hi):
                fc.add(rid, kind, "FQ007", "price_out_of_range", WARNING, "price_per_litre",
                       "Unit price outside the plausible range", ppl, f"{lo}-{hi}")

        # --- document integrity -------------------------------------------
        if r.get("price_unit_label") and "/G" in str(r["price_unit_label"]).upper() and litres:
            fc.add(rid, kind, "FQ011", "unit_label_inconsistent", WARNING, "price_unit_label",
                   "Volume is printed in litres but the unit price is labelled per gallon",
                   r["price_unit_label"], "PRICE/L")

        marking = str(r.get("receipt_marking") or "").upper()
        if "DUPLICATE" in marking:
            fc.add(rid, kind, "FQ012", "duplicate_receipt_marking", CRITICAL, "receipt_marking",
                   "The receipt is a reprint marked DUPLICATE, so it may already have been claimed",
                   r.get("receipt_marking"), "original receipt")
        if "PREAUTH" in marking:
            fc.add(rid, kind, "FQ013", "preauth_only_evidence", WARNING, "receipt_marking",
                   "Pre-authorisation slip rather than a settled sale receipt",
                   r.get("receipt_marking"), "final transaction receipt")

        notes = str(r.get("page_notes") or "").lower()
        if "highlighter" in notes:
            fc.add(rid, kind, "FQ020", "field_annotated_on_source", WARNING, None,
                   "Fields on the physical document are obscured by handwritten annotation",
                   "highlighter over date and unit price", "unaltered document")

        # --- contact detail sanity ----------------------------------------
        phone = str(r.get("phone") or "")
        m = re.match(r"^\((\d{3})\)", phone)
        if m and jur:
            area = m.group(1)
            expected_areas = {"AB": {"403", "587", "780", "825", "368"},
                              "BC": {"604", "778", "236", "250", "672"},
                              "MB": {"204", "431"}, "SK": {"306", "639"},
                              "ON": {"416", "647", "437", "905", "289", "365", "705", "249",
                                     "519", "226", "548", "613", "343", "807"}}.get(jur)
            if expected_areas and area not in expected_areas:
                fc.add(rid, kind, "FQ018", "contact_detail_implausible", WARNING, "phone",
                       "Telephone area code does not belong to the printed jurisdiction",
                       phone, f"{jur} area code")

    # --- cross-record rules ------------------------------------------------
    _fuel_duplicate_rules(fuel, fc)
    _vendor_identifier_conflicts(fuel, fc)
    _statement_reconciliation(fuel, fc, cfg)


def _fuel_duplicate_rules(fuel: pd.DataFrame, fc: FlagCollector) -> None:
    """Exact and near duplicates.

    Exact duplicate: same vendor, date and amount, which is almost always the
    same slip submitted twice. Near duplicate: identical transaction economics
    on a different date or at a different address, which is the pattern a
    fabricated or reused receipt produces.
    """
    kind = "fuel_purchase"

    exact_key = fuel.apply(
        lambda r: (r["vendor_name"], r["transaction_date"], r["litres"], r["total_cost"]),
        axis=1, result_type="reduce")
    for key, grp in fuel.groupby(exact_key.map(str)):
        if len(grp) > 1 and "None" not in key:
            for rid in grp["fuel_record_id"]:
                others = [x for x in grp["source_document_id"] if x != grp.set_index("fuel_record_id").loc[rid, "source_document_id"]]
                fc.add(rid, kind, "FQ009", "duplicate_invoice", CRITICAL, None,
                       "Identical vendor, date and amount appear on more than one document",
                       key, f"also on {sorted(set(others))}")

    econ = fuel.dropna(subset=["litres", "total_cost"])
    econ_key = econ.apply(
        lambda r: (round(r["litres"], 3), round(r["total_cost"], 2),
                   round(r["price_per_litre"], 3) if pd.notna(r["price_per_litre"]) else None),
        axis=1, result_type="reduce")
    for key, grp in econ.groupby(econ_key.map(str)):
        if len(grp) < 2:
            continue
        dates = grp["transaction_date"].nunique(dropna=False)
        if dates > 1:
            docs = sorted(grp["source_document_id"].tolist())
            for rid in grp["fuel_record_id"]:
                fc.add(rid, kind, "FQ010", "near_duplicate_transaction", CRITICAL, None,
                       "Identical litres, unit price and total appear on documents with different dates",
                       key, f"documents {docs}")


def _vendor_identifier_conflicts(fuel: pd.DataFrame, fc: FlagCollector) -> None:
    """A vendor's tax registration number should be stable across its receipts.

    Two receipts claiming the same brand with different registration numbers
    means at least one of them is not what it says it is.
    """
    def brand(name: Optional[str]) -> Optional[str]:
        if not name:
            return None
        n = re.sub(r"[^a-z]", "", str(name).lower())
        for b in ("shell", "petrocanada", "esso", "costco", "ufa", "cooperative", "coop"):
            if b in n:
                return b
        return None

    fuel = fuel.copy()
    fuel["_brand"] = fuel["vendor_name"].map(brand)
    for b, grp in fuel.dropna(subset=["_brand"]).groupby("_brand"):
        nums = grp.dropna(subset=["gst_number"])
        norm = nums["gst_number"].map(lambda s: re.sub(r"[^0-9A-Za-z]", "", str(s)).upper())
        if norm.nunique() > 1:
            # Flag only the registration numbers that fail the CRA 9-digit shape,
            # since a legitimately different branch still shares the corporate number.
            for rid, raw, n in zip(nums["fuel_record_id"], nums["gst_number"], norm):
                digits = re.sub(r"[^0-9]", "", n)
                if len(digits) != 9:
                    fc.add(rid, "fuel_purchase", "FQ017", "vendor_identifier_conflict", CRITICAL, "gst_number",
                           "Tax registration number does not match the shape used by this vendor on other receipts",
                           raw, "9 digit CRA business number")


def _statement_reconciliation(fuel: pd.DataFrame, fc: FlagCollector, cfg) -> None:
    """Consolidated statements declare their own totals; check the line items against them."""
    ref = cfg.reference
    for doc_id, grp in fuel.groupby("source_document_id"):
        decl_diesel = grp["doc_declared_diesel_litres"].dropna().unique()
        if len(decl_diesel) == 0:
            continue
        declared = float(decl_diesel[0])
        actual = grp.loc[grp["fuel_type"] == "DIESEL", "litres"].sum()
        rid0 = grp["fuel_record_id"].iloc[0]
        if abs(actual - declared) > 0.5:
            fc.add(rid0, "fuel_purchase", "FQ021", "statement_total_mismatch", CRITICAL, "litres",
                   "Line item litres do not sum to the total the statement declares",
                   f"line items {actual:.3f}", f"declared {declared:.3f}")
        else:
            fc.add(rid0, "fuel_purchase", "FQ021ok", "statement_total_reconciled", INFO, "litres",
                   "Line item litres reconcile to the total declared on the statement",
                   f"line items {actual:.3f}", f"declared {declared:.3f}")

        # The federal fuel charge is a published rate, so the carbon line gives a
        # second independent confirmation of the same litre figure.
        carbon = grp["doc_declared_diesel_carbon"].dropna().unique()
        if len(carbon):
            year = grp["transaction_date"].dropna().map(lambda d: d.year).mode()
            if len(year):
                rate = (ref.get("federal_fuel_charge", {}).get(int(year[0]), {}) or {}).get("diesel")
                if rate:
                    implied = declared * rate
                    if abs(implied - float(carbon[0])) > 0.05:
                        fc.add(rid0, "fuel_purchase", "FQ022", "carbon_charge_mismatch", WARNING, None,
                               "Declared federal fuel charge does not match litres times the published rate",
                               f"printed {carbon[0]}", f"implied {implied:.2f}")
                    else:
                        fc.add(rid0, "fuel_purchase", "FQ022ok", "carbon_charge_reconciled", INFO, None,
                               "Declared federal fuel charge matches litres times the published rate",
                               f"printed {carbon[0]}", f"implied {implied:.2f}")


# ==========================================================================
# trip rules
# ==========================================================================

def validate_trips(trips: pd.DataFrame, cfg, fc: FlagCollector) -> None:
    v = cfg["validation"]
    tol = v["tolerance"]
    conf_floor = cfg["confidence"]["bands"]["moderate"]
    jur_codes = list(cfg.reference["jurisdictions"].keys())
    gaz = Gazetteer(cfg.reference)
    routing = cfg.reference["routing"]

    for _, r in trips.iterrows():
        rid, kind = r["trip_record_id"], "trip"

        # --- completeness -------------------------------------------------
        if pd.isna(r.get("trip_date")):
            fc.add(rid, kind, "TQ019", "missing_trip_date", CRITICAL, "trip_date",
                   "Trip has no usable date, so it cannot be placed in a reporting period",
                   r.get("trip_date_raw"), "a valid date")
        if "ambiguous_date_format" in (r.get("trip_date_flags") or []):
            fc.add(rid, kind, "TQ018", "ambiguous_date_format", WARNING, "trip_date",
                   "Numeric date could be read as either day-month or month-day and no other evidence resolves it",
                   r.get("trip_date_raw"), "unambiguous date")
        if pd.isna(r.get("origin")) or pd.isna(r.get("destination")):
            fc.add(rid, kind, "TQ001", "missing_trip_endpoint", CRITICAL, "origin/destination",
                   "Trip endpoint could not be resolved to a known place",
                   f"{r.get('origin_raw')} -> {r.get('destination_raw')}", "resolvable place names")
        if pd.isna(r.get("vehicle_id")):
            fc.add(rid, kind, "TQ009", "missing_vehicle_id", CRITICAL, "vehicle_id",
                   "No VIN or unit number on the log, so distance cannot be attributed to a specific vehicle",
                   r.get("status_vehicle_id"), "VIN or unit number")

        oc = r.get("ocr_confidence_min")
        if oc is not None and not pd.isna(oc) and oc < conf_floor:
            fc.add(rid, kind, "TQ002", "low_extraction_confidence", CRITICAL, None,
                   "Lowest confidence across required fields is below the review threshold",
                   round(float(oc), 1), f">= {conf_floor}")

        # --- odometer arithmetic ------------------------------------------
        s, e, dist = r.get("start_odometer"), r.get("end_odometer"), r.get("distance_km")
        if all(x is not None and not pd.isna(x) for x in (s, e)):
            if e < s:
                fc.add(rid, kind, "TQ005", "end_odometer_below_start", CRITICAL, "end_odometer",
                       "End odometer is lower than start odometer", f"{s} -> {e}", "end >= start")
            elif dist is not None and not pd.isna(dist):
                span = e - s
                if not _close(span, dist, 1.0, tol["distance_rel"]):
                    fc.add(rid, kind, "TQ003", "odometer_distance_mismatch", CRITICAL, "distance_km",
                           "Reported distance does not match the odometer span",
                           f"odometer span {span:.0f} km", f"reported {dist:.0f} km")
        if dist is not None and not pd.isna(dist):
            if dist <= v["distance"]["min_km"]:
                fc.add(rid, kind, "TQ004", "non_positive_distance", CRITICAL, "distance_km",
                       "Distance is zero or negative", dist, "> 0")
            if dist > v["distance"]["max_daily_km"]:
                fc.add(rid, kind, "TQ015", "distance_exceeds_daily_maximum", WARNING, "distance_km",
                       "Single-day distance exceeds what hours-of-service permit",
                       f"{dist:.0f} km", f"<= {v['distance']['max_daily_km']} km")

        # --- jurisdiction integrity ---------------------------------------
        if r.get("has_jurisdiction_detail"):
            jsum = sum(_num(r.get(f"km_{c}")) for c in jur_codes)
            if dist is not None and not pd.isna(dist) and abs(jsum - dist) > tol["jurisdiction_sum_abs_km"]:
                fc.add(rid, kind, "TQ006", "jurisdiction_sum_mismatch", CRITICAL, "jurisdiction_km_total",
                       "Distance by jurisdiction does not add up to the trip total, so some distance is unattributed",
                       f"sum of jurisdictions {jsum:.0f} km", f"trip total {dist:.0f} km")

            oj, dj = r.get("origin_jurisdiction"), r.get("destination_jurisdiction")
            waypoint_jurs = {gaz.jurisdiction_of(w) for w in (list(r.get("origin_waypoints") or []) +
                                                              list(r.get("destination_waypoints") or []))}
            route_jurs = {j for j in ({oj, dj} | waypoint_jurs) if j}
            if oj and dj and oj == dj and len(route_jurs) == 1:
                for c in jur_codes:
                    km = r.get(f"km_{c}")
                    # pandas gives NaN for a blank cell and bool(NaN) is True,
                    # so this has to test for a real positive number.
                    if c != oj and pd.notna(km) and km > 0:
                        fc.add(rid, kind, "TQ007", "impossible_jurisdiction_allocation", CRITICAL, f"km_{c}",
                               f"Trip begins and ends in {oj} yet reports distance in {c}",
                               f"km_{c} = {km:.0f}", f"all distance in {oj}")
            if oj and dj and oj != dj:
                for c in (oj, dj):
                    if not r.get(f"km_{c}"):
                        fc.add(rid, kind, "TQ020", "missing_jurisdiction_segment", CRITICAL, f"km_{c}",
                               f"Trip crosses {oj} and {dj} but reports no distance in {c}",
                               f"km_{c} is blank", f"non-zero {c} distance")
        else:
            fc.add(rid, kind, "TQ008", "missing_jurisdiction_detail", CRITICAL, None,
                   "Log provides no distance-by-jurisdiction breakdown, which is the core IFTA reporting element",
                   "no jurisdiction columns", "distance split by jurisdiction")

        if r.get("origin_is_compound") or r.get("destination_is_compound"):
            fc.add(rid, kind, "TQ017", "compound_route_description", WARNING, "origin/destination",
                   "One log row describes a multi-leg journey, so it cannot be checked against a single point-to-point distance",
                   f"{r.get('origin_raw')} -> {r.get('destination_raw')}", "one leg per row")

        # --- geographic plausibility --------------------------------------
        oc_ = gaz.coords(r.get("origin"))
        dc_ = gaz.coords(r.get("destination"))
        if oc_ and dc_ and dist and not pd.isna(dist) and not r.get("origin_is_compound") \
                and not r.get("destination_is_compound") and oc_ != dc_:
            straight = haversine_km(oc_, dc_)
            expected = straight * routing["circuity_factor"]
            if dist < straight:
                fc.add(rid, kind, "TQ016", "distance_below_geographic_minimum", CRITICAL, "distance_km",
                       "Reported distance is shorter than the straight-line distance between the two places",
                       f"{dist:.0f} km reported", f"at least {straight:.0f} km straight line")
            else:
                ratio = dist / expected if expected else None
                if ratio and (ratio < routing["circuity_tolerance_low"] or ratio > routing["circuity_tolerance_high"]):
                    fc.add(rid, kind, "TQ021", "route_distance_implausible", WARNING, "distance_km",
                           "Reported distance is far from what this road route would normally be",
                           f"{dist:.0f} km", f"about {expected:.0f} km expected")

    _low_confidence_cells(trips, cfg, fc)
    _trip_duplicate_rules(trips, fc)
    _trip_sequence_rules(trips, fc, cfg)
    _route_consistency_rules(trips, fc)


def _trip_duplicate_rules(trips: pd.DataFrame, fc: FlagCollector) -> None:
    """Duplicate trips, and whole duplicated log pages."""
    kind = "trip"

    key = trips.apply(
        lambda r: (r["origin"], r["destination"], r["start_odometer"],
                   r["end_odometer"], r["distance_km"]),
        axis=1, result_type="reduce")
    for k, grp in trips.groupby(key.map(str)):
        if len(grp) < 2 or "None" in k:
            continue
        pages = sorted({f"{d}p{p}" for d, p in zip(grp["source_document_id"], grp["source_page"])})
        same_date = grp["trip_date"].nunique(dropna=False) == 1
        for rid in grp["trip_record_id"]:
            fc.add(rid, kind, "TQ010", "duplicate_trip", CRITICAL, None,
                   "Identical origin, destination and odometer readings appear on more than one log row"
                   + ("" if same_date else " with different dates"),
                   k, f"appears on {pages}")

    # A page whose every row matches another page is a re-submitted sheet.
    sigs: Dict[str, List] = {}
    for doc_id, grp in trips.groupby("source_document_id"):
        if grp["source_system"].iloc[0] != "distance_log_2_scanned":
            continue
        sig = str(sorted(grp.apply(
            lambda r: (str(r["trip_date"]), r["start_odometer"], r["end_odometer"], r["distance_km"]),
            axis=1, result_type="reduce").tolist()))
        sigs.setdefault(sig, []).append(doc_id)
    for sig, docs in sigs.items():
        if len(docs) > 1:
            for doc_id in docs:
                for rid in trips.loc[trips["source_document_id"] == doc_id, "trip_record_id"]:
                    fc.add(rid, kind, "TQ011", "duplicate_source_page", CRITICAL, None,
                           "This entire log sheet is reproduced on another page of the same submission",
                           doc_id, f"identical to {sorted(set(docs) - {doc_id})}")


def _trip_sequence_rules(trips: pd.DataFrame, fc: FlagCollector, cfg) -> None:
    """Continuity of the odometer chain and of the route.

    With no vehicle identifier anywhere in the evidence, the only way to sequence
    trips is the odometer chain itself. That is a documented assumption, not a
    fact the data supports, so continuity findings are reported as such.
    """
    kind = "trip"
    scanned = trips[trips["source_system"] == "distance_log_2_scanned"].copy()
    if scanned.empty:
        return
    # A re-submitted sheet would otherwise make every one of its rows look like an
    # odometer regression. Drop redundant copies first and report the duplication
    # once, under its own rule, rather than as dozens of phantom sequence breaks.
    scanned = scanned.drop_duplicates(
        subset=["trip_date", "start_odometer", "end_odometer", "distance_km", "origin_raw", "destination_raw"],
        keep="first")
    scanned = scanned.sort_values(["trip_date", "start_odometer"], na_position="last")
    prev = None
    for _, r in scanned.iterrows():
        if prev is not None:
            if prev["end_odometer"] is not None and r["start_odometer"] is not None:
                gap = r["start_odometer"] - prev["end_odometer"]
                if gap < 0:
                    fc.add(r["trip_record_id"], kind, "TQ013", "odometer_regression", CRITICAL, "start_odometer",
                           "Odometer moves backwards between consecutive trips",
                           f"{prev['end_odometer']:.0f} -> {r['start_odometer']:.0f}", "non-decreasing")
                elif gap > 0:
                    fc.add(r["trip_record_id"], kind, "TQ013b", "odometer_gap", WARNING, "start_odometer",
                           "Distance travelled between logged trips is unaccounted for",
                           f"{gap:.0f} km gap", "continuous odometer")
            po, ro = prev["destination"], r["origin"]
            if po and ro and po != ro and not r.get("origin_is_compound") and not prev.get("destination_is_compound"):
                fc.add(r["trip_record_id"], kind, "TQ012", "route_continuity_break", CRITICAL, "origin",
                       "This trip starts somewhere other than where the previous trip ended, with no travel recorded in between",
                       f"previous ended {po}, this starts {ro}", "origin matches previous destination")
        prev = r


def _route_consistency_rules(trips: pd.DataFrame, fc: FlagCollector) -> None:
    """The same route driven repeatedly should cover a similar distance.

    This uses only the carrier's own data, so it needs no external road network
    and no assumption about what the distance ought to be. A route reported at
    570 km on one day and 900 km on another is internally inconsistent whatever
    the true figure is.
    """
    kind = "trip"
    df = trips.dropna(subset=["origin", "destination", "distance_km"]).copy()
    df = df[~df["origin_is_compound"].astype(bool) & ~df["destination_is_compound"].astype(bool)]
    for (o, d), grp in df.groupby(["origin", "destination"]):
        if len(grp) < 3:
            continue
        med = grp["distance_km"].median()
        if med <= 0:
            continue
        for _, r in grp.iterrows():
            dev = abs(r["distance_km"] - med) / med
            if dev > 0.25:
                fc.add(r["trip_record_id"], kind, "TQ014", "route_distance_inconsistency", WARNING, "distance_km",
                       "Distance reported for this route differs materially from the carrier's own usual figure",
                       f"{r['distance_km']:.0f} km", f"usual {med:.0f} km over {len(grp)} trips")


def _low_confidence_cells(trips: pd.DataFrame, cfg, fc: FlagCollector) -> None:
    """Confidence on individual jurisdiction cells.

    A jurisdiction fuel cell is not one of the fields that gates the record, so
    it does not move `ocr_confidence_min`. It still matters: the litres figure
    underneath a poorly formed digit is what an IFTA credit is claimed on.
    """
    floor = cfg["confidence"]["bands"]["moderate"]
    for _, r in trips.iterrows():
        for col, conf in (r.get("cell_confidences") or {}).items():
            if conf is not None and conf < floor:
                fc.add(r["trip_record_id"], "trip", "TQ022", "low_confidence_jurisdiction_cell", CRITICAL, col,
                       "A jurisdiction distance or fuel cell could not be read reliably",
                       f"{col} confidence {conf:.0f}", f">= {floor}")
