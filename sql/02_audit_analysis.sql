-- Analytical queries behind the findings and the executive briefing.

-- ---------------------------------------------------------------------------
-- A1. The audit queue. Risk and confidence are reported side by side and never
--     combined, because they drive different actions.
-- ---------------------------------------------------------------------------
SELECT r.record_id, r.record_kind, r.source_document_id,
       r.risk_score, r.risk_band, r.confidence_score, r.confidence_band,
       r.recommended_action, r.risk_narrative
FROM ifta_curated.fact_audit_risk r
WHERE r.risk_band IN ('high', 'medium')
ORDER BY r.risk_score DESC, r.confidence_score DESC
LIMIT 50;

-- ---------------------------------------------------------------------------
-- A2. The action quadrant. This is the table that separates a business problem
--     from a reading problem: same high risk, different next step.
-- ---------------------------------------------------------------------------
SELECT CASE WHEN risk_score >= 45 THEN 'high risk' ELSE 'lower risk' END       AS risk_side,
       CASE WHEN confidence_score >= 65 THEN 'trusted data' ELSE 'unverified data' END AS data_side,
       recommended_action,
       COUNT(*) AS records
FROM ifta_curated.fact_audit_risk
WHERE confidence_score IS NOT NULL
GROUP BY 1, 2, 3
ORDER BY 1, 2;

-- ---------------------------------------------------------------------------
-- A3. Fuel bought in a jurisdiction against distance driven in it.
--     This ratio is what IFTA settles between jurisdictions: tax is paid where
--     fuel is bought and owed where distance is driven.
-- ---------------------------------------------------------------------------
WITH deduped AS (
  -- The re-submitted January sheet would double that month, so distinct trips only.
  SELECT DISTINCT trip_date, start_odometer, end_odometer, distance_km,
         km_ab, km_bc, fuel_ab, fuel_bc
  FROM ifta_curated.fact_trip
  WHERE source_system = 'distance_log_2_scanned'
),
totals AS (
  SELECT SUM(COALESCE(km_ab,0))   AS km_ab,   SUM(COALESCE(km_bc,0))   AS km_bc,
         SUM(COALESCE(fuel_ab,0)) AS fuel_ab, SUM(COALESCE(fuel_bc,0)) AS fuel_bc
  FROM deduped
)
SELECT 'AB' AS jurisdiction, km_ab AS distance_km, fuel_ab AS litres,
       ROUND(fuel_ab / NULLIF(km_ab, 0), 4)                      AS litres_per_km,
       ROUND(km_ab   / NULLIF(km_ab + km_bc, 0), 4)              AS distance_share,
       ROUND(fuel_ab / NULLIF(fuel_ab + fuel_bc, 0), 4)          AS fuel_share
FROM totals
UNION ALL
SELECT 'BC', km_bc, fuel_bc,
       ROUND(fuel_bc / NULLIF(km_bc, 0), 4),
       ROUND(km_bc   / NULLIF(km_ab + km_bc, 0), 4),
       ROUND(fuel_bc / NULLIF(fuel_ab + fuel_bc, 0), 4)
FROM totals;

-- ---------------------------------------------------------------------------
-- A4. Monthly fuel economy. Litres per kilometre is only meaningful over a
--     period long enough for the tank to start and end in a similar state; at
--     trip level it measures when the driver chose to fill up, not consumption.
-- ---------------------------------------------------------------------------
WITH deduped AS (
  SELECT DISTINCT reporting_period, trip_date, start_odometer, end_odometer,
         distance_km, fuel_ab, fuel_bc
  FROM ifta_curated.fact_trip
  WHERE source_system = 'distance_log_2_scanned'
)
SELECT reporting_period,
       COUNT(*)                                        AS trips,
       SUM(distance_km)                                AS distance_km,
       SUM(COALESCE(fuel_ab,0) + COALESCE(fuel_bc,0))  AS litres,
       ROUND(SUM(COALESCE(fuel_ab,0) + COALESCE(fuel_bc,0)) / NULLIF(SUM(distance_km),0), 4)
                                                       AS litres_per_km,
       ROUND(100 * SUM(COALESCE(fuel_ab,0) + COALESCE(fuel_bc,0)) / NULLIF(SUM(distance_km),0), 1)
                                                       AS litres_per_100km
FROM deduped
GROUP BY reporting_period
ORDER BY reporting_period;

-- ---------------------------------------------------------------------------
-- A5. Fuel purchases with no travel recorded around them, and the reverse.
-- ---------------------------------------------------------------------------
SELECT f.source_document_id, f.transaction_date, f.vendor_name, f.jurisdiction,
       f.fuel_type, f.litres, f.total_cost,
       CASE WHEN t.trip_record_id IS NULL THEN 'no trip within window' ELSE 'matched' END AS coverage
FROM ifta_curated.fact_fuel_purchase f
LEFT JOIN ifta_curated.fact_trip t
  ON t.trip_date BETWEEN DATE_ADD('day', -1, f.transaction_date)
                     AND DATE_ADD('day',  1, f.transaction_date)
 AND (t.origin_jurisdiction = f.jurisdiction OR t.destination_jurisdiction = f.jurisdiction)
WHERE t.trip_record_id IS NULL
ORDER BY f.transaction_date;

-- ---------------------------------------------------------------------------
-- A6. The same route reported at materially different distances by the carrier.
--     Uses the carrier's own median, so it needs no external road network.
-- ---------------------------------------------------------------------------
WITH route_stats AS (
  SELECT origin, destination,
         APPROX_PERCENTILE(distance_km, 0.5) AS median_km,
         COUNT(*) AS observations
  FROM ifta_curated.fact_trip
  WHERE distance_km IS NOT NULL AND NOT origin_is_compound
  GROUP BY origin, destination
  HAVING COUNT(*) >= 3
)
SELECT t.trip_date, t.origin, t.destination, t.distance_km,
       s.median_km, s.observations,
       ROUND(ABS(t.distance_km - s.median_km) / NULLIF(s.median_km,0), 3) AS deviation
FROM ifta_curated.fact_trip t
JOIN route_stats s ON t.origin = s.origin AND t.destination = s.destination
WHERE ABS(t.distance_km - s.median_km) / NULLIF(s.median_km,0) > 0.25
ORDER BY deviation DESC;

-- ---------------------------------------------------------------------------
-- A7. Full traceability for one record: curated value back to the source file,
--     with every transformation in between. This is the query an auditor runs
--     when a carrier disputes a finding.
-- ---------------------------------------------------------------------------
SELECT t.trip_record_id,
       t.container_filename, t.source_filename, t.source_page, t.source_row,
       t.source_file_sha256,
       t.origin_raw, t.origin, t.trip_date_raw, t.trip_date, t.date_resolution,
       l.stage, l.action, l.field_name, l.before, l.after, l.rule_id, l.detail,
       q.rule_id AS quality_rule, q.code AS quality_flag, q.severity, q.observed, q.expected
FROM ifta_curated.fact_trip t
LEFT JOIN ifta_curated.lineage_event      l ON l.record_id = t.trip_record_id
LEFT JOIN ifta_curated.data_quality_event q ON q.record_id = t.trip_record_id
WHERE t.trip_record_id = :record_id
ORDER BY l.event_timestamp;

-- ---------------------------------------------------------------------------
-- A8. Every conflict between sources and the reason a value was selected.
-- ---------------------------------------------------------------------------
SELECT field_name, source_a, value_a, source_b, value_b,
       selected_value, selected_source, decision_method, decision_confidence, decision_reason
FROM ifta_curated.conflict_resolution
ORDER BY decision_confidence DESC, field_name;
