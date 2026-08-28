# Deliverable 6: Analytics and machine learning methodology and results

Supports rubric: Feature Engineering and Analytics (15), Explainability (10)

## 1. What the data allows

There are no labelled outcomes. Nothing in this evidence records which records an
auditor previously assessed or what they concluded. That rules out supervised
classification, and it also rules out honestly calling any output a probability of
fraud.

It also rules out the usual evaluation vocabulary. There is no precision, no recall,
no AUC to quote, because there is nothing to measure against. Anyone presenting those
numbers here would be measuring agreement with their own rules.

So the method has to be defensible on its reasoning rather than on a validation
score, and that shapes every choice below.

## 2. Four layers, cheapest and most explainable first

| Layer | Method | Records affected | Why at this position |
|---|---|---|---|
| 1 | Data quality rules | 172 | Deterministic, auditable line by line, no training data. If a record cannot be read, nothing downstream means anything |
| 2 | Business rules | 118 excluding the systemic flag | Encode IFTA requirements directly. Each fires for a stated reason a carrier can contest |
| 3 | Robust statistics | 71 outlier observations | Finds unusual values without assuming a distribution shape |
| 4 | Isolation Forest | 155 scored | Catches combinations no single rule expresses |

Most of the weight sits in layers 1 and 2. That is deliberate. A rule that says
"jurisdiction distances do not sum to the trip total, observed 80 km, expected 530 km"
survives being read out in an audit meeting. A model score does not.

## 3. Layer 3: why robust statistics

Mean and standard deviation are the wrong tools when outliers are what you are
looking for, because the outliers contaminate the estimates used to find them. One
extreme value drags the mean toward itself and inflates the standard deviation, so
the threshold moves to accommodate the very point it should flag.

Median and median absolute deviation do not move. On the trip distance column here:

| Statistic | Value |
|---|---|
| Mean | 785.3 |
| Standard deviation | 476.5 |
| Median | 850.0 |
| MAD | 200.0 |

The modified z-score uses the Iglewicz and Hoaglin form, `0.6745 x (x - median) / MAD`,
with a threshold of 3.5. The constant makes MAD a consistent estimator of the standard
deviation for normal data, so the threshold keeps its usual interpretation.

There is a failure mode worth naming: when more than half the values are identical
the MAD is zero and the formula is undefined. The implementation falls back to an
IQR-derived scale, and the IQR bounds are applied alongside the z-score so a value
outside either is flagged.

**Minimum population.** No distributional statement is made on fewer than five
observations. Saying nothing is more useful than producing a number nobody should use.

## 4. Layer 4: why Isolation Forest, and why it is capped

**Why this model.** Three practical reasons rather than a preference.

It makes no assumption about the shape of the data. A Gaussian method would assume
distributions that trip distance and litres per kilometre plainly do not have.

It handles the mixed scales here without tuning. Distance in thousands and circuity
ratio around 1.0 in the same feature space would need careful scaling for a
distance-based method like local outlier factor or a one-class SVM.

Its mechanism can be explained to a non-specialist honestly: it repeatedly splits the
data at random, and a point that gets isolated in very few splits is unusual. That
survives being written into an audit note. "The decision boundary of the RBF kernel"
does not.

**Why it is capped at 10 of 100 risk points.** A model that cannot explain a specific
score in terms a carrier can check should not be able to move a record into an
auditor's queue on its own. The cap means the model can raise a record that rules
already flagged, and cannot create a finding by itself.

**Where it is skipped entirely.** On the 17 fuel records the model does not run.
Seventeen rows cannot support a contamination estimate, and the pipeline logs the
decision:

```
skipping isolation forest: 17 rows, 5 usable features (minimum 30 rows)
```

Producing a number there would have been worse than producing nothing.

**Configuration.** 200 estimators, contamination 0.10, random seed 42, all in
`config/config.yaml`. Contamination at 0.10 is an assumption about how much of the
data is unusual, not a finding, and it affects only where the model draws its own
outlier boundary, not the ranking.

## 5. Guarding against leakage

The model sees only operating quantities: trip distance, circuity ratio, route
deviation, trip-level litres per kilometre, unallocated distance.

It deliberately does not see anything derived from a quality flag. If a rule already
knows a record is a duplicate, letting the model see that flag would have it
rediscover the rule engine's output, and the two layers would stop being independent
evidence. A model that agrees with the rules because it was shown the rules proves
nothing.

Median imputation happens inside the model step only, and the number of imputed
features per record is written to `fact_model_score`, so a high score driven by
imputed values can be discounted rather than acted on.

## 6. Explaining a model score

Model attribution methods are not used. What is reported instead is which of the
record's features sit furthest from the population median, in MAD units:

```
trip_distance_km is 4.2 deviations above the usual value (3,250 against a typical 850)
route_deviation_ratio is 2.8 deviations above the usual value (0.61 against 0.02)
```

That is arithmetic an auditor can redo by hand, and a carrier can check. A SHAP value
is neither.

## 7. Clustering, considered and rejected

The assessment lists clustering as an option. It was considered and is not used.

With 117 distinct trips on a single AB to BC corridor, clustering would recover the
corridor structure, which is already obvious, and produce cluster labels that mean
nothing to an auditor. "This trip is in cluster 3" is not a finding.

Clustering earns its place when there are enough vehicles to establish behavioural
baselines and flag a vehicle that departs from its own peer group. That needs vehicle
identifiers, which is the point at which it becomes the natural next model. It is
first on the modelling roadmap in
[future_state_roadmap.md](future_state_roadmap.md) section 3.

## 8. When MLflow earns its place

Not used here. One unsupervised model, 155 rows, random seed pinned in config,
rebuilt deterministically every run. An experiment tracking server would be ceremony
around a model that can be reproduced by running the pipeline.

The trigger is any one of:

- More than one model in production simultaneously, so a score has to be attributable
  to a specific version
- Retraining on a schedule, where a score attached to an audit finding must be
  reproducible months later
- Model output influencing an assessment that a carrier can appeal, at which point
  the exact artefact and its training data become evidence

At that point MLflow or the SageMaker Model Registry becomes necessary, and the
choice between them is whether models are also trained outside SageMaker.

## 9. Findings, not records

The final step is not a model at all, and it is the one that most changes what an
auditor receives.

Ranking records directly does not work here. The January log sheet was submitted
twice, producing 34 individually high-scoring rows describing one mistake. Ranked by
record, that single issue fills the entire priority list and everything else
disappears below it.

So records are clustered into findings, where a finding is one thing an auditor would
actually go and do. Ranking is then by a blend an audit branch would recognise:

```
priority = 0.40 x severity
         + 0.22 x magnitude at stake, log-scaled
         + 0.18 x the worst record-level risk in the group
         + 0.10 x mean confidence in the underlying data
         + 0.10 x whether the evidence itself appears altered
```

The last term is the one worth defending. A clerical duplication is corrected and the
file moves on. A document that looks falsified changes the audit itself, widening
scope and opening penalty and referral questions. Magnitude alone would rank the
falsification concern below a larger but innocent error, which is not how an audit
branch triages.

Eleven findings resulted, nine of them cases an auditor can act on and two systemic
control weaknesses affecting the whole submission. The two classes are ranked
separately so that "no vehicle identifier anywhere", which is real and important,
does not occupy a slot in the top three where it would displace something actionable
this week.
