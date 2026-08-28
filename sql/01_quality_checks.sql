-- Data quality checks an analyst runs after every pipeline load.
-- Each returns rows only when something is wrong, so an empty result is a pass.

-- ---------------------------------------------------------------------------
-- Q1. Quality flags by rule and severity. The standing view of the submission.
-- ---------------------------------------------------------------------------
SELECT record_kind, severity, code, COUNT(*) AS records, COUNT(DISTINCT record_id) AS distinct_records
FROM ifta_curated.data_quality_event
GROUP BY record_kind, severity, code
ORDER BY CASE severity WHEN 'critical' THEN 1 WHEN 'warning' THEN 2 ELSE 3 END, records DESC;

-- ---------------------------------------------------------------------------
-- Q2. Completeness of the elements IFTA actually requires on a fuel receipt.
--     Splits genuinely missing values from fields the document format never prints,
--     because the two need different responses from the auditor.
-- ---------------------------------------------------------------------------
SELECT document_class,
       COUNT(*)                                                            AS records,
       SUM(CASE WHEN litres IS NULL THEN 1 ELSE 0 END)                     AS missing_litres,
       SUM(CASE WHEN status_litres = 'not_present_on_document' THEN 1 ELSE 0 END)
                                                                           AS litres_absent_by_format,
       SUM(CASE WHEN transaction_date IS NULL THEN 1 ELSE 0 END)           AS missing_date,
       SUM(CASE WHEN jurisdiction IS NULL THEN 1 ELSE 0 END)               AS missing_jurisdiction,
       SUM(CASE WHEN vehicle_id IS NULL THEN 1 ELSE 0 END)                 AS missing_vehicle_id,
       ROUND(AVG(ocr_confidence_min), 1)                                   AS avg_min_ocr_confidence
FROM ifta_curated.fact_fuel_purchase
GROUP BY document_class
ORDER BY records DESC;

-- ---------------------------------------------------------------------------
-- Q3. Trips whose distance by jurisdiction does not add up to the trip total.
--     COALESCE is required: a blank jurisdiction cell is NULL, and NULL in the
--     sum silently makes the whole comparison NULL rather than failing loudly.
-- ---------------------------------------------------------------------------
SELECT trip_record_id, source_document_id, trip_date, origin, destination,
       distance_km,
       COALESCE(km_ab,0)+COALESCE(km_bc,0)+COALESCE(km_sk,0)+COALESCE(km_mb,0)
        +COALESCE(km_on,0)+COALESCE(km_qc,0)+COALESCE(km_yt,0)              AS allocated_km,
       distance_km - (COALESCE(km_ab,0)+COALESCE(km_bc,0)+COALESCE(km_sk,0)
        +COALESCE(km_mb,0)+COALESCE(km_on,0)+COALESCE(km_qc,0)+COALESCE(km_yt,0)) AS unallocated_km
FROM ifta_curated.fact_trip
WHERE has_jurisdiction_detail
  AND ABS(distance_km - (COALESCE(km_ab,0)+COALESCE(km_bc,0)+COALESCE(km_sk,0)
        +COALESCE(km_mb,0)+COALESCE(km_on,0)+COALESCE(km_qc,0)+COALESCE(km_yt,0))) > 1
ORDER BY unallocated_km DESC;

-- ---------------------------------------------------------------------------
-- Q4. Reported distance against the odometer readings on the same row.
-- ---------------------------------------------------------------------------
SELECT trip_record_id, source_document_id, trip_date, origin, destination,
       start_odometer, end_odometer,
       end_odometer - start_odometer AS odometer_span,
       distance_km,
       distance_km - (end_odometer - start_odometer) AS difference_km
FROM ifta_curated.fact_trip
WHERE start_odometer IS NOT NULL AND end_odometer IS NOT NULL AND distance_km IS NOT NULL
  AND ABS(distance_km - (end_odometer - start_odometer)) > 1
ORDER BY ABS(distance_km - (end_odometer - start_odometer)) DESC;

