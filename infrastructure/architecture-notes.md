# Infrastructure notes

Deployment is not required by the assessment, so this directory holds design notes
rather than infrastructure-as-code. The full architecture is in
[../docs/D1_aws_architecture.md](../docs/D1_aws_architecture.md); this is the
operator's short version.

## Resources a deployment would create

| Resource | Configuration |
|---|---|
| S3 buckets | `raw`, `extracted`, `validated`, `curated`, `quarantine`, `analytics`. SSE-KMS default encryption; bucket policy denies unencrypted and non-TLS requests; `raw` has Object Lock in compliance mode and versioning |
| KMS key | One customer managed key per environment, key policy independent of the bucket policy, S3 Bucket Keys enabled |
| IAM roles | `ifta-pipeline-role`, `ifta-auditor-role`, `ifta-datascientist-role`, `ifta-admin-role`, separated as in the architecture document |
| Glue | Database `ifta_curated`, the transform job, a crawler or direct registration |
| Athena | Workgroup `ifta-audit-wg` with an encrypted result location and a per-query bytes-scanned limit |
| Step Functions | The extract-validate-curate-score-publish state machine |
| Lambda | Classify, submit-textract, handle-completion |
| EventBridge, SQS, SNS, DynamoDB | Ingestion buffering and the idempotency ledger at scale |
| CloudTrail, CloudWatch | Data events to a separate logging account; alarms on queue depth, failure rate and mean OCR confidence |

## Configuration boundary

Nothing here carries an account id, a bucket name or a credential. Those come from the
task or execution role at runtime, and `config/config.yaml` references them as
`${IFTA_RAW_BUCKET}` style placeholders resolved from the environment at load time.

## Region

`ca-central-1`. The evidence is treated as Protected A, so it stays in a Canadian
region and never leaves the account boundary.

## Scaling triggers

The point at which each component changes is tabulated in
[../docs/scalability_10k_to_100m.md](../docs/scalability_10k_to_100m.md)
section 2. The short version: pandas moves to Glue at the first cross-record shuffle,
not at a volume threshold, and Textract is 95 percent of the bill at scale so the
routing tier is the first thing to build.
