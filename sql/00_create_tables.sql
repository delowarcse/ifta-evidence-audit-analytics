-- Glue Data Catalog definitions for the curated zone.
--
-- In the running system these are created by a Glue crawler or by the Glue job
-- itself writing through the catalog. They are written out here so the schema an
-- auditor queries is reviewable in the repository rather than only in the console.
--
-- Storage decisions and why:
--   Parquet          columnar, so a query touching 3 of 60 columns reads 3
--   Snappy           splittable and cheap to decompress; gzip saves ~20 percent more
--                    space but is not splittable, which costs more than it saves
--   External tables  the data is the S3 object; dropping a table never drops evidence
--   SSE-KMS          set on the bucket, so every object is encrypted at rest

CREATE DATABASE IF NOT EXISTS ifta_curated
  LOCATION 's3://${CURATED_BUCKET}/curated/';

-- Partitioning note.
--
-- The demonstration dataset is 172 records. Partitioning it would create more
-- metadata than data and make every query slower, so these tables are written
-- unpartitioned and the partition clauses below are commented out.
--
-- At the volumes described in the scaling section the partitioning that pays for
-- itself is (report_year, report_month) on the fact tables, because effectively
-- every audit query is scoped to a reporting period. Jurisdiction is deliberately
-- NOT a partition key: with seven Canadian jurisdictions and a heavy skew toward
-- AB and BC it would produce badly unbalanced partitions, and jurisdiction filters
-- are already cheap because the column is dictionary-encoded in Parquet.

CREATE EXTERNAL TABLE IF NOT EXISTS ifta_curated.fact_fuel_purchase (
  fuel_record_id            string  COMMENT 'deterministic id derived from source document and line index',
  source_document_id        string  COMMENT 'document within the evidence container',
  source_filename           string,
  source_file_sha256        string  COMMENT 'content hash of the file as read',
  source_page               int,
  source_row                int     COMMENT 'line item index; a statement yields several records',
  container_filename        string,
  document_class            string,
  capture_medium            string,
  invoice_number_raw        string,
  transaction_date_raw      string  COMMENT 'exactly as printed',
  transaction_date          date    COMMENT 'normalized; null when unresolvable',
  transaction_time          string,
  vendor_name_raw           string,
  vendor_name               string,
  city_raw                  string,
  city                      string  COMMENT 'resolved against the reference gazetteer',
  jurisdiction              string,
  postal_code               string,
  gst_number                string,
  fuel_type_raw             string,
  fuel_type                 string  COMMENT 'DIESEL or GASOLINE',
  fuel_grade                string,
  litres_raw                string,
  litres                    double,
  price_per_litre           double,
  total_cost                double,
  tax_gst                   double,
  tax_federal               double,
  tax_provincial            double,
  payment_method            string,
  vehicle_id                string,
  receipt_marking           string  COMMENT 'DUPLICATE, PREAUTH and similar printed markings',
  status_litres             string  COMMENT 'extracted | empty_on_document | not_present_on_document | illegible',
  status_vehicle_id         string,
  ocr_confidence_min        double  COMMENT 'lowest confidence across the required fields',
  pipeline_run_id           string,
  pipeline_version          string,
  transformation_version    string
)
STORED AS PARQUET
LOCATION 's3://${CURATED_BUCKET}/curated/fact_fuel_purchase/'
TBLPROPERTIES ('parquet.compression'='SNAPPY');

