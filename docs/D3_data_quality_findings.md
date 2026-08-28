# Deliverable 3: Data quality assessment

Supports rubric: Data Preparation and Quality (15), Explainability (10)

380 quality flags across 172 records. Nothing was corrected; every flag names the
rule, the value observed and the value expected.

## 1. Summary

| Severity | Flags | Meaning |
|---|---|---|
| Critical | 279 | The record cannot support an IFTA conclusion as it stands |
| Warning | 99 | Usable, but something needs explaining |
| Info | 2 | Recorded because a check passed and that is worth knowing |

All 172 records carry at least one flag, but that number is misleading on its own:
155 of them carry the single systemic flag that no vehicle identifier exists.
**Excluding that one rule, 118 of 172 records are flagged and 69 carry a critical
flag.** Both figures are reported because the first sounds worse than it is and the
second is the one an auditor should act on.

## 2. The five categories the handout names

### Missing values

| What is missing | Records | Response |
|---|---|---|
| Vehicle identifier | 155 trips, 16 fuel | Flagged. Cannot be inferred |
| Trip date | 9 spreadsheet rows | Flagged. Trip cannot be placed in a period |
| Distance by jurisdiction | 21 spreadsheet rows | Flagged. The core IFTA element is absent |
| Litres on a fuel receipt | 1 (FI-009) | Flagged. No litres means no credit can be calculated |
| Price and total on cardlock slips | 3 | Flagged as `not_present_on_document`, not as missing |
| Trip start and end times | 155 | Column exists, populated null |
| City on a receipt | 2 | Flagged `illegible`, not guessed from the postal code |

The distinction between the last three rows and the first four is the point. A blank
Unit # box on a cardlock slip is a carrier completeness failure. A cardlock slip
that never prints a price is the vendor's format working normally. A city obscured
by a bad scan is our problem, not the carrier's. Collapsing all of these to NULL
would tell an auditor to chase the wrong party.

The pipeline records four states: `extracted`, `empty_on_document`,
`not_present_on_document`, `illegible`.

**One case worth naming.** FI-004's city is unreadable, but its postal code reads
T4P, which is Red Deer. The pipeline does not fill the city in. An inference from a
postal prefix is a reasonable working assumption and a poor piece of evidence, and
once written into a city column nothing downstream can tell it apart from a value
that was actually printed on the page.

### Duplicate records

| Duplicate | Scope | Effect |
|---|---|---|
| Log sheet filed twice | 17 rows x 2 pages | 13,210 km and 7,681 L counted twice |
| Identical trips | 2 pairs | Same odometer span on different dates |
| Near-duplicate fuel receipts | FI-005 and FI-007 | Identical litres, price and total, four years apart |
| Receipt marked DUPLICATE | FI-006 | Vendor reprint; may already have been claimed |

Near-duplicate detection deliberately keys on the transaction economics rather than
on the date. Real fuel transactions do not repeat to three decimal places, so
identical litres and totals on different dates is a stronger signal than any single
field.

### Inconsistent distances

| Check | Failures | Example |
|---|---|---|
| Odometer span against reported distance | 2 | Thunder Bay to Kingston: span 625 km, reported 1,625 km |
| Reported distance below straight-line distance | 1 | Edmonton to Kelowna reported 575 km; the cities are 600 km apart |
| Route distance against the carrier's own median | 1 | Same route, materially different figure |
| Route continuity | 5 | Trip starts where the previous ended, odometer unbroken |
| Daily distance against hours of service | 3 | Over 1,300 km in one day |

The odometer check is the strongest of these because both numbers are on the same
row of the same document and describe the same movement. They cannot both be right.

The route median check is worth calling out for what it does not need: no external
road network, no assumption about correct distance. A carrier reporting 570 km and
900 km for the same route is internally inconsistent whatever the true figure is.

### Implausible fuel consumption

Trip-level litres per kilometre produces 1.38 L/km on one row, which as a
consumption figure is impossible. It is not evidence of anything. Fuel is bought
when the tank is empty, not in proportion to the distance just travelled, so the
trip-level ratio measures fill timing.

At monthly grain, where the tank starts and ends in a similar state, the picture is
different:

| Period | Distance km | Litres | L/100 km | Change |
|---|---|---|---|---|
| 2022-01 | 13,210 | 7,681 | 58.1 | |
| 2022-02 | 15,520 | 8,508 | 54.8 | -5.7% |
| 2022-03 | 22,400 | 11,891 | 53.1 | -3.2% |
| 2022-04 | 17,515 | 9,070 | 51.8 | -2.4% |
| 2022-05 | 15,755 | 8,312 | 52.8 | +1.9% |
| 2022-06 | 15,710 | 8,372 | 53.3 | +1.0% |