-- ---------------------------------------------------------------------------
-- Q5. Distance claimed in a jurisdiction the trip never entered.
-- ---------------------------------------------------------------------------
SELECT trip_record_id, trip_date, origin, destination, origin_jurisdiction,
       distance_km, km_ab, km_bc, km_sk, km_mb, km_on
FROM ifta_curated.fact_trip
WHERE origin_jurisdiction = destination_jurisdiction
  AND NOT origin_is_compound
  AND ( (origin_jurisdiction <> 'AB' AND COALESCE(km_ab,0) > 0)
     OR (origin_jurisdiction <> 'BC' AND COALESCE(km_bc,0) > 0)
     OR (origin_jurisdiction <> 'SK' AND COALESCE(km_sk,0) > 0)
     OR (origin_jurisdiction <> 'MB' AND COALESCE(km_mb,0) > 0)
     OR (origin_jurisdiction <> 'ON' AND COALESCE(km_on,0) > 0) );

-- ---------------------------------------------------------------------------
-- Q6. Duplicate and near-duplicate fuel transactions.
--     Identical litres, price and total on different dates is the signature of
--     a copied receipt; transactions do not repeat to three decimal places.
-- ---------------------------------------------------------------------------
SELECT litres, price_per_litre, total_cost,
       COUNT(*)                              AS occurrences,
       COUNT(DISTINCT transaction_date)      AS distinct_dates,
       ARRAY_JOIN(ARRAY_AGG(DISTINCT source_document_id), ', ') AS documents,
       ARRAY_JOIN(ARRAY_AGG(DISTINCT CAST(transaction_date AS VARCHAR)), ', ') AS dates
FROM ifta_curated.fact_fuel_purchase
WHERE litres IS NOT NULL AND total_cost IS NOT NULL
GROUP BY litres, price_per_litre, total_cost
HAVING COUNT(*) > 1
ORDER BY occurrences DESC;

-- ---------------------------------------------------------------------------
-- Q7. Whole duplicated log sheets, found by comparing page fingerprints.
-- ---------------------------------------------------------------------------
WITH page_fingerprint AS (
  SELECT source_document_id,
         COUNT(*) AS rows_on_page,
         SUM(distance_km) AS total_km,
         MIN(start_odometer) AS first_odometer,
         MAX(end_odometer)   AS last_odometer
  FROM ifta_curated.fact_trip
  WHERE source_system = 'distance_log_2_scanned'
  GROUP BY source_document_id
)
SELECT a.source_document_id AS page_a, b.source_document_id AS page_b,
       a.rows_on_page, a.total_km, a.first_odometer, a.last_odometer
FROM page_fingerprint a
JOIN page_fingerprint b
  ON a.source_document_id < b.source_document_id
 AND a.rows_on_page = b.rows_on_page
 AND a.total_km     = b.total_km
 AND a.first_odometer = b.first_odometer
 AND a.last_odometer  = b.last_odometer;

-- ---------------------------------------------------------------------------
-- Q8. Records where confidence is too low to draw a conclusion, whatever the
--     risk score says. These go to re-extraction, not to an auditor.
-- ---------------------------------------------------------------------------
SELECT c.record_id, c.record_kind, c.confidence_score, c.confidence_band,
       c.conf_ocr, c.conf_internal_consistency, c.checks_available, c.confidence_note
FROM ifta_curated.fact_confidence c
WHERE c.confidence_band = 'manual_verification_required'
ORDER BY c.confidence_score;

-- ---------------------------------------------------------------------------
-- Q9. Every raw value that normalization changed, with the rule that changed it.
--     This is the query that answers "what did your pipeline do to my data".
-- ---------------------------------------------------------------------------
SELECT record_id, field_name, before AS raw_value, after AS normalized_value, rule_id, detail
FROM ifta_curated.lineage_event
WHERE stage = 'normalization' AND action IN ('value_normalized', 'ambiguity_resolved')
ORDER BY field_name, record_id;
