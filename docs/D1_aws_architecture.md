# Deliverable 1: Solution architecture

Supports rubric: AWS Architecture and Scalability (15)

Growth from 10,000 to 100 million evidence files is answered separately in
[scalability_10k_to_100m.md](scalability_10k_to_100m.md).

## 1. Design principles

Four rules shaped every choice below.

**Evidence is immutable.** Raw files are written once, never modified, never
deleted by the pipeline. Everything downstream is derived and can be rebuilt.
An audit that cannot produce the original document has no findings.

**Every derived value is traceable.** A number in an Athena result must lead back
to a page in a file, through every transformation that touched it.

**Managed and serverless by default.** The audit branch is a small team. Every
server they run is a server they patch instead of doing audit work.

**No service without a job.** Each service below answers a requirement in the
handout. Services considered and rejected are listed in section 7, because the
rejections say more about the reasoning than the selections do.

## 2. Flow

```
Evidence arrives                    S3 raw/ (immutable, SSE-KMS, versioned, Object Lock)
        |                                   |
        |                            EventBridge on ObjectCreated
        |                                   |
        |                            SQS queue (buffer, retry, dead letter)
        |                                   v
        |                            Lambda: classify and route
        |                              /            \
        |                    structured?          unstructured?
        |                        |                     |
        |              Glue / pandas parser     Textract async
        |                        \                     /
        |                         v                   v
        |                          S3 extracted/  (raw OCR output, per-field confidence)
        |                                   |
        |                    Step Functions orchestrates the rest
        |                                   v
        |                     Glue job: normalize and validate
        |                            /                \
        |                    passes checks?      fails hard checks?
        |                          |                    |
        |                          v                    v
        |                   S3 validated/          S3 quarantine/
        |                          |
        |                          v
        |                   Glue job: reconcile, score confidence, engineer features
        |                          |
        |                          v
        |                   S3 curated/ (Parquet, Snappy, partitioned)
        |                          |
        |          +---------------+---------------+
        |          v                               v
        |   Glue Data Catalog                 SageMaker
        |   Athena queries                    anomaly detection
        |          |                               |
        |          +---------------+---------------+
        |                          v
        |                   S3 analytics/  audit risk, findings
        |                          |
        |                          v
        |             QuickSight / executive briefing
        |
   CloudTrail, CloudWatch, KMS, IAM apply across every box above
```

## 3. Service selection

Each service is justified against the nine points the assessment asks for.

### Amazon S3

1. **Why needed** Evidence must be stored immutably, cheaply, at any volume, with
   independent lifecycle rules per zone.
2. **What it does** Object store for all six zones and the durable boundary between
   pipeline stages.
3. **Input** Evidence files; Parquet from Glue.
4. **Output** Objects addressed by key, versioned, hash-verifiable.
5. **Preferred over** EFS or an RDS blob column. Neither gives eleven nines of
   durability at S3's price, and neither offers Object Lock, which is what makes
   "the evidence cannot be altered" a technical guarantee rather than a policy.
6. **Scalability** Effectively unbounded. The one real limit is 5,500 GET and 3,500
   PUT per second per key prefix, which is why keys lead with a hash component at
   high volume (see [scalability](scalability_10k_to_100m.md) section 3).
7. **Maintainability** No capacity planning. Lifecycle policy is declarative.
8. **Security** SSE-KMS with a customer managed key, bucket policy denying any
   unencrypted or non-TLS request, Object Lock in compliance mode on `raw/`,
   versioning everywhere, access logs to a separate account.
9. **Cost** At 100 million files averaging 250 KB, roughly 25 TB. Standard is about
   575 USD per month; with Intelligent-Tiering and Glacier Instant Retrieval for
   evidence older than 90 days, roughly 120 to 180 USD per month.

### Amazon Textract

1. **Why needed** Twenty-one of the twenty-four evidence files are images with no
   text layer. Nothing downstream exists without OCR.
2. **What it does** `AnalyzeExpense` returns vendor, date, total and line items from
   receipts with a confidence per field. `AnalyzeDocument` with TABLES returns cell
   values with row and column indices for the ruled log sheets.
