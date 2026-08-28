"""Confidence and risk must stay independent, and both must be explainable."""

import pandas as pd
import pytest

from ifta.confidence import score_fuel_confidence, score_trip_confidence
from ifta.risk_scoring import score_records
from test_validation import _fuel_row, _trip_row


def _flags(*rows):
    cols = ["record_id", "record_kind", "rule_id", "code", "severity",
            "field_name", "message", "observed", "expected"]
    return pd.DataFrame(rows, columns=cols) if rows else pd.DataFrame(columns=cols)


def _support(rid, score=85.0):
    return pd.DataFrame([{"record_id": rid, "record_kind": "fuel_purchase",
                          "cross_source_support": score, "cross_source_note": "n"}])


class TestConfidence:
    def test_weights_sum_to_one_hundred(self, cfg):
        assert sum(cfg["confidence"]["weights"].values()) == 100

    def test_clean_corroborated_record_scores_high(self, cfg):
        out = score_fuel_confidence(pd.DataFrame([_fuel_row(tax_gst=28.57)]),
                                    _flags(), _support("f1", 100.0), cfg)
        assert out["confidence_score"].iloc[0] >= cfg["confidence"]["bands"]["high"]
        assert out["confidence_band"].iloc[0] == "high"

    def test_low_ocr_drives_manual_verification(self, cfg):
        row = _fuel_row(ocr_confidence_min=38.0, price_per_litre=None, total_cost=None,
                        status_price_per_litre="not_present_on_document",
                        status_total_cost="not_present_on_document")
        out = score_fuel_confidence(pd.DataFrame([row]), _flags(), _support("f1", 20.0), cfg)
        assert out["confidence_band"].iloc[0] == "manual_verification_required"

    def test_unverifiable_scores_below_verified(self, cfg):
        """A document with nothing to check against must not score as well as one
        that was checked and passed. This is the whole reason the component exists."""
        verified = score_fuel_confidence(pd.DataFrame([_fuel_row(tax_gst=28.57)]),
                                         _flags(), _support("f1", 85.0), cfg)
        unverifiable = score_fuel_confidence(
            pd.DataFrame([_fuel_row(price_per_litre=None, total_cost=None,
                                    status_price_per_litre="not_present_on_document",
                                    status_total_cost="not_present_on_document")]),
            _flags(), _support("f1", 85.0), cfg)
        assert unverifiable["conf_internal_consistency"].iloc[0] < verified["conf_internal_consistency"].iloc[0]
        assert unverifiable["checks_available"].iloc[0] == "none"

    def test_failed_check_scores_below_unverifiable(self, cfg):
        """Order must be: checked-and-passed > cannot-check > checked-and-failed."""
        failed = score_fuel_confidence(
            pd.DataFrame([_fuel_row(total_cost=999.0)]),
            _flags(("f1", "fuel_purchase", "FQ004", "arithmetic_mismatch_total",
                    "critical", "total_cost", "", "", "")),
            _support("f1", 85.0), cfg)
        unverifiable = score_fuel_confidence(
            pd.DataFrame([_fuel_row(price_per_litre=None, total_cost=None,
                                    status_price_per_litre="not_present_on_document",
                                    status_total_cost="not_present_on_document")]),
            _flags(), _support("f1", 85.0), cfg)
        assert failed["conf_internal_consistency"].iloc[0] < unverifiable["conf_internal_consistency"].iloc[0]

    def test_components_stay_within_bounds(self, cfg):
        out = score_fuel_confidence(pd.DataFrame([_fuel_row(), _fuel_row(fuel_record_id="f2")]),
                                    _flags(), _support("f1"), cfg)
        for col in ["conf_ocr", "conf_completeness", "conf_schema",
                    "conf_internal_consistency", "conf_cross_source", "confidence_score"]:
            assert out[col].between(0, 100).all(), f"{col} left the 0-100 range"


