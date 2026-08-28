"""Feature engineering.

The assessment names four features explicitly plus trend features. Each is built
here, and each carries a stated limitation, because several of them are easy to
misread. Litres per kilometre is the clearest example: fuel is bought when the
tank is empty, not in proportion to the distance just travelled, so the trip-level
ratio is close to meaningless. Computed over a period where the tank starts and
ends in a similar state, the same ratio becomes one of the most reliable numbers
in an IFTA audit. Both are produced, and the period-level one is what feeds risk.

Features are grouped by the grain they are computed at:

  fuel record   one row per fuel purchase
  trip record   one row per trip
  period        one row per vehicle-equivalent per month
  jurisdiction  one row per jurisdiction per month
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from .normalization import Gazetteer, haversine_km

log = logging.getLogger(__name__)


def _safe_div(a: Optional[float], b: Optional[float]) -> Optional[float]:
    """Division that returns None instead of raising or producing infinity.

    Zero and missing denominators are common here (a trip with no distance, a
    month with no fuel), and an infinity silently poisons every downstream
    aggregate it touches.
    """
    if a is None or b is None or pd.isna(a) or pd.isna(b) or b == 0:
        return None
    return float(a) / float(b)


# --------------------------------------------------------------------------
# fuel record level
# --------------------------------------------------------------------------

def fuel_features(fuel: pd.DataFrame, matches: pd.DataFrame, cfg) -> pd.DataFrame:
    """Per-purchase features.

    Limitation that applies to all of them: with no vehicle identifier on any
    receipt but one, a purchase cannot be tied to a specific truck. Every
    per-vehicle interpretation of these numbers is therefore unavailable, which
    is itself one of the findings.
    """
    heavy = cfg["validation"]["heavy_truck"]
    m = matches.set_index("fuel_record_id") if not matches.empty else pd.DataFrame()
    rows: List[Dict[str, Any]] = []

    for _, r in fuel.iterrows():
        rid = r["fuel_record_id"]
        litres, total, ppl = r.get("litres"), r.get("total_cost"), r.get("price_per_litre")

        implied_ppl = _safe_div(total, litres)
        # A printed unit price and one derived from the total are two independent
        # readings of the same fact. Where they disagree, at least one is wrong.
        ppl_delta = (abs(implied_ppl - ppl) if implied_ppl is not None and pd.notna(ppl) else None)

        tank_fraction = _safe_div(litres, heavy["tank_capacity_l_max"])
        match_status = m.loc[rid, "match_status"] if rid in m.index else "unmatched"

        rows.append({
            "record_id": rid,
            "fuel_litres": litres,
            "fuel_cost": total,
            "price_per_litre_printed": ppl,
            "price_per_litre_implied": None if implied_ppl is None else round(implied_ppl, 4),
            "price_per_litre_delta": None if ppl_delta is None else round(ppl_delta, 4),
            "tank_capacity_fraction": None if tank_fraction is None else round(tank_fraction, 3),
            "is_diesel": r.get("fuel_type") == "DIESEL",
            "volume_class": ("heavy_vehicle_scale" if pd.notna(litres) and litres >= 150
                             else "light_vehicle_scale" if pd.notna(litres) else "unknown"),
            "has_trip_within_window": match_status == "matched",
            "fuel_without_travel_evidence": match_status in ("no_matching_trip", "unmatchable_no_date"),
            "attribution_level": ("no_vehicle_id_and_no_odometer_chain"
                                 if pd.isna(r.get("vehicle_id")) else None),
            "purchase_jurisdiction": r.get("jurisdiction"),
            "purchase_month": (r["transaction_date"].strftime("%Y-%m")
                               if pd.notna(r.get("transaction_date")) else None),
        })
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------
# trip record level
# --------------------------------------------------------------------------

def trip_features(trips: pd.DataFrame, matches: pd.DataFrame, cfg) -> pd.DataFrame:
    gaz = Gazetteer(cfg.reference)
    routing = cfg.reference["routing"]
    jur_codes = list(cfg.reference["jurisdictions"].keys())
    matched_trips = set(matches["trip_record_id"].dropna()) if not matches.empty else set()

    # The carrier's own median for a route is the fairest yardstick for that
    # route: it needs no external road network and no assumption about what the
    # distance ought to be.
    routed = trips.dropna(subset=["origin", "destination", "distance_km"])
    route_median = routed.groupby(["origin", "destination"])["distance_km"].median().to_dict()
    route_count = routed.groupby(["origin", "destination"])["distance_km"].size().to_dict()

    rows: List[Dict[str, Any]] = []
    for _, r in trips.iterrows():
        rid = r["trip_record_id"]
        dist = r.get("distance_km")
        oc, dc = gaz.coords(r.get("origin")), gaz.coords(r.get("destination"))

        straight = haversine_km(oc, dc) if (oc and dc) else None
        expected = straight * routing["circuity_factor"] if straight else None
        circuity = _safe_div(dist, expected)

        key = (r.get("origin"), r.get("destination"))
        med = route_median.get(key)
        route_dev = (abs(dist - med) / med if med and pd.notna(dist) and med > 0 else None)

        jur_km = {c: r.get(f"km_{c}") for c in jur_codes}
        jur_fuel = {c: r.get(f"fuel_{c}") for c in jur_codes}
        total_jur_km = sum(v for v in jur_km.values() if pd.notna(v))
        total_jur_fuel = sum(v for v in jur_fuel.values() if pd.notna(v))

        # Trip level litres per kilometre. Reported because the assessment asks
        # for it, but it is dominated by when the driver chose to fill up rather
        # than by how much fuel the trip consumed. The period aggregate is the
        # number that should drive any conclusion.
        lpk_trip = _safe_div(total_jur_fuel or None, dist)

        rows.append({
            "record_id": rid,
            "trip_distance_km": dist,
            "trip_month": r["trip_date"].strftime("%Y-%m") if pd.notna(r.get("trip_date")) else None,
            "trip_dow": r["trip_date"].strftime("%A") if pd.notna(r.get("trip_date")) else None,
            "trip_iso_week": (f"{r['trip_date'].isocalendar()[0]}-W{r['trip_date'].isocalendar()[1]:02d}"
                              if pd.notna(r.get("trip_date")) else None),
            "straight_line_km": None if straight is None else round(straight, 1),
            "expected_road_km": None if expected is None else round(expected, 1),
            "circuity_ratio": None if circuity is None else round(circuity, 3),
            "route_median_km": med,
            "route_observations": route_count.get(key),
            "route_deviation_ratio": None if route_dev is None else round(route_dev, 3),
            "jurisdiction_km_total": total_jur_km or None,
            "jurisdiction_fuel_total": total_jur_fuel or None,
            "unallocated_km": (dist - total_jur_km if pd.notna(dist) and r.get("has_jurisdiction_detail")
                               else None),
            "litres_per_km_trip": None if lpk_trip is None else round(lpk_trip, 4),
            "has_fuel_within_window": rid in matched_trips,
            "travel_without_fuel_evidence": (rid not in matched_trips) and pd.notna(dist),
            # How close this record comes to identifying a vehicle. The scanned log
            # has an unbroken odometer sequence, which at least ties its rows to one
            # continuous vehicle; the spreadsheet has neither identifier nor chain.
            "attribution_level": ("vehicle_inferred_from_odometer_chain_only"
                                  if r.get("source_system") == "distance_log_2_scanned"
                                  else "no_vehicle_id_and_no_odometer_chain"),
            **{f"share_km_{c}": _safe_div(jur_km[c], total_jur_km or None) for c in jur_codes},
        })
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------
# period level, the grain where fuel efficiency is actually meaningful
# --------------------------------------------------------------------------

def period_features(trips: pd.DataFrame, cfg) -> pd.DataFrame:
    """Monthly fuel and distance behaviour for the scanned log.

    Over a month the tank starts and ends in roughly the same state, so purchased
    litres and consumed litres converge and litres per kilometre becomes a fair
    measure of the fleet's actual fuel economy. This is the level at which an
    implausible consumption claim can be defended.
    """
    heavy = cfg["validation"]["heavy_truck"]
    jur_codes = list(cfg.reference["jurisdictions"].keys())

    df = trips[trips["source_system"] == "distance_log_2_scanned"].copy()
    # The re-submitted January sheet would otherwise double that month's totals.
    df = df.drop_duplicates(subset=["trip_date", "start_odometer", "end_odometer",
                                    "distance_km", "origin_raw", "destination_raw"], keep="first")
    if df.empty:
        return pd.DataFrame()

    rows: List[Dict[str, Any]] = []
    for period, grp in df.groupby("reporting_period"):
        km = grp["distance_km"].sum()
        fuel_total = sum(grp[f"fuel_{c}"].sum(skipna=True) for c in jur_codes)
        lpk = _safe_div(fuel_total, km)
        odo_span = (grp["end_odometer"].max() - grp["start_odometer"].min()
                    if grp["start_odometer"].notna().any() else None)
        rows.append({
            "period": period,
            "trips": len(grp),
            "distance_km": km,
            "odometer_span_km": odo_span,
            "distance_vs_odometer_delta_km": (km - odo_span) if odo_span is not None else None,
            "fuel_litres": fuel_total,
            "litres_per_km": None if lpk is None else round(lpk, 4),
            "litres_per_100km": None if lpk is None else round(lpk * 100, 1),
            "within_plausible_efficiency": (
                None if lpk is None else bool(heavy["l_per_km_min"] <= lpk <= heavy["l_per_km_max"])),
            **{f"km_{c}": grp[f"km_{c}"].sum(skipna=True) for c in jur_codes},
            **{f"fuel_{c}": grp[f"fuel_{c}"].sum(skipna=True) for c in jur_codes},
        })
    out = pd.DataFrame(rows).sort_values("period").reset_index(drop=True)

    # Month-on-month change in fuel economy. A step change usually means either
    # the reporting practice changed or the vehicle did, and both are worth a look.
    out["litres_per_km_prev"] = out["litres_per_km"].shift(1)
    out["efficiency_change_pct"] = (
        (out["litres_per_km"] - out["litres_per_km_prev"]) / out["litres_per_km_prev"] * 100).round(1)
    return out


def jurisdiction_features(trips: pd.DataFrame, fuel: pd.DataFrame, cfg) -> pd.DataFrame:
    """Fuel bought in a jurisdiction against distance driven in it.

    This ratio is the whole point of IFTA. A carrier pays fuel tax where it buys
    fuel and owes tax where it drives, and the difference is settled between
    jurisdictions. A jurisdiction with substantial distance and no fuel purchases
    is where a jurisdiction is owed money.
    """
    jur_codes = list(cfg.reference["jurisdictions"].keys())
    df = trips[trips["source_system"] == "distance_log_2_scanned"].copy()
    df = df.drop_duplicates(subset=["trip_date", "start_odometer", "end_odometer",
                                    "distance_km", "origin_raw", "destination_raw"], keep="first")
    rows: List[Dict[str, Any]] = []
    for c in jur_codes:
        km = df[f"km_{c}"].sum(skipna=True) if f"km_{c}" in df else 0.0
        litres = df[f"fuel_{c}"].sum(skipna=True) if f"fuel_{c}" in df else 0.0
        receipts = fuel[fuel["jurisdiction"] == c]
        rows.append({
            "jurisdiction": c,
            "distance_km": km,
            "fuel_litres_logged": litres,
            "fuel_litres_receipted": receipts["litres"].sum(skipna=True),
            "receipt_count": len(receipts),
            "litres_per_km": _safe_div(litres, km),
            "km_share": None,
            "fuel_share": None,
            "receipt_coverage_ratio": _safe_div(receipts["litres"].sum(skipna=True), litres or None),
        })
    out = pd.DataFrame(rows)
    tk, tf = out["distance_km"].sum(), out["fuel_litres_logged"].sum()
    out["km_share"] = (out["distance_km"] / tk).round(4) if tk else None
    out["fuel_share"] = (out["fuel_litres_logged"] / tf).round(4) if tf else None
    # Positive means more of the fleet's fuel was bought here than distance driven
    # here, which is the direction that produces a balance owing to somewhere else.
    out["fuel_minus_distance_share"] = (out["fuel_share"] - out["km_share"]).round(4)
    return out.sort_values("distance_km", ascending=False).reset_index(drop=True)


def daily_weekly_monthly_trends(trips: pd.DataFrame) -> Dict[str, pd.DataFrame]:
    """Trend tables at the three grains the assessment asks for."""
    df = trips.dropna(subset=["trip_date"]).copy()
    df = df.drop_duplicates(subset=["trip_date", "start_odometer", "end_odometer",
                                    "distance_km", "origin_raw", "destination_raw"], keep="first")
    if df.empty:
        return {"daily": pd.DataFrame(), "weekly": pd.DataFrame(), "monthly": pd.DataFrame()}
    df["day"] = pd.to_datetime(df["trip_date"])
    daily = (df.groupby(df["day"].dt.date)
             .agg(trips=("trip_record_id", "count"), distance_km=("distance_km", "sum"))
             .reset_index().rename(columns={"day": "date"}))
    weekly = (df.groupby(df["day"].dt.to_period("W").astype(str))
              .agg(trips=("trip_record_id", "count"), distance_km=("distance_km", "sum"))
              .reset_index().rename(columns={"day": "week"}))
    monthly = (df.groupby(df["day"].dt.to_period("M").astype(str))
               .agg(trips=("trip_record_id", "count"), distance_km=("distance_km", "sum"))
               .reset_index().rename(columns={"day": "month"}))
    return {"daily": daily, "weekly": weekly, "monthly": monthly}
