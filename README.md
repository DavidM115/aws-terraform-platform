# AWS Terraform Platform: Secure, Verifiable Infrastructure

## Overview

This project builds a small, security-focused AWS environment with Terraform, then **proves** it is secure by checking the live account with Python. It deploys a private EC2 instance with no inbound rules, hardened S3 buckets and VPC Flow Logs, backed by remote state and a budget alert.

**Tools:** Terraform (1.11+), Python (boto3, pytest, moto), Checkov, TruffleHog, pre-commit  
**Infrastructure:** VPC across two Availability Zones, NAT gateway, private EC2 (Amazon Linux 2023), logs and backups buckets  
**Platform:** AWS (`us-west-2`), GitHub Actions  
**Certification topics:** AWS Solutions Architect Associate, HashiCorp Terraform Associate

| Component | Status |
| --- | --- |
| Remote state and budget (`bootstrap/`) | Built |
| `dev` environment | Deployed, verified, and rebuilt from code |
| `staging`, `prod` | Configured, not deployed |
| Secret scanning in GitHub Actions | Built |
| OIDC plan and apply pipeline | In progress |
| Checkov | `bootstrap/` triaged; 16 findings open in `modules/` |

---

## Business Context

Many cloud incidents begin with ordinary mistakes: an open port, a public bucket, a leaked long-lived key. A successful `terraform apply` shows that resources were created, not that they are safe. Teams therefore write controls as code, scan before deploying, and verify afterwards. This project practises that loop: **define, scan, deploy, verify, rebuild**.

| Role | How this project applies |
| --- | --- |
| Cloud Engineer | Reusable Terraform modules, remote state, separate environments, cost control |
| Cloud Security Engineer | Least exposure, encryption, TLS-only access, automated compliance checks |
| DevOps / Platform Engineer | Pre-commit hooks, CI secret scanning, reproducible builds |
| SOC Analyst | VPC Flow Logs provide the network evidence used in investigations |

---

## Prerequisites

- An AWS account and an AWS CLI that is authenticated (`aws sts get-caller-identity`)
- Terraform 1.11 or newer (`terraform version`)
- Python 3 and Git
- Session Manager plugin for the AWS CLI (only for shell access)

> **Cost warning:** NAT gateways and EC2 instances bill by the hour. A NAT gateway is roughly $33 a month at us-east-1 rates. Destroy `dev` when you finish.

---

## Architecture

```mermaid
flowchart TB
    admin([Administrator]) -->|Session Manager| ssm[AWS Systems Manager]
    internet((Internet))

    subgraph vpc["VPC 10.0.0.0/16, us-west-2"]
        igw[Internet Gateway]
        subgraph az1["Availability Zone 1"]
            pub1["Public subnet 10.0.0.0/24<br/>NAT Gateway"]
            priv1["Private subnet 10.0.10.0/24<br/>EC2: no public IP"]
        end
        subgraph az2["Availability Zone 2"]
            pub2["Public subnet 10.0.1.0/24"]
            priv2["Private subnet 10.0.11.0/24"]
        end
        s3ep[S3 gateway endpoint]
    end

    priv1 -->|HTTPS only| pub1
    pub1 --> igw --> internet
    pub1 -.->|agent connects outbound| ssm
    priv1 -.-> s3ep
    priv2 -.-> s3ep
    vpc -->|Flow Logs| logs[(Logs bucket)]
    backups[(Backups bucket)]
```

**Data flow:** an administrator uses Session Manager, and the instance's SSM agent connects **outbound**, so no inbound port is needed. Outbound HTTPS leaves through the NAT gateway, S3 traffic uses the gateway endpoint, and VPC Flow Logs are written to the logs bucket.

| Resource | Detail |
| --- | --- |
| VPC | `10.0.0.0/16` in dev; two public and two private subnets |
| NAT gateway | One in dev; prod is configured for one per Availability Zone |
| EC2 instance | Amazon Linux 2023, private subnet, IMDSv2 required, encrypted root volume |
| Instance role | Systems Manager access, no stored keys |
| Logs bucket | Receives VPC Flow Logs, with lifecycle expiry |
| Backups bucket | Versioned, old versions expire automatically |
| State bucket | Versioned, native S3 locking, `prevent_destroy` |
| Budget | Monthly cost alert by email |

### Security controls

