from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, TypeVar

import boto3
from botocore.exceptions import ClientError, NoCredentialsError

if TYPE_CHECKING:
    from mypy_boto3_ec2 import EC2Client
    from mypy_boto3_ec2.type_defs import InstanceTypeDef
    from mypy_boto3_s3 import S3Client

PROJECT = "aws-tf-platform"  # constant

REQUIRED_SETTINGS = (
    "BlockPublicAcls",
    "IgnorePublicAcls",
    "BlockPublicPolicy",
    "RestrictPublicBuckets",
)


def parse_arguments(argv=None):
    parser = argparse.ArgumentParser(description="AWS environment security validation")

    parser.add_argument(
        "--env",
        required=True,
        choices=["dev", "prod", "staging"],
        help="Environment to validate (dev, prod, or staging)",
    )

    return parser.parse_args(argv)


def get_instances_by_environment(ec2: EC2Client, env: str) -> list[InstanceTypeDef]:
    """The paginator fetches instances with the specified environment tag.

    Args:
        ec2 (EC2Client): The EC2 client.
        env (str): The name of the environment associated with the EC2 client.

    Returns:
        list[InstanceTypeDef]: A list of instances matching the environment tag.
    """

    instances: list[InstanceTypeDef] = []

    paginator = ec2.get_paginator("describe_instances")

    for page in paginator.paginate(
        Filters=[
            {"Name": "tag:Environment", "Values": [env]},
            {
                "Name": "instance-state-name",
                "Values": ["running", "pending", "stopping", "stopped"],
            },
        ]
    ):
        for reservation in page.get("Reservations", []):
            instances.extend(reservation.get("Instances", []))

    return instances


def get_buckets_by_environment(s3: S3Client, env: str) -> list[str]:
    """Fetches S3 buckets with the specified environment tag.

    Args:
        s3 (S3Client): The S3 Bucket resource.
        env (str): The name of the environment associated with the S3 buckets.

    Returns:
        list[str]: A list of buckets by environment tag.
    """

    response = s3.list_buckets()

    prefix = f"{PROJECT}-{env}-"

    buckets = [
        name
        for bucket in response.get("Buckets", [])
        if (name := bucket.get("Name")) is not None and name.startswith(prefix)
    ]
    return sorted(buckets)


def get_bucket_purpose(bucket_name: str, env: str) -> str:
    """Fetches S3 buckets that have a specific purpose.

    Args:
        s3 (S3Client): The S3 Bucket resource.
        env (str): The name of the environment associated with the S3 buckets.

    Returns:
        str: A string of the S3 bucket's purpose.
    """
    remainder: str = ""

    # STEP 1: Remove the prefix f"{PROJECT}-{env}-" from the front with str.removeprefix.
    remainder = bucket_name.removeprefix(f"{PROJECT}-{env}-")

    # STEP 2: What's left is 'logs-123456789012'. rsplit removes the trailing '-<account id>':
    purpose = remainder.rsplit("-", 1)[0]

    # STEP 3: Return it.
    return purpose


T = TypeVar("T")  # Type variable lets the helper return whatever type the call returns


def get_or_none(call: Callable[..., T], missing_code: str, **kwargs: Any) -> T | None:
    """Run an S3 get_* call. Return None if the setting was never configured; re-raise any other error."""

    try:
        return call(**kwargs)
    except ClientError as error:
        code = error.response.get("Error", {}).get("Code")
        if code == missing_code:
            return None
        raise


def check_no_public_ip(ec2: EC2Client, env: str) -> list[str]:
    """Checks EC2 instances for public IPs. An empty list means a pass.

    Args:
        ec2 (EC2Client): The EC2 client.
        env (str): The value of the Environment tag.

    Returns:
        list[str]: A list of failure messages for instances with public IPs.
    """
    failures = []

    instances = get_instances_by_environment(ec2, env)

    if not instances:
        return [f"No running or stopped instances found for the '{env}' environment."]

    for instance in instances:
        instance_id = instance.get("InstanceId")
        public_ip = instance.get("PublicIpAddress")

        if public_ip:
            failures.append(
                f"Instance {instance_id} has a public IP address: {public_ip}"
            )

    return failures