3. **Input** S3 object reference.
4. **Output** JSON blocks with text, confidence and geometry.
5. **Preferred over** Tesseract on Fargate, which needs template engineering per
   vendor layout, produces a word-level confidence rather than a field-level one,
   and means running and patching containers. Textract is roughly 15 times more
   expensive per page and removes the template maintenance that would otherwise
   dominate the team's time. At 100 million pages that trade reverses, and the
   hybrid answer is in [scalability](scalability_10k_to_100m.md) section 4.
6. **Scalability** Async API with SNS completion; concurrency governed by the SQS
   queue depth rather than by Textract itself.
7. **Maintainability** No models to train. New vendor layouts need no code change,
   which matters because a carrier can submit any format.
8. **Security** Encrypted in transit; output written to a KMS-encrypted bucket.
9. **Cost** `AnalyzeExpense` is about 10 USD per 1,000 pages. This is the dominant
   cost at scale and the reason for the routing tier described in
   [scalability](scalability_10k_to_100m.md) section 4.

**The specific reason for Textract on this evidence:** the fourteen receipts come
from nine different vendors with nine different layouts, and a carrier can submit a
tenth tomorrow. A template-based approach needs a new template per layout. Textract
generalises, which is the property that matters when the input format is not under
our control.

### AWS Glue

1. **Why needed** Normalization, validation and feature engineering across the full
   dataset. This work needs a full pass over the data with shuffles and joins, which
   is not a per-file operation.
2. **What it does** Serverless Spark for the transform jobs; the Data Catalog for
   schema.
3. **Input** JSON from `extracted/`.
4. **Output** Partitioned Parquet in `validated/` and `curated/`.
5. **Preferred over** Lambda, which has a 15 minute ceiling and no shuffle, so a
   cross-record duplicate check over 100 million rows is not expressible in it. Also
   preferred over EMR, which is cheaper per unit at sustained high load but requires
   cluster management the team does not have capacity for. The crossover is in
   [scalability](scalability_10k_to_100m.md) section 5.
6. **Scalability** Scales by DPU. Auto Scaling on Glue 4.0 sizes the job to the data.
7. **Maintainability** The transform logic is the same PySpark that runs locally as
   pandas in this repository. The rule functions are pure and take a DataFrame.
8. **Security** Runs under a job role with read on `extracted/`, write on `curated/`
   and `quarantine/`, and nothing else. Connections use KMS-encrypted parameters.
9. **Cost** 0.44 USD per DPU-hour. The daily job at 100 million files is estimated in
   [scalability](scalability_10k_to_100m.md) section 5.

**At the demonstration scale Glue is the wrong tool and is not used.** 172 records
run in pandas in under ten seconds. A Glue job would take longer to start than the whole
pipeline takes to run. The trigger point for moving is stated in
[scalability](scalability_10k_to_100m.md) section 5.

### AWS Glue Data Catalog

1. **Why needed** Athena and SageMaker both need to know the curated schema.
2. **What it does** Central metastore: tables, columns, partitions, comments.
3. **Input** Crawler output or direct registration from the Glue job.
4. **Output** Table definitions queryable by Athena, Redshift Spectrum and Spark.
5. **Preferred over** Hive metastore on EC2, which is a server to run for a metadata
   service that AWS operates for a tenth of a cent per thousand requests.
6. **Scalability** Millions of partitions; partition indexes keep planning fast.
7. **Maintainability** Schema versioning is built in, so a column addition is visible.
8. **Security** Lake Formation grants column-level and row-level access, which is
   how the auditor and data scientist roles in section 6 are actually enforced.
9. **Cost** Negligible: 1 USD per 100,000 objects stored per month.

### Amazon Athena

1. **Why needed** Auditors need ad hoc SQL over curated evidence without anyone
   provisioning a warehouse.
2. **What it does** Serverless Presto over S3.
3. **Input** SQL plus catalog metadata.
4. **Output** Result sets to S3.
5. **Preferred over** Redshift, which is the better answer for sustained concurrent
   BI load but requires a cluster running whether or not anyone queries. Audit query
   patterns are bursty and irregular, which is exactly the shape Athena prices well.
6. **Scalability** Scales with partition pruning and columnar reads. Performance is
   governed by bytes scanned, which is a design property of the storage layout
   rather than of Athena.
7. **Maintainability** No infrastructure. The SQL in `sql/` is the whole surface.
8. **Security** Workgroup enforces an encrypted result location and a per-query data
   scanned limit, which caps both cost and accidental full-table scans.