class TestRisk:
    def _score(self, cfg, fuel_df, flags, conf_support=95.0):
        conf = score_fuel_confidence(fuel_df, flags, _support(fuel_df["fuel_record_id"].iloc[0], conf_support), cfg)
        feats = pd.DataFrame([{"record_id": fuel_df["fuel_record_id"].iloc[0],
                               "fuel_without_travel_evidence": False, "attribution_level": None}])
        return score_records(fuel_df, "fuel_record_id", "fuel_purchase", flags, feats,
                             pd.DataFrame(), pd.DataFrame(), conf, cfg)

    def test_weights_sum_to_one_hundred(self, cfg):
        assert sum(cfg["risk"]["weights"].values()) == 100

    def test_clean_record_is_routine(self, cfg):
        out = self._score(cfg, pd.DataFrame([_fuel_row(tax_gst=28.57)]), _flags())
        assert out["risk_band"].iloc[0] == "routine"

    def test_duplicate_evidence_raises_risk_without_lowering_confidence(self, cfg):
        """A legible duplicate is a business problem, not a reading problem.
        Risk must rise while confidence stays high."""
        flags = _flags(("f1", "fuel_purchase", "FQ010", "near_duplicate_transaction",
                        "critical", None, "", "", ""))
        out = self._score(cfg, pd.DataFrame([_fuel_row(tax_gst=28.57)]), flags)
        assert out["risk_score"].iloc[0] > 0
        assert out["confidence_score"].iloc[0] >= cfg["confidence"]["bands"]["moderate"]

    def test_high_risk_and_low_confidence_routes_to_document_verification(self, cfg):
        flags = _flags(("f1", "fuel_purchase", "FQ010", "near_duplicate_transaction",
                        "critical", None, "", "", ""),
                       ("f1", "fuel_purchase", "FQ012", "duplicate_receipt_marking",
                        "critical", None, "", "", ""),
                       ("f1", "fuel_purchase", "FQ002", "low_extraction_confidence",
                        "critical", None, "", "", ""))
        row = _fuel_row(ocr_confidence_min=30.0, price_per_litre=None, total_cost=None,
                        status_price_per_litre="not_present_on_document",
                        status_total_cost="not_present_on_document")
        out = self._score(cfg, pd.DataFrame([row]), flags, conf_support=15.0)
        assert out["risk_band"].iloc[0] == "high"
        assert out["recommended_action"].iloc[0] == "verify_source_document_first"

    def test_high_risk_and_high_confidence_routes_to_investigation(self, cfg):
        flags = _flags(("f1", "fuel_purchase", "FQ009", "duplicate_invoice",
                        "critical", None, "", "", ""),
                       ("f1", "fuel_purchase", "FQ012", "duplicate_receipt_marking",
                        "critical", None, "", "", ""))
        out = self._score(cfg, pd.DataFrame([_fuel_row(tax_gst=28.57)]), flags)
        assert out["risk_band"].iloc[0] == "high"
        assert out["recommended_action"].iloc[0] == "investigate_business_behaviour"

    def test_every_scored_record_carries_a_plain_language_reason(self, cfg):
        flags = _flags(("f1", "fuel_purchase", "FQ009", "duplicate_invoice",
                        "critical", None, "", "", ""))
        out = self._score(cfg, pd.DataFrame([_fuel_row(tax_gst=28.57)]), flags)
        narrative = out["risk_narrative"].iloc[0]
        assert narrative and "duplicate_invoice" not in narrative, "narrative must not leak rule codes"
        assert "more than one document" in narrative

    def test_risk_stays_within_bounds(self, cfg):
        flags = _flags(*[("f1", "fuel_purchase", "X", c, "critical", None, "", "", "")
                         for c in ["duplicate_invoice", "near_duplicate_transaction",
                                   "implausible_fuel_volume", "impossible_jurisdiction_allocation",
                                   "missing_litres_quantity", "duplicate_receipt_marking"]])
        out = self._score(cfg, pd.DataFrame([_fuel_row()]), flags)
        assert 0 <= out["risk_score"].iloc[0] <= 100