CREATE EXTERNAL TABLE IF NOT EXISTS ifta_curated.fact_trip (
  trip_record_id            string,
  source_document_id        string,
  source_filename           string,
  source_file_sha256        string,
  source_page               int,
  source_row                int,
  container_filename        string,
  source_system             string  COMMENT 'distance_log_1_structured or distance_log_2_scanned',
  reporting_period          string,
  trip_date_raw             string,
  trip_date                 date,
  date_resolution           string  COMMENT 'how an ambiguous date was settled, if it was',
  origin_raw                string,
  origin                    string,
  destination_raw           string,
  destination               string,
  origin_jurisdiction       string,
  destination_jurisdiction  string,
  origin_is_compound        boolean COMMENT 'the cell describes a multi-leg journey',
  start_odometer            double,
  end_odometer              double,
  distance_km               double,
  km_ab double, km_bc double, km_sk double, km_mb double, km_on double, km_qc double, km_yt double,
  fuel_ab double, fuel_bc double, fuel_sk double, fuel_mb double, fuel_on double, fuel_qc double,
  jurisdiction_km_total     double,
  has_jurisdiction_detail   boolean,
  vehicle_id                string  COMMENT 'null throughout this evidence set',
  ocr_confidence_min        double,
  pipeline_run_id           string,
  pipeline_version          string,
  transformation_version    string
)
STORED AS PARQUET
LOCATION 's3://${CURATED_BUCKET}/curated/fact_trip/'
TBLPROPERTIES ('parquet.compression'='SNAPPY');
-- At scale: PARTITIONED BY (report_year int, report_month int)

CREATE EXTERNAL TABLE IF NOT EXISTS ifta_curated.data_quality_event (
  record_id string, record_kind string, rule_id string, code string,
  severity string  COMMENT 'critical | warning | info',
  field_name string, message string,
  observed string COMMENT 'the value that triggered the rule',
  expected string COMMENT 'what the rule required',
  pipeline_run_id string, pipeline_version string, transformation_version string
)
STORED AS PARQUET
LOCATION 's3://${CURATED_BUCKET}/curated/data_quality_event/'
TBLPROPERTIES ('parquet.compression'='SNAPPY');

CREATE EXTERNAL TABLE IF NOT EXISTS ifta_curated.lineage_event (
  event_id string, record_id string, pipeline_run_id string,
  stage string, action string, field_name string,
  before string COMMENT 'value before this stage touched it',
  after string  COMMENT 'value after',
  rule_id string, detail string, event_timestamp string
)
STORED AS PARQUET
LOCATION 's3://${CURATED_BUCKET}/curated/lineage_event/'
TBLPROPERTIES ('parquet.compression'='SNAPPY');

CREATE EXTERNAL TABLE IF NOT EXISTS ifta_curated.fact_confidence (
  record_id string, record_kind string,
  conf_ocr double, conf_completeness double, conf_schema double,
  conf_internal_consistency double, conf_cross_source double,
  confidence_score double, confidence_band string,
  checks_available string, checks_failed int, confidence_note string,
  pipeline_run_id string, pipeline_version string, transformation_version string
)
STORED AS PARQUET
LOCATION 's3://${CURATED_BUCKET}/curated/fact_confidence/'
TBLPROPERTIES ('parquet.compression'='SNAPPY');

CREATE EXTERNAL TABLE IF NOT EXISTS ifta_curated.fact_audit_risk (
  record_id string, record_kind string, source_document_id string,
  risk_duplicate_evidence double, risk_fuel_distance_coherence double,
  risk_jurisdiction_integrity double, risk_evidence_gap double,
  risk_entity_attribution double, risk_statistical_outlier double,
  risk_worst_component double, risk_breadth double,
  risk_score double, risk_band string,
  confidence_score double, confidence_band string,
  recommended_action string, triggered_rules string, risk_narrative string,
  isolation_forest_score double, statistical_outlier_features string,
  pipeline_run_id string, pipeline_version string, transformation_version string
)
STORED AS PARQUET
LOCATION 's3://${CURATED_BUCKET}/curated/fact_audit_risk/'
TBLPROPERTIES ('parquet.compression'='SNAPPY');

CREATE EXTERNAL TABLE IF NOT EXISTS ifta_curated.conflict_resolution (
  conflict_id string, subject string, field_name string,
  source_a string, value_a string, source_b string, value_b string,
  selected_value string, selected_source string,
  decision_method string, decision_reason string, decision_confidence string,
  pipeline_run_id string, pipeline_version string, transformation_version string
)
STORED AS PARQUET
LOCATION 's3://${CURATED_BUCKET}/curated/conflict_resolution/'
TBLPROPERTIES ('parquet.compression'='SNAPPY');