| Risk | Control | Verified by |
| --- | --- | --- |
| Internet exposure | No public IP, no inbound rules | Compliance script |
| Credential theft from metadata | IMDSv2 required | Compliance script |
| Data at rest | Encrypted volume, SSE-S3 | Compliance script |
| Public data leak | Block Public Access, ACLs disabled | Compliance script |
| Data in transit | Non-TLS requests denied | Compliance script |
| Missing network evidence | VPC Flow Logs | Compliance script |
| Committed secrets | TruffleHog | Pre-commit and CI |

---

## Steps

### 1. Clone and set up Python

```bash
git clone https://github.com/DavidM115/aws-terraform-platform.git
cd aws-terraform-platform
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
export AWS_DEFAULT_REGION=us-west-2
```

### 2. Bootstrap remote state (once)

The state bucket does not exist yet, so start with local state and then migrate it.

```bash
cd bootstrap
echo 'budget_email = "you@example.com"' > terraform.tfvars
mv backend.tf backend.tf.off
terraform init
terraform apply
terraform output -raw backend_hcl > backend.hcl
mv backend.tf.off backend.tf
terraform init -migrate-state -backend-config=backend.hcl
cd ..
```

`terraform.tfvars` and `backend.hcl` are ignored by Git.

### 3. Deploy the dev environment

```bash
cd envs/dev
terraform init -backend-config=../../bootstrap/backend.hcl
terraform plan -var-file=dev.tfvars
terraform apply -var-file=dev.tfvars
cd ../..
```

<!-- Screenshot 1: add the file, then remove these comment markers
![Terraform apply completed](screenshots/01_terraform_apply.png)
-->

### 4. Verify the live environment

```bash
python scripts/compliance_check.py --env dev
echo $?   # 0 = all checks passed
```

The script fails closed: missing resources or API errors count as failures. If S3 checks pass but EC2 and VPC checks fail, check your region.

<!-- Screenshot 2: add the file, then remove these comment markers
![Compliance report with all checks passing](screenshots/02_compliance_pass.png)
-->

### 5. Prove the check can fail

Temporarily allow SSH from anywhere on the instance's security group, then rerun the script. It should report a failure.

```bash
aws ec2 authorize-security-group-ingress --group-id <sg-id> --protocol tcp --port 22 --cidr 0.0.0.0/0
python scripts/compliance_check.py --env dev; echo $?
aws ec2 revoke-security-group-ingress --group-id <sg-id> --protocol tcp --port 22 --cidr 0.0.0.0/0
```

<!-- Screenshot 3: add the file, then remove these comment markers
![Compliance report catching an open inbound rule](screenshots/03_compliance_fail.png)
-->

### 6. Prove it is repeatable

```bash
cd envs/dev
terraform destroy -var-file=dev.tfvars
terraform apply -var-file=dev.tfvars
cd ../..
python scripts/compliance_check.py --env dev
```

On `dev`, this passed again with no manual steps.

### 7. Test and scan

```mermaid
flowchart LR
    code[Terraform and Python] --> hooks["pre-commit<br/>fmt, ruff, TruffleHog"]
    hooks --> gh["GitHub Actions<br/>secret scan"]
    code --> ck[Checkov]
    code --> tests["pytest with moto<br/>no AWS account needed"]
    deploy[Deployed dev] --> comp[compliance_check.py]
```

```bash
pytest    # mocked AWS, no account needed
for dir in bootstrap modules envs; do
  checkov -d "$dir" --framework terraform --compact --quiet
done
```

Scan each folder separately. A single multi-folder run repeated the `bootstrap/` results and did not report on the others. Exceptions are recorded in [docs/security-findings.md](docs/security-findings.md), and design tradeoffs in [docs/decisions.md](docs/decisions.md).

---

## Key Skills Demonstrated

- Infrastructure as Code with reusable Terraform modules and per-environment configuration
- Remote state in S3 with versioning and native locking
- Private-by-default networking with Session Manager instead of SSH
- S3 hardening: encryption, Block Public Access, TLS-only policies, lifecycle rules
- Compliance automation in Python (boto3) that fails closed
- Testing with pytest and moto
- Static analysis and secret scanning with Checkov, TruffleHog and pre-commit
- Troubleshooting, such as tracing failed checks to a region mismatch

---

## Known Limitations and Next Steps

1. Triage the 16 Checkov findings in `modules/`.
2. Add remote state backends for `staging` and `prod`.
3. Finish the OIDC plan and apply workflows.
4. Pin GitHub Actions to commit SHAs.
5. Restrict outbound traffic with VPC endpoints for production use.

---

## Cleanup

```bash
terraform -chdir=envs/dev destroy -var-file=dev.tfvars
```

The state bucket stays in place on purpose.

## License

MIT
