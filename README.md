# IFTA evidence extraction, normalization, analytics and audit risk

Candidate assessment, Government of Alberta Data Scientist, Req ID 86144.

Takes 24 files of IFTA audit evidence, most of it scanned images with no text layer,
and produces a ranked list of cases an auditor can open, each traceable back to the
page it came from.

### Quick Start

```bash
pip install -r requirements.txt
make run      # seconds, not minutes
make test     # 100 tests
```

Windows has no `make`; use `python run.py` and `pytest tests` instead - see
**Reproducing** below for the exact commands.

## What it found

From four supplied files, 17 fuel purchase records and 155 trip records, 380 quality
flags, 8 evidence conflicts each with a written decision, and 11 distinct findings.

The three cases ranked highest:

1. **A monthly distance log sheet was submitted twice.** Pages 5 and 6 of the scanned
   PDF are the same January 2022 sheet, all 17 rows identical. 13,210 km and 7,681
   litres counted twice, which is 13 percent of the distinct distance in the submission.
2. **Two fuel receipts record an identical transaction four years apart**, matching two
   distance log rows carrying identical odometer readings. One carries Shell's
   nine-digit business number, corroborated by an unrelated Shell receipt in the same
   submission; the other carries eleven digits matching nothing, a Georgia telephone
   area code on a British Columbia receipt, and prices per gallon while measuring in
   litres.
3. **130 km claimed in a province the trip never entered.** Grande Prairie to Nisku,
   both in Alberta, with 130 of 530 km recorded as British Columbia distance.

Nothing is described as fraud. The filed IFTA returns were not supplied, so every
finding states what it cannot determine.

## The three design decisions that matter

**Confidence and risk are separate scores and are never merged.** Confidence asks how
much the data can be trusted; risk asks how strongly it warrants review. A record with
high risk and low confidence goes back for re-scanning, not to an auditor, because the
anomaly may be in the reading. Merging them destroys exactly that distinction.

**Nothing is corrected, only flagged.** Every normalized value sits beside its raw
original with a lineage event recording the rule that changed it. `Fort St. Jhon, BC`
stays in the curated table next to `Fort St. John, BC`.

**Records are clustered into findings before anything is ranked.** The duplicated log
sheet is 34 individually suspicious records and one thing an auditor would go and do.
Ranked by record, that single issue filled the entire top ten.

## Layout

```
ifta-audit-analytics/
  README.md
  IFTA_Case_Study_Presentation.pptx   the 14-slide deck
  requirements.txt
  Makefile
  config/
    config.yaml              thresholds, weights, bands, source precedence
    reference_data.yaml      gazetteer, tax rates, fuel types, border crossings
    logging.yaml
  data/
    raw/                     the 4 supplied files plus 21 extracted page images
    extracted/               recorded OCR output, per-field confidence, uncleaned
    curated/                 21 Parquet tables
    quarantine/
  src/ifta/
    config.py                config loading, env placeholder expansion
    lineage.py               deterministic ids, content hashes, lineage events
    extraction.py            Textract and recorded backends, structured parser
    ingestion.py             evidence register, record assembly
    normalization.py         dates, numbers, places, fuel types, jurisdictions
    validation.py            22 quality rules, flag only, never repair
    reconciliation.py        ambiguity resolution, source precedence, matching
    confidence.py            5-component record reliability score
    features.py              17 engineered features at 4 grains
    anomaly.py               robust statistics and Isolation Forest
    risk_scoring.py          6-component audit risk, recommended action
    findings.py              clusters records into distinct audit cases
    pipeline.py              orchestration and CLI
  docs/                        the written deliverables, mapped below
  notebooks/                   3, all execute against the curated tables
  tests/                       100 tests
  sql/                         Glue DDL, quality checks, audit analysis
  infrastructure/              operator notes; deployment is not required
  outputs/
    executive_briefing.html  the one-page briefing
    architecture_diagram.svg
    audit_priorities.csv     the top three
    audit_findings_all.csv   all 11
    run_summary.json
```

## Where each deliverable is

The eight deliverables the assessment asks for, and the two discussion sections.