def check_imdsv2_required(ec2: EC2Client, env: str) -> list[str]:
    """Checks EC2 instances for the IMDSv2 requirement. An empty list means a pass.

    Args:
        ec2 (EC2Client): The EC2 client.
        env (str): The name of the environment associated with the EC2 instance.

    Returns:
        list[str]: A list of failure message strings.
    """
    failures: list[str] = []

    instances = get_instances_by_environment(ec2, env)

    if not instances:
        return [f"No running or stopped instances found for the '{env}' environment."]

    for instance in instances:
        instance_id = instance.get("InstanceId")
        imdsv2_status = instance.get("MetadataOptions", {}).get("HttpTokens")

        if imdsv2_status != "required":
            failures.append(
                f"Instance {instance_id} does not meet the IMDSv2 requirement."
            )

    return failures


def check_root_volume_encryption(ec2: EC2Client, env: str) -> list[str]:
    """Checks if the EC2 instances' root volumes are encrypted. An empty list means a pass.

    Args:
        ec2 (EC2Client): The EC2 client.
        env (str): The name of the environment associated with the EC2 instance.

    Returns:
        list[str]: A list of failure message strings.
    """
    failures: list[str] = []

    instances = get_instances_by_environment(ec2, env)

    if not instances:
        return [f"No running or stopped instances found for the '{env}' environment."]

    for instance in instances:
        instance_id = instance.get("InstanceId")
        root_device = instance.get("RootDeviceName")
        root_volume_id = None

        for mapping in instance.get("BlockDeviceMappings", []):
            if mapping.get("DeviceName") == root_device and "Ebs" in mapping:
                root_volume_id = mapping.get("Ebs", {}).get("VolumeId")
                break

        if root_volume_id is None:
            failures.append(f"Instance {instance_id} has no root EBS volume.")
            continue

        volumes = ec2.describe_volumes(VolumeIds=[root_volume_id])["Volumes"]
        vol = volumes[0]
        encryption_status = vol.get("Encrypted")

        if not encryption_status:
            failures.append(
                f"Root Volume {root_volume_id} for instance {instance_id} is not encrypted."
            )

    return failures


def check_inbound_rules(ec2: EC2Client, env: str) -> list[str]:
    """Checks EC2 instances for no open inbound rules. An empty list means a pass.

    Args:
         ec2 (EC2Client): The EC2 client.
         env (str): The name of the environment associated with the EC2 instance.

    Returns:
         list[str]: A list of failure message strings.
    """
    failures: list[str] = []

    instances = get_instances_by_environment(ec2, env)

    if not instances:
        return [f"No running or stopped instances found for the '{env}' environment."]

    # STEP 1: Map each security group ID -> the instance IDs that use it.
    # Removes duplicate groups, and it lets one message name every instance sharing a bad group.
    group_users: dict[str, list[str]] = {}
    for instance in instances:
        instance_id = instance.get("InstanceId")
        groups = instance.get("SecurityGroups", [])

        if not groups:
            # fail closed: an instance with no groups listed can't be verified
            failures.append(
                f"Couldn't determine the security groups for instance '{instance_id}'"
            )
            continue

        for group in groups:
            group_id = group.get("GroupId")

            if not group_id:
                failures.append(
                    f"Missing security group ID for instance '{instance_id}'."
                )
                continue

            if not instance_id:
                failures.append("EC2 instance is missing an 'InstanceId'.")
                continue

            group_users.setdefault(group_id, []).append(instance_id)

    # STEP 2: ONE API call for all groups.
    inbound_by_group: dict[str, list] = {}
    if group_users:
        response = ec2.describe_security_groups(
            Filters=[{"Name": "group-id", "Values": list(group_users.keys())}]
        )

        inbound_by_group = {
            group_id: group.get("IpPermissions", [])
            for group in response.get("SecurityGroups", [])
            if (group_id := group.get("GroupId")) is not None
        }

    # STEP 3: Judge each group.
    for group_id, users in group_users.items():
        if group_id not in inbound_by_group:
            failures.append(
                f"AWS didn't return the security group {group_id}"
            )  # fail closed: AWS didn't return the group
        elif inbound_by_group[
            group_id
        ]:  # a non-empty list means there are inbound rules
            failures.append(
                f"Security group '{group_id}' has inbound rules "
                f"and is attached to instances: {', '.join(users)}"
            )

    return failures


