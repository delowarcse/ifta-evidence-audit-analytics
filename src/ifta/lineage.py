"""Lineage and traceability.

The audit requirement is that any number an auditor sees in a query result can
be walked back to a specific region of a specific original file. Three things
make that work:

1. Deterministic identifiers. A record id is a hash of the things that locate
   the record in its source, never a random uuid and never a row counter. Rerun
   the pipeline and you get the same ids, so reruns update rows instead of
   duplicating them.
2. A content hash of every source file, so the pipeline can prove the file it
   read is the file the auditor is looking at.
3. A lineage event per record per stage, written as its own table.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

log = logging.getLogger(__name__)


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def stable_id(prefix: str, *parts: Any) -> str:
    """Deterministic id from the record's position in its source.

    Rerunning the pipeline on unchanged input must produce unchanged ids,
    otherwise every rerun would look like a fresh set of records to Athena and
    the curated tables would accumulate duplicates.
    """
    payload = "|".join("" if p is None else str(p) for p in parts)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]
    return f"{prefix}-{digest}"


def new_run_id() -> str:
    """One id per pipeline execution, stamped on every record it writes."""
    return "run-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]


@dataclass
class SourceRef:
    """Where a record physically came from."""

    source_document_id: str
    source_filename: str
    source_file_sha256: str
    source_page: Optional[int] = None
    source_row: Optional[int] = None
    source_asset: Optional[str] = None
    container_filename: Optional[str] = None

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class LineageEvent:
    """One transformation applied to one record.

    `before` and `after` are kept for the fields the stage actually touched.
    That is what lets an auditor see the exact moment a value changed and what
    rule changed it.
    """

    event_id: str
    record_id: str
    pipeline_run_id: str
    stage: str
    action: str
    field_name: Optional[str] = None
    before: Optional[str] = None
    after: Optional[str] = None
    rule_id: Optional[str] = None
    detail: Optional[str] = None
    event_timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


class LineageRecorder:
    """Collects lineage events for the run and emits them as a table.

    Held in memory here because the demonstration dataset is small. At scale
    this becomes an append to a partitioned Parquet dataset or a DynamoDB
    write; the call sites do not change.
    """

    def __init__(self, pipeline_run_id: str) -> None:
        self.run_id = pipeline_run_id
        self._events: List[LineageEvent] = []

    def record(
        self,
        record_id: str,
        stage: str,
        action: str,
        field_name: Optional[str] = None,
        before: Any = None,
        after: Any = None,
        rule_id: Optional[str] = None,
        detail: Optional[str] = None,
    ) -> None:
        ev = LineageEvent(
            event_id=stable_id("ev", record_id, stage, action, field_name, len(self._events)),
            record_id=record_id,
            pipeline_run_id=self.run_id,
            stage=stage,
            action=action,
            field_name=field_name,
            before=None if before is None else str(before),
            after=None if after is None else str(after),
            rule_id=rule_id,
            detail=detail,
        )
        self._events.append(ev)

    def normalization(self, record_id: str, field_name: str, before: Any, after: Any, rule_id: str) -> None:
        """Only record a normalization when the value actually changed.

        Logging a no-op transformation on every field would bury the handful of
        events an auditor cares about under thousands of identical rows.
        """
        if str(before) == str(after):
            return
        self.record(record_id, "normalization", "value_normalized", field_name, before, after, rule_id)

    @property
    def events(self) -> List[LineageEvent]:
        return self._events

    def to_records(self) -> List[Dict[str, Any]]:
        return [e.as_dict() for e in self._events]

    def write_json(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_records(), indent=1))
        log.info("wrote %d lineage events to %s", len(self._events), path.name)
