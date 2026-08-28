"""Audit risk scoring.

Confidence and risk answer different questions and are deliberately kept apart:

  confidence  how much do we trust what this record says
  risk        how strongly does what it says warrant an auditor's attention

They must not be merged. A pristine, fully reconciled receipt can describe a
purchase that has no business being in an IFTA claim, and that record should
score high risk and high confidence at the same time. Conversely a barely
readable slip is a data problem, not evidence of wrongdoing.

The score is a weighted sum of six components, each capped at 100. It is
presented as a review priority, never as a probability of fraud, because there
is no labelled outcome data that would justify the latter.

Every point a record scores is accompanied by the rule that awarded it, so a
score can be argued with rather than merely believed.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Set

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)

# Which quality rule feeds which risk component, and how many points it carries
# within that component. Points are capped at 100 per component before weighting.
RISK_RULES: Dict[str, Dict[str, int]] = {
    "duplicate_evidence": {
        "duplicate_invoice": 100,
        "near_duplicate_transaction": 90,
        "duplicate_source_page": 85,
        "duplicate_trip": 70,
        "duplicate_receipt_marking": 60,
    },
    "fuel_distance_coherence": {
        "implausible_fuel_volume": 90,
        "distance_below_geographic_minimum": 85,
        "odometer_distance_mismatch": 80,
        "fuel_type_atypical_for_qualified_vehicle": 45,
        "volume_consistent_with_light_vehicle": 45,
        "route_distance_implausible": 40,
        "route_distance_inconsistency": 35,
        "distance_exceeds_daily_maximum": 30,
        "arithmetic_mismatch_total": 30,
    },
    "jurisdiction_integrity": {
        "impossible_jurisdiction_allocation": 100,
        "jurisdiction_sum_mismatch": 80,
        "missing_jurisdiction_segment": 70,
        "missing_jurisdiction_detail": 55,
        "route_continuity_break": 45,
        "odometer_regression": 45,
    },
    "evidence_gap": {
        "missing_litres_quantity": 90,
        "missing_transaction_date": 70,
        "missing_trip_date": 70,
        "preauth_only_evidence": 45,
        "missing_litres_document_format": 40,
        "field_annotated_on_source": 40,
        "vendor_identifier_conflict": 80,
        "contact_detail_implausible": 30,
        "unit_label_inconsistent": 25,
    },
    # Graded rather than binary. A rule that fires on almost every record adds a
    # constant to every score and separates nothing, which is worse than useless
    # in a ranking. What does vary is how far short of identification a record
    # falls: a named unit number, an odometer chain that at least ties rows to one
    # continuous vehicle, or nothing at all.
    "entity_attribution": {
        "no_vehicle_id_and_no_odometer_chain": 100,
        "vehicle_inferred_from_odometer_chain_only": 50,
    },
}

# Human-readable phrasing for each rule, used in the auditor-facing output.
RULE_NARRATIVE = {
    "duplicate_invoice": "the same purchase appears on more than one document",
    "near_duplicate_transaction": "another receipt shows identical litres, price and total on a different date",
    "duplicate_source_page": "this log sheet was submitted twice",
    "duplicate_trip": "the same trip appears on more than one log row",
    "duplicate_receipt_marking": "the receipt is a reprint marked DUPLICATE",
    "implausible_fuel_volume": "the volume is larger than a truck's tanks can hold",
    "distance_below_geographic_minimum": "the distance claimed is shorter than the straight line between the two places",
    "odometer_distance_mismatch": "the distance claimed does not match the odometer readings",
    "fuel_type_atypical_for_qualified_vehicle": "the fuel is gasoline, not the diesel a qualified tractor uses",
    "volume_consistent_with_light_vehicle": "the fill is the size of a car tank, not a truck tank",
    "route_distance_implausible": "the distance is far from what this route normally covers",
    "route_distance_inconsistency": "the carrier reports very different distances for the same route",
    "distance_exceeds_daily_maximum": "the day's distance exceeds legal driving hours",
    "arithmetic_mismatch_total": "the printed litres, price and total do not multiply out",
    "impossible_jurisdiction_allocation": "distance is claimed in a province the trip never entered",
    "jurisdiction_sum_mismatch": "the distances by province do not add up to the trip total",
    "missing_jurisdiction_segment": "a province the trip passed through has no distance recorded",
    "missing_jurisdiction_detail": "the log records no distance by province at all",
    "route_continuity_break": "the trip starts somewhere other than where the last one ended",
    "odometer_regression": "the odometer goes backwards",
    "missing_litres_quantity": "the receipt records dollars but no litres, so no credit can be calculated",
    "missing_transaction_date": "the purchase has no readable date",
    "missing_trip_date": "the trip has no date, so it cannot be placed in a reporting period",
    "preauth_only_evidence": "this is a pre-authorisation slip, not a completed sale",
    "missing_litres_document_format": "this receipt format does not print a litre quantity",
    "field_annotated_on_source": "the date and price on the paper receipt are covered by highlighter",
    "vendor_identifier_conflict": "the vendor tax number is not in the form this vendor uses elsewhere",
    "contact_detail_implausible": "the phone number does not belong to the province printed on the receipt",
    "unit_label_inconsistent": "the receipt prices per gallon but measures in litres",
    "no_vehicle_id_and_no_odometer_chain": "there is no vehicle number and no odometer chain, so this cannot be tied to any particular truck",
    "vehicle_inferred_from_odometer_chain_only": "there is no vehicle number; the truck is inferred only from an unbroken odometer sequence",
    "fuel_without_travel_evidence": "fuel was bought but no travel is recorded around that date",
}


# Components that represent something wrong with the record itself, as opposed to
# a limitation on what can be concluded from it.
SEVERITY_COMPONENTS = ("duplicate_evidence", "fuel_distance_coherence",
                       "jurisdiction_integrity", "evidence_gap")


def _component_score(codes: Set[str], table: Dict[str, int]) -> tuple:
    """Highest-severity contributor sets the level; additional ones add a little.

    A record with three duplicate-related problems is worse than one with a
    single problem, but not three times worse, so extra contributors are damped.
    """
    hits = [(c, table[c]) for c in codes if c in table]
    if not hits:
        return 0.0, []
    hits.sort(key=lambda x: -x[1])
    score = float(hits[0][1])
    for _, pts in hits[1:]:
        score += pts * 0.25
    return min(100.0, score), [c for c, _ in hits]


def score_records(records: pd.DataFrame, id_col: str, kind: str, flags: pd.DataFrame,
                  features: pd.DataFrame, iso: pd.DataFrame, stats: pd.DataFrame,
                  confidence: pd.DataFrame, cfg) -> pd.DataFrame:
    w = cfg["risk"]["weights"]
    bands = cfg["risk"]["bands"]
    conf_moderate = cfg["confidence"]["bands"]["moderate"]

    codes_by_rec = flags.groupby("record_id")["code"].apply(set).to_dict() if not flags.empty else {}
    iso_by_rec = iso.set_index("record_id")["isolation_forest_score"].to_dict() if not iso.empty else {}
    stat_hits = (stats.groupby("record_id")["feature"].apply(list).to_dict() if not stats.empty else {})
    conf_by_rec = confidence.set_index("record_id") if not confidence.empty else pd.DataFrame()
    feat = features.set_index("record_id") if not features.empty else pd.DataFrame()

    rows: List[Dict[str, Any]] = []
    for _, r in records.iterrows():
        rid = r[id_col]
        codes: Set[str] = set(codes_by_rec.get(rid, set()))

        # Coverage gaps come from the feature table rather than the rule engine,
        # because whether a purchase has matching travel is a property of the
        # whole dataset, not of the single document.
        if rid in feat.index:
            f = feat.loc[rid]
            if bool(f.get("fuel_without_travel_evidence", False)):
                codes.add("fuel_without_travel_evidence")
            # "travel without fuel" is deliberately not a per-record risk driver.
            # A carrier does not buy fuel on every trip, so at trip grain it fires
            # on most rows and means nothing. It is reported at period and
            # jurisdiction grain instead, where a coverage gap is real.
            if f.get("attribution_level"):
                codes.add(str(f["attribution_level"]))

        gap_table = dict(RISK_RULES["evidence_gap"])
        gap_table["fuel_without_travel_evidence"] = 60

        comp: Dict[str, float] = {}
        reasons: Dict[str, List[str]] = {}
        for name, table in (("duplicate_evidence", RISK_RULES["duplicate_evidence"]),
                            ("fuel_distance_coherence", RISK_RULES["fuel_distance_coherence"]),
                            ("jurisdiction_integrity", RISK_RULES["jurisdiction_integrity"]),
                            ("evidence_gap", gap_table),
                            ("entity_attribution", RISK_RULES["entity_attribution"])):
            comp[name], reasons[name] = _component_score(codes, table)

        iso_score = float(iso_by_rec.get(rid, 0.0))
        n_stat = len(stat_hits.get(rid, []))
        comp["statistical_outlier"] = min(100.0, max(iso_score, 40.0 * n_stat))
        reasons["statistical_outlier"] = stat_hits.get(rid, [])

        # A plain weighted average cannot express audit risk. Because no component
        # carries more than 25 of the 100 weight, a record with one confirmed
        # duplicate invoice and nothing else could never rise above 25, which
        # would rank a proven double claim as routine.
        #
        # So the score combines two ideas: how bad the single worst problem is,
        # and how many different areas are affected. One serious finding is enough
        # to warrant review, and several compounding ones are worse still.
        #
        # Attribution and statistical rank are excluded from the severity term.
        # Neither is evidence of a problem with this record: one is a limit on
        # what can be concluded, the other is a position in a distribution. They
        # contribute through breadth only.
        severity = max(comp[k] for k in SEVERITY_COMPONENTS)
        breadth = sum(w[k] * v for k, v in comp.items()) / 100.0
        total = 0.65 * severity + 0.35 * breadth
        band = "high" if total >= bands["high"] else "medium" if total >= bands["medium"] else "routine"

        conf_score = float(conf_by_rec.loc[rid, "confidence_score"]) if rid in conf_by_rec.index else None
        conf_band = conf_by_rec.loc[rid, "confidence_band"] if rid in conf_by_rec.index else None

        # The action depends on both axes. This is the step that stops a low
        # confidence record being reported as suspicious behaviour when the real
        # problem is that nobody can read it yet.
        if band == "high" and conf_score is not None and conf_score >= conf_moderate:
            action = "investigate_business_behaviour"
        elif band == "high":
            action = "verify_source_document_first"
        elif conf_score is not None and conf_score < conf_moderate:
            action = "data_remediation"
        else:
            action = "routine"

        narrative = [RULE_NARRATIVE.get(c, c) for c in sorted(codes) if c in RULE_NARRATIVE]
        rows.append({
            "record_id": rid, "record_kind": kind,
            "source_document_id": r.get("source_document_id"),
            **{f"risk_{k}": round(v, 1) for k, v in comp.items()},
            "risk_worst_component": round(severity, 1), "risk_breadth": round(breadth, 1),
            "risk_score": round(total, 1), "risk_band": band,
            "confidence_score": conf_score, "confidence_band": conf_band,
            "recommended_action": action,
            "triggered_rules": ",".join(sorted(c for c in codes if c in RULE_NARRATIVE)),
            "risk_narrative": "; ".join(narrative[:6]),
            "isolation_forest_score": iso_score or None,
            "statistical_outlier_features": ",".join(stat_hits.get(rid, [])) or None,
        })
    return pd.DataFrame(rows)


def entity_rollup(risk: pd.DataFrame, records: Dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Aggregate record risk to the entities the evidence can actually support.

    There is no VIN or unit number anywhere in the distance evidence, so a
    per-vehicle roll-up would be an invention. What the data does support is the
    operation each document set describes: the scanned log is one continuous
    odometer chain, and the spreadsheet is a separate set of movements with no
    shared identifier. Those are the entities used here, and the naming makes
    clear they are document groupings rather than identified vehicles.
    """
    trips = records.get("trips", pd.DataFrame())
    fuel = records.get("fuel", pd.DataFrame())

    def entity_of(rid: str) -> Optional[str]:
        if not trips.empty and rid in set(trips["trip_record_id"]):
            row = trips[trips["trip_record_id"] == rid].iloc[0]
            if row["source_system"] == "distance_log_2_scanned":
                return "OPS-A: continuous-odometer operation (scanned IFTA log, Jan-Jun 2022)"
            return "OPS-B: unattributed movements (spreadsheet distance log)"
        if not fuel.empty and rid in set(fuel["fuel_record_id"]):
            row = fuel[fuel["fuel_record_id"] == rid].iloc[0]
            return ("OPS-C: commercial fuel account (co-op and cardlock diesel)"
                    if row.get("fuel_type") == "DIESEL"
                    else "OPS-D: retail gasoline purchases on a commercial log")
        return None

    df = risk.copy()
    df["entity"] = df["record_id"].map(entity_of)
    df = df.dropna(subset=["entity"])
    agg = df.groupby("entity").agg(
        records=("record_id", "count"),
        high_risk_records=("risk_band", lambda s: int((s == "high").sum())),
        mean_risk=("risk_score", "mean"),
        max_risk=("risk_score", "max"),
        mean_confidence=("confidence_score", "mean"),
        needs_verification=("recommended_action",
                            lambda s: int((s == "verify_source_document_first").sum())),
    ).reset_index()
    agg["mean_risk"] = agg["mean_risk"].round(1)
    agg["max_risk"] = agg["max_risk"].round(1)
    agg["mean_confidence"] = agg["mean_confidence"].round(1)
    return agg.sort_values("mean_risk", ascending=False).reset_index(drop=True)
