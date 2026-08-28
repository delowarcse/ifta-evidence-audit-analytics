"""Standardization of extracted values.

The governing rule for this module: the raw value is never overwritten. Every
normalized field is written alongside its raw counterpart plus, where relevant,
a flag explaining what happened. An auditor defending a finding has to be able
to show the characters that were on the paper, not our tidied version of them.

Where a value is genuinely ambiguous, this module refuses to guess. Ambiguous
dates come out as candidates plus a flag, and reconciliation resolves them from
corroborating evidence rather than from a coin toss on locale.
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple

log = logging.getLogger(__name__)

_NUM_RE = re.compile(r"-?\d+(?:[.,]\d+)?")
# Question mark and horizontal ellipsis (U+2026), the two markers the extraction
# layer writes where a character could not be read. Escaped rather than literal so
# this file stays pure ASCII.
_ILLEGIBLE_RE = re.compile(r"[?\u2026]")


@dataclass
class NormalizedValue:
    """A normalized value carrying its own provenance."""

    raw: Optional[str]
    value: Any
    rule_id: Optional[str] = None
    flags: Tuple[str, ...] = ()
    candidates: Tuple[Any, ...] = ()

    @property
    def ok(self) -> bool:
        return self.value is not None


# --------------------------------------------------------------------------
# numbers
# --------------------------------------------------------------------------

def normalize_number(raw: Optional[str], field: str = "") -> NormalizedValue:
    """Pull a number out of a printed value.

    Anything with an illegible marker is refused rather than guessed at, because
    a partially read number is worse than a missing one: it looks usable.
    """
    if raw is None or str(raw).strip() == "":
        return NormalizedValue(raw, None, "NUM-EMPTY")
    text = str(raw).strip()
    if _ILLEGIBLE_RE.search(text):
        return NormalizedValue(raw, None, "NUM-ILLEGIBLE", ("illegible_numeric",))
    m = _NUM_RE.search(text.replace(",", ""))
    if not m:
        return NormalizedValue(raw, None, "NUM-UNPARSEABLE", ("unparseable_numeric",))
    try:
        val = float(m.group(0))
    except ValueError:
        return NormalizedValue(raw, None, "NUM-UNPARSEABLE", ("unparseable_numeric",))
    if math.isnan(val) or math.isinf(val):
        return NormalizedValue(raw, None, "NUM-UNPARSEABLE", ("unparseable_numeric",))
    return NormalizedValue(raw, val, "NUM-OK")


# --------------------------------------------------------------------------
# dates
# --------------------------------------------------------------------------

_MONTHS = {m.lower(): i for i, m in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], start=1)}

# Formats that carry no ambiguity because the year is unmistakably first, or the
# month is spelled out.
_UNAMBIGUOUS = [
    (re.compile(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})"), lambda m: (int(m[1]), int(m[2]), int(m[3]))),
    (re.compile(r"^(\d{4})(\d{2})(\d{2})$"), lambda m: (int(m[1]), int(m[2]), int(m[3]))),
    (re.compile(r"^([A-Za-z]{3})-(\d{1,2})-(\d{4})$"),
     lambda m: (int(m[3]), _MONTHS[m[1].lower()], int(m[2]))),
    (re.compile(r"^([A-Za-z]{3,9})\s+(\d{1,2}),?\s+(\d{4})$"),
     lambda m: (int(m[3]), _MONTHS[m[1][:3].lower()], int(m[2]))),
]

_TWO_PART = re.compile(r"^(\d{1,2})[-/](\d{1,2})[-/](\d{2,4})$")


def _mk(y: int, mo: int, d: int) -> Optional[date]:
    try:
        return date(y, mo, d)
    except ValueError:
        return None


def normalize_date(raw: Optional[str], prefer_day_first: bool = True) -> NormalizedValue:
    """Parse a printed date.

    Two-part numeric dates such as 03-06-2016 are the hard case. Rather than
    assuming a locale, both readings are returned as candidates and the record
    is flagged. Reconciliation resolves them against other evidence; anything
    still unresolved stays visibly unresolved.
    """
    if raw is None or str(raw).strip() == "":
        return NormalizedValue(raw, None, "DATE-EMPTY")
    text = str(raw).strip()

    if _ILLEGIBLE_RE.search(text):
        return NormalizedValue(raw, None, "DATE-ILLEGIBLE", ("illegible_date",))

    # Spreadsheet cells arrive as "2025-11-30 00:00:00".
    text = text.split(" 00:00:00")[0].strip()

    for pattern, extract in _UNAMBIGUOUS:
        m = pattern.match(text)
        if m:
            y, mo, d = extract(m)
            dt = _mk(y, mo, d)
            if dt:
                return NormalizedValue(raw, dt, "DATE-UNAMBIGUOUS")
            return NormalizedValue(raw, None, "DATE-INVALID", ("invalid_date",))

    m = _TWO_PART.match(text)
    if m:
        a, b, y = int(m[1]), int(m[2]), int(m[3])
        if y < 100:                       # 22 -> 2022 on the scanned log sheets
            y += 2000
        day_first = _mk(y, b, a)          # a = day,   b = month
        month_first = _mk(y, a, b)        # a = month, b = day
        if day_first and month_first and day_first != month_first:
            chosen = day_first if prefer_day_first else month_first
            return NormalizedValue(
                raw, chosen, "DATE-AMBIGUOUS",
                ("ambiguous_date_format",),
                tuple(sorted({day_first, month_first})),
            )
        resolved = day_first or month_first
        if resolved:
            return NormalizedValue(raw, resolved, "DATE-SINGLE-VALID")
        return NormalizedValue(raw, None, "DATE-INVALID", ("invalid_date",))

    return NormalizedValue(raw, None, "DATE-UNPARSEABLE", ("unparseable_date",))


def normalize_time(raw: Optional[str]) -> NormalizedValue:
    if raw is None or str(raw).strip() == "":
        return NormalizedValue(raw, None, "TIME-EMPTY")
    text = str(raw).strip().upper()
    m = re.match(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?\s*(AM|PM)?$", text)
    if m:
        h, mi, s = int(m[1]), int(m[2]), int(m[3] or 0)
        if m[4] == "PM" and h < 12:
            h += 12
        if m[4] == "AM" and h == 12:
            h = 0
        if 0 <= h < 24 and 0 <= mi < 60:
            return NormalizedValue(raw, f"{h:02d}:{mi:02d}:{s:02d}", "TIME-OK")
    # The co-op statement prints times as HHMM with no separator.
    if re.match(r"^\d{4}$", text):
        h, mi = int(text[:2]), int(text[2:])
        if 0 <= h < 24 and 0 <= mi < 60:
            return NormalizedValue(raw, f"{h:02d}:{mi:02d}:00", "TIME-HHMM")
    return NormalizedValue(raw, None, "TIME-UNPARSEABLE", ("unparseable_time",))


# --------------------------------------------------------------------------
# places
# --------------------------------------------------------------------------

class Gazetteer:
    """Resolves the place spellings that appear in the evidence.

    Matching is alias-driven rather than fuzzy. "Lankey" resolves to Langley
    because that alias is listed in reference_data.yaml with a reviewer's name
    on it, not because an edit-distance threshold happened to clear. An auditor
    can read the mapping table; they cannot read a similarity score.
    """

    def __init__(self, reference: Dict[str, Any]) -> None:
        self.entries = reference.get("gazetteer", [])
        self._lookup: Dict[str, Dict[str, Any]] = {}
        for e in self.entries:
            for key in [e["canonical"]] + list(e.get("aliases", [])):
                self._lookup[self._key(key)] = e
            # bare city name without the province suffix
            self._lookup.setdefault(self._key(e["canonical"].split(",")[0]), e)

    @staticmethod
    def _key(s: str) -> str:
        return re.sub(r"[^a-z0-9]", "", str(s).lower())

    def resolve(self, raw: Optional[str]) -> NormalizedValue:
        if raw is None or str(raw).strip() == "":
            return NormalizedValue(raw, None, "GAZ-EMPTY")
        text = str(raw).strip()
        hit = self._lookup.get(self._key(text))
        if hit:
            flags = () if self._key(text) == self._key(hit["canonical"]) else ("place_name_standardized",)
            return NormalizedValue(raw, hit["canonical"], "GAZ-MATCH", flags)
        return NormalizedValue(raw, None, "GAZ-NOMATCH", ("unresolved_place_name",))

    def jurisdiction_of(self, canonical: Optional[str]) -> Optional[str]:
        if not canonical:
            return None
        hit = self._lookup.get(self._key(canonical))
        return hit["jur"] if hit else None

    def coords(self, canonical: Optional[str]) -> Optional[Tuple[float, float]]:
        if not canonical:
            return None
        hit = self._lookup.get(self._key(canonical))
        return (hit["lat"], hit["lon"]) if hit else None

    def parse_route_cell(self, raw: Optional[str]) -> Dict[str, Any]:
        """Handle log cells that describe a route rather than a single place.

        Several rows put "nisku to grande prairie" in the Starting Point column.
        That is not a typo, it is the driver recording a multi-leg day in one
        row. It matters because a row covering two legs cannot be checked
        against a single origin-destination distance, and its jurisdiction
        split describes the whole day rather than one movement.
        """
        if raw is None or str(raw).strip() == "":
            return {"place": None, "waypoints": [], "is_compound": False, "flags": ("missing_place",)}
        text = str(raw).strip()
        parts = re.split(r"\s+to\s+", text, flags=re.IGNORECASE)
        if len(parts) == 1:
            nv = self.resolve(text)
            return {"place": nv.value, "waypoints": [], "is_compound": False,
                    "flags": nv.flags, "rule_id": nv.rule_id}
        resolved = [self.resolve(p) for p in parts]
        places = [r.value for r in resolved]
        flags: List[str] = ["compound_route_description"]
        if any(v is None for v in places):
            flags.append("unresolved_place_name")
        return {"place": places[0], "waypoints": [p for p in places[1:] if p],
                "is_compound": True, "flags": tuple(flags), "rule_id": "GAZ-COMPOUND"}


# --------------------------------------------------------------------------
# fuel type and jurisdiction
# --------------------------------------------------------------------------

def normalize_fuel_type(raw: Optional[str], reference: Dict[str, Any]) -> NormalizedValue:
    if raw is None or str(raw).strip() == "":
        return NormalizedValue(raw, None, "FUEL-EMPTY")
    key = str(raw).strip().upper()
    mapping = reference.get("fuel_type_map", {})
    hit = mapping.get(key)
    if hit is None:
        for k, v in mapping.items():
            if key.startswith(k):
                hit = v
                break
    if hit is None:
        return NormalizedValue(raw, None, "FUEL-UNMAPPED", ("unmapped_fuel_type",))
    return NormalizedValue(raw, hit["class"], "FUEL-MAPPED")


def fuel_grade(raw: Optional[str], reference: Dict[str, Any]) -> Optional[str]:
    if raw is None:
        return None
    hit = reference.get("fuel_type_map", {}).get(str(raw).strip().upper())
    return hit.get("grade") if hit else None


_JUR_RE = re.compile(r"\b(AB|BC|SK|MB|ON|QC|YT|NT|NU|NS|NB|PE|NL)\b", re.IGNORECASE)


def normalize_jurisdiction(raw: Optional[str], reference: Dict[str, Any]) -> NormalizedValue:
    if raw is None or str(raw).strip() == "":
        return NormalizedValue(raw, None, "JUR-EMPTY")
    m = _JUR_RE.search(str(raw).upper())
    if not m:
        return NormalizedValue(raw, None, "JUR-UNPARSEABLE", ("unparseable_jurisdiction",))
    code = m.group(1).upper()
    if code not in reference.get("jurisdictions", {}):
        return NormalizedValue(raw, code, "JUR-UNKNOWN", ("jurisdiction_outside_reference",))
    return NormalizedValue(raw, code, "JUR-OK")


def haversine_km(a: Tuple[float, float], b: Tuple[float, float]) -> float:
    """Great-circle distance. Used only as a floor for road distance checks."""
    r = 6371.0088
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    dlat, dlon = lat2 - lat1, lon2 - lon1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))
