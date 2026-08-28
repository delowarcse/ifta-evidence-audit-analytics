# Deliverable 4: ML-ready dataset description

Supports rubric: Data Preparation and Quality (15), AWS Architecture (15)

## 1. Shape of the model

Twenty-one tables in three groups. It is deliberately not a full star schema.

**Why no dimensional model.** A conventional design would give `dim_vehicle`,
`dim_vendor`, `dim_location` with surrogate keys. `dim_vehicle` is impossible: there
is no vehicle identifier in any distance record, so the table would have no natural
key and every fact row would point at an "unknown" member. That is not a dimension,
it is a null with extra steps. `dim_vendor` and `dim_location` would each hold fewer
than fifty rows and buy nothing over the denormalized columns already present.

At production volume, with vehicle identifiers present, `dim_vehicle` becomes the
most valuable table in the model. It is absent because the data does not support it,
and that absence is itself a finding.

## 2. Tables

### Facts

| Table | Grain | Rows | Purpose |
|---|---|---|---|
| `fact_fuel_purchase` | One fuel transaction | 17 | Normalized purchases with raw values beside them |
| `fact_trip` | One trip record | 155 | Normalized trips with jurisdiction detail |
| `fact_fuel_features` | One fuel record | 17 | Engineered features |
| `fact_trip_features` | One trip record | 155 | Engineered features |
| `fact_period_summary` | Month | 6 | Where fuel economy is actually meaningful |
| `fact_jurisdiction_summary` | Jurisdiction | 7 | Fuel against distance, the IFTA calculation |
| `fact_confidence` | Record | 172 | Five components plus the total |
| `fact_audit_risk` | Record | 172 | Six components, band, recommended action |
| `fact_audit_finding` | Finding | 11 | Records clustered into audit cases |
| `fact_statistical_outlier` | Record and feature | 71 | Robust z and IQR results |
| `fact_model_score` | Record | 155 | Isolation Forest output |
| `fact_risk_explanation` | Record | 15 | Plain-language reason for the top scores |

### Governance

| Table | Grain | Rows | Purpose |
|---|---|---|---|
| `evidence_register` | Source file | 24 | Hash and size of every file |
| `data_quality_event` | Flag | 380 | Rule, severity, observed, expected |
| `lineage_event` | Transformation | 682 | Before, after, rule, run |
| `conflict_resolution` | Conflict | 8 | Both values, selection, written reason |
| `fuel_trip_match` | Fuel record | 17 | Match status and day offset |
| `dim_entity_risk` | Operation | 4 | Roll-up to the entities the evidence supports |

### Trends

`trend_daily` (129), `trend_weekly` (39), `trend_monthly` (17).

## 3. Column specification

A representative selection of `fact_trip` columns is shown below. The Glue DDL in
`sql/00_create_tables.sql` registers the core analytical columns for the seven
tables an auditor queries directly; the complete column set for every table is
the Parquet schema itself, carried in each file and readable with any Parquet
tool.

| Column | Type | Description | Source | Transformation | Nulls | Confidence | Quality |
|---|---|---|---|---|---|---|---|
| `trip_record_id` | string | Deterministic key | derived | sha256 of document and row | never | n/a | n/a |
| `source_file_sha256` | string | Content hash | file | sha256 | never | n/a | n/a |
| `trip_date_raw` | string | Exactly as printed | evidence | none | when blank | `ocr_confidence_min` | `missing_trip_date` |
| `trip_date` | date | Normalized | derived | parse; ambiguity resolved from evidence only | when unresolvable | inherits | `ambiguous_date_format` |
| `date_resolution` | string | How ambiguity was settled | derived | records the method | when not ambiguous | n/a | n/a |
| `origin_raw` | string | As printed | evidence | none | never | per field | n/a |
| `origin` | string | Canonical place | derived | alias table lookup | when unresolvable | inherits | `unresolved_place_name` |
| `origin_is_compound` | boolean | Cell describes several legs | derived | route parse | never | n/a | `compound_route_description` |
| `distance_km` | double | Reported distance | evidence | numeric parse | when blank | per field | `odometer_distance_mismatch` |
| `km_ab` .. `km_yt` | double | Distance by jurisdiction | evidence | numeric parse | **blank means blank, not zero** | per cell | `jurisdiction_sum_mismatch` |
| `fuel_ab` .. `fuel_qc` | double | Litres bought by jurisdiction | evidence | numeric parse | blank means blank | per cell | `low_confidence_jurisdiction_cell` |
| `vehicle_id` | string | VIN or unit | evidence | none | **always null here** | n/a | `missing_vehicle_id` |
| `ocr_confidence_min` | double | Weakest required field | extraction | minimum | never | is the confidence | `low_extraction_confidence` |
| `pipeline_run_id` | string | Which run wrote this | derived | stamp | never | n/a | n/a |

