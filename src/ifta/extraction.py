"""Evidence extraction.

Two kinds of evidence arrive and they need different handling:

* Structured  (Distance log 1.xlsx) is parsed directly. There is no OCR step, so
  the read itself is certain. That does not make the *content* trustworthy, and
  the distinction matters: extraction confidence and business confidence are
  scored separately downstream.
* Unstructured (14 receipt images, 7 scanned log pages) needs OCR. Amazon
  Textract returns a confidence per detected field, which is carried through
  unchanged.

`ExtractedField` is the single currency between backends. Whether a value came
from Textract, from a recorded fixture or from openpyxl, downstream code sees
the same object, so swapping backends changes nothing after this module.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from .lineage import SourceRef, file_sha256, stable_id

log = logging.getLogger(__name__)

# A field can be missing for four different reasons and they are not
# interchangeable. A blank Unit # box on a cardlock slip is a carrier
# completeness problem; a cardlock slip that never prints a price is normal;
# a smudged litre value is our problem, not the carrier's.
STATUS_EXTRACTED = "extracted"
STATUS_EMPTY = "empty_on_document"
STATUS_ABSENT = "not_present_on_document"
STATUS_ILLEGIBLE = "illegible"


@dataclass
class ExtractedField:
    name: str
    raw_value: Optional[str]
    confidence: Optional[float]
    status: str

    @property
    def has_value(self) -> bool:
        return self.status == STATUS_EXTRACTED and self.raw_value not in (None, "")

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ExtractedRecord:
    """One business record and the source coordinates that locate it.

    A single file does not always mean a single record. `FI-014` is a monthly
    co-op statement carrying four separate fuel purchases, so `source_row`
    identifies the line item within the document.
    """

    record_kind: str
    source: SourceRef
    fields: Dict[str, ExtractedField]
    document_class: str
    capture_medium: str
    extraction_method: str
    extraction_timestamp: str
    processing_version: str
    page_notes: List[str]
    document_level: Dict[str, ExtractedField]

    def value(self, name: str) -> Optional[str]:
        f = self.fields.get(name)
        return f.raw_value if f and f.has_value else None

    def confidence(self, name: str) -> Optional[float]:
        f = self.fields.get(name)
        return f.confidence if f else None

    def status(self, name: str) -> str:
        f = self.fields.get(name)
        return f.status if f else STATUS_ABSENT


def _field(name: str, blob: Dict[str, Any]) -> ExtractedField:
    return ExtractedField(
        name=name,
        raw_value=blob.get("value"),
        confidence=blob.get("confidence"),
        status=blob.get("status", STATUS_EXTRACTED),
    )


class ExtractionBackend:
    """Interface shared by the live and recorded extraction paths."""

    def fuel_records(self) -> List[ExtractedRecord]:
        raise NotImplementedError

    def scanned_trip_records(self) -> List[ExtractedRecord]:
        raise NotImplementedError


class RecordedBackend(ExtractionBackend):
    """Replays extraction output captured from the evidence files.

    This is the default backend. It makes the case study reproducible with no
    AWS account and no per-run Textract charge, while exercising exactly the
    same downstream code as the live path.
    """

    def __init__(self, extracted_dir: Path, raw_dir: Path) -> None:
        self.extracted_dir = Path(extracted_dir)
        self.raw_dir = Path(raw_dir)
        self._hash_cache: Dict[str, str] = {}

    def _hash(self, filename: str) -> str:
        if filename not in self._hash_cache:
            p = self.raw_dir / filename
            self._hash_cache[filename] = file_sha256(p) if p.exists() else "unavailable"
        return self._hash_cache[filename]

    def fuel_records(self) -> List[ExtractedRecord]:
        blob = json.loads((self.extracted_dir / "fuel_invoices_extraction.json").read_text())
        container = blob["container_document"]["filename"]
        out: List[ExtractedRecord] = []
        for doc in blob["documents"]:
            doc_level = {k: _field(k, v) for k, v in doc.get("document_level_fields", {}).items()}
            for rec in doc["records"]:
                src = SourceRef(
                    source_document_id=doc["source_document_id"],
                    source_filename=doc["asset"],
                    source_file_sha256=self._hash(doc["asset"]),
                    source_page=doc.get("container_page"),
                    source_row=rec["record_index"],
                    source_asset=doc["asset"],
                    container_filename=container,
                )
                out.append(
                    ExtractedRecord(
                        record_kind="fuel_purchase",
                        source=src,
                        fields={k: _field(k, v) for k, v in rec["fields"].items()},
                        document_class=doc["document_class"],
                        capture_medium=doc["capture_medium"],
                        extraction_method=blob["extraction_method"],
                        extraction_timestamp=blob["extraction_timestamp"],
                        processing_version=blob["processing_version"],
                        page_notes=doc.get("page_notes", []),
                        document_level=doc_level,
                    )
                )
        log.info("extracted %d fuel purchase records from %d documents", len(out), len(blob["documents"]))
        return out

    def scanned_trip_records(self) -> List[ExtractedRecord]:
        blob = json.loads((self.extracted_dir / "distance_log2_extraction.json").read_text())
        container = blob["container_document"]["filename"]
        out: List[ExtractedRecord] = []
        for doc in blob["documents"]:
            default_conf = doc["default_cell_confidence"]
            for row in doc["rows"]:
                overrides = row.get("cell_confidence_overrides", {})
                fields: Dict[str, ExtractedField] = {}
                for col, val in row["cells"].items():
                    if val is None:
                        # The form prints every jurisdiction column whether or not
                        # the driver used it, so a blank cell is a real blank on
                        # the page rather than a failed read.
                        fields[col] = ExtractedField(col, None, None, STATUS_EMPTY)
                    else:
                        fields[col] = ExtractedField(col, str(val), overrides.get(col, default_conf), STATUS_EXTRACTED)
                src = SourceRef(
                    source_document_id=doc["source_document_id"],
                    source_filename=doc["asset"],
                    source_file_sha256=self._hash(doc["asset"]),
                    source_page=doc["source_page"],
                    source_row=row["row_index"],
                    source_asset=doc["asset"],
                    container_filename=container,
                )
                out.append(
                    ExtractedRecord(
                        record_kind="trip",
                        source=src,
                        fields=fields,
                        document_class=doc["document_class"],
                        capture_medium=doc["capture_medium"],
                        extraction_method=blob["extraction_method"],
                        extraction_timestamp=blob["extraction_timestamp"],
                        processing_version=blob["processing_version"],
                        page_notes=doc.get("page_notes", []),
                        document_level={"reporting_period": ExtractedField(
                            "reporting_period", doc["reporting_period"], 99.0, STATUS_EXTRACTED)},
                    )
                )
        log.info("extracted %d scanned trip rows from %d pages", len(out), len(blob["documents"]))
        return out


class TextractBackend(ExtractionBackend):
    """Live Amazon Textract path.

    Not exercised in the demonstration run, but kept complete and in the same
    file so the mapping from a Textract response to `ExtractedField` is
    reviewable rather than hypothetical. Receipts go through AnalyzeExpense,
    which is purpose-built for vendor / date / total / line item extraction.
    The ruled distance log sheets go through AnalyzeDocument with the TABLES
    feature, because what matters there is cell geometry, not expense semantics.
    """

    def __init__(self, bucket: str, prefix: str, region: str) -> None:
        self.bucket, self.prefix, self.region = bucket, prefix, region
        self._client = None

    @property
    def client(self):
        if self._client is None:
            import boto3  # imported lazily so the recorded path needs no AWS SDK

            self._client = boto3.client("textract", region_name=self.region)
        return self._client

    @staticmethod
    def map_expense_response(response: Dict[str, Any]) -> List[Dict[str, ExtractedField]]:
        """Map an AnalyzeExpense response onto our field vocabulary.

        Textract labels a field it recognises (VENDOR_NAME, INVOICE_RECEIPT_DATE)
        and falls back to the literal printed label otherwise, so both are read.
        """
        alias = {
            "VENDOR_NAME": "vendor_name", "INVOICE_RECEIPT_DATE": "transaction_date",
            "INVOICE_RECEIPT_ID": "invoice_number", "TOTAL": "total_cost",
            "SUBTOTAL": "subtotal", "TAX": "tax_total", "CITY": "city",
            "STATE": "jurisdiction", "ZIP_CODE": "postal_code",
            "STREET": "vendor_address", "ADDRESS": "vendor_address",
        }
        out = []
        for doc in response.get("ExpenseDocuments", []):
            fields: Dict[str, ExtractedField] = {}
            for sf in doc.get("SummaryFields", []):
                label = sf.get("Type", {}).get("Text", "")
                name = alias.get(label) or sf.get("LabelDetection", {}).get("Text", label).strip().lower()
                val = sf.get("ValueDetection", {})
                text = val.get("Text")
                # Textract reports confidence per detection; take the value
                # detection's score because that is the number we are trusting.
                fields[name] = ExtractedField(
                    name=name,
                    raw_value=text,
                    confidence=val.get("Confidence"),
                    status=STATUS_EXTRACTED if text else STATUS_ILLEGIBLE,
                )
            out.append(fields)
        return out

    @staticmethod
    def map_table_response(response: Dict[str, Any], columns: List[str]) -> List[Dict[str, ExtractedField]]:
        """Flatten AnalyzeDocument TABLES blocks into one dict per data row."""
        blocks = {b["Id"]: b for b in response.get("Blocks", [])}

        def text_of(block: Dict[str, Any]) -> str:
            words = []
            for rel in block.get("Relationships", []):
                if rel["Type"] == "CHILD":
                    for cid in rel["Ids"]:
                        child = blocks.get(cid, {})
                        if child.get("BlockType") in ("WORD", "SELECTION_ELEMENT"):
                            words.append(child.get("Text", ""))
            return " ".join(w for w in words if w).strip()

        grid: Dict[int, Dict[int, Dict[str, Any]]] = {}
        for b in response.get("Blocks", []):
            if b.get("BlockType") == "CELL":
                grid.setdefault(b["RowIndex"], {})[b["ColumnIndex"]] = b

        rows = []
        for r in sorted(grid):
            if r == 1:  # header row of the printed form
                continue
            fields: Dict[str, ExtractedField] = {}
            for ci, col in enumerate(columns, start=1):
                cell = grid[r].get(ci)
                text = text_of(cell) if cell else ""
                fields[col] = ExtractedField(
                    name=col,
                    raw_value=text or None,
                    confidence=cell.get("Confidence") if cell else None,
                    status=STATUS_EXTRACTED if text else STATUS_EMPTY,
                )
            rows.append(fields)
        return rows

    def fuel_records(self) -> List[ExtractedRecord]:  # pragma: no cover - requires AWS
        raise NotImplementedError(
            "Live Textract extraction is wired through map_expense_response; "
            "set aws.textract_backend to 'recorded' to run without AWS."
        )

    def scanned_trip_records(self) -> List[ExtractedRecord]:  # pragma: no cover - requires AWS
        raise NotImplementedError(
            "Live Textract extraction is wired through map_table_response; "
            "set aws.textract_backend to 'recorded' to run without AWS."
        )


class StructuredParser:
    """Reads Distance log 1.xlsx.

    Spreadsheets need no OCR, so every cell read is recorded at confidence 100.
    That says the characters are certain. It says nothing about whether the
    numbers are right, which is what validation and confidence scoring test.
    """

    SHEET_CONFIDENCE = 100.0

    def __init__(self, xlsx_path: Path) -> None:
        self.path = Path(xlsx_path)

    def trip_records(self) -> List[ExtractedRecord]:
        import openpyxl

        wb = openpyxl.load_workbook(self.path, data_only=True)
        ws = wb.worksheets[0]
        rows = list(ws.iter_rows(values_only=True))
        header = [str(h).strip() if h is not None else "" for h in rows[0]]
        digest = file_sha256(self.path)
        out: List[ExtractedRecord] = []
        for i, raw in enumerate(rows[1:]):
            if all(v is None for v in raw):
                continue
            fields: Dict[str, ExtractedField] = {}
            for col, val in zip(header, raw):
                if not col:
                    continue
                key = col.strip().lower()
                if val is None:
                    fields[key] = ExtractedField(key, None, None, STATUS_EMPTY)
                else:
                    fields[key] = ExtractedField(key, str(val), self.SHEET_CONFIDENCE, STATUS_EXTRACTED)
            src = SourceRef(
                source_document_id="DL1-S1",
                source_filename=self.path.name,
                source_file_sha256=digest,
                source_page=1,
                source_row=i,
                source_asset=f"{self.path.name}#{ws.title}!A{i + 2}",
                container_filename=self.path.name,
            )
            out.append(
                ExtractedRecord(
                    record_kind="trip",
                    source=src,
                    fields=fields,
                    document_class="distance_log_structured",
                    capture_medium="native_spreadsheet",
                    extraction_method="openpyxl_direct_read",
                    extraction_timestamp="",
                    processing_version="1.0.0",
                    page_notes=[f"Worksheet {ws.title}. No vehicle identifier column exists on this sheet."],
                    document_level={},
                )
            )
        log.info("parsed %d trip rows from %s", len(out), self.path.name)
        return out


def build_backend(cfg) -> ExtractionBackend:
    mode = cfg["aws"].get("textract_backend", "recorded")
    if mode == "recorded":
        return RecordedBackend(cfg.path("extracted"), cfg.path("raw"))
    return TextractBackend(cfg["aws"]["raw_bucket"], "raw/", cfg["aws"]["region"])