def check_public_access_block(s3: S3Client, env: str) -> list[str]:
    """Checks if public access is blocked on the S3 buckets. An empty list means a pass.

    Args:
        s3 (S3Client): The S3 client.
        env (str): The name of the environment associated with the S3 bucket.

    Returns:
        list[str]: A list of failure message strings.
    """
    failures = []

    buckets = get_buckets_by_environment(s3, env)

    if not buckets:
        return [f"No S3 buckets found for the '{env}' environment."]

    for bucket in buckets:
        response = get_or_none(
            s3.get_public_access_block,
            "NoSuchPublicAccessBlockConfiguration",
            Bucket=bucket,
        )

        if response is None:
            failures.append(f"Bucket '{bucket}' has no public access block.")
            continue

        settings = response.get("PublicAccessBlockConfiguration", {})
        turned_off = [
            name for name in REQUIRED_SETTINGS if settings.get(name) is not True
        ]
        if turned_off:
            failures.append(
                f"Bucket '{bucket}' has public access block settings turned off: "
                f"{', '.join(turned_off)}."
            )

    return failures


def check_bucket_encryption(s3: S3Client, env: str) -> list[str]:
    """Checks if S3 buckets are encrypted with AES256. An empty list means a pass.

    Args:
         s3 (S3Client): The S3 client.
         env (str): The name of the environment associated with the S3 bucket.

    Returns:
         list[str]: A list of failure message strings.
    """
    failures = []

    buckets = get_buckets_by_environment(s3, env)

    if not buckets:
        return [f"No S3 buckets found for the '{env}' environment."]

    for bucket in buckets:
        response = get_or_none(
            s3.get_bucket_encryption,
            "ServerSideEncryptionConfigurationNotFoundError",
            Bucket=bucket,
        )

        if response is None:
            failures.append(f"Bucket '{bucket}' has no default encryption.")
            continue

        rules = response.get("ServerSideEncryptionConfiguration", {}).get("Rules", [])
        algorithms = {
            rule.get("ApplyServerSideEncryptionByDefault", {}).get("SSEAlgorithm")
            for rule in rules
        }
        if "AES256" not in algorithms:
            found = (
                ", ".join(sorted(str(algorithm) for algorithm in algorithms)) or "none"
            )
            failures.append(
                f"Bucket '{bucket}' does not use AES256 default encryption: "
                f"Found: {found}."
            )

    return failures


def check_owner_enforcement(s3: S3Client, env: str) -> list[str]:
    """Checks if ACLs are disabled (BucketOwnerEnforced) on the S3 Buckets. An empty list means a pass.

    Args:
         s3 (S3Client): The S3 client.
         env (str): The name of the environment associated with the S3 bucket.

     Returns:
         list[str]: A list of failure message strings.
    """
    failures: list[str] = []

    buckets = get_buckets_by_environment(s3, env)

    if not buckets:
        return [f"No S3 buckets found for the '{env}' environment."]

    for bucket in buckets:
        response = get_or_none(
            s3.get_bucket_ownership_controls,
            "OwnershipControlsNotFoundError",
            Bucket=bucket,
        )

        if response is None:
            failures.append(f"Bucket '{bucket}' ownership controls not found.")
            continue

        rules = response.get("OwnershipControls", {}).get("Rules", [])
        ownership = {rule.get("ObjectOwnership") for rule in rules}
        if "BucketOwnerEnforced" not in ownership:
            found = ", ".join(sorted(str(owner) for owner in ownership)) or "none"
            failures.append(
                f"Bucket '{bucket}' does not enforce bucket-owner ownership: "
                f"Found: {found}."
            )

    return failures


def is_tls_deny(statement: dict[str, Any]) -> bool:
    """True if this policy statement denies requests where aws:SecureTransport is false. Pure function."""

    if statement.get("Effect") != "Deny":
        return False

    tls_value = (
        statement.get("Condition", {}).get("Bool", {}).get("aws:SecureTransport")
    )

    values = tls_value if isinstance(tls_value, list) else [tls_value]

    denies_non_tls = any(
        isinstance(item, str) and item.lower() == "false" for item in values
    )

    return denies_non_tls