**Null handling is the row that matters.** A blank jurisdiction cell is stored as
null, never as zero. Storing zero would assert the carrier travelled no distance in
that province, which is a claim the evidence does not make, and it would silently
satisfy the jurisdiction-sum check. The June trip with a blank AB cell would have
passed validation and its 450 km of unattributed distance would never have surfaced.

Every normalized column has a `*_raw` twin. The rule is absolute.

## 4. Format

**Parquet with Snappy.** Columnar, so a query reading 3 of 60 columns reads 3.
Snappy over gzip because Snappy is splittable, which matters for parallel reads;
gzip saves roughly 20 percent more space and costs more in read parallelism than it
saves in storage.

Observed here: 172 records across 21 tables, 337 KB total. The `fact_trip` table is
52 KB for 155 rows with 63 columns.

**Schema evolution.** Parquet carries its own schema, so adding a column is
backward compatible: existing files simply lack it and readers return null. This
matters because business rules will change, and the alternative, rewriting history,
would break the lineage guarantee.

## 5. Partitioning

**At this scale: none, deliberately.** 172 records partitioned by year and month
would create 6 partitions averaging 29 records, more metadata than data. Athena
would spend longer listing partitions than scanning. Partitioning small data makes
it slower.

**At production scale: `report_year` and `report_month`** on the fact tables.
Nearly every audit query is scoped to a reporting period, so this is the filter that
appears in almost every WHERE clause, and carriers file continuously so the
partitions come out evenly sized.

**Jurisdiction is deliberately not a partition key**, despite being an obvious
candidate. Seven Canadian jurisdictions with heavy skew toward AB and BC would give
badly unbalanced partitions. Jurisdiction filters are already cheap because the
column is low cardinality and dictionary-encoded inside each Parquet file, so
partitioning on it adds planning cost without reducing bytes scanned.

**Over-partitioning is the more common failure.** Partitioning by year, month, day
and jurisdiction would give roughly 25,000 partitions a year, most holding a handful
of rows. The small-file problem that creates costs more than the pruning saves.

## 6. Query optimization

| Technique | Effect |
|---|---|
| Partition pruning on period | A single-quarter query reads 1/28th of a seven-year dataset |
| Columnar projection | Selecting 5 of 63 columns reads 5 |
| Predicate pushdown | Parquet row-group statistics skip groups that cannot match |
| Dictionary encoding | Jurisdiction, band and status columns compress heavily and filter fast |
| File compaction | Target 128 MB to 1 GB per file; many small files is the main Athena performance killer |
| Athena workgroup limits | A per-query bytes-scanned cap prevents an accidental full-table scan |

## 7. What makes this ML-ready

**One row per entity at a defined grain**, with the grain stated. Feature tables are
separate from fact tables so a model reads a clean numeric matrix.

**No leakage by construction.** The features fed to the model exclude everything
derived from a quality flag. If a rule already knows a record is a duplicate, letting
the model see that flag would have it rediscover the rule engine's output, and the
two layers would stop being independent evidence. The model sees only operating
quantities: distance, circuity, route deviation, litres per kilometre, unallocated
distance.

**Nulls are meaningful and preserved.** Median imputation happens inside the model
step only, and the count of imputed features is written to `fact_model_score` so a
high score driven by imputed values can be discounted.

**Reproducible.** Random seed in config, deterministic record ids, versions stamped
on every row. The same input produces byte-identical output, which the test suite
verifies by running the pipeline twice.
