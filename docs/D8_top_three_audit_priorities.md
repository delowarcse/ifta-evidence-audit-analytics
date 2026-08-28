# Deliverable 8: Audit prioritization, the three highest-risk cases

Supports rubric: Communication and Presentation (15), Explainability (10)

Eleven distinct findings were produced. Nine are cases an auditor can act on; two are
control weaknesses affecting the whole submission and are reported separately in
section 5 so they do not displace actionable work.

Ranking is by severity, quantity at stake, the worst record-level risk in the group,
confidence in the underlying data, and whether the evidence itself appears altered.
The clustering of records into findings is described in
[D6](D6_analytical_ml_methodology.md) section 9; the six risk components and their
weights are in `config/config.yaml` under `risk`, implemented in
`src/ifta/risk_scoring.py`.

Nothing below is described as fraud. The evidence supports statements about what the
documents say and where they contradict each other, and no more.

---

## Priority 1: F-01, an entire monthly log sheet was submitted twice

**Priority score 83.3. Critical. 34 records. Confidence in the underlying data 83.6.**

### Evidence

Pages 5 and 6 of `Distance log 2.pdf` are the same January 2022 sheet. All 17 rows
match on date, start odometer, end odometer, distance and jurisdiction split. The
odometer chain on both runs 702,870 to 716,080.

**13,210 km and 7,681 litres appear twice.**

### Why it warrants review

Distance is the denominator of every IFTA calculation. A month counted twice inflates
total distance, which changes each jurisdiction's share and therefore the tax owed to
each. The effect is not confined to January: because the calculation is
proportional, an inflated total distance dilutes every jurisdiction's share for the
whole reporting period.

13,210 km is 13 percent of the 100,110 km of distinct distance in this six-month
submission. That is a material distortion of the base.

### Confidence in the data

High, 83.6. Both sheets are clean scans and read at confidence 92. There is no doubt
about what they say. The duplication is a fact about the evidence, not an artefact of
reading it.

### What the analysis cannot determine

Whether the sheet was filed twice by mistake or the duplicated distance was actually
claimed. The filed IFTA return is not in this evidence, so the pipeline can say the
month appears twice in the submission and cannot say it was claimed twice.

### Recommended next steps

1. Compare the January 2022 distance on the filed return against the single-sheet
   total of 13,210 km.
2. If the return used the doubled figure, recalculate the quarter and reassess.
3. Check whether the same duplication appears in periods not sampled here.

---

## Priority 2: F-02, two receipts recording an identical transaction four years apart

**Priority score 82.9. Critical. 4 records. Confidence 79.7. Evidence integrity concern.**

### Evidence

| | FI-007 | FI-005 |
|---|---|---|
| Date | 2016-05-04 | 2020-08-23 |
| Volume | 29.230 L | 29.230 L |
| Unit price | $1.129 | $1.129 |
| Total | $33.00 | $33.00 |
| Vendor | Shell Canada | SShell Canada |
| City | Langley | Lankey |
| Postal code | V1M 3A6 | V1M 3A8 |
| Telephone | (604) 513-9420 | (678) 899-8989 |
| Tax registration | 137400032RT | 62165364653 |
| Price label | PRICE/L | PRICE/G |

Two rows in `Distance log 1.xlsx` carry identical odometer readings, 41,908 to
41,938, one dated against each receipt.

### Why it warrants review

Fuel transactions do not repeat to three decimal places by chance, and an odometer
cannot read the same on two dates four years apart. These are not two events.

The 2016 document is corroborated: its tax registration is nine digits in CRA form
and the identical number appears on FI-009, an unrelated Shell receipt from Burnaby
in the same submission. The 2020 document carries an eleven-digit number matching
nothing, a Georgia telephone area code on a British Columbia receipt, three spelling
irregularities, and a unit price labelled per gallon on a transaction its own
arithmetic proves is per litre.

This ranks second despite involving only 58 litres because of what it implies rather
than what it costs. A clerical duplication is corrected and the file moves on. A
document that appears altered changes the audit itself: scope widens, and penalty and
referral questions open.

### Confidence in the data

Moderate, 79.7. Both documents are legible and were read correctly. The 2020
document loses points not for legibility but because independent evidence in the same
submission contradicts it. This is a business finding, not a reading problem.

### What the analysis cannot determine