Two things follow. First, the series is stable and falls through winter into spring
then flattens, which is the shape real operations produce and a reason to treat the
fuel figures as broadly genuine. Second, 53.8 L/100 km overall sits at the top of
the normal band for a Class 8 tractor, which is consistent with heavy loads on the
mountain corridor this vehicle runs but is worth an auditor's question.

Recording that as a question rather than a finding is the correct treatment. There
is no vehicle specification in the evidence to compare it against.

### Conflicting values

Eight conflicts, each with a written decision. The resolution rules are the source
precedence order in `config/config.yaml` and the matching logic in
`src/ifta/reconciliation.py`; every decision below is written to
`data/curated/conflict_resolution.parquet` and exported to
`outputs/conflict_resolution.csv`.

| Field | Source A | Source B | Selected | Why |
|---|---|---|---|---|
| trip_date | log `03-06-2016` | FI-011 dated 2016-06-03 | 2016-06-03 | Receipt at Edmonton on one candidate date only |
| trip_date | log `10-08-2022` | FI-001 dated 2022-08-10 | 2022-08-10 | Same reasoning |
| vendor_name | FI-007 `Shell Canada` | FI-005 `SShell Canada` | FI-007 | Valid tax number |
| city | FI-007 `Langley` | FI-005 `Lankey` | FI-007 | Valid tax number |
| phone | FI-007 `(604) 513-9420` | FI-005 `(678) 899-8989` | FI-007 | 604 is BC, 678 is Georgia |
| gst_number | FI-007 `137400032RT` | FI-005 `62165364653` | FI-007 | Nine digits and matches FI-009 |
| postal_code | FI-007 `V1M 3A6` | FI-005 `V1M 3A8` | FI-007 | Same |

The losing value is never erased. Both sit in the `conflict_resolution` table with
the decision method and reason.

## 3. Jurisdiction integrity, the category the handout does not name

These matter more than their size because they move money between jurisdictions
without changing any total.

| Rule | Failures | Effect |
|---|---|---|
| Jurisdiction distances do not sum to trip total | 3 trips | 550 km attributed to nobody |
| Distance claimed in a province never entered | 1 trip | 130 km moved from AB to BC |
| A crossed province with no distance recorded | see above | Understates that jurisdiction |

**The aggregate picture.** Across the six months of the scanned log:

| Jurisdiction | Distance km | Share | Litres bought | Share | Difference |
|---|---|---|---|---|---|
| AB | 71,660 | 72.0% | 44,621 | 82.9% | +10.9 pp |
| BC | 27,900 | 28.0% | 9,213 | 17.1% | -10.9 pp |

Buying fuel where it is cheaper is legal and ordinary, and IFTA exists precisely to
settle it. What this means for the audit is that the BC distance figure directly
determines what BC is owed on the return, so every error in the jurisdiction split
lands on the number that matters most. The 550 km unallocated and the 130 km
misallocated are small in themselves and sit exactly on that calculation.

## 4. Extraction quality

| Source | Records | Mean min confidence | Range |
|---|---|---|---|
| Scanned log pages | 134 | 93.7 | 92.0 to 93.5 |
| Spreadsheet | 21 | 100.0 | native read, no OCR |
| Fuel receipts | 17 | 87.6 | 38.0 to 97.0 |

The receipts carry all the variance, which is expected: they are photographs of
thermal paper in varying condition, and the log sheets are clean scans of a printed
form.

Two records fall below the manual verification threshold:

| Record | Score | Why |
|---|---|---|
| FI-013 | 54.5 | OCR 38; no price or total on the document, so nothing can be checked |
| Thunder Bay to Kingston trip | 64.8 | Read perfectly at 100; failed its arithmetic check |

Those two are worth contrasting. One is unreadable, the other is entirely legible
and wrong. They score similarly and need completely different responses, which is
why `checks_available` is reported alongside the score.

## 5. Reliability and confidence scoring

The handout asks for a confidence framework: the factors that influence it, how it
is calculated, and how an auditor should read it. The implementation is
`src/ifta/confidence.py`; this is what it does and why.

**Confidence answers one question only: how much can the values in this record be
trusted.** It is deliberately not the question of whether the record looks
suspicious, which is what the risk score in `src/ifta/risk_scoring.py` handles. A
perfectly legible receipt can describe improper behaviour, and a barely readable
receipt can describe an ordinary purchase. Section 6 is entirely about keeping
those two apart.

### The five factors