9. **Cost** 5 USD per TB scanned. Partitioning and Parquet are what keep this small;
   the worked figures are in [scalability](scalability_10k_to_100m.md) section 7.

### AWS Lambda

1. **Why needed** Short, event-driven work: classify an arriving file, submit a
   Textract job, handle a completion notification.
2. **What it does** Runs a function per event.
3. **Input** SQS message carrying an S3 event.
4. **Output** Textract job id, or a routing decision.
5. **Preferred over** Fargate for this work, because the tasks are seconds long and
   Lambda bills per millisecond with no idle.
6. **Scalability** Thousands concurrent; reserved concurrency is used deliberately to
   throttle rather than to enable, so Textract is not overwhelmed.
7. **Maintainability** Small single-purpose functions.
8. **Security** One execution role per function, each with a single-prefix S3 grant.
9. **Cost** Negligible at any volume discussed here.

**Where Lambda stops being appropriate:** anything needing more than 15 minutes,
more than 10 GB of memory, or a shuffle across records. Cross-record duplicate
detection is the clearest example: it needs all records at once, so it belongs in
Glue no matter how few records there are.

### AWS Step Functions

1. **Why needed** The pipeline has ordered stages with retries, branches and partial
   failure. That state belongs somewhere explicit.
2. **What it does** Orchestrates extract, validate, curate, score, publish. Retries
   with backoff, catches per state, routes failures to quarantine.
3. **Input** Execution started per batch or per schedule.
4. **Output** Execution history: which stage ran, with what input, and what happened.
5. **Preferred over** Airflow on MWAA, which is more capable and costs roughly 350
   USD per month minimum plus operational care. This DAG is linear with a couple of
   branches. Also preferred over chaining Lambdas directly, which buries the state
   machine in application code where it cannot be inspected.
6. **Scalability** Distributed Map handles the fan-out at high volume; standard
   workflows are fine below that.
7. **Maintainability** The execution graph is the documentation, and a failed run
   shows exactly which state failed on which input.
8. **Security** Role per state machine; each task role is narrower still.
9. **Cost** 25 USD per million state transitions. At 100 million files with batching,
   a few hundred dollars a month.

**Restartability, which is the real reason it is here.** Because record ids are
content-derived (see [D4](D4_ml_ready_schema.md) section 3), re-running a
failed stage overwrites the same rows rather than appending new ones. Step Functions
restarts from the failed state; idempotent ids make that safe. Neither alone is
sufficient.

### Amazon SageMaker

1. **Why needed** Training and hosting the unsupervised anomaly model, and providing
   notebooks for the analyst work in `notebooks/`.
2. **What it does** Processing jobs for feature preparation, training jobs for the
   model, batch transform for scoring.
3. **Input** Curated Parquet.
4. **Output** Model artefact in S3, scores back to S3.
5. **Preferred over** a real-time endpoint, which is not needed: audit scoring is a
   batch activity on a daily cadence. Batch transform costs nothing between runs
   where an endpoint bills continuously.
6. **Scalability** Instance type and count per job.
7. **Maintainability** Model artefacts versioned in S3, registered in the Model
   Registry, so the model that produced a given score can be identified later.
8. **Security** VPC-only, no direct internet, KMS-encrypted volumes.
9. **Cost** A daily `ml.m5.xlarge` batch transform of a few minutes is under 10 USD
   per month at this scale.

**Honest note:** at 155 rows, SageMaker is unnecessary. The model runs in
scikit-learn inside the pipeline. SageMaker earns its place when the feature table
no longer fits one machine or when model governance requires a registry.

### MLflow

1. **Why needed** When model versions multiply, the score attached to an audit
   finding has to be reproducible months later.
2. **What it does** Tracks parameters, metrics, artefacts and lineage per run.
3. **Input** Training run metadata.
4. **Output** A queryable experiment history.
5. **Preferred over** SageMaker Experiments alone where the team also runs models
   outside SageMaker; MLflow is portable. Where everything is inside SageMaker, the
   Model Registry is sufficient and MLflow is redundant.
6. **Scalability** Not a bottleneck.
7. **Maintainability** Needs a tracking server and a backing store, which is real
   operational cost.