def check_tls_only(s3: S3Client, env: str) -> list[str]:
    """Checks if the S3 buckets are TLS-only. An empty list means a pass.

    Args:
        s3 (S3Client): The S3 client
        env (str): The name of the environment associated with the S3 bucket.

    Returns:
        list[str]: A list of failure message strings.
    """
    failures: list[str] = []

    buckets = get_buckets_by_environment(s3, env)

    if not buckets:
        return [f"No S3 buckets found for the '{env}' environment."]

    for bucket in buckets:
        response = get_or_none(
            s3.get_bucket_policy, "NoSuchBucketPolicy", Bucket=bucket
        )

        if response is None:
            failures.append(f"Bucket '{bucket}' has no bucket policy.")
            continue

        policy = json.loads(response["Policy"])  # the policy arrives as a JSON STRING
        statements = policy.get("Statement", [])
        if isinstance(statements, dict):  # if it is a single dict, wrap it in a list.
            statements = [statements]

        has_tls_deny = any(is_tls_deny(statement) for statement in statements)
        if not has_tls_deny:
            failures.append(
                f"Bucket '{bucket}' has no policy statement denying non-TLS requests."
            )

    return failures


EXPECTED_VERSIONING: dict[str, str | None] = {
    "backups": "Enabled",
    "logs": None,  # never versioned: get_bucket_versioning has NO "Status" key
}


def check_versioning(s3: S3Client, env: str) -> list[str]:
    """Checks the versioning status of the S3 Buckets. A never-versioned bucket returns an empty dict. An empty list means a pass.

    Args:
        s3 (S3Client): The S3 client.
        env (str): The name of the environment associated with the S3 bucket.

    Returns:
        list[str]: A list of failure message strings.
    """
    failures: list[str] = []

    buckets = get_buckets_by_environment(s3, env)

    if not buckets:
        return [f"No S3 buckets found for the '{env}' environment."]

    for bucket in buckets:
        purpose = get_bucket_purpose(bucket, env)

        if purpose not in EXPECTED_VERSIONING:
            failures.append(f"Bucket '{bucket}' has an unknown purpose.")
            continue

        status = s3.get_bucket_versioning(Bucket=bucket).get("Status")
        if status != EXPECTED_VERSIONING[purpose]:
            failures.append(
                f"Non-versioned Bucket: '{bucket}', Purpose: {purpose}, Expected: 'Enabled' or None (logs), Actual: {status}"
            )

    return failures


def check_private_routes_avoid_igw(ec2: EC2Client, env: str) -> list[str]:
    """Checks if private route tables avoid the IGW. An empty list means a pass.

    Args:
        ec2 (EC2Client): The EC2 client.
        env (str): The name of the environment associated with the EC2 instance.

    Returns:
        list[str]: A list of failure message strings.
    """
    failures = []

    tables = []
    paginator = ec2.get_paginator("describe_route_tables")

    for page in paginator.paginate(
        Filters=[
            {"Name": "tag:Environment", "Values": [env]},
            {"Name": "tag:Name", "Values": ["*privatert*"]},
        ]
    ):
        tables.extend(page.get("RouteTables", []))

    if not tables:
        return [f"No private route tables found for the '{env}' evironment."]

    for table in tables:
        table_id = table.get("RouteTableId", "unknown")
        name = ""
        for tag in table.get("Tags", []):
            if tag.get("Key") == "Name":
                name = tag.get("Value", "")
                break

        for route in table.get("Routes", []):
            gateway = route.get("GatewayId", "")
            if gateway.startswith("igw-"):
                destination = (
                    route.get("DestinationCidrBlock")
                    or route.get("DestinationIpv6CidrBlock")
                    or "unknown"
                )
                failures.append(
                    f"Private route table '{table_id}' (name '{name}') routes "
                    f"'{destination}' to internet gateway '{gateway}'."
                )

    return failures


