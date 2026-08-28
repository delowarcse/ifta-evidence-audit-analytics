# Deliverable 5: Feature engineering summary

Supports rubric: Feature Engineering and Analytics (15)

Seventeen features. The four the assessment names, the trend features it asks for,
and eleven more the evidence supports. Each entry gives the formula, what it means in
the business, its IFTA relevance, its audit relevance and its limitations.

---

## F1. Litres per kilometre, trip level

**Formula** `litres purchased on the trip / distance travelled on the trip`

**Business meaning** Nominally fuel economy. In practice it measures when the driver
chose to fill up.

**IFTA relevance** Fuel consumption is one of the three inputs to the tax
calculation, so a consumption figure matters.

**Audit relevance** Low on its own. Reported because the assessment asks for it, and
because showing why it fails is more useful than quietly substituting something else.

**Limitations** This is the feature most likely to be misread, so the limitation is
stated first. A driver who runs 430 km and then puts 680 litres into an empty tank
produces 1.58 L/km, which is impossible as consumption and entirely normal as a
purchase. In this evidence the trip-level ratio exceeds 1.0 L/km on several rows.
None of those is evidence of anything. **This feature does not feed the risk score.**

---

## F2. Litres per kilometre, period level

**Formula** `sum of litres in the month / sum of distance in the month`

**Business meaning** Actual fleet fuel economy.

**IFTA relevance** Over a month the tank starts and ends in a similar state, so
purchased litres and consumed litres converge. This is the grain at which a
consumption claim can be defended.

**Audit relevance** High. An implausible period figure is one of the strongest
signals available, and a stable one is evidence the fuel figures are broadly genuine.

Observed:

| Period | Distance km | Litres | L/100 km | Change |
|---|---|---|---|---|
| 2022-01 | 13,210 | 7,681 | 58.1 | |
| 2022-02 | 15,520 | 8,508 | 54.8 | -5.7% |
| 2022-03 | 22,400 | 11,891 | 53.1 | -3.2% |
| 2022-04 | 17,515 | 9,070 | 51.8 | -2.4% |
| 2022-05 | 15,755 | 8,312 | 52.8 | +1.9% |
| 2022-06 | 15,710 | 8,372 | 53.3 | +1.0% |

Two readings. The series falls through winter into spring and flattens, which is the
seasonal shape real operations produce and a reason to treat the fuel figures as
genuine. And 53.8 L/100 km overall sits at the top of the normal band for a Class 8
tractor, consistent with heavy loads on a mountain corridor but worth a question.

**Limitations** Requires the tank to start and end in a similar state, which a month
usually satisfies and a week often does not. Mixes vehicles if the odometer chain
assumption is wrong.

---

## F3. Fuel cost per kilometre

**Formula** `fuel cost / distance travelled`

**Business meaning** Operating cost per kilometre.

**IFTA relevance** Indirect. IFTA taxes litres, not dollars.

**Audit relevance** Moderate. Useful as a cross-check on litres, since cost and
volume should move together at a stable unit price. A cost that moves independently
of volume points at a pricing or volume error.

**Limitations** Fuel prices moved sharply through 2022, so a raw time series is
dominated by market movement rather than behaviour. Unusable on the three cardlock
receipts, which print no price at all.

---

## F4. Jurisdiction fuel against jurisdiction distance

**Formula** `litres bought in J / distance driven in J`, plus the share difference
`fuel share of J - distance share of J`

**Business meaning** Where fuel is bought against where it is burned.

**IFTA relevance** This is the entire mechanism. Tax is paid at the pump where fuel
is bought and owed on distance driven; the return settles the difference.

**Audit relevance** Highest of any feature here. Observed:

| Jurisdiction | Distance km | Share | Litres | Share | Difference |
|---|---|---|---|---|---|
| AB | 71,660 | 72.0% | 44,621 | 82.9% | +10.9 pp |
| BC | 27,900 | 28.0% | 9,213 | 17.1% | -10.9 pp |

Buying fuel where it is cheaper is legal and ordinary. What this means for the audit
is that the BC distance figure directly determines what BC is owed, so every error in
the jurisdiction split lands on the number that matters most. The 550 km unallocated
and the 130 km misallocated found elsewhere sit exactly on this calculation.

