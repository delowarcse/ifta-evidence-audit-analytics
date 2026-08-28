"""End-to-end pipeline.

Stages, in order:

  register    hash every source file
  extract     structured parser and OCR backend
  normalize   standardize, keeping raw values beside normalized ones
  validate    attach quality flags, never repair
  reconcile   resolve ambiguity from evidence, record conflicts, match fuel to trips
  score       record confidence
  features    engineered features at record, period and jurisdiction grain
  detect      robust statistics and unsupervised outlier ranking
  risk        audit risk and recommended action
  publish     write curated Parquet, lineage, and the auditor-facing outputs

Reruns are safe. Record ids are content-derived, so running twice over unchanged
evidence produces the same ids and overwrites rather than accumulates.

    python -m ifta.pipeline --config config/config.yaml
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

import numpy as np
import pandas as pd

from . import features as F
from . import findings as FD
from . import reconciliation as R
from .anomaly import isolation_forest_scores, statistical_outliers, top_contributing_features
from .confidence import score_fuel_confidence, score_trip_confidence
from .config import Config, load_config, setup_logging
from .extraction import StructuredParser, build_backend
from .ingestion import build_evidence_register, build_fuel_frame, build_trip_frame
from .lineage import LineageRecorder, new_run_id
from .risk_scoring import entity_rollup, score_records
from .validation import FlagCollector, validate_fuel, validate_trips

log = logging.getLogger("ifta.pipeline")

# Features fed to the unsupervised model. Deliberately restricted to quantities
# that describe operating behaviour. Anything derived from a quality flag is
# excluded, otherwise the model would rediscover the rule engine's own output
# and the two layers would stop being independent evidence.
TRIP_MODEL_FEATURES = ["trip_distance_km", "circuity_ratio", "route_deviation_ratio",
                       "litres_per_km_trip", "unallocated_km"]
FUEL_MODEL_FEATURES = ["fuel_litres", "fuel_cost", "price_per_litre_printed",
                       "price_per_litre_delta", "tank_capacity_fraction"]


def _write(df: pd.DataFrame, path: Path, name: str) -> None:
    """Write a curated table as Snappy-compressed Parquet.

    Object columns holding lists are stringified first: Parquet can carry nested
    types, but Athena consumers of this dataset are simpler to write against a
    flat schema, and these columns are read by humans rather than joined on.
    """
    out = df.copy()
    for col in out.columns:
        if out[col].dtype == object and out[col].dropna().apply(lambda v: isinstance(v, (list, tuple, dict, set))).any():
            out[col] = out[col].apply(lambda v: json.dumps(v, default=str) if isinstance(v, (list, tuple, dict, set)) else v)
    fp = path / f"{name}.parquet"
    out.to_parquet(fp, engine="pyarrow", compression="snappy", index=False)
    log.info("wrote %-28s %5d rows  %6.1f KB", name, len(out), fp.stat().st_size / 1024)


def run(cfg: Config) -> Dict[str, pd.DataFrame]:
    run_id = new_run_id()
    started = datetime.now(timezone.utc)
    log.info("pipeline run %s  version %s", run_id, cfg.pipeline_version)
    np.random.seed(cfg.seed)

    lineage = LineageRecorder(run_id)

    # -- register --------------------------------------------------------
    register = build_evidence_register(cfg.path("raw"), cfg.path("evidence"),
                                       cfg.get("ingestion", {}).get("non_evidence_files"))

    # -- extract ---------------------------------------------------------
    backend = build_backend(cfg)
    fuel_recs = backend.fuel_records()
    scanned_recs = backend.scanned_trip_records()
    structured_recs = StructuredParser(cfg.path("raw") / "Distance log 1.xlsx").trip_records()

    # -- normalize -------------------------------------------------------
    fuel = build_fuel_frame(fuel_recs, cfg.reference, lineage)
    trips = build_trip_frame(scanned_recs, structured_recs, cfg.reference, lineage)

    # -- validate --------------------------------------------------------
    fc = FlagCollector()
    validate_fuel(fuel, cfg, fc)
    validate_trips(trips, cfg, fc)
    flags = fc.frame()
    log.info("quality flags: %d (%s)", len(flags),
             flags["severity"].value_counts().to_dict() if not flags.empty else {})

    # -- reconcile -------------------------------------------------------
    conflicts = R.resolve_ambiguous_trip_dates(trips, fuel, cfg, lineage)
    conflicts += R.detect_fuel_conflicts(fuel, flags, cfg, lineage)
    matches = R.match_fuel_to_trips(fuel, trips, cfg)
    support = R.cross_source_support(fuel, trips, matches, flags)
    conflicts_df = pd.DataFrame([c.as_dict() for c in conflicts])

    # -- confidence ------------------------------------------------------
    fuel_conf = score_fuel_confidence(fuel, flags, support, cfg)
    trip_conf = score_trip_confidence(trips, flags, support, cfg)
    confidence = pd.concat([fuel_conf, trip_conf], ignore_index=True)
    for _, r in confidence.iterrows():
        lineage.record(r["record_id"], "confidence", "score_assigned", "confidence_score",
                       None, r["confidence_score"], "CONF-01",
                       f"band {r['confidence_band']}, checks available: {r['checks_available']}")

    # -- features --------------------------------------------------------
    fuel_feat = F.fuel_features(fuel, matches, cfg)
    trip_feat = F.trip_features(trips, matches, cfg)
    periods = F.period_features(trips, cfg)
    jurisdictions = F.jurisdiction_features(trips, fuel, cfg)
    trends = F.daily_weekly_monthly_trends(trips)

    # -- detect ----------------------------------------------------------
    trip_stats = statistical_outliers(trip_feat, TRIP_MODEL_FEATURES, cfg, "record_id")
    fuel_stats = statistical_outliers(fuel_feat, FUEL_MODEL_FEATURES, cfg, "record_id")
    trip_iso = isolation_forest_scores(trip_feat, TRIP_MODEL_FEATURES, cfg, "record_id")
    fuel_iso = isolation_forest_scores(fuel_feat, FUEL_MODEL_FEATURES, cfg, "record_id")
    stats = pd.concat([trip_stats, fuel_stats], ignore_index=True)
    iso = pd.concat([trip_iso, fuel_iso], ignore_index=True) if len(trip_iso) or len(fuel_iso) else pd.DataFrame()

    # -- risk ------------------------------------------------------------
    fuel_risk = score_records(fuel, "fuel_record_id", "fuel_purchase", flags, fuel_feat,
                              fuel_iso, fuel_stats, fuel_conf, cfg)
    trip_risk = score_records(trips, "trip_record_id", "trip", flags, trip_feat,
                              trip_iso, trip_stats, trip_conf, cfg)
    risk = pd.concat([fuel_risk, trip_risk], ignore_index=True).sort_values(
        "risk_score", ascending=False).reset_index(drop=True)
    entities = entity_rollup(risk, {"trips": trips, "fuel": fuel})

    # Records are clustered into findings before anything is ranked. Ranking raw
    # records would let a single duplicated log sheet occupy the whole priority
    # list with thirty-four rows describing one problem.
    audit_findings = FD.build_findings(risk, flags, trips, fuel,
                                       {"fuel_features": fuel_feat, "trip_features": trip_feat}, cfg)
    log.info("findings: %d distinct, %d critical", len(audit_findings),
             int((audit_findings["severity"] == "critical").sum()) if not audit_findings.empty else 0)

    for _, r in risk.iterrows():
        lineage.record(r["record_id"], "risk_scoring", "score_assigned", "risk_score",
                       None, r["risk_score"], "RISK-01",
                       f"band {r['risk_band']}, action {r['recommended_action']}, rules: {r['triggered_rules']}")

    # -- explanations ----------------------------------------------------
    explanations = []
    for rid in risk.head(15)["record_id"]:
        kind = risk.loc[risk["record_id"] == rid, "record_kind"].iloc[0]
        src, cols = ((trip_feat, TRIP_MODEL_FEATURES) if kind == "trip" else (fuel_feat, FUEL_MODEL_FEATURES))
        explanations.append({"record_id": rid,
                             "statistical_explanation": " | ".join(
                                 top_contributing_features(src, cols, "record_id", rid)) or "no feature is a statistical outlier"})
    explanations_df = pd.DataFrame(explanations)

    # -- publish ---------------------------------------------------------
    stamp = {"pipeline_run_id": run_id, "pipeline_version": cfg.pipeline_version,
             "transformation_version": cfg.transformation_version}
    curated = cfg.path("curated")
    tables: Dict[str, pd.DataFrame] = {
        "evidence_register": register,
        "fact_fuel_purchase": fuel.assign(**stamp),
        "fact_trip": trips.assign(**stamp),
        "data_quality_event": flags.assign(**stamp),
        "conflict_resolution": conflicts_df.assign(**stamp) if not conflicts_df.empty else conflicts_df,
        "fuel_trip_match": matches.assign(**stamp),
        "fact_confidence": confidence.assign(**stamp),
        "fact_fuel_features": fuel_feat.assign(**stamp),
        "fact_trip_features": trip_feat.assign(**stamp),
        "fact_period_summary": periods.assign(**stamp) if not periods.empty else periods,
        "fact_jurisdiction_summary": jurisdictions.assign(**stamp),
        "fact_statistical_outlier": stats.assign(**stamp) if not stats.empty else stats,
        "fact_model_score": iso.assign(**stamp) if not iso.empty else iso,
        "fact_audit_risk": risk.assign(**stamp),
        "dim_entity_risk": entities.assign(**stamp),
        "fact_risk_explanation": explanations_df.assign(**stamp),
        "fact_audit_finding": audit_findings.assign(**stamp) if not audit_findings.empty else audit_findings,
        "trend_daily": trends["daily"], "trend_weekly": trends["weekly"], "trend_monthly": trends["monthly"],
        "lineage_event": pd.DataFrame(lineage.to_records()),
    }
    for name, df in tables.items():
        if df is not None and not df.empty:
            _write(df, curated, name)

    outputs = cfg.path("outputs")
    top_n = int(cfg["risk"]["top_n_priorities"])
    if not audit_findings.empty:
        audit_findings.to_csv(outputs / "audit_findings_all.csv", index=False)
        cases = audit_findings[audit_findings["finding_class"] == "case"]
        cases.head(top_n).to_csv(outputs / "audit_priorities.csv", index=False)
    risk.to_csv(outputs / "audit_risk_all_records.csv", index=False)
    flags.to_csv(outputs / "data_quality_events.csv", index=False)
    if not conflicts_df.empty:
        conflicts_df.to_csv(outputs / "conflict_resolution.csv", index=False)
    lineage.write_json(outputs / "lineage_events.json")

    elapsed = (datetime.now(timezone.utc) - started).total_seconds()
    summary = {
        "pipeline_run_id": run_id,
        "pipeline_version": cfg.pipeline_version,
        "completed_utc": datetime.now(timezone.utc).isoformat(),
        "elapsed_seconds": round(elapsed, 2),
        "evidence_files": int(len(register)),
        "fuel_purchase_records": int(len(fuel)),
        "trip_records": int(len(trips)),
        "quality_flags": int(len(flags)),
        "quality_flags_critical": int((flags["severity"] == "critical").sum()) if not flags.empty else 0,
        "conflicts_recorded": int(len(conflicts_df)),
        "lineage_events": int(len(lineage.events)),
        "records_high_risk": int((risk["risk_band"] == "high").sum()),
        "records_needing_manual_verification": int(
            (confidence["confidence_band"] == "manual_verification_required").sum()),
        "mean_confidence": round(float(confidence["confidence_score"].mean()), 1),
        "distinct_findings": int(len(audit_findings)),
        "critical_findings": int((audit_findings["severity"] == "critical").sum()) if not audit_findings.empty else 0,
    }
    (outputs / "run_summary.json").write_text(json.dumps(summary, indent=2))
    log.info("run complete in %.2fs: %s", elapsed, summary)

    tables.update({"summary": pd.DataFrame([summary]), "risk": risk, "confidence": confidence,
                   "findings": audit_findings, "entities": entities, "flags": flags,
                   "matches": matches, "conflicts": conflicts_df, "register": register,
                   "trip_features": trip_feat, "fuel_features": fuel_feat,
                   "periods": periods, "jurisdictions": jurisdictions})
    return tables


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="IFTA evidence extraction and audit risk pipeline")
    ap.add_argument("--config", default="config/config.yaml")
    args = ap.parse_args(argv)
    cfg = load_config(args.config)
    setup_logging(cfg.root)
    run(cfg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