Whether the 2020 document was altered deliberately or is a poor reproduction. Only
the physical document or the vendor's transaction record settles that. The analysis
also cannot say which odometer reading is genuine.

### Recommended next steps

1. Request the original 2020 receipt on paper.
2. Ask Shell Canada to confirm whether a transaction exists at store 8757387 on
   2020-08-23.
3. Establish the genuine odometer reading from maintenance or inspection records.
4. If the document is not genuine, widen the sample: a carrier that produced one
   copied receipt is unlikely to have produced only one.

---

## Priority 3: F-04, distance claimed in a province the trip never entered

**Priority score 80.3. Critical. 1 record. Confidence 80.4. Evidence integrity concern.**

### Evidence

10 February 2022, Grande Prairie, Alberta to Nisku, Alberta. Odometer 720,050 to
720,580, total 530 km. The jurisdiction columns record **400 km in Alberta and
130 km in British Columbia**.

Both places are in Alberta and the highway route between them does not leave the
province. The log's own adjacent rows place the vehicle in Alberta on either side of
this trip.

### Why it warrants review

This is geographically impossible rather than merely unusual, which is what puts a
single 130 km row in the top three.

Misallocating distance between jurisdictions is the mechanism by which an IFTA return
is understated, and it is the hardest kind of error to detect from summary figures.
Total distance is unchanged, so nothing in a monthly total looks wrong. Only the
per-jurisdiction split moves, and that is precisely what determines how much each
jurisdiction is owed.

It also sits in a context worth noting. Across the six months the carrier drove 28.0
percent of its distance in British Columbia while buying 17.1 percent of its fuel
there. Buying fuel where it is cheaper is entirely legal, and it means the British
Columbia distance figure is what determines the balance owing to British Columbia.
Every error in the jurisdiction split lands directly on that number.

### Confidence in the data

High, 80.4. The cells are clean and read at confidence 93. Both place names resolve
unambiguously to Alberta.

### What the analysis cannot determine

Whether this is a transcription slip on one row or a pattern. One row in the sampled
period is geographically impossible, but the sample is six months of one operation,
and 48 rows were excluded from this test because their origin cell describes a
multi-leg route rather than a single place. The true count is at least one and the
test has a known blind spot.

### Recommended next steps

1. Correct the allocation for this trip.
2. Run the same test across the carrier's full reporting history, specifically for
   Alberta-to-Alberta trips carrying out-of-province distance.
3. Ask how jurisdiction distances are derived. A manual estimate produces this error
   pattern; a telematics feed does not.

---

## 4. The next five, for completeness

| Rank | ID | Finding | At stake |
|---|---|---|---|
| 4 | F-03 | Distance not fully allocated to any jurisdiction, 3 trips | 550 km |
| 5 | F-06 | Fuel documents that cannot support a credit: one prepay slip with no litres, one reprint marked DUPLICATE, one pre-authorisation, one with date and price under highlighter | 4 records |
| 6 | F-05 | Reported distance contradicts the odometer on the same row | 952 km net |
| 7 | F-07 | Eleven of seventeen fuel records are retail gasoline, median fill 40.9 L | 443.5 L |
| 8 | F-08 | Fuel purchases with no distance record anywhere in the submission | 1,857 L |
| 9 | F-11 | Five trips begin where the previous one did not end, odometer unbroken | 5 breaks |

## 5. Two systemic findings, reported separately

These are control weaknesses across the whole submission rather than cases to
investigate, and they are ranked apart so they do not displace actionable work.

**F-09: no vehicle identifier appears anywhere in the distance evidence.** Neither
log carries a VIN or unit number in any row. Of the fuel documents only one prints a
vehicle identifier, and that is the most degraded receipt in the set. IFTA reporting
is per qualified vehicle, so this makes per-vehicle fuel economy, the single most
effective test available to an auditor, impossible to compute. **Requiring a unit
number on distance logs and fuel cards is the one change that would most improve
this carrier's evidence, and it is one column.**

**F-10: a large fuel volume on a document too degraded to verify.** FI-013 reads as
600 litres of diesel at reading confidence 57, on a receipt printing no unit price
and no total, so nothing on the document can check it. Peer cardlock receipts in the
same bundle run 266 and 413 litres, so 600 is the high end of normal rather than
absurd. This is an extraction question, not a business anomaly, and it is listed here
rather than as a case for exactly that reason. The remedy is a re-scan or the co-op
account statement, not an auditor.
