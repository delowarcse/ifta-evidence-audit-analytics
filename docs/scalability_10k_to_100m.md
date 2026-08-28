# Architecture and scalability: 10,000 to 100 million evidence files

Answers the handout's "Architecture & Scalability Consideration".
Supports rubric: AWS Architecture and Scalability (15)

The handout asks what changes when the audit branch grows from 10,000 evidence
files to 100 million. The short answer is that the zone layout, the content
derived record ids and the two-score design survive unchanged, and that three
specific things break: the OCR bill, the single-machine assumption, and the file
count in the lake. Each is addressed below with the volume at which it starts to
matter.

Figures throughout use the same unit prices quoted in
[D1](D1_aws_architecture.md) section 3, at ca-central-1 list price, and assume
100 million files averaging 250 KB and roughly one page each.

## 1. The shape of the problem

| | Demonstration | 10,000 files | 100 million files |
|---|---|---|---|
| Evidence volume | 24 files, 2 MB | ~2.5 GB | ~25 TB |
| Records | 172 | ~70,000 | ~700 million |
| Curated size | 337 KB | ~150 MB | ~1.5 TB |
| Runtime | 12 seconds, pandas | minutes, pandas | hours, Spark |
| Dominant cost | none | Textract | Textract, by a wide margin |
| Binding constraint | none | none | OCR spend, then shuffle |

The jump is four orders of magnitude, which is enough that the constraint moves
twice. Below roughly 100,000 files nothing binds and the design in
[D1](D1_aws_architecture.md) runs as written. Between there and a few million,
processing time binds. Above that, cost binds, and it stays the binding
constraint from then on.

## 2. What does not change, and why that matters

Four properties of the current design are volume independent, and stating them
first is the point of this section: most of the architecture is already the
answer.

**The six zone layout.** `raw/`, `extracted/`, `validated/`, `curated/`,
`quarantine/`, `analytics/` are the same at every scale. The reason they exist is
the audit requirement to reproduce a curated number from the original file, and
that requirement does not soften at volume.

**Content derived record ids.** A record id is a hash of the source document and
row, not a counter. This is what makes any stage safely re-runnable, and it is
worth more at 100 million files than at 172, because at that volume partial
failure is continuous rather than exceptional. A counter would require a global
sequence, which is a coordination point and therefore a bottleneck.

**Confidence and risk as separate scores.** Never merged, for the reason given in
[D6](D6_analytical_ml_methodology.md). Nothing about volume argues for merging
them.

**The finding layer.** Records are clustered into distinct audit cases before
anything is ranked. This matters *more* at scale, not less. At 172 records a
ranked record list is merely awkward; at 700 million it is unusable, because one
systemic issue would fill the queue indefinitely. The finding layer is what keeps
the auditor's queue proportional to the number of distinct problems rather than
to the number of rows.

## 3. Ingestion

Ingestion is the least difficult part of the problem, because S3 and EventBridge
absorb the volume without design changes. Three things do need attention.

**S3 request rates and key design.** S3 sustains 5,500 GET and 3,500 PUT per
second *per key prefix*. A key layout leading with `carrier=.../year=.../` puts
every arrival from one large carrier behind one prefix, which is exactly the hot
partition the limit punishes. At high volume the key leads with a short hash
component:

```
raw/<first 2 hex of sha256>/<carrier>/<year>/<month>/<sha256>.<ext>
```

This spreads writes across 256 prefixes while keeping the carrier and period
readable in the key. The hash is of the file content, which means it also gives
deduplication for free (section 4).

**Buffering.** EventBridge to SQS to Lambda, already in the design. SQS is what
turns a 50,000 file burst from a dropped-event incident into a queue that drains.
Lambda reserved concurrency throttles deliberately, so that a burst does not
convert directly into a Textract bill.

**Idempotency.** At 100 million files, "have we already processed this?" cannot
be a `ListObjects` call. A DynamoDB table keyed on the content hash records
processing state, which also makes duplicate submissions visible as a fact rather
than as a coincidence discovered later.

Ingestion scales because every component is already horizontal. Nothing here is a
new design; it is the existing design with a key prefix change.

## 4. Extraction, which is where the money goes

**At 100 million pages, `AnalyzeExpense` at 10 USD per 1,000 pages is 1,000,000
USD.** Every other service in the architecture, summed, is under 5 percent of
that. Any discussion of cost at scale that is not primarily about OCR is
discussing the wrong thing.

Two mechanisms cut it, and neither degrades the audit result.

**Deduplicate by content hash before OCR.** The file content hash is already
computed at ingestion and already the S3 key. If the hash has been seen, the
extraction output is reused and the new file is registered as another reference
to the same content. In an evidence corpus this is not a marginal saving:
carriers resubmit, quarters overlap, and the same statement is attached to
several filings. The demonstration corpus contains a duplicate submitted sheet in
24 files, which is a rate that would be worth catching at any volume. Assuming a
conservative 15 to 30 percent duplicate rate, this alone removes 150,000 to
300,000 USD.

