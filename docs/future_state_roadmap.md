# Future state: six months and a team of engineers

Answers the handout's "Future-State Discussion".
Supports rubric: AWS Architecture and Scalability (15), Communication (15)

Sequenced by value per unit of effort rather than by technical interest. The
highest-value item is the cheapest one on the list, and it is not technology.

Everything below aims at one measurable outcome: **a shorter and more accurate
audit queue**, so auditors spend their time on the cases that recover money. Any
proposed work that does not move that number is not on this list.

## 0. Now, before anyone writes code: require a unit number

**Effort: one letter to carriers and one column on a form. Value: larger than
every engineering item below combined.**

No vehicle identifier exists anywhere in the distance evidence. This is the
single largest constraint on the entire analysis, and it is stated as a
limitation in the README, in [D3](D3_data_quality_findings.md), in
[D4](D4_ml_ready_schema.md) as the reason `dim_vehicle` cannot exist, and in
[D5](D5_feature_engineering.md) as the reason the strongest available test cannot
be computed.

Adding one column unlocks, immediately and with no model:

- **Per-vehicle fuel economy**, which is the strongest test available to an IFTA
  auditor and is currently impossible. A tractor consistently reporting 0.28 L/km
  against a fleet median of 0.52 is a finding that needs no statistics.
- **Real fuel-to-trip matching.** Fuel is currently matched to trips by date and
  place, which is inference. With a unit number it is a join.
- **Per-vehicle baselines**, which is what makes clustering worth doing at all
  (see section 3).
- **Odometer continuity per vehicle** rather than per log sheet, which turns a
  weak signal into a strong one.

It is listed first because a team of engineers cannot build this. It is a
policy change, it costs nothing, and every model below is worth more once it
lands. Recommending six months of engineering while leaving this unasked would be
the wrong advice.

## 1. Months 1 to 2: the auditor review application

**Build the thing that produces labels.**

The methodology in [D6](D6_analytical_ml_methodology.md) opens by stating what
the data does not allow: there are no labelled outcomes, nothing records which
records an auditor previously assessed or what they concluded, and therefore
there is no precision, no recall and no honest probability of anything. Every
weight in the risk score is reasoned rather than fitted, and reasoned weights are
defensible but not measurable.

A review application closes that gap as a by-product of work auditors already do.
An auditor opens a case, works it, and records the outcome: assessed, no
adjustment, referred, evidence insufficient. **Every closed case is a label.**

| What it gives | Why it matters |
|---|---|
| Labels, at roughly the rate cases are worked | Around 200 closed cases is enough to fit weights rather than argue them |
| Measured precision at k | "Of the top 20 we flagged, 14 recovered money" replaces "these weights seem reasonable" |
| A feedback record | A rule that never once led to an assessment is a rule to retire, and currently there is no way to know which those are |
| Auditor notes against the finding | Written reasoning that survives staff turnover |

Built as a small web application over the existing curated tables, with Cognito
for identity and the existing four IAM roles for authorisation. It is deliberately
first among the engineering items because everything in section 4 depends on the
labels it produces, and labels accumulate at the speed of audit work rather than
the speed of development. Starting label collection in month 1 rather than month 4
is worth three months of data.

**Automation this enables:** case assignment, status tracking, and the weekly
queue itself, which is currently a CSV.

## 2. Months 2 to 4: entity resolution

**Link carriers, vendors, vehicles and locations across submissions and
quarters.**

Every finding in this case study is scoped to one submission, because that is all
the evidence there is. That scope is also the limitation stated repeatedly in
[D8](D8_top_three_audit_priorities.md): the analysis can say what these documents
contain and where they contradict each other, and no more.

Entity resolution changes the unit of analysis from the submission to the carrier.

- **A vendor appearing on receipts from forty carriers** with a business number
  matching nothing is a different and much stronger finding than the same
  observation in one submission. The second-priority finding in this case study,
  two receipts recording an identical transaction four years apart, is currently
  a question about one document. Across a corpus it becomes a pattern or it
  becomes noise, and either answer is more useful than the question.
- **Quarter-over-quarter carrier baselines** turn "this ratio is unusual" into
  "this ratio is unusual *for this carrier*", which is a far lower false positive
  rate.
- **Cross-quarter duplicate detection** catches the same log sheet submitted in
  two different filings, which the current per-submission scope cannot see at all.

Technically this is fuzzy matching over names, addresses and business numbers,
with the resolved entity written as a dimension and the *evidence for the match*
retained alongside it. A merged entity that cannot be un-merged, or whose merge
reasoning cannot be inspected, would violate the lineage guarantee that the rest
of the system maintains.

## 3. Months 3 to 6: supervised ranking, and clustering with baselines

Two modelling items, both of which are blocked until sections 0 and 1 deliver.