8. **Security** Behind the VPC, authenticated.
9. **Cost** A small managed instance, roughly 50 USD per month.

**Not used in this case study.** One unsupervised model over 155 rows, with the
random seed pinned in config and the model rebuilt deterministically on every run.
An experiment tracking server would be ceremony. The trigger for adopting it is in
[D6](D6_analytical_ml_methodology.md) section 8.

### Supporting services

| Service | Why it is here | What would break without it |
|---|---|---|
| **EventBridge** | Decouples S3 events from processing; routes by rule; schedules the daily run | Direct S3-to-Lambda works at low volume but gives no routing, no replay, no fan-out |
| **SQS** | Buffers arrivals, absorbs bursts, provides retry and a dead letter queue | A 50,000 file burst would exhaust Lambda concurrency and drop events with no record of what was lost |
| **CloudWatch** | Metrics, logs, alarms on queue depth, failure rate, Textract confidence distribution | No operational visibility; a degrading OCR model would go unnoticed |
| **CloudTrail** | Records every API call, including every read of Protected A evidence | Cannot answer who looked at what, which is a Protected A handling requirement |
| **IAM** | Role separation between pipeline, auditor, data scientist, administrator | Least privilege is not implementable |
| **KMS** | Customer managed keys; key policy separate from bucket policy | SSE-KMS is a stated requirement, and a customer managed key is what allows access to be revoked independently of the bucket |
| **SNS** | Textract async completion; alerting to the audit team | Would require polling Textract, wasting invocations |
| **DynamoDB** | Document processing state and the idempotency ledger at high volume | At 100 million files, "has this been processed" cannot be a list-objects call |

**Deliberately not included:** Amazon Comprehend (no NLP requirement here),
Amazon Kinesis (evidence arrives in batches, not as a stream), Amazon Redshift (no
sustained concurrent BI load), AWS Lake Formation at demonstration scale (bucket
policies and IAM are sufficient until there are enough tables and roles to justify
it; it becomes the right answer at the point where column-level grants are needed).

## 4. Storage zones

An S3 layered lake is appropriate here, and the reason is specific rather than
conventional: the audit requirement is to reproduce, from the original file, every
transformation that produced a curated number. That requires the intermediate states
to be durable and separately addressable. A pipeline that read raw and wrote curated
in one step could not answer "what did OCR actually return before you cleaned it".

| Zone | Purpose | Format | Transformation applied | Retention | Who reads it |
|---|---|---|---|---|---|
| `raw/` | Evidence exactly as received | Original bytes | None | 7 years, Object Lock compliance mode | Pipeline role, auditor read-only |
| `extracted/` | OCR and parser output before cleaning | JSON with per-field confidence | Extraction only | 2 years | Pipeline, data scientist |
| `validated/` | Normalized and flagged, nothing repaired | Parquet | Standardize, flag | 7 years | Pipeline, data scientist |
| `curated/` | Analytics and ML ready | Parquet, Snappy, partitioned | Reconcile, score, engineer features | 7 years | Auditor, analyst, ML |
| `quarantine/` | Records that failed a hard check | JSON plus the failure reason | None | 2 years | Data engineer |
| `analytics/` | Risk scores, findings, briefing outputs | Parquet and CSV | Scoring and aggregation | 7 years | Audit manager, auditor |

Seven year retention aligns with the IFTA record retention period of four years plus
a margin for reassessment. `raw/` uses Object Lock in compliance mode so that
evidence cannot be deleted even by an administrator during the retention window,
which is what makes the immutability claim real.

Two zones from the suggested list are deliberately absent. There is no separate
`ml/` zone: the ML-ready dataset is the curated zone, and a second copy would be
another thing to keep in step for no benefit. There is no `staging/` zone either;
`extracted/` already serves that purpose.

## 5. Partitioning

At the demonstration scale, none. 172 records across 21 tables would produce more
partition metadata than data, and every query would spend longer planning than
scanning. Partitioning small data makes it slower.

At production scale, `report_year` and `report_month` on the fact tables. Almost
every audit query is scoped to a reporting period, so this is the filter that
appears in nearly every WHERE clause, and it produces evenly sized partitions
because carriers file continuously.