def check_flowlog_status(ec2: EC2Client, env: str) -> list[str]:
    """Checks the flow log for an active status. Every VPC in the environment must
        have an ACTIVE flow log. An empty list means a pass.

    Args:
        ec2 (EC2Client): The EC2 client.
        env (str): The name of the environment associated with the EC2 instance.

    Returns:
        list[str]: A list of failure message strings.
    """
    failures: list[str] = []

    vpcs = ec2.describe_vpcs(
        Filters=[{"Name": "tag:Environment", "Values": [env]}]
    ).get("Vpcs", [])
    if not vpcs:
        return [f"No VPCs found for environment '{env}'."]

    vpc_ids: list[str] = []
    for vpc in vpcs:
        vpc_id = vpc.get("VpcId")
        if not vpc_id:
            failures.append(f"A VPC in environment '{env}' is missing its VpcId.")
            continue
        vpc_ids.append(vpc_id)

    if not vpc_ids:
        return failures

    flow_logs = ec2.describe_flow_logs(
        Filters=[{"Name": "resource-id", "Values": vpc_ids}]
    ).get("FlowLogs", [])

    statuses_by_vpc: dict[str, list[str]] = {}
    for flow_log in flow_logs:
        resource_id = flow_log.get("ResourceId")
        status = flow_log.get("FlowLogStatus") or "MISSING"
        if resource_id:
            statuses_by_vpc.setdefault(resource_id, []).append(status)

    for vpc_id in vpc_ids:
        statuses = statuses_by_vpc.get(vpc_id, [])
        if not statuses:
            failures.append(f"VPC '{vpc_id}' has no flow logs.")
        elif "ACTIVE" not in statuses:
            failures.append(
                f"VPC '{vpc_id}' has no ACTIVE flow log; statuses found: "
                f"{', '.join(statuses)}."
            )

    return failures


# (name shown in the report, which client it needs, the function)
CHECKS: list[tuple[str, str, Callable[[Any, str], list[str]]]] = [
    ("instance_has_no_public_ip", "ec2", check_no_public_ip),
    ("imdsv2_required", "ec2", check_imdsv2_required),
    ("encryted_root_volumes", "ec2", check_root_volume_encryption),
    ("no_inbound_rules", "ec2", check_inbound_rules),
    ("public_access_blocked", "s3", check_public_access_block),
    ("bucket_encryption_enabled", "s3", check_bucket_encryption),
    ("bucket_owner_enforced", "s3", check_owner_enforcement),
    ("tls_only_bucket", "s3", check_tls_only),
    ("bucket_versioning_status", "s3", check_versioning),
    ("no_private_rt_access_to_IGW", "ec2", check_private_routes_avoid_igw),
    ("active_flowlog_for_vpc", "ec2", check_flowlog_status),
]


def run_checks(clients, env, checks) -> bool:
    """Runs every check an prints one PASS/FAIL line per check.

    Args:
        clients : The EC2 or S3 clients.
        env (str): The name of the environment associated with the EC2 or S3 client resources.

    Returns:
        bool: Returns True if all checks passed.
    """
    all_passed = True

    for name, client_kind, check in checks:
        try:
            failures = check(clients[client_kind], env)

            if failures:
                print(f"FAIL  {name}")
                for failure in failures:
                    print(f"    {failure}")
                all_passed = False
            else:
                print(f"PASS  {name}")

        except Exception as error:  # noqa: BLE001 - fail closed: any error is a failed check
            print(f"FAIL  {name}")
            print(f"    {type(error).__name__}: {error}")
            all_passed = False

    return all_passed


def main(argv=None):
    args = parse_arguments(argv)

    # Build a session
    session = boto3.session.Session()

    # Get and check the region from the current active session
    if not session.region_name:
        print("No region configured, exiting with 1.", file=sys.stderr)
        return 1

    try:
        # Check current identity using the same session
        identity = session.client("sts").get_caller_identity()
    except (NoCredentialsError, ClientError):
        print("Credentials missing or expired: run aws sso login", file=sys.stderr)
        return 1

    # Create EC2 and S3 clients
    clients = {"ec2": session.client("ec2"), "s3": session.client("s3")}

    current_region = session.region_name
    current_profile = session.profile_name

    print("---- AWS Compliance Check Report ----")
    print(f"/tAccount ID:  {identity['Account']}")
    print(f"/tCurrent profile:   {current_profile}")
    print(f"/tCurrent Region:  {current_region}/n")

    # Run compliance checks
    ok = run_checks(clients, args.env, CHECKS)  # pass CHECKS explicitly, at call time

    if not ok:
        print("\nOne or more checks failed.")
        return 1

    print("\nAll checks passed!")
    return 0


# Standard guard to control code execution depending on how the Python file is launched
if __name__ == "__main__":
    sys.exit(main())