**Limitations** Depends entirely on the carrier's own jurisdiction allocation being
correct, which is the thing under audit. Circular unless corroborated by telematics.

---

## F5. Jurisdiction receipt coverage

**Formula** `litres on receipts for J / litres the log claims were bought in J`

**Business meaning** How much of the claimed fuel is actually supported by paper.

**IFTA relevance** A credit is claimed on receipted litres. Unsupported litres cannot
be claimed.

**Audit relevance** High. In this evidence the coverage is close to zero: the log
claims 44,621 litres in AB and the receipts in the bundle account for 2,677.

**Limitations** Almost certainly reflects an incomplete submission rather than a
reporting failure, and the two look identical from here. Reported as a coverage gap,
not as a finding.

---

## F6. Odometer span against reported distance

**Formula** `end odometer - start odometer`, compared to `distance_km`

**Business meaning** Does the trip's own paperwork agree with itself.

**IFTA relevance** Distance is what is taxed.

**Audit relevance** Very high, and the most defensible feature in the set. Both
numbers are on the same row of the same document and describe the same movement, so
no external reference and no assumption is needed. Two failures found, the larger
overstating distance by 1,000 km.

**Limitations** Needs both odometer readings. Absent from many real-world logs.

---

## F7. Jurisdiction sum against trip total

**Formula** `distance_km - sum of the jurisdiction columns`

**Business meaning** Distance attributed to nobody.

**IFTA relevance** Every kilometre must be attributed to the jurisdiction it was
driven in.

**Audit relevance** High. Three trips, 550 km unattributed. Small in absolute terms
and sitting directly on the tax calculation.

**Limitations** Only computable where the log has jurisdiction columns, which the
spreadsheet does not.

---

## F8. Impossible jurisdiction allocation

**Formula** For a trip whose origin, destination and waypoints are all in J, any
non-zero distance in a jurisdiction other than J.

**Business meaning** Distance claimed in a province the vehicle never entered.

**IFTA relevance** Moving distance between jurisdictions moves money between them
without changing any total, so nothing in a summary looks wrong.

**Audit relevance** Very high, because it is impossible rather than merely unusual.
One case: Grande Prairie AB to Nisku AB, 530 km, with 130 km recorded in BC.

**Limitations** Only applies where both endpoints resolve and neither is a compound
route cell. Forty-eight rows are excluded on that basis, so this is a floor.

---

## F9. Fuel purchases with no travel nearby, and trips with no fuel nearby

**Formula** Match on jurisdiction within a one-day window.

**Business meaning** Coverage between the two evidence sets.

**IFTA relevance** A credit claimed in a jurisdiction with no corresponding distance
has nothing behind it.

**Audit relevance** Moderate, with an important asymmetry. Fuel with no travel is
meaningful: five records, 1,857 litres. Travel with no fuel is not, because a carrier
does not buy fuel on every trip, so at trip grain it fires on most rows.
**Only the first direction feeds risk.**

**Limitations** With no vehicle identifier the match rests on date and jurisdiction
alone. That is a coincidence of timing, not a demonstrated link, and it is labelled
as such.

---

## F10. Route distance against the carrier's own median

**Formula** `abs(distance - median distance for this origin-destination pair) / median`,
where the pair has three or more observations.

**Business meaning** Internal consistency of the carrier's own reporting.

**IFTA relevance** Inflated distance on a route inflates that jurisdiction's share.

**Audit relevance** High, and unusually defensible because it needs no external road
network and no assumption about what the distance should be. A carrier reporting
570 km and 900 km for the same route is inconsistent whatever the truth is.

**Limitations** Needs repeat observations. Systematic overstatement on every instance
of a route would move the median and go undetected.

---

## F11. Circuity ratio

**Formula** `reported distance / (great-circle distance x 1.22)`

**Business meaning** Whether the distance is plausible for the geography.

**IFTA relevance** Catches distance that cannot correspond to the journey described.

**Audit relevance** The hard version is decisive: reported distance **below** the
straight line is impossible. One case, Edmonton to Kelowna reported at 575 km when
the cities are 600 km apart. The soft version, outside a 0.80 to 1.60 band, is
advisory only.

**Limitations** The 1.22 circuity factor is a documented assumption. Excluded on
compound route rows, and unusable where a place does not resolve.

---

## F12. Route continuity

