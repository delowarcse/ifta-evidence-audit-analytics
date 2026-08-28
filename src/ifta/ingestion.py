"""Evidence register and record assembly.

Two jobs:

1. Build the evidence register, one row per physical source file, with its
   content hash. This is the anchor of the lineage chain.
2. Turn `ExtractedRecord` objects into normalized rows, keeping the raw value
   beside every normalized value.

Every normalization that changes a value emits a lineage event, so the curated
tables and the lineage table are produced from the same pass and cannot drift.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

from . import normalization as N
from .extraction import ExtractedRecord, STATUS_EXTRACTED
from .lineage import LineageRecorder, SourceRef, file_sha256, stable_id

log = logging.getLogger(__name__)

# Fuel columns whose confidence drives the record-level OCR sub-score.
FUEL_OCR_CRITICAL = ["transaction_date", "vendor_name", "jurisdiction", "fuel_type", "litres"]
TRIP_OCR_CRITICAL = ["date", "origin", "destination", "total_km", "end_km", "start_km"]


def build_evidence_register(raw_dir: Path, evidence_dir: Path,
                            exclude: Optional[List[str]] = None) -> pd.DataFrame:
    """One row per source file with a content hash.

    The hash is what lets an auditor confirm months later that the file in the
    evidence store is bit-for-bit the file the pipeline scored.

    `exclude` names files that sit in the raw zone without being carrier
    evidence. Counting the assessment handout as evidence would overstate the
    volume processed, and a register that overstates is not a register.
    """
    skip = set(exclude or [])
    rows: List[Dict[str, Any]] = []
    for p in sorted(list(raw_dir.glob("*.*")) + list(evidence_dir.glob("*.*"))):
        # Word writes a ~$ lock file beside an open document; it is not evidence.
        if p.is_dir() or p.name.startswith("~$") or p.name in skip:
            continue
        rows.append({
            "source_file": p.name,
            "relative_path": str(p.relative_to(raw_dir.parent.parent)),
            "size_bytes": p.stat().st_size,
            "media_type": p.suffix.lower().lstrip("."),
            "source_file_sha256": file_sha256(p),
        })
    df = pd.DataFrame(rows)
    log.info("evidence register: %d files", len(df))
    return df


def _min_confidence(rec: ExtractedRecord, names: List[str]) -> Optional[float]:
    """Lowest confidence across the fields the record depends on.

    A mean would let four crisp fields hide one unreadable litre value. The
    record is only as trustworthy as its weakest load-bearing field.
    """
    vals = [rec.confidence(n) for n in names if rec.confidence(n) is not None]
    return min(vals) if vals else None


def _src_cols(src: SourceRef) -> Dict[str, Any]:
    return {
        "source_document_id": src.source_document_id,
        "source_filename": src.source_filename,
        "source_file_sha256": src.source_file_sha256,
        "source_page": src.source_page,
        "source_row": src.source_row,
        "source_asset": src.source_asset,
        "container_filename": src.container_filename,
    }


def build_fuel_frame(records: List[ExtractedRecord], reference: Dict[str, Any],
                     lineage: LineageRecorder) -> pd.DataFrame:
    rows: List[Dict[str, Any]] = []
    for rec in records:
        src = rec.source
        rid = stable_id("fuel", src.source_document_id, src.source_row)

        d = N.normalize_date(rec.value("transaction_date"))
        t = N.normalize_time(rec.value("transaction_time"))
        litres = N.normalize_number(rec.value("litres"), "litres")
        ppl = N.normalize_number(rec.value("price_per_litre"), "price_per_litre")
        total = N.normalize_number(rec.value("total_cost"), "total_cost")
        jur = N.normalize_jurisdiction(rec.value("jurisdiction"), reference)
        ftype = N.normalize_fuel_type(rec.value("fuel_type"), reference)

        # The consolidated statement carries vendor identity once at the top of
        # the document rather than on each line, so fall back to it.
        def doc_or_field(name: str, doc_name: Optional[str] = None) -> Optional[str]:
            v = rec.value(name)
            if v:
                return v
            f = rec.document_level.get(doc_name or name)
            return f.raw_value if f and f.has_value else None

        vendor = doc_or_field("vendor_name")
        city_raw = doc_or_field("city", "vendor_city")
        jur_raw = rec.value("jurisdiction") or (
            rec.document_level["vendor_jurisdiction"].raw_value
            if "vendor_jurisdiction" in rec.document_level else None)
        if jur.value is None and jur_raw:
            jur = N.normalize_jurisdiction(jur_raw, reference)

        city_nv = N.Gazetteer(reference).resolve(city_raw) if city_raw else N.NormalizedValue(None, None, "GAZ-EMPTY")

        lineage.normalization(rid, "transaction_date", d.raw, d.value, d.rule_id or "")
        lineage.normalization(rid, "city", city_nv.raw, city_nv.value, city_nv.rule_id or "")
        lineage.normalization(rid, "fuel_type", ftype.raw, ftype.value, ftype.rule_id or "")
        lineage.record(rid, "extraction", "record_extracted",
                       detail=f"{rec.document_class} via {rec.extraction_method}")

        taxes = {k: N.normalize_number(rec.value(k)).value
                 for k in ("tax_gst", "tax_pst", "tax_federal", "tax_provincial", "tax_fuel_charge")}
        tax_total = sum(v for k, v in taxes.items() if v is not None and k != "tax_fuel_charge") or None

        rows.append({
            "fuel_record_id": rid,
            **_src_cols(src),
            "document_class": rec.document_class,
            "capture_medium": rec.capture_medium,
            "extraction_method": rec.extraction_method,
            "extraction_timestamp": rec.extraction_timestamp,
            "page_notes": " | ".join(rec.page_notes),

            "invoice_number_raw": rec.value("invoice_number") or doc_or_field("invoice_number"),
            "transaction_date_raw": d.raw, "transaction_date": d.value,
            "transaction_date_candidates": [str(c) for c in d.candidates],
            "transaction_date_flags": list(d.flags),
            "transaction_time_raw": t.raw, "transaction_time": t.value,
            "vendor_name_raw": vendor, "vendor_name": (vendor or "").strip() or None,
            "city_raw": city_raw, "city": city_nv.value,
            "jurisdiction_raw": jur_raw, "jurisdiction": jur.value,
            "postal_code": rec.value("postal_code"),
            "phone": rec.value("phone"),
            "gst_number": rec.value("gst_number"),
            "fuel_type_raw": rec.value("fuel_type"), "fuel_type": ftype.value,
            "fuel_grade": N.fuel_grade(rec.value("fuel_type"), reference),
            "litres_raw": litres.raw, "litres": litres.value,
            "price_per_litre_raw": ppl.raw, "price_per_litre": ppl.value,
            "price_unit_label": rec.value("price_unit_label"),
            "total_cost_raw": total.raw, "total_cost": total.value,
            "fuel_amount_dollars": N.normalize_number(rec.value("fuel_amount_dollars")).value,
            "other_charges": N.normalize_number(rec.value("other_charges")).value,
            **taxes,
            "tax_total": tax_total,
            "payment_method": rec.value("payment_method"),
            "vehicle_id_raw": rec.value("vehicle_id"), "vehicle_id": rec.value("vehicle_id"),
            "receipt_marking": rec.value("receipt_marking"),
            "site_id": rec.value("site_id"),
            "customer_type": rec.value("customer_type"),

            # field-status columns keep the four kinds of "missing" distinguishable
            "status_litres": rec.status("litres"),
            "status_price_per_litre": rec.status("price_per_litre"),
            "status_total_cost": rec.status("total_cost"),
            "status_vehicle_id": rec.status("vehicle_id"),
            "status_city": rec.status("city"),

            "ocr_confidence_min": _min_confidence(rec, FUEL_OCR_CRITICAL),
            "ocr_confidence_litres": rec.confidence("litres"),
            "ocr_confidence_date": rec.confidence("transaction_date"),

            # document-level declarations, used to cross-check the line items
            "doc_declared_total": N.normalize_number(
                rec.document_level["declared_total"].raw_value).value if "declared_total" in rec.document_level else None,
            "doc_declared_diesel_litres": N.normalize_number(
                rec.document_level["declared_diesel_litres"].raw_value).value if "declared_diesel_litres" in rec.document_level else None,
            "doc_declared_diesel_carbon": N.normalize_number(
                rec.document_level["declared_diesel_carbon_charge"].raw_value).value if "declared_diesel_carbon_charge" in rec.document_level else None,
            "doc_declared_gas_litres": N.normalize_number(
                rec.document_level["declared_gas_litres"].raw_value).value if "declared_gas_litres" in rec.document_level else None,
            "doc_declared_gas_carbon": N.normalize_number(
                rec.document_level["declared_gas_carbon_charge"].raw_value).value if "declared_gas_carbon_charge" in rec.document_level else None,
        })
    df = pd.DataFrame(rows)
    log.info("normalized %d fuel purchase records", len(df))
    return df


def build_trip_frame(scanned: List[ExtractedRecord], structured: List[ExtractedRecord],
                     reference: Dict[str, Any], lineage: LineageRecorder) -> pd.DataFrame:
    gaz = N.Gazetteer(reference)
    jur_codes = list(reference["jurisdictions"].keys())
    rows: List[Dict[str, Any]] = []

    for rec in scanned:
        src = rec.source
        rid = stable_id("trip", src.source_document_id, src.source_row)
        period = rec.document_level["reporting_period"].raw_value

        # The sheet is a single reporting month, so a DD/M/YY reading is
        # confirmed by the page itself rather than assumed from locale.
        d = N.normalize_date(rec.value("date"), prefer_day_first=True)
        date_resolution = None
        if d.value is not None and period:
            y, m = int(period[:4]), int(period[5:7])
            matching = [c for c in (d.candidates or (d.value,)) if c.year == y and c.month == m]
            if len(matching) == 1 and matching[0] != d.value:
                lineage.record(rid, "normalization", "ambiguity_resolved", "date", d.value, matching[0],
                               "DATE-PERIOD-ANCHOR", f"resolved against sheet reporting period {period}")
                d = N.NormalizedValue(d.raw, matching[0], "DATE-PERIOD-ANCHOR", ())
                date_resolution = "resolved_by_sheet_period"
            elif len(matching) == 1:
                d = N.NormalizedValue(d.raw, matching[0], "DATE-PERIOD-ANCHOR", ())
                date_resolution = "confirmed_by_sheet_period"

        o = gaz.parse_route_cell(rec.value("origin"))
        dst = gaz.parse_route_cell(rec.value("destination"))
        start = N.normalize_number(rec.value("start_km"))
        end = N.normalize_number(rec.value("end_km"))
        total = N.normalize_number(rec.value("total_km"))

        jur_km = {c: N.normalize_number(rec.value(f"km_{c}")).value for c in jur_codes}
        jur_fuel = {c: N.normalize_number(rec.value(f"fuel_{c}")).value for c in jur_codes}

        lineage.normalization(rid, "origin", o and rec.value("origin"), o["place"], o.get("rule_id") or "")
        lineage.normalization(rid, "destination", rec.value("destination"), dst["place"], dst.get("rule_id") or "")
        lineage.record(rid, "extraction", "record_extracted",
                       detail=f"{rec.document_class} page {src.source_page} row {src.source_row}")

        rows.append({
            "trip_record_id": rid,
            **_src_cols(src),
            "source_system": "distance_log_2_scanned",
            "document_class": rec.document_class,
            "capture_medium": rec.capture_medium,
            "extraction_method": rec.extraction_method,
            "reporting_period": period,
            "page_notes": " | ".join(rec.page_notes),

            "trip_date_raw": d.raw, "trip_date": d.value,
            "trip_date_flags": list(d.flags), "trip_date_candidates": list(d.candidates),
            "date_resolution": date_resolution,
            "origin_raw": rec.value("origin"), "origin": o["place"],
            "origin_waypoints": o["waypoints"], "origin_is_compound": o["is_compound"],
            "destination_raw": rec.value("destination"), "destination": dst["place"],
            "destination_waypoints": dst["waypoints"], "destination_is_compound": dst["is_compound"],
            "origin_jurisdiction": gaz.jurisdiction_of(o["place"]),
            "destination_jurisdiction": gaz.jurisdiction_of(dst["place"]),
            "place_flags": sorted(set(o["flags"]) | set(dst["flags"])),

            "start_odometer_raw": start.raw, "start_odometer": start.value,
            "end_odometer_raw": end.raw, "end_odometer": end.value,
            "distance_km_raw": total.raw, "distance_km": total.value,
            "trip_start_time": None, "trip_end_time": None,

            **{f"km_{c}": jur_km[c] for c in jur_codes},
            **{f"fuel_{c}": jur_fuel[c] for c in jur_codes},
            "jurisdiction_km_total": sum(v for v in jur_km.values() if v is not None) or None,
            "jurisdiction_fuel_total": sum(v for v in jur_fuel.values() if v is not None) or None,
            "has_jurisdiction_detail": any(v is not None for v in jur_km.values()),

            "vehicle_id_raw": None, "vehicle_id": None,
            "status_vehicle_id": "not_present_on_document",
            "ocr_confidence_min": _min_confidence(rec, TRIP_OCR_CRITICAL),
            # Per-cell confidence for the jurisdiction columns. These do not gate
            # the record, but a badly formed digit in a fuel cell is exactly what
            # an IFTA credit gets claimed on, so it is carried separately.
            "cell_confidences": {
                f"{p}_{c}": rec.confidence(f"{p}_{c}")
                for p in ("km", "fuel") for c in jur_codes
                if rec.confidence(f"{p}_{c}") is not None
            },
        })

    for rec in structured:
        src = rec.source
        rid = stable_id("trip", src.source_document_id, src.source_row)
        d = N.normalize_date(rec.value("date"), prefer_day_first=True)
        o = gaz.parse_route_cell(rec.value("origin"))
        dst = gaz.parse_route_cell(rec.value("destination"))
        start = N.normalize_number(rec.value("start_odometer"))
        end = N.normalize_number(rec.value("end_odometer"))
        total = N.normalize_number(rec.value("distance_km"))

        lineage.normalization(rid, "origin", rec.value("origin"), o["place"], o.get("rule_id") or "")
        lineage.normalization(rid, "destination", rec.value("destination"), dst["place"], dst.get("rule_id") or "")
        lineage.record(rid, "extraction", "record_extracted", detail="spreadsheet direct read")

        rows.append({
            "trip_record_id": rid,
            **_src_cols(src),
            "source_system": "distance_log_1_structured",
            "document_class": rec.document_class,
            "capture_medium": rec.capture_medium,
            "extraction_method": rec.extraction_method,
            "reporting_period": None,
            "page_notes": " | ".join(rec.page_notes),

            "trip_date_raw": d.raw, "trip_date": d.value,
            "trip_date_flags": list(d.flags), "trip_date_candidates": list(d.candidates),
            "date_resolution": None,
            "origin_raw": rec.value("origin"), "origin": o["place"],
            "origin_waypoints": o["waypoints"], "origin_is_compound": o["is_compound"],
            "destination_raw": rec.value("destination"), "destination": dst["place"],
            "destination_waypoints": dst["waypoints"], "destination_is_compound": dst["is_compound"],
            "origin_jurisdiction": gaz.jurisdiction_of(o["place"]),
            "destination_jurisdiction": gaz.jurisdiction_of(dst["place"]),
            "place_flags": sorted(set(o["flags"]) | set(dst["flags"])),

            "start_odometer_raw": start.raw, "start_odometer": start.value,
            "end_odometer_raw": end.raw, "end_odometer": end.value,
            "distance_km_raw": total.raw, "distance_km": total.value,
            "trip_start_time": None, "trip_end_time": None,

            **{f"km_{c}": None for c in jur_codes},
            **{f"fuel_{c}": None for c in jur_codes},
            "jurisdiction_km_total": None, "jurisdiction_fuel_total": None,
            "has_jurisdiction_detail": False,

            "vehicle_id_raw": None, "vehicle_id": None,
            "status_vehicle_id": "not_present_on_document",
            "ocr_confidence_min": _min_confidence(rec, ["date", "origin", "destination", "distance_km"]),
            "cell_confidences": {},
        })

    df = pd.DataFrame(rows)
    log.info("normalized %d trip records (%d scanned, %d structured)", len(df), len(scanned), len(structured))
    return df