**Route by document class.** Not every page needs `AnalyzeExpense`. A cheap
classifier, a Lambda deciding from file type, page geometry and a text layer
probe, routes:

| Class | Route | Unit cost |
|---|---|---|
| Native spreadsheet or CSV | Direct parse, no OCR | ~0 |
| PDF with a text layer | Text extraction, no OCR | ~0 |
| Clean scan, known vendor layout | Tesseract on Fargate, first pass | ~0.6 USD / 1,000 |
| Everything else, low-confidence first pass | Textract `AnalyzeExpense` | 10 USD / 1,000 |

This is the hybrid answer deferred from [D1](D1_aws_architecture.md), where
Tesseract was rejected as the *primary* extractor. That rejection stands: as a
sole extractor it needs a template per vendor layout and gives word-level rather
than field-level confidence. As a *first tier* whose low-confidence output falls
through to Textract, neither objection applies, because Textract remains the
answer for anything the cheap path cannot read cleanly.

In this evidence the cheap path saves very little: twenty-one of the twenty-four
files are images with no text layer, and only the spreadsheet distance log parses
directly. At corpus scale the mix shifts, because telematics exports and
spreadsheet logs arrive natively and never need OCR at all.

**Combined effect: roughly half.** 1,000,000 USD becomes 400,000 to 550,000 USD.
It remains the single largest line and no architecture removes that, because the
evidence genuinely is images and somebody has to read them.

## 5. Processing

**The volume is not what breaks pandas. The shuffle is.**

Most of this pipeline is embarrassingly parallel: normalize a row, validate a
row, score a row. Those stages would run on 700 million records in Lambda or in
Glue with no algorithmic change.

Duplicate detection is not. Deciding whether a distance log sheet has been
submitted twice requires comparing every record against every other candidate
record, which needs all records available at once. That is a shuffle, and a
shuffle is exactly what a single pandas process cannot do once the data exceeds
memory. This is the reason the answer is Spark rather than "a bigger box", and it
is the reason the cross-record checks belong in Glue no matter how few records
there are.

**The trigger point.** Deliberately stated as a threshold rather than a
principle, because "use Spark when it gets big" is not an engineering decision:

| Records | Engine | Reason |
|---|---|---|
| < 1 million | pandas, in Lambda or a Glue Python shell job | Fits in memory. Spark's startup exceeds the whole runtime |
| 1 to 50 million | Glue Spark, modest DPU count | Shuffle no longer fits one machine |
| > 50 million | Glue Spark, auto scaling, partitioned by period | Job is long enough that DPU tuning pays for itself |

At the demonstration scale the pipeline runs in pandas in 12 seconds. A Glue job
would spend longer starting than the entire pipeline takes to finish, which is
why Glue is described in the architecture and not used in the implementation.

**The transform logic does not need rewriting**, which is the reason this is a
configuration change rather than a project. The rule functions in `src/ifta/` are
pure and take a DataFrame. Porting to PySpark is a change of DataFrame
implementation, not a change of rules, and the rules are the part that took
judgment.

**Glue versus EMR, the crossover deferred from [D1](D1_aws_architecture.md).**
Glue is 0.44 USD per DPU-hour with no cluster to manage. EMR is roughly 30 to 40
percent cheaper per unit of compute but requires cluster sizing, patching and
capacity planning. The crossover is not a data volume, it is a *utilisation*: EMR
wins when the cluster runs more than roughly 60 percent of the time, because
below that the idle cost and the operational salary exceed the unit saving. A
daily batch over 700 million records is a few hours a day, which is well under
that line. **Glue remains correct at 100 million files.** EMR becomes the answer
only if the branch moves to continuous processing.

**Estimated daily Glue cost at 100 million files:** a daily incremental job over
roughly 2 million new records, 20 DPU for about 40 minutes, is around 6 USD per
day, or 180 USD per month. A full quarterly reprocess of the entire corpus is
roughly 100 DPU-hours, about 44 USD per run. Both are rounding errors against the
OCR line, which is the whole point of section 4.

## 6. Lineage and traceability

Lineage is the requirement most likely to be quietly abandoned under volume
pressure, so it is worth being specific that it does not have to be.

**682 lineage events for 172 records is roughly 4 events per record.** At 700
million records that is 2.8 billion events. Written as Parquet at the observed
density, that is on the order of 100 GB per full corpus pass. This is a large
table and an entirely ordinary one. It is not a reason to record less.

Three things keep it tractable:

**Lineage is append-only and partitioned by run.** `pipeline_run_id` and date.
Nobody queries all lineage; they query the lineage of one record or one run, and
both are single-partition reads.

**Traceability is structural, not stored.** The link from a curated row to its
source page is the record id itself, which is derived from the source document
hash and row. Even with the lineage table unavailable, `fact_trip.source_file_
sha256` and `source_page` answer "where did this come from". The lineage events
record *what was done*, which is the more expensive question; the *where from*
question needs no join at all. This is the property that makes lineage survive
scale, and it is a consequence of the id design in section 2.

**Retention differs by zone.** Lineage for the current retention window stays
queryable; older lineage tiers to Glacier Instant Retrieval, still addressable,
at roughly a tenth of the storage price. An audit reaching back seven years pays
a retrieval cost, which is the right trade because that query is rare.

