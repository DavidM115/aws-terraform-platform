# Security findings

Scanned with Checkov (`bootstrap/`, `modules/`, `envs/`). Result: 0 failed, 4 skipped with documented reasons.

Regenerate the raw report with:

    checkov -d bootstrap -d modules -d envs --framework terraform --compact --output json > checkov.json
    python scripts/checkov_report.py checkov.json

## Skipped checks

| Check ID | Resource | File | Why Skipped |
| --- | --- | --- | --- |
| CKV2_AWS_62 | aws_s3_bucket.state | /main.tf | No consumer for bucket events yet |
| CKV_AWS_18 | aws_s3_bucket.state | /main.tf | Logs bucket cannot log to itself, access logging out of lab scope |
| CKV_AWS_144 | aws_s3_bucket.state | /main.tf | Single-region lab, replication doubles storage cost |
| CKV_AWS_145 | aws_s3_bucket.state | /main.tf | SSE-S3 by design, KMS adds cost and key policy work (decisions.md) |

## Fixed

None. All findings were skipped with reasons.