**Supervised ranking.** With labels from the review application, the six
component weights in the risk score stop being arguments and become parameters. A
gradient boosted ranker over the existing features, evaluated on held-out closed
cases, reports a measured precision at k that can be put in front of an audit
manager.

**The rule layer stays.** This is the important part and it is not a hedge. A
supervised model that cannot explain itself in an audit meeting is not deployable
in this setting, whatever its precision. The design remains: rules produce the
finding and the explanation, the model contributes to the ordering. The model's
score is capped in the same way the Isolation Forest is capped at 10 of 100
points today, for the reason given in
[D6](D6_analytical_ml_methodology.md) section 4.

**Clustering, which is currently rejected.** [D6](D6_analytical_ml_methodology.md)
section 7 rejects clustering because 117 trips on a single corridor would recover
the corridor and produce labels that mean nothing to an auditor. With vehicle
identifiers and a multi-carrier corpus, clustering becomes the natural next model:
group vehicles by operating behaviour, then flag the vehicle that departs from
its own peer group. That is a finding an auditor can act on, and it is the form
of clustering the handout is really asking about. It is first on the modelling
roadmap for that reason, and it is blocked entirely on section 0.

**Model governance arrives with the models.** MLflow or the SageMaker Model
Registry becomes justified at this point and not before, for the reason set out
in [D1](D1_aws_architecture.md): once a score attached to a closed audit finding
must be reproducible months later, an experiment history stops being ceremony.

## 4. What would be automated

In rough order of how much manual effort each removes:

| Automated | Currently | Value |
|---|---|---|
| Evidence intake and OCR routing | Manual submission handling | Already designed; this is deployment, not invention |
| Confidence recalibration against a labelled sample | Rubric-assigned bands | Closes the largest gap between this case study and production, see section 5 |
| The weekly audit queue | A CSV produced by a run | Auditors see cases, not files |
| Quality rule regression testing | 100 tests on fixed evidence | Rule changes tested against the full corpus before release |
| Re-scan requests for low-confidence records | Named in the briefing, actioned by hand | Closes the loop the two-score design opens |
| Carrier evidence quality reporting | Nothing | A carrier told their logs lack unit numbers may fix it at source, which is cheaper than any detection |

The last row is the pattern worth noting: **the cheapest audit improvement is
usually better evidence, not better detection.**

## 5. Accuracy, reliability, scalability, governance, audit effectiveness

The handout names five dimensions. Taken in turn, and honestly, since three of
them are already largely addressed and two are not.

**Accuracy.** The weakest point in the current system is stated plainly in the
README: extraction confidence is assigned against a documented legibility rubric,
not measured from live Textract output. The fix is a labelled sample. Take 500
pages, transcribe them by hand, compare against extraction output, and recalibrate
the bands against measured field-level error rates. Until that is done, the
confidence numbers are internally consistent and externally unvalidated, and that
distinction should be maintained in front of auditors. This is the highest
priority accuracy work and it is closer to data entry than to data science.

**Reliability.** Largely addressed by the existing design: content-derived ids
make every stage idempotent, Step Functions makes restarts explicit, and the test
suite runs the pipeline twice and compares byte-for-byte. What is missing is
operational rather than architectural, namely alerting on the distribution of
extraction confidence over time. A gradual decline in OCR quality is the failure
mode most likely to go unnoticed, because nothing errors and every number still
looks plausible.

**Scalability.** Addressed in [scalability_10k_to_100m.md](scalability_10k_to_100m.md).
The summary is that the design holds, the OCR bill is the constraint, and the
shuffle is what forces Spark.

**Governance.** The controls are designed but not certified. A production system
needs the department's security assessment and authorization process, a data
retention schedule signed off by records management, and a documented model
review before any supervised score influences an audit selection. That last one
matters: the point at which a model affects who gets audited is the point at which
it acquires an accountability requirement that an unsupervised anomaly score used
for triage does not have.

**Audit effectiveness.** The only honest measure is dollars recovered per auditor
hour, and it cannot currently be computed because outcomes are not recorded. This
is the same gap section 1 closes, which is why the review application is the
first engineering item rather than the most interesting one.

## 6. What would not be built

Stated because the rejections carry as much reasoning as the selections.

**A fraud score.** The system does not and will not output a probability of
fraud. There are no labelled fraud outcomes, fraud requires intent, and intent is
not in the evidence. Every finding in this repository describes what documents
say and where they contradict each other. That constraint should survive any
amount of additional engineering.

**Real-time scoring.** Audit selection is a batch activity on a periodic cadence
matched to filing periods. A real-time endpoint would bill continuously to serve
a daily question.

**A full dimensional star schema.** Rejected in [D4](D4_ml_ready_schema.md) and
the reasoning holds until vehicle identifiers exist. `dim_vehicle` becomes the
most valuable table in the model at that point, and not before.

**Automated assessment.** Nothing in this roadmap moves toward a system that
issues an assessment without an auditor. The system shortens and orders a queue.
A person decides.