CloudTrail data events remain on for every evidence read regardless of volume.
That is a Protected A handling requirement, not a scaling decision.

## 7. Query performance

**Small files, not query volume, are what make a lake slow.** Ten thousand tiny
Parquet files are dramatically slower to query than one hundred well sized ones
holding the same data, because Athena pays a per-file open and the row group
statistics that enable predicate pushdown only work when row groups are large
enough to be selective. A streaming ingestion writing one file per arrival
produces exactly the pathological case.

Four controls, in order of effect:

| Control | Effect |
|---|---|
| **Compaction** as a scheduled job | Target 128 MB to 1 GB per file. This is the single largest lever and it is operational, not architectural |
| **Partition by `report_year`, `report_month`** | Nearly every audit query is scoped to a reporting period. A single-quarter query over seven years reads about 1/28th of the corpus |
| **Partition indexes** in the Glue Data Catalog | Above roughly 100,000 partitions, planning time itself becomes the bottleneck. Indexes keep planning constant |
| **Columnar projection and pushdown** | Selecting 5 of 63 columns reads 5. Free, given Parquet |

**Worked figure.** The curated corpus at 100 million files is roughly 1.5 TB. A
full scan at 5 USD per TB is about 7.50 USD per query, which is the number that
makes people nervous. With period partitioning and column projection, a typical
audit query reading one quarter and eight columns scans on the order of 7 GB, or
about 3.5 cents. **The Athena bill is set by the storage layout, not by Athena.**
An Athena workgroup with a per-query bytes-scanned cap enforces this rather than
trusting it, which also stops one accidental `SELECT *` from costing more than a
month of well formed queries.

**Jurisdiction remains deliberately not a partition key** at every scale, for the
skew reason given in [D4](D4_ml_ready_schema.md) section 5. Seven jurisdictions
weighted heavily toward AB and BC would give badly unbalanced partitions, and the
column is already cheap to filter because it is low cardinality and dictionary
encoded within each file.

## 8. Storage cost control

25 TB in S3 Standard is about 575 USD per month. This is small next to OCR, but
it is also the cost that compounds, because evidence is retained for seven years
and never deleted.

| Control | Applied to | Saving |
|---|---|---|
| Intelligent-Tiering | `raw/`, from day 0 | Automatic, no retrieval penalty, no access pattern assumption required |
| Glacier Instant Retrieval | `raw/` older than 90 days | ~68% on the largest zone. Millisecond retrieval, so evidence stays auditable |
| Expire `extracted/` at 2 years | OCR JSON | Regenerable from `raw/` if ever needed, at OCR cost |
| Expire `quarantine/` at 2 years | Failed records | Already superseded or resolved |
| Snappy Parquet in curated zones | ~1.5 TB | Roughly 5:1 against the JSON equivalent |
| S3 Bucket Keys | All KMS traffic | ~99% off KMS request charges, which at 100M objects is otherwise material |
| Delete incomplete multipart uploads | All buckets | Small, and invisible without a lifecycle rule |

Net effect on the evidence zone: roughly 575 USD per month becomes 120 to 180
USD. `raw/` is never deleted inside the retention window regardless of cost,
because Object Lock in compliance mode is what makes the immutability claim real,
and a cost optimisation that can delete evidence is not a cost optimisation.

## 9. What the bill actually looks like

Monthly, steady state at 100 million files, after the controls above:

| Line | Estimate | Share |
|---|---|---|
| Textract, amortised over ongoing arrivals | dominant, see below | ~95% |
| S3 storage, all zones | 150 to 250 USD | |
| Glue | ~180 USD | |
| Athena | ~50 USD | |
| Step Functions | a few hundred USD | |
| Lambda, SQS, EventBridge, DynamoDB | < 100 USD | |
| SageMaker batch transform | < 50 USD | |
| CloudTrail, CloudWatch, KMS | ~100 USD | |

The 100 million file corpus is a one-time backfill of 400,000 to 550,000 USD in
OCR, then an ongoing cost proportional to arrival rate. **Every recommendation
in this document that is not about OCR is worth less than 1,000 USD per month.**
That is the honest summary, and it is why section 4 is the longest section.

## 10. Limitations of this analysis

**The unit prices are list prices** and do not reflect any enterprise agreement
or committed-use discount the Government of Alberta may hold. Directionally the
OCR conclusion is robust to any plausible discount, because no discount closes a
20:1 gap.

**The duplicate rate is assumed, not measured.** 15 to 30 percent is drawn from
the observable behaviour of this corpus and general experience with resubmitted
evidence, not from a sample of the branch's actual holdings. It is the single
assumption most worth testing before committing to a backfill budget, and testing
it is cheap: hash the existing 10,000 files and count.

**No load testing was performed.** The throughput figures are derived from
published service limits and the observed behaviour of the pipeline at 172
records. The extrapolation across four orders of magnitude is a design argument,
not a benchmark, and it should be validated on a 100,000 file sample before the
full backfill.