**Formula** `destination of trip N != origin of trip N+1`, with the odometer chain
unbroken.

**Business meaning** The vehicle appears somewhere it did not drive to.

**IFTA relevance** Unlogged travel is unreported distance.

**Audit relevance** Moderate to high. Five breaks in six months. The odometer runs
continuously across them, so either travel happened that was never logged or a
location was recorded wrongly.

**Limitations** Requires ordering by date, and with no vehicle identifier the
sequence assumption rests on the odometer chain. Duplicate rows must be removed
first, otherwise a re-submitted sheet produces dozens of phantom breaks. That defect
occurred during development and is now covered by a test.

---

## F13. Daily, weekly and monthly trends

**Formula** Trip count and distance aggregated at each grain.

**Business meaning** Operating rhythm.

**IFTA relevance** Reporting is quarterly, so the monthly series is the natural unit.

**Audit relevance** Moderate. Its main value is context for other features: the
monthly fuel economy series in F2 is only interpretable against the distance series.

**Limitations** Nine spreadsheet rows have no date and are absent from every trend.

---

## F14. Fuel type against vehicle class

**Formula** Fuel class, grade and fill size against the plausible envelope for a
qualified vehicle.

**Business meaning** Whether the fuel could have gone into an IFTA-qualified vehicle.

**IFTA relevance** A qualified vehicle is over 11,797 kg or has three or more axles.
Vehicles of that class run diesel. Fuel bought for a non-qualified vehicle cannot be
claimed against qualified-vehicle distance.

**Audit relevance** High. Eleven of seventeen fuel records are gasoline with a median
fill of 40.9 litres. The six diesel records run 266 to 600 litres.

**Limitations** A fleet can legitimately include gasoline vehicles. This identifies a
question, not a conclusion, and the recommendation is to ask the carrier which vehicle
each purchase was for.

---

## F15. Tank capacity fraction

**Formula** `litres / assumed maximum tank capacity`

**Business meaning** Whether a fill could physically have happened.

**IFTA relevance** A volume beyond any tank is either an error or an unclaimable
purchase.

**Audit relevance** Low here because nothing breaches it, which is itself worth
knowing: the 600 litre receipt that looks alarming is 40 percent of a plausible tank.

**Limitations** Rests on the assumed 1,500 litre capacity, set in
`config/config.yaml` under `validation.heavy_truck` as a generous upper bound for
twin 750 litre saddle tanks. No vehicle specification exists in the evidence to
confirm it.

---

## F16. Printed against implied unit price

**Formula** `abs(price printed - total / litres)`

**Business meaning** Two independent readings of the same fact.

**IFTA relevance** Indirect, but it validates the litre figure a credit rests on.

**Audit relevance** Moderate, and it does real work: it is what confirms FI-005's
`PRICE/G` label is wrong, since 29.230 x 1.129 gives exactly the printed 33.00, so
the price is per litre and the label is not.

**Limitations** Needs all three values. Unusable on the cardlock and prepay receipts.

---

## F17. Attribution level

**Formula** Vehicle identifier present, or inferable from an unbroken odometer chain,
or neither.

**Business meaning** How close a record comes to identifying a vehicle.

**IFTA relevance** Reporting is per qualified vehicle.

**Audit relevance** This began as a binary "missing vehicle id" flag, which fired on
99 percent of records and therefore added a constant to every score and separated
nothing. Graded, it discriminates: the scanned log has an odometer chain, the
spreadsheet has neither.

**Limitations** An odometer chain is consistency, not identification.

---

## Features considered and rejected

| Feature | Why not |
|---|---|
| Per-vehicle fuel economy | No vehicle identifier anywhere. This is the single most valuable feature an IFTA auditor has and it cannot be built |
| Fuel purchase outside expected trip geography | Needs the purchase tied to a vehicle whose position is known |
| Fuel purchase outside driving hours | Neither log records trip times |
| Vehicle-specific historical deviation | Needs vehicle identity and more history |
| Repeated invoice numbers | Checked; none repeat. The near-duplicate check on transaction economics is stronger anyway, since a fabricated receipt would carry a fresh number |
| Driver behaviour clustering | No driver identifier |
| Price against a regional market benchmark | Would need an external price series; the internal printed-versus-implied check in F16 answers the same question without it |