| # | Deliverable | Where |
|---|---|---|
| 1 | Solution architecture | [docs/D1_aws_architecture.md](docs/D1_aws_architecture.md), [outputs/architecture_diagram.svg](outputs/architecture_diagram.svg) |
| 2 | Implementation | [src/ifta/](src/ifta/) (13 modules), [notebooks/](notebooks/) (3), [sql/](sql/), [tests/](tests/) (100) |
| 3 | Data quality assessment | [docs/D3_data_quality_findings.md](docs/D3_data_quality_findings.md) |
| 4 | ML-ready dataset description | [docs/D4_ml_ready_schema.md](docs/D4_ml_ready_schema.md) |
| 5 | Feature engineering summary | [docs/D5_feature_engineering.md](docs/D5_feature_engineering.md) |
| 6 | Analytics / ML results | [docs/D6_analytical_ml_methodology.md](docs/D6_analytical_ml_methodology.md) |
| 7 | Executive briefing | [outputs/executive_briefing.html](outputs/executive_briefing.html) |
| 8 | Audit prioritization | [docs/D8_top_three_audit_priorities.md](docs/D8_top_three_audit_priorities.md) |
| n/a | Scaling 10k to 100M files | [docs/scalability_10k_to_100m.md](docs/scalability_10k_to_100m.md) |
| n/a | Future state, six months | [docs/future_state_roadmap.md](docs/future_state_roadmap.md) |

Deliverables 2 and 7 are the artefacts themselves rather than documents about
them, which is why `docs/` skips those two numbers.

## Reproducing

Python 3.7 or later. Developed and verified on 3.7.4 with pandas 1.3.5, scikit-learn
1.0.2, pyarrow 12.0.1.

**macOS / Linux:**
```bash
make install
make run                                        # writes data/curated and outputs
make test                                       # 100 tests
python -m ifta.pipeline --config config/config.yaml    # equivalent to make run
```

**Windows (no `make`):**
```bash
pip install -r requirements.txt
python run.py                                   # equivalent to make run, no PYTHONPATH needed
pytest tests                                    # 100 tests
```

`run.py` adds `src/` to `sys.path` itself, so it works unmodified on any OS without
setting `PYTHONPATH`. The `make` targets are a convenience wrapper around the same
`python -m ifta.pipeline` call shown above; only the wrapper is macOS/Linux-specific.

Runtime on the supplied evidence is a few seconds on a laptop, dominated by library
imports and file hashing rather than by the 172 records. It varies with machine load;
under contention it has taken half a minute.

Reruns over unchanged evidence produce identical data. Record ids are a hash of the
source document and row rather than a counter, so a rerun overwrites the same rows
instead of appending, and every derived value lands the same way twice. The test
suite runs the pipeline twice and compares.

Two columns are expected to change between runs and are the only things that do:
`pipeline_run_id`, which stamps each row with the run that wrote it, and
`event_timestamp` on `lineage_event`. Ignoring those two, all 21 curated tables are
identical across runs, including across separate processes.

No AWS account, credentials or network access is required. The extraction backend
replays recorded output by default; `aws.textract_backend: textract` in
`config/config.yaml` switches to live Textract, and the response mapping is in
`src/ifta/extraction.py`.

No credential appears anywhere in this repository. Bucket names and key aliases are
`${IFTA_RAW_BUCKET}` style placeholders resolved from the environment at load time,
and an unresolved placeholder is left visible in logs rather than silently blanked.

## Configuration

Every threshold, weight and band is in `config/config.yaml`. None is inline in `src/`.
Changing the confidence band from 65 to 70 is a config edit and a rerun. That is also
what makes the weights arguable: a reviewer who disagrees can change them and see the
effect in seconds.

`config/reference_data.yaml` holds the reference data an auditor should be able to
review directly: the place-name gazetteer with its aliases, GST and HST rates, federal
fuel charge rates, fuel type mappings, and highway border crossing points.

## Known limitations

The three that most affect the finding:

- **Extraction confidence is recorded against a documented legibility rubric, not
  measured from live Textract.** The bands would need recalibrating on a labelled
  sample before production. This is the largest gap between the case study and a
  deployed system.
- **No vehicle identifier exists anywhere in the distance evidence**, so per-vehicle
  fuel economy, the strongest test available to an IFTA auditor, cannot be computed.
- **The filed IFTA returns were not supplied**, so findings describe the evidence
  bundle and not what was claimed.
