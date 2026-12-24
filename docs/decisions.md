# Design decisions and tradeoffs

A running log of the choices behind this platform: what the options were, what I chose, what it costs me, and what I would do in production.

## Entry template

- **Status:** Implemented / In progress / Planned
- **Options:** what I considered
- **Chose:** the decision
- **Why:** the reasoning
- **Tradeoff:** what I gave up or what could go wrong
- **In production:** what I would do with a real budget or requirements
- **Say it like this:** a one-breath interview answer

---

## 1. Egress: HTTPS to any destination instead of VPC endpoints

- **Status:** Implemented
- **Options:** (a) allow TCP 443 to `0.0.0.0/0` through the NAT gateway; (b) interface VPC endpoints for `ssm`, `ssmmessages`, and `ec2messages`, with egress limited to the VPC CIDR.
- **Chose:** (a).
- **Why:** The SSM agent has to reach AWS's public service endpoints. AWS doesn't publish a prefix list for them, so the destination can't be narrowed any other way. Interface endpoints bill hourly per endpoint per AZ, which costs about as much as the NAT gateway for little benefit in a lab.
- **Tradeoff:** Least privilege on the *port*, but not on the destination. A compromised instance could send HTTPS anywhere. Inbound is fully closed, so nothing can start a connection to the instance.
- **In production:** Interface endpoints so traffic never leaves the AWS network, plus egress rules scoped to the VPC CIDR, and VPC Flow Logs to watch for unexpected destinations.
- **Say it like this:** "I locked inbound completely and restricted egress to port 443, but left the destination open so the SSM agent can reach AWS through the NAT. In production I'd use interface endpoints and keep egress inside the VPC."

## 2. Access via SSM Session Manager instead of a bastion or SSH

- **Status:** Implemented
- **Options:** (a) bastion host with SSH; (b) SSH rule from a trusted IP; (c) SSM Session Manager with zero inbound rules.
- **Chose:** (c).
- **Why:** No inbound ports, no SSH keys to manage, no bastion to patch, and sessions can be logged.
- **Tradeoff:** Depends on the instance's IAM role, the SSM agent, and an outbound path to AWS. When any of those break, you can't get in. I hit this when the egress rule was too narrow.
- **In production:** The same, with session logging to S3 or CloudWatch and permission sets that restrict who can start sessions.
- **Say it like this:** "The instance has no inbound rules at all, so there's nothing to attack from the network. I get shell access through Session Manager, which is auditable and needs no keys."

## 2b. Instance placement: first AZ's private subnet

- **Status:** Implemented
- **Options:** (a) pick any private subnet; (b) match the instance's AZ to the single NAT gateway's AZ.
- **Chose:** (b), by taking the first key of the sorted private subnet map.
- **Why:** With `single_nat_gateway = true`, the NAT sits in the first AZ. An instance in the same AZ avoids cross-AZ data charges.
- **Tradeoff:** The match comes from two separate mechanisms (list slicing for the NAT, key ordering for the subnet), and nothing enforces it. Changing one side could break the alignment silently.
- **In production:** Pass the AZ explicitly, or one NAT per AZ with an instance in each.

## 3. NAT gateway: single or one per AZ, controlled by a variable

- **Status:** Implemented
- **Options:** (a) always one per AZ; (b) always one; (c) a `single_nat_gateway` toggle.
- **Chose:** (c), with a `lookup()` fallback so every private route table finds a NAT gateway that exists.
- **Why:** One NAT is cheaper for dev and a single point of failure. One per AZ costs more and survives an AZ outage. The same module serves both.
- **Tradeoff:** More logic in the module (a computed key set, the fallback lookup) in exchange for flexibility. The variable has no default, so every environment has to choose.
- **In production:** One per AZ for production workloads, and the toggle stays for non-production.
- **Say it like this:** "A NAT gateway runs about $33 a month at us-east-1 rates, so dev uses one shared gateway and production uses one per AZ. A single boolean switches between them without changing the code."

## 4. S3 gateway endpoint on the private route tables

- **Status:** Implemented
- **Options:** (a) let S3 traffic go through the NAT; (b) a free gateway endpoint.
- **Chose:** (b), attached to the private route tables only.
- **Why:** NAT gateways charge per GB processed. The endpoint gives private subnets a free path to S3. Public subnets don't use NAT, so they gain nothing.
- **Tradeoff:** None significant. Gateway endpoints are free. Endpoint policies could restrict which buckets are reachable, and I haven't set one.

## 5. Remote state with S3 native locking instead of DynamoDB

- **Status:** Implemented
- **Options:** (a) S3 backend with a DynamoDB lock table; (b) S3 with `use_lockfile`.
- **Chose:** (b).
- **Why:** DynamoDB-based locking is deprecated, and native locking removes a moving part.
- **Tradeoff:** Requires Terraform 1.11 or newer. Older tutorials and exam material still show the DynamoDB pattern.
- **In production:** The same, with the state bucket in a separate account and cross-account access.

## 6. One directory per environment instead of Terraform workspaces

- **Status:** In progress (dev implemented; staging and prod reuse the same modules)
- **Options:** (a) workspaces; (b) a directory per environment with shared modules.
- **Chose:** (b).
- **Why:** State and configuration are explicit and easy to diff, and environments can diverge safely, such as one NAT versus two.
- **Tradeoff:** Some duplication between the `envs/*` roots.
- **In production:** The same, usually with separate AWS accounts per environment.

## 7. Provider version: floor in modules, ceiling in the root

- **Status:** Implemented
- **Chose:** Modules say `>= 6.0`, and the root pins `~> 6.0`. The lock file is committed, and I added Linux hashes for CI.
- **Why:** A module should state only what it has been tested against. The root decides what actually runs, and the lock file pins the exact version.
- **Tradeoff:** A new major provider version needs a deliberate upgrade.

## 8. Instance type allow-list

- **Status:** Implemented (pattern still being tightened)
- **Chose:** A validation block that allows only x86_64 families, since the AMI path is x86_64.
- **Why:** It catches an architecture mismatch at plan time, not as an apply error, and doubles as cost control.
- **Tradeoff:** The allow-list needs maintaining.
- **In production:** Derive the architecture from the instance type, so the AMI and type can't disagree.

## 9. Budget tracks usage before credits

- **Status:** Implemented
- **Chose:** `include_credit = false` on the AWS Budget.
- **Why:** With credits included, the budget can read near zero while credits are being spent, so the alert would stay quiet.
- **Tradeoff:** The alert fires on gross spend, which can look scarier than the bill actually is.

## 10. Public repository

- **Status:** Implemented
- **Why:** Required reviewers on environments, which the production approval gate relies on, are only available for public repositories on the free plans.
- **Tradeoff:** Everything is visible, so no state files, keys, or personal values go in the repo. `.gitignore` and secret scanning enforce that.

## 11. Checkov: quiet mode off
- **Status:** Implemented
- **Chose:** Removed `quiet: true` as Checkov auto-loads .checkov.yaml from the working directory.
- **Why** So checkov_report.py can list skips with their reasons.  

---

## Open decisions (not made yet)

- **AMI updates:** The "latest AMI" SSM parameter changes regularly, and a change makes Terraform want to replace the instance. Options: ignore AMI changes and roll images deliberately, or let it replace. The golden AMI pipeline later addresses this.
- **Apply role permissions (Phase 3):** Broad for the lab. Plan: tighten with a policy generated from CloudTrail activity.
- **Webhook secret (Phase 5):** Set the value through Terraform (it lands in encrypted state) or set it once by hand after creating a placeholder.
- **Single account versus an account per environment:** Single account for now.