**Jurisdiction is deliberately not a partition key.** Seven Canadian jurisdictions
with heavy skew toward AB and BC would give badly unbalanced partitions, and
jurisdiction filters are already cheap because the column is low cardinality and
dictionary-encoded within each Parquet file. Partitioning on it would add planning
cost without reducing bytes scanned.

Full reasoning, including the small-file problem and compaction, is in
[D4](D4_ml_ready_schema.md) section 5 and
[scalability](scalability_10k_to_100m.md) section 7.

## 6. Security

The handout names two requirements explicitly. Both are addressed, alongside the
controls that make them meaningful.

### SSE-KMS

Every bucket has default encryption with a customer managed key, one key per
environment. A customer managed key rather than an AWS managed key because only a
customer managed key has a key policy that can be written independently of the
bucket policy, which means access can be revoked at the key even if a bucket policy
is misconfigured. S3 Bucket Keys are enabled to cut KMS request costs by roughly 99
percent at high object counts.

Bucket policy denies any request without `x-amz-server-side-encryption: aws:kms`,
and denies any request where `aws:SecureTransport` is false, so encryption in
transit is enforced rather than assumed.

### Least-privilege IAM

Four roles, separated because they need genuinely different access:

| Role | S3 | KMS | Athena and Glue | Rationale |
|---|---|---|---|---|
| `ifta-pipeline-role` | Read `raw/`, `extracted/`; write `extracted/`, `validated/`, `curated/`, `quarantine/`. No delete anywhere | Encrypt and decrypt | Start jobs, write catalog | The pipeline never needs to delete evidence, so it cannot |
| `ifta-auditor-role` | Read `curated/`, `analytics/`, `raw/`. No write anywhere | Decrypt only | Athena query only | Auditors read evidence and results; they must not be able to alter either |
| `ifta-datascientist-role` | Read `extracted/`, `validated/`, `curated/`; write a personal sandbox prefix | Decrypt, plus encrypt in sandbox | Athena, SageMaker | Needs the intermediate zones to debug extraction; must not touch `raw/` or production `curated/` |
| `ifta-admin-role` | Manage configuration; cannot delete from `raw/` during the Object Lock window | Key administration, not data decryption | Full | Key administration and data decryption are separated so an administrator cannot silently read evidence |

Access is granted through IAM roles assumed with a session, never through long-lived
access keys. No credential appears in this repository; `config/config.yaml` carries
`${IFTA_RAW_BUCKET}` style placeholders resolved from the environment at load time,
and unresolved placeholders are left visible in logs rather than silently blanked.

### Audit logging

CloudTrail data events on the evidence buckets, delivered to a separate logging
account that the pipeline account cannot write to. This records every read of every
evidence object, which is what allows the question "who accessed this carrier's
records" to be answered.

CloudWatch alarms on queue depth, job failure rate, quarantine volume and the mean
extraction confidence, because a silent decline in OCR quality is the failure mode
most likely to go unnoticed.

### Protected A handling

The assessment handout is classified Protected A, so the evidence is treated as
Protected A: encrypted at rest and in transit, access logged, least privilege
enforced, retained in a Canadian region, and never sent to a service outside the
account boundary.

**No claim is made that this design is certified compliant with any Government of
Alberta standard.** These are the technical controls a Protected A workload would
normally require. Whether they satisfy a particular policy is a determination for
the department's security assessment and authorization process, not for a candidate
assessment.

## 7. Alternatives considered and rejected

| Alternative | Why rejected |
|---|---|
| Tesseract on Fargate instead of Textract | Template engineering per vendor layout; word-level rather than field-level confidence; containers to patch. Becomes attractive only as a first-pass tier at very high volume |
| Redshift instead of Athena | Cluster running continuously for a bursty, irregular query pattern |
| EMR instead of Glue | Cheaper per unit at sustained high load, but a cluster to manage |
| MWAA instead of Step Functions | More capable than this linear DAG needs, roughly 350 USD per month minimum |
| RDS for curated data | Analytical scans on a row store; loses the S3 separation of storage and compute |
| DocumentDB or DynamoDB as the primary store | Wrong access pattern; analytical queries over columns, not key lookups |
| Kinesis for ingestion | Evidence arrives in batches, not as a stream |
| A single Lambda doing everything | No shuffle, 15 minute ceiling, and orchestration state buried in code |
