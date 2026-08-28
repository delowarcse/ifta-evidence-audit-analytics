"""Grouping scored records into distinct audit findings.

A record-level risk table is the wrong thing to hand an auditor. The January log
sheet in this evidence was submitted twice, which produced thirty-four high
scoring rows describing a single problem. Ranked by record, that one issue fills
the entire priority list and hides everything else.

So records are clustered into findings. A finding is one thing an auditor would
actually go and do something about, with all the records it touches attached to
it, the quantity at stake where that can be computed, and an explicit statement
of what the analysis cannot determine.

Ranking is by finding severity, not by how many rows a problem happens to span.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, asdict, field
from typing import Any, Callable, Dict, List, Optional

import pandas as pd

log = logging.getLogger(__name__)


@dataclass
class Finding:
    finding_id: str
    title: str
    category: str
    severity: str
    affected_records: List[str] = field(default_factory=list)
    source_documents: List[str] = field(default_factory=list)
    record_count: int = 0
    max_risk_score: float = 0.0
    mean_confidence: float = 0.0
    quantified_impact: str = ""
    what_we_observed: str = ""
    why_it_is_unusual: str = ""
    supporting_evidence: str = ""
    what_we_cannot_determine: str = ""
    recommended_action: str = ""
    finding_class: str = "case"
    integrity_concern: bool = False
    km_at_stake: float = 0.0
    litres_at_stake: float = 0.0
    finding_priority_score: float = 0.0

    def as_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["affected_records"] = ",".join(self.affected_records[:40])
        d["source_documents"] = ",".join(sorted(set(self.source_documents)))
        return d


# Severity weight used to rank findings. Judgement, not arithmetic: these are
# ordered by what an IFTA auditor can act on and recover, which is not the same
# as how many rows the problem spans.
SEVERITY_WEIGHT = {"critical": 100.0, "high": 75.0, "medium": 50.0, "low": 25.0}

# Findings split into two kinds, and they are not ranked against each other.
#   case      a specific set of evidence an auditor can go and test
#   systemic  a control weakness across the whole submission, which is a
#             recommendation to the carrier rather than a case to investigate
# Mixing them would let "no vehicle identifier anywhere" occupy a slot in the top
# three, where it displaces something an auditor can actually act on this week.
FINDING_CLASS_CASE = "case"
FINDING_CLASS_SYSTEMIC = "systemic"


def _jur_km_sum(row: pd.Series, columns) -> float:
    """Sum the jurisdiction distance columns of one row.

    Written out rather than inlined because `float(value or 0)` looks correct and
    is not: a NaN is truthy, so it passes straight through `or` and poisons the
    total.
    """
    total = 0.0
    for c in columns:
        if not c.startswith("km_"):
            continue
        v = row.get(c)
        if pd.notna(v):
            total += float(v)
    return total


def _agg(risk: pd.DataFrame, ids: List[str]) -> Dict[str, float]:
    sub = risk[risk["record_id"].isin(ids)]
    if sub.empty:
        return {"max_risk": 0.0, "mean_conf": 0.0}
    return {"max_risk": float(sub["risk_score"].max()),
            "mean_conf": float(sub["confidence_score"].dropna().mean() or 0.0)}


def build_findings(risk: pd.DataFrame, flags: pd.DataFrame, trips: pd.DataFrame,
                   fuel: pd.DataFrame, features: Dict[str, pd.DataFrame], cfg) -> pd.DataFrame:
    """Assemble the finding set from scored records and quality flags."""
    out: List[Finding] = []
    by_code = flags.groupby("code")["record_id"].apply(list).to_dict() if not flags.empty else {}
    t = trips.set_index("trip_record_id")
    f = fuel.set_index("fuel_record_id")

    def docs_for(ids: List[str]) -> List[str]:
        d = []
        for i in ids:
            if i in t.index:
                d.append(str(t.loc[i, "source_document_id"]))
            elif i in f.index:
                d.append(str(f.loc[i, "source_document_id"]))
        return d

    def add(fid, title, category, severity, ids, km_at_stake=0.0, litres_at_stake=0.0,
            finding_class=FINDING_CLASS_CASE, integrity_concern=False, **kw) -> None:
        # Sorted so a rerun emits the same order; set iteration order is not
        # stable across processes and would otherwise make diffs look like changes.
        ids = sorted({i for i in ids if i})
        if not ids:
            return
        a = _agg(risk, ids)
        # Priority blends four things an auditor would actually weigh: how serious
        # the issue is, how much distance or fuel is at stake, how strongly the
        # underlying records scored, and how much the data can be trusted. The
        # magnitude term is log-scaled so a 13,000 km duplication outranks a 500 km
        # one without swamping a small but serious integrity problem.
        magnitude = math.log10(1 + km_at_stake + litres_at_stake * 3) / 5.0 * 100
        # Evidence that appears altered rather than merely wrong is escalated. A
        # clerical duplication is corrected and the file moves on; a document that
        # looks falsified changes the audit itself, widening scope and opening
        # penalty and referral questions. Magnitude alone would rank it below a
        # larger but innocent error, which is not how an audit branch triages.
        score = (0.40 * SEVERITY_WEIGHT[severity]
                 + 0.22 * min(100.0, magnitude)
                 + 0.18 * a["max_risk"]
                 + 0.10 * a["mean_conf"]
                 + 0.10 * (100.0 if integrity_concern else 0.0))
        out.append(Finding(
            finding_id=fid, title=title, category=category, severity=severity,
            affected_records=ids, source_documents=docs_for(ids), record_count=len(ids),
            max_risk_score=round(a["max_risk"], 1), mean_confidence=round(a["mean_conf"], 1),
            finding_class=finding_class, integrity_concern=integrity_concern,
            km_at_stake=round(km_at_stake, 1), litres_at_stake=round(litres_at_stake, 1),
            finding_priority_score=round(score, 1), **kw))

    # -- F-01 duplicated log sheet ----------------------------------------
    ids = by_code.get("duplicate_source_page", [])
    if ids:
        sub = t.loc[[i for i in ids if i in t.index]]
        pages = sorted(sub["source_document_id"].unique())
        dup_km = sub[sub["source_document_id"] == pages[-1]]["distance_km"].sum()
        dup_fuel = sum(sub[sub["source_document_id"] == pages[-1]][c].sum(skipna=True)
                       for c in sub.columns if c.startswith("fuel_") and c != "fuel_record_id")
        add("F-01", "An entire monthly distance log sheet was submitted twice",
            "duplicate_evidence", "critical", ids,
            km_at_stake=float(dup_km), litres_at_stake=float(dup_fuel),
            quantified_impact=f"{dup_km:,.0f} km and {dup_fuel:,.0f} litres counted twice",
            what_we_observed=(f"Pages {pages[0]} and {pages[-1]} of the scanned distance log are the same "
                              f"January 2022 sheet. All {len(sub) // 2} rows match on date, start odometer, "
                              f"end odometer, distance and jurisdiction split."),
            why_it_is_unusual=("Distance is the denominator of every IFTA calculation. A month counted twice "
                               "inflates total distance, which changes the jurisdiction shares and therefore "
                               "the tax owed to each member jurisdiction."),
            supporting_evidence=(f"Identical odometer chain 702,870 to 716,080 on both pages; "
                                 f"{dup_km:,.0f} km duplicated."),
            what_we_cannot_determine=("Whether the sheet was filed twice by mistake or the duplicate distance "
                                      "was actually claimed on the return. The submitted IFTA return is not in "
                                      "this evidence set, so the pipeline cannot tell which."),
            recommended_action=("Compare the January 2022 distance on the filed IFTA return against the single-sheet "
                                "total. If the return used the doubled figure, recalculate the quarter."))

    # -- F-02 near-duplicate fuel receipt / reused trip -------------------
    fuel_ids = by_code.get("near_duplicate_transaction", [])
    trip_ids = [i for i in by_code.get("duplicate_trip", []) if i in t.index
                and t.loc[i, "source_system"] == "distance_log_1_structured"]
    if fuel_ids:
        sub = f.loc[[i for i in fuel_ids if i in f.index]]
        add("F-02", "Two fuel receipts record an identical transaction four years apart, "
                    "matching two distance log rows with identical odometer readings",
            "duplicate_evidence", "critical", fuel_ids + trip_ids,
            km_at_stake=60.0, litres_at_stake=float(sub["litres"].sum(skipna=True)),
            integrity_concern=True,
            quantified_impact=f"{sub['litres'].sum():,.2f} litres and ${sub['total_cost'].sum():,.2f} across the pair",
            what_we_observed=("Two Shell receipts each record 29.230 litres at $1.129 per litre for $33.00, "
                              "one dated 2016-05-04 at Langley BC and one dated 2020-08-23 at a place printed "
                              "as Lankey BC. Two rows in the spreadsheet distance log carry the same odometer "
                              "readings, 41,908 to 41,938, one against each date."),
            why_it_is_unusual=("Fuel transactions do not repeat to three decimal places by chance, and an odometer "
                               "cannot read the same on two dates four years apart. One of each pair is a copy."),
            supporting_evidence=("The 2016 receipt carries Shell's tax registration 137400032RT, which also appears "
                                 "on the Burnaby Shell receipt in this same submission. The 2020 receipt carries "
                                 "62165364653, which is eleven digits and not a valid CRA business number format. "
                                 "It also prints the city as Lankey, the street as 898 Steet, and a telephone "
                                 "area code of 678, which is in the United States, not British Columbia."),
            what_we_cannot_determine=("Whether the 2020 document was altered deliberately or is a poor reproduction. "
                                      "Only the physical document or the vendor's own transaction record can settle that."),
            recommended_action=("Request the original 2020 receipt and ask Shell Canada to confirm whether a "
                                "transaction exists at store 8757387 on 2020-08-23. Confirm which odometer reading "
                                "is genuine against maintenance or inspection records."))

    # -- F-03 unattributed jurisdiction distance --------------------------
    ids = by_code.get("jurisdiction_sum_mismatch", [])
    if ids:
        sub = t.loc[[i for i in ids if i in t.index]]
        # The re-submitted January sheet carries the same defective row twice.
        # Both records are reported, but the kilometres at stake are counted once,
        # otherwise this finding would inherit F-01's duplication.
        unique = sub.drop_duplicates(subset=["trip_date", "start_odometer", "end_odometer", "distance_km"])
        gap = sum(float(r["distance_km"]) - _jur_km_sum(r, unique.columns) for _, r in unique.iterrows())
        rows_desc = "; ".join(f"{r['trip_date']} {r['origin']} to {r['destination']}, "
                              f"{r['distance_km']:.0f} km total but "
                              f"{_jur_km_sum(r, unique.columns):.0f} km allocated"
                              for _, r in unique.iterrows())
        add("F-03", "Distance travelled is not fully allocated to any jurisdiction",
            "jurisdiction_integrity", "critical", ids, km_at_stake=float(gap),
            quantified_impact=f"{gap:,.0f} km travelled but attributed to no jurisdiction",
            what_we_observed=f"{len(unique)} trips report a total distance larger than the sum of their jurisdiction columns: {rows_desc}.",
            why_it_is_unusual=("Every kilometre a qualified vehicle travels must be attributed to the jurisdiction "
                               "it was travelled in. Distance that is reported in the total but not allocated is "
                               "distance no jurisdiction can tax."),
            supporting_evidence="Arithmetic on the log itself: the jurisdiction columns do not sum to the printed total.",
            what_we_cannot_determine=("Which jurisdiction the missing distance belongs to. The log gives no basis "
                                      "for assigning it, and the pipeline does not guess."),
            recommended_action=("Ask the carrier for the trip records behind these three dates and reallocate the "
                                "missing distance. Check whether the same pattern appears in quarters not sampled here."))

    # -- F-04 impossible jurisdiction allocation --------------------------
    ids = by_code.get("impossible_jurisdiction_allocation", [])
    if ids:
        r0 = t.loc[ids[0]]
        add("F-04", "Distance is claimed in a province the trip never entered",
            "jurisdiction_integrity", "critical", ids, integrity_concern=True,
            km_at_stake=float(r0.get("km_BC")) if pd.notna(r0.get("km_BC")) else 0.0,
            quantified_impact=f"{r0.get('km_BC'):,.0f} km attributed to British Columbia on an Alberta-only trip",
            what_we_observed=(f"The trip on {r0['trip_date']} runs from {r0['origin']} to {r0['destination']}. "
                              f"Both places are in Alberta and the route between them does not leave Alberta, "
                              f"yet {r0.get('km_BC'):.0f} of the {r0['distance_km']:.0f} km are recorded as "
                              f"British Columbia distance."),
            why_it_is_unusual=("Moving distance from one jurisdiction to another changes which jurisdiction is owed "
                               "tax. This is the mechanism by which an IFTA return is understated, and here the "
                               "geography makes it impossible rather than merely unlikely."),
            supporting_evidence=("Origin and destination both resolve to Alberta in the reference gazetteer, and "
                                 "the log's own previous and next rows place the vehicle in Alberta on either side."),
            what_we_cannot_determine=("Whether this is a transcription slip on one row or a pattern. Only one row in "
                                      "the sampled period is geographically impossible, but the sample is six months "
                                      "of one operation."),
            recommended_action=("Correct the allocation for this trip and test the full reporting history for "
                                "Alberta-to-Alberta trips carrying out-of-province distance."))

    # -- F-05 odometer contradicts reported distance ----------------------
    ids = sorted(set(by_code.get("odometer_distance_mismatch", [])
                    + by_code.get("distance_below_geographic_minimum", [])))
    if ids:
        sub = t.loc[[i for i in ids if i in t.index]]
        detail = "; ".join(
            f"{r['origin']} to {r['destination']}: odometer moves "
            f"{(r['end_odometer'] - r['start_odometer']):.0f} km but {r['distance_km']:.0f} km is reported"
            for _, r in sub.iterrows() if pd.notna(r.get("start_odometer")))
        overstate = sum(float(r["distance_km"]) - (float(r["end_odometer"]) - float(r["start_odometer"]))
                        for _, r in sub.iterrows() if pd.notna(r.get("start_odometer")))
        add("F-05", "Reported distance contradicts the odometer readings on the same row",
            "distance_integrity", "critical", ids, km_at_stake=abs(float(overstate)),
            quantified_impact=f"net {overstate:,.0f} km difference between odometer movement and reported distance",
            what_we_observed=detail or "Reported distance is shorter than the straight line between the two places.",
            why_it_is_unusual=("The two figures come from the same row of the same document and describe the same "
                               "movement. They cannot both be right, and distance is what IFTA taxes."),
            supporting_evidence="Arithmetic on the log row itself, plus straight-line geography for the endpoints.",
            what_we_cannot_determine=("Which figure is correct. The odometer is normally the stronger evidence, but "
                                      "no vehicle identifier exists to confirm the readings belong to one truck."),
            recommended_action="Obtain the trip sheets or telematics extract for these dates and establish the true distance.")

    # -- F-06 fuel evidence that cannot support a claim -------------------
    ids = (by_code.get("missing_litres_quantity", []) + by_code.get("duplicate_receipt_marking", [])
           + by_code.get("preauth_only_evidence", []) + by_code.get("field_annotated_on_source", []))
    ids = sorted(set(ids))
    if ids:
        add("F-06", "Fuel documents that cannot support a tax credit as submitted",
            "evidence_quality", "high", ids, integrity_concern=True,
            litres_at_stake=float(f.loc[[i for i in ids if i in f.index], "litres"].sum(skipna=True)),
            quantified_impact=f"{len(ids)} of {len(fuel)} fuel records affected",
            what_we_observed=("One receipt records a dollar amount with no litre quantity; one is a reprint the "
                              "vendor marked DUPLICATE; one is a pre-authorisation slip rather than a completed "
                              "sale; and on one the transaction date and unit price are covered by green highlighter."),
            why_it_is_unusual=("IFTA fuel tax credits are calculated from litres purchased in a jurisdiction. A slip "
                               "with no litres supports no credit at all, a reprint may be claimed twice, and a "
                               "pre-authorisation is not proof that fuel was delivered."),
            supporting_evidence="The document markings and the absent fields are printed on the receipts themselves.",
            what_we_cannot_determine=("Whether these were actually claimed. The pipeline sees the evidence bundle, "
                                      "not the return."),
            recommended_action=("Ask for the settled transaction record behind the pre-authorisation, the original "
                                "of the reprint, and a vendor statement showing litres for the prepay slip. "
                                "Ask why two fields on one receipt are obscured."))

    # -- F-07 fuel type inconsistent with a qualified vehicle -------------
    ids = by_code.get("fuel_type_atypical_for_qualified_vehicle", [])
    if ids:
        sub = f.loc[[i for i in ids if i in f.index]]
        add("F-07", "Most fuel evidence is retail gasoline in passenger-vehicle quantities",
            "fuel_distance_coherence", "high", ids, litres_at_stake=float(sub["litres"].sum(skipna=True)),
            quantified_impact=(f"{len(sub)} of {len(fuel)} fuel records, {sub['litres'].sum():,.1f} litres, "
                               f"median fill {sub['litres'].median():.1f} litres"),
            what_we_observed=(f"{len(sub)} of the {len(fuel)} fuel records are gasoline, with fills between "
                              f"{sub['litres'].min():.1f} and {sub['litres'].max():.1f} litres. One was bought at "
                              f"an automobile dealership forecourt. The diesel records in the same bundle run "
                              f"266 to 600 litres."),
            why_it_is_unusual=("A vehicle qualifies for IFTA at 11,797 kg gross weight or three or more axles, and "
                               "vehicles of that class run diesel. A 29 litre gasoline fill is a car. Fuel bought "
                               "for a non-qualified vehicle cannot be claimed against qualified-vehicle distance."),
            supporting_evidence=("Fuel grade and litre quantity printed on each receipt; contrast with the cardlock "
                                 "and co-op diesel receipts in the same submission."),
            what_we_cannot_determine=("Which vehicle each purchase was for. No receipt but one carries a unit number, "
                                      "so the pipeline cannot prove these fills went into a non-qualified vehicle."),
            recommended_action=("Ask the carrier to identify the vehicle for each gasoline purchase and to produce "
                                "its registration and weight. Exclude any purchase for a non-qualified vehicle."))

    # -- F-08 fuel with no corresponding travel ---------------------------
    ff = features.get("fuel_features", pd.DataFrame())
    ids = ff.loc[ff.get("fuel_without_travel_evidence", pd.Series(dtype=bool)).fillna(False), "record_id"].tolist() \
        if not ff.empty else []
    if ids:
        sub = f.loc[[i for i in ids if i in f.index]]
        add("F-08", "Fuel purchases with no distance record anywhere in the submission",
            "evidence_gap", "high", ids, litres_at_stake=float(sub["litres"].sum(skipna=True)),
            quantified_impact=f"{sub['litres'].sum(skipna=True):,.2f} litres, ${sub['total_cost'].sum(skipna=True):,.2f}",
            what_we_observed=(f"{len(sub)} fuel purchases have no trip in the same jurisdiction within the matching "
                              f"window. Four of them are September 2022 line items on a Vermilion co-op statement, "
                              f"and the distance evidence in this submission stops in June 2022."),
            why_it_is_unusual=("Fuel bought in a jurisdiction earns a tax credit there. A credit claimed with no "
                               "corresponding distance is a credit with nothing behind it."),
            supporting_evidence="Date and jurisdiction comparison between the fuel records and every distance record supplied.",
            what_we_cannot_determine=("Whether the distance records simply were not supplied. This is as likely an "
                                      "incomplete submission as a reporting problem, and the two look identical here."),
            recommended_action="Request distance records covering every period in which fuel was purchased, then re-run this comparison.")

    # -- F-09 no vehicle identification, systemic -------------------------
    trip_ids = trips["trip_record_id"].tolist()
    add("F-09", "No vehicle identifier appears anywhere in the distance evidence",
        "entity_attribution", "critical", trip_ids, finding_class=FINDING_CLASS_SYSTEMIC,
        quantified_impact=f"{len(trips)} of {len(trips)} distance records and "
                          f"{int(fuel['vehicle_id'].isna().sum())} of {len(fuel)} fuel records unattributed",
        what_we_observed=("Neither distance log carries a VIN or unit number in any row. Of the fuel documents, only "
                          "one prints a vehicle identifier, and that receipt is the most degraded in the set."),
        why_it_is_unusual=("IFTA reporting is per qualified vehicle. Without an identifier, fuel cannot be matched to "
                           "the vehicle that burned it, per-vehicle fuel economy cannot be computed, and the single "
                           "most effective anomaly test available to an auditor is unavailable."),
        supporting_evidence="The Unit # field is printed but left blank on both cardlock receipts; the log sheets have no such column at all.",
        what_we_cannot_determine=("Almost every per-vehicle question. The scanned log's odometer chain is continuous "
                                  "across six months, which is consistent with one vehicle, but consistency is not proof."),
        recommended_action=("Require unit numbers on distance logs and fuel cards before the next filing period. This "
                            "is the single change that would most improve the evidence."))

    # -- F-10 unverifiable value on a degraded document -------------------
    ids = by_code.get("low_extraction_confidence", [])
    if ids:
        sub = f.loc[[i for i in ids if i in f.index]]
        add("F-10", "A large fuel volume on a document too degraded to verify",
            "extraction_quality", "medium", ids, finding_class=FINDING_CLASS_SYSTEMIC,
            litres_at_stake=float(sub["litres"].sum(skipna=True)),
            quantified_impact=f"{sub['litres'].sum(skipna=True):,.0f} litres of diesel at low reading confidence",
            what_we_observed=("One co-op cardlock receipt reads as 600.000 litres of diesel, but the scan is badly "
                              "degraded: the vendor name is reconstructed from a footer line, the month digit of the "
                              "date is lost, and reading confidence on the litre value is 57."),
            why_it_is_unusual=("600 litres is large enough to matter and uncertain enough that it should not be relied "
                               "on. This receipt prints no unit price and no total, so there is nothing on the document "
                               "to check the litre figure against."),
            supporting_evidence=("Peer cardlock receipts in the same bundle show 266 and 413 litres of diesel, so 600 is "
                                 "plausible for this channel rather than absurd. The record also carries customer type "
                                 "COMM and the only vehicle identifier in the set."),
            what_we_cannot_determine=("Whether the value is 600.000 or a misread of a smaller figure. Nothing on the "
                                      "document permits an arithmetic check, so this is an extraction question, not a "
                                      "business one, and it must be settled before the record is used either way."),
            recommended_action=("Re-scan the original at higher resolution, or obtain the co-op account statement for "
                                "the period, which will carry the same transaction with a price and a total."))

    # -- F-11 route continuity -------------------------------------------
    ids = by_code.get("route_continuity_break", [])
    if ids:
        sub = t.loc[[i for i in ids if i in t.index]]
        add("F-11", "Trips begin where the previous trip did not end",
            "distance_integrity", "medium", ids,
            quantified_impact=f"{len(sub)} sequence breaks in six months of logs",
            what_we_observed="; ".join(f"{r['trip_date']}: previous trip ended elsewhere, this one starts at {r['origin']}"
                                       for _, r in sub.iterrows()),
            why_it_is_unusual=("The odometer runs continuously across these breaks, so the vehicle did not teleport. "
                               "Either travel happened that was never logged, or a location was recorded wrongly. "
                               "Unlogged travel is unreported distance."),
            supporting_evidence="Destination of each trip compared against the origin of the next, with the odometer chain intact throughout.",
            what_we_cannot_determine="Which of the two explanations applies to each break.",
            recommended_action="Ask the carrier to reconcile these five dates against dispatch records.")

    df = pd.DataFrame([x.as_dict() for x in out])
    if df.empty:
        return df
    return df.sort_values("finding_priority_score", ascending=False).reset_index(drop=True)
