"""Conflict handling and cross-source matching.

Three jobs, all of them about what happens when evidence disagrees.

1. Resolve ambiguity using other evidence rather than a default. A numeric date
   that could be read two ways is resolved only if an independent document
   supports exactly one reading. Otherwise it stays ambiguous and says so.
2. Detect conflicts between sources and choose a value using a published
   precedence ladder, keeping both sides and the reason for the choice.
3. Match fuel purchases to trips, which produces the coverage features and the
   cross-source support component of the confidence score.

Nothing here overwrites a source value. A conflict produces a *selected* value
in a separate column, with the losing value, the rule and the reason preserved
next to it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, asdict
from datetime import timedelta
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from .lineage import LineageRecorder, stable_id

log = logging.getLogger(__name__)

# Which precedence tier each document class belongs to.
DOC_CLASS_PRECEDENCE = {
    "fuel_statement_consolidated": "vendor_account_statement",
    "fuel_receipt_retail": "original_transaction_receipt",
    "fuel_receipt_cardlock": "original_transaction_receipt",
    "fuel_receipt_prepay": "original_transaction_receipt",
    "distance_log_scanned": "carrier_distance_log_scanned",
    "distance_log_structured": "carrier_distance_log_spreadsheet",
}


@dataclass
class Conflict:
    conflict_id: str
    subject: str
    field_name: str
    source_a: str
    value_a: Optional[str]
    source_b: str
    value_b: Optional[str]
    selected_value: Optional[str]
    selected_source: Optional[str]
    decision_method: str
    decision_reason: str
    decision_confidence: str

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _rank_of(doc_class: str, marking: Optional[str], cfg) -> Tuple[int, str]:
    tier = DOC_CLASS_PRECEDENCE.get(doc_class, "derived_or_inferred")
    m = str(marking or "").upper()
    if "DUPLICATE" in m or "PREAUTH" in m:
        tier = "reprint_or_preauth_receipt"
    ladder = {x["id"]: x for x in cfg["reconciliation"]["source_precedence"]}
    return ladder[tier]["rank"], tier


# --------------------------------------------------------------------------
# ambiguity resolution
# --------------------------------------------------------------------------

def resolve_ambiguous_trip_dates(trips: pd.DataFrame, fuel: pd.DataFrame, cfg,
                                 lineage: LineageRecorder) -> List[Conflict]:
    """Resolve day-month ambiguity using independent fuel evidence.

    A trip dated 03-06-2016 could be 3 June or 6 March. If a fuel receipt from a
    place on that route exists on exactly one of the two candidate dates, the
    receipt settles it: the receipt is third-party evidence and the log is not.
    If both or neither match, the date stays ambiguous.
    """
    out: List[Conflict] = []
    if fuel.empty:
        return out
    fuel_by_date = fuel.dropna(subset=["transaction_date"]).groupby("transaction_date")

    for idx, r in trips.iterrows():
        cands = r.get("trip_date_candidates") or []
        if len(cands) < 2:
            continue
        hits = []
        for c in cands:
            if c not in fuel_by_date.groups:
                continue
            grp = fuel_by_date.get_group(c)
            route_jurs = {r.get("origin_jurisdiction"), r.get("destination_jurisdiction")}
            if grp["jurisdiction"].isin([j for j in route_jurs if j]).any():
                hits.append((c, grp))

        rid = r["trip_record_id"]
        if len(hits) == 1:
            chosen, grp = hits[0]
            doc = grp["source_document_id"].iloc[0]
            city = grp["city"].iloc[0]
            trips.at[idx, "trip_date"] = chosen
            trips.at[idx, "date_resolution"] = "resolved_by_fuel_evidence"
            trips.at[idx, "trip_date_flags"] = [f for f in (r.get("trip_date_flags") or [])
                                                if f != "ambiguous_date_format"] + ["date_resolved_from_second_source"]
            lineage.record(rid, "reconciliation", "ambiguity_resolved", "trip_date",
                           r.get("trip_date"), chosen, "RC-DATE-01",
                           f"fuel receipt {doc} at {city} dated {chosen} supports this reading")
            out.append(Conflict(
                conflict_id=stable_id("cf", rid, "trip_date"),
                subject=rid, field_name="trip_date",
                source_a="carrier_distance_log_spreadsheet", value_a=str(r.get("trip_date_raw")),
                source_b="original_transaction_receipt", value_b=f"{doc} dated {chosen}",
                selected_value=str(chosen), selected_source="original_transaction_receipt",
                decision_method="corroboration_by_independent_document",
                decision_reason=(f"Printed date {r.get('trip_date_raw')} reads as either "
                                 f"{' or '.join(str(c) for c in cands)}. A fuel receipt at {city} "
                                 f"({grp['jurisdiction'].iloc[0]}) exists on {chosen} and on no other "
                                 f"candidate date, and that jurisdiction is on this trip's route."),
                decision_confidence="moderate"))
        else:
            reason = ("no fuel evidence on either candidate date" if not hits
                      else "fuel evidence exists on more than one candidate date")
            lineage.record(rid, "reconciliation", "ambiguity_unresolved", "trip_date",
                           r.get("trip_date_raw"), None, "RC-DATE-01", reason)
            out.append(Conflict(
                conflict_id=stable_id("cf", rid, "trip_date"),
                subject=rid, field_name="trip_date",
                source_a="carrier_distance_log_spreadsheet", value_a=str(r.get("trip_date_raw")),
                source_b="none", value_b=None,
                selected_value=None, selected_source=None,
                decision_method="left_unresolved",
                decision_reason=(f"Printed date {r.get('trip_date_raw')} reads as either "
                                 f"{' or '.join(str(c) for c in cands)} and {reason}. "
                                 f"Recorded as ambiguous rather than defaulted to a locale."),
                decision_confidence="none"))
    return out


# --------------------------------------------------------------------------
# conflicting evidence between documents
# --------------------------------------------------------------------------

def detect_fuel_conflicts(fuel: pd.DataFrame, flags: pd.DataFrame, cfg,
                          lineage: LineageRecorder) -> List[Conflict]:
    """Compare documents that describe economically identical transactions.

    Two receipts printing the same litres, unit price and total are describing
    the same purchase or one is a copy of the other. Where their descriptive
    fields disagree, precedence decides which is carried forward, and the
    reasoning is written down field by field.
    """
    out: List[Conflict] = []
    near = flags[flags["code"] == "near_duplicate_transaction"]["record_id"].unique() if not flags.empty else []
    if len(near) == 0:
        return out
    grp = fuel[fuel["fuel_record_id"].isin(near)].copy()
    key = grp.apply(lambda r: (round(r["litres"], 3), round(r["total_cost"], 2)), axis=1)
    grp["_k"] = key.map(str)

    for _, pair in grp.groupby("_k"):
        if len(pair) != 2:
            continue
        ranked = []
        for _, r in pair.iterrows():
            rank, tier = _rank_of(r["document_class"], r.get("receipt_marking"), cfg)
            # A vendor tax registration that does not have the CRA nine-digit
            # shape is the strongest single signal that a receipt is not what it
            # claims to be, so it demotes the document below its class default.
            gst_digits = "".join(ch for ch in str(r.get("gst_number") or "") if ch.isdigit())
            valid_gst = len(gst_digits) == 9
            ranked.append((rank + (0 if valid_gst else 2), tier, valid_gst, r))
        ranked.sort(key=lambda x: x[0])
        (_, win_tier, win_gst, win), (_, lose_tier, lose_gst, lose) = ranked[0], ranked[1]

        # Compare what the documents actually print, not the standardized values.
        # Normalization resolves "Lankey" to "Langley, BC" on both records, so
        # comparing normalized fields would hide the very disagreement that makes
        # this pair worth looking at.
        for field in ("vendor_name", "vendor_address", "city", "phone", "gst_number",
                      "transaction_date", "postal_code"):
            raw_field = f"{field}_raw"
            col = raw_field if raw_field in win.index else field
            a, b = win.get(col), lose.get(col)
            if pd.isna(a) and pd.isna(b):
                continue
            if str(a) == str(b):
                continue
            reason = (
                f"{win['source_document_id']} carries a tax registration number of the correct "
                f"nine-digit form and {lose['source_document_id']} does not, so the former is "
                f"treated as the reliable description of this transaction."
                if win_gst and not lose_gst else
                f"{win['source_document_id']} sits higher on the source precedence ladder "
                f"({win_tier}) than {lose['source_document_id']} ({lose_tier})."
            )
            out.append(Conflict(
                conflict_id=stable_id("cf", win["fuel_record_id"], lose["fuel_record_id"], field),
                subject=f"{win['source_document_id']} vs {lose['source_document_id']}",
                field_name=field,
                source_a=win["source_document_id"], value_a=None if pd.isna(a) else str(a),
                source_b=lose["source_document_id"], value_b=None if pd.isna(b) else str(b),
                selected_value=None if pd.isna(a) else str(a),
                selected_source=win["source_document_id"],
                decision_method="source_precedence_with_identifier_validation",
                decision_reason=reason,
                decision_confidence="high" if win_gst and not lose_gst else "moderate"))
            lineage.record(lose["fuel_record_id"], "reconciliation", "value_superseded", field,
                           b, a, "RC-PREC-01", reason)
    return out


# --------------------------------------------------------------------------
# fuel to trip matching
# --------------------------------------------------------------------------

def match_fuel_to_trips(fuel: pd.DataFrame, trips: pd.DataFrame, cfg) -> pd.DataFrame:
    """Link a fuel purchase to travel that could plausibly have consumed it.

    IFTA does not require one purchase per trip, so a purchase with no matching
    trip is not itself a violation. It is, however, the signal that either the
    distance record or the fuel record is incomplete, which is what makes it
    worth measuring.

    Matching is deliberately loose: same jurisdiction, within a configurable
    number of days. A tighter rule would manufacture false gaps out of ordinary
    operating patterns.
    """
    window = int(cfg["reconciliation"]["match_window_days"])
    need_jur = bool(cfg["reconciliation"]["match_requires_jurisdiction"])
    rows: List[Dict[str, Any]] = []

    trips_dated = trips.dropna(subset=["trip_date"]).copy()
    for _, f in fuel.iterrows():
        fdate, fjur = f.get("transaction_date"), f.get("jurisdiction")
        if pd.isna(fdate):
            rows.append({"fuel_record_id": f["fuel_record_id"], "trip_record_id": None,
                         "match_status": "unmatchable_no_date", "day_offset": None})
            continue
        lo, hi = fdate - timedelta(days=window), fdate + timedelta(days=window)
        cand = trips_dated[(trips_dated["trip_date"] >= lo) & (trips_dated["trip_date"] <= hi)]
        if need_jur and fjur:
            in_jur = cand.apply(
                lambda t: (t.get("origin_jurisdiction") == fjur) or (t.get("destination_jurisdiction") == fjur)
                or bool(pd.notna(t.get(f"km_{fjur}")) and float(t.get(f"km_{fjur}")) > 0), axis=1)
            cand = cand[in_jur] if len(cand) else cand
        if cand.empty:
            rows.append({"fuel_record_id": f["fuel_record_id"], "trip_record_id": None,
                         "match_status": "no_matching_trip", "day_offset": None})
        else:
            best = cand.assign(_off=(cand["trip_date"] - fdate).abs()).sort_values("_off").iloc[0]
            rows.append({"fuel_record_id": f["fuel_record_id"], "trip_record_id": best["trip_record_id"],
                         "match_status": "matched", "day_offset": (best["trip_date"] - fdate).days})
    df = pd.DataFrame(rows)
    log.info("fuel to trip matching: %s", df["match_status"].value_counts().to_dict())
    return df


def cross_source_support(fuel: pd.DataFrame, trips: pd.DataFrame, matches: pd.DataFrame,
                         flags: pd.DataFrame) -> pd.DataFrame:
    """Score how much independent evidence stands behind each record.

    This is the component of confidence that no single document can earn on its
    own. A receipt that reconciles internally *and* lines up with a trip in the
    same jurisdiction is worth more than one that only reconciles internally.
    """
    codes = (flags.groupby("record_id")["code"].apply(set).to_dict() if not flags.empty else {})
    rows: List[Dict[str, Any]] = []

    matched = matches.set_index("fuel_record_id")["match_status"].to_dict() if not matches.empty else {}
    for _, r in fuel.iterrows():
        rid = r["fuel_record_id"]
        c = codes.get(rid, set())
        score, notes = 30.0, ["no independent corroboration available"]
        if "statement_total_reconciled" in c or "carbon_charge_reconciled" in c:
            score, notes = 100.0, ["line items reconcile to totals declared elsewhere on the same document"]
        elif matched.get(rid) == "matched":
            score, notes = 85.0, ["a trip in the same jurisdiction is recorded within the matching window"]
        elif matched.get(rid) == "no_matching_trip":
            score, notes = 35.0, ["no trip in the same jurisdiction within the matching window"]
        elif matched.get(rid) == "unmatchable_no_date":
            score, notes = 20.0, ["record has no usable date, so it cannot be corroborated at all"]
        if "near_duplicate_transaction" in c or "duplicate_invoice" in c:
            score = min(score, 15.0)
            notes.append("another document carries identical transaction values, so the two contradict each other")
        if "vendor_identifier_conflict" in c:
            score = min(score, 10.0)
            notes.append("vendor tax registration does not match the form used elsewhere by this vendor")
        rows.append({"record_id": rid, "record_kind": "fuel_purchase",
                     "cross_source_support": score, "cross_source_note": "; ".join(notes)})

    fuel_matched_trips = set(matches["trip_record_id"].dropna()) if not matches.empty else set()
    for _, r in trips.iterrows():
        rid = r["trip_record_id"]
        c = codes.get(rid, set())
        if rid in fuel_matched_trips:
            score, note = 85.0, "a fuel purchase in the same jurisdiction supports this trip"
        elif r.get("has_jurisdiction_detail"):
            score, note = 55.0, "odometer chain is continuous with adjacent rows but no fuel evidence supports it"
        else:
            score, note = 30.0, "no jurisdiction detail and no fuel evidence supports this trip"
        if "duplicate_source_page" in c or "duplicate_trip" in c:
            score = min(score, 15.0)
            note += "; the same trip appears on more than one sheet"
        if "date_resolved_from_second_source" in (r.get("trip_date_flags") or []):
            score = max(score, 70.0)
            note += "; date confirmed against an independent fuel receipt"
        rows.append({"record_id": rid, "record_kind": "trip",
                     "cross_source_support": score, "cross_source_note": note})
    return pd.DataFrame(rows)