Each is scored 0 to 100, then combined with the weights in `config/config.yaml`.

| Factor | Weight | What it measures | How it is scored |
|---|---|---|---|
| OCR confidence | 25 | Can the characters be read | The minimum per-field confidence across the required fields, not the mean. One unreadable litres value invalidates the record even if everything else is crisp |
| Completeness | 20 | Are the IFTA-required elements present | Weighted 0.8 on the critical fields, 0.2 on the desirable ones |
| Schema validity | 15 | Do values parse and sit in a legal range | Starts at 100, drops 25 for each schema failure such as an illegible date or an out-of-range price |
| Internal consistency | 25 | Does the document agree with itself | Three states, described below |
| Cross-source support | 15 | Does independent evidence corroborate it | Carried from reconciliation; defaults to 30 when nothing independent touches the record |

### How it is calculated

The score is the weighted average of the five, on a 0 to 100 scale, and the record
is placed in a band:

- **85 and above: high.** Usable as it stands.
- **65 to 84: moderate.** Usable with the noted caveat.
- **Below 65: manual verification required.** No audit conclusion until a person
  has looked at the source.

The bands are in `config/config.yaml` under `confidence.bands`, so a reviewer who
disagrees can change the threshold and rerun.

**The one design decision worth stating.** Internal consistency has three states,
and their ordering took a test to get right:

| State | Score | Meaning |
|---|---|---|
| Checked and passed | 85 or 100 | The document's own numbers agree |
| Nothing to check | 50 | No information either way, so the midpoint |
| Checked and failed | 40 or below | Positive evidence that a printed number is wrong |

"Checked and failed" scores *below* "nothing to check" on purpose. A receipt whose
litres, price and total do not multiply out has told us something is wrong; a
cardlock slip that prints no price has told us nothing. Scoring the second as worse
would punish a document for the format its vendor chose.

### How an auditor should read it

A confidence score is a statement about the evidence, not about the carrier. A low
score means "do not rely on these numbers yet", never "this carrier did something".
The number that says whether to investigate the carrier is the risk score, and the
two are never merged. Every record also carries `checks_available`, so an auditor
can see whether a mid-range score came from a document that failed its checks or
from one that offered nothing to check. Those need different responses, which is
the subject of the next section.

## 6. Extraction error versus business anomaly

The handout asks how the system separates an OCR or extraction problem from a
genuine business anomaly. The two records in section 4 are the worked example.

| Record | Confidence | Risk | The problem is |
|---|---|---|---|
| FI-013 | 54.5, OCR 38 | driven by an unreadable figure | in the reading |
| Thunder Bay to Kingston trip | 64.8, read at 100 | driven by a failed arithmetic check | in the numbers |

Both score in a similar range and both would draw attention, but they need opposite
responses. FI-013 needs a better scan. The Thunder Bay trip needs an auditor,
because it was read perfectly and is still internally contradictory.

**The mechanism that separates them is that confidence and risk are computed on
different inputs.** An extraction problem shows up as a low OCR sub-score and
schema failures, which pull confidence down. A business anomaly shows up as a
consistency failure on fields that were read cleanly, which raises risk while
confidence stays high. A record can therefore be high risk and high confidence, or
high risk and low confidence, and those two combinations mean different things.

The routing in `src/ifta/risk_scoring.py` makes this explicit rather than leaving
it to judgement. The recommended action for each record follows both axes:

| Risk | Confidence | Recommended action | Reading |
|---|---|---|---|
| High | At or above moderate | `investigate_business_behaviour` | Read cleanly and still wrong: an auditor's case |
| High | Below moderate | `verify_source_document_first` | Suspicious, but the reading is not trustworthy yet: re-scan before acting |
| Low or medium | Below moderate | `data_remediation` | Not alarming, but the evidence needs improving |
| Low or medium | At or above moderate | `routine` | Nothing pressing |

The row that matters is the second. Without it, a record that is merely hard to
read would be reported to an auditor as suspicious behaviour, and the auditor would
spend time chasing an anomaly that lives in the scan rather than in the carrier's
operation. Separating the scores is what prevents that, and it is why they are
never combined into one number.

## 7. What was deliberately not done

- No value was corrected, filled, or interpolated
- No place name was fuzzy-matched; the alias table in `config/reference_data.yaml`
  is explicit and reviewable, so `Lankey` resolves to Langley because a person wrote
  that down, not because an edit distance cleared a threshold
- No ambiguous date was resolved by locale; two remain ambiguous because no evidence
  settles them
- No record was dropped, including the duplicated sheet, which stays in the curated
  tables flagged as a duplicate so the duplication itself remains auditable
