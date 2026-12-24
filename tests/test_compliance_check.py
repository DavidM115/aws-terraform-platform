import json

import boto3
import compliance_check as cc
import pytest
from moto import mock_aws

REGION = "us-west-2"
ACCOUNT = "123456789012"  # moto's default fake account ID


# ---------------------------------------------------------------------------
# 1. Fixtures: ONE mock_aws() context, shared by the ec2 and s3 clients.
#    (Two separate mock_aws() fixtures could end up with separate fake accounts.)
# ---------------------------------------------------------------------------
@pytest.fixture
def aws(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)

    # Safely clear any local profiles that might override credentials
    monkeypatch.delenv("AWS_PROFILE", raising=False)

    with mock_aws():
        yield


@pytest.fixture
def ec2(aws):
    return boto3.client("ec2", region_name=REGION)


@pytest.fixture
def s3(aws):
    return boto3.client("s3", region_name=REGION)


# ---------------------------------------------------------------------------
# 2. Helpers (the "arrange" step)
# ---------------------------------------------------------------------------
def get_network(ec2):
    """Return (vpc_id, subnet_id). Creates them on first use, then reuses them."""
    vpcs = ec2.describe_vpcs(Filters=[{"Name": "tag:Purpose", "Values": ["test"]}])[
        "Vpcs"
    ]
    if vpcs:
        vpc_id = vpcs[0]["VpcId"]
        subnet_id = ec2.describe_subnets(
            Filters=[{"Name": "vpc-id", "Values": [vpc_id]}]
        )["Subnets"][0]["SubnetId"]
        return vpc_id, subnet_id
    vpc_id = ec2.create_vpc(
        CidrBlock="10.0.0.0/16",
        TagSpecifications=[
            {"ResourceType": "vpc", "Tags": [{"Key": "Purpose", "Value": "test"}]}
        ],
    )["Vpc"]["VpcId"]
    subnet_id = ec2.create_subnet(VpcId=vpc_id, CidrBlock="10.0.1.0/24")["Subnet"][
        "SubnetId"
    ]
    return vpc_id, subnet_id


def launch_instance(
    ec2, env, public_ip=False, http_tokens="optional", encrypted=False, sg_id=None
):
    """Create one fake instance tagged Environment=<env> and return its ID.

    Defaults are the BAD case for IMDS and encryption, because that is what moto gives by default.
    """
    _, subnet_id = get_network(ec2)
    image = ec2.describe_images()["Images"][0]

    kwargs = {
        "ImageId": image["ImageId"],
        "MinCount": 1,
        "MaxCount": 1,
        "TagSpecifications": [
            {"ResourceType": "instance", "Tags": [{"Key": "Environment", "Value": env}]}
        ],
        "MetadataOptions": {"HttpTokens": http_tokens},
        "BlockDeviceMappings": [
            {
                "DeviceName": image.get("RootDeviceName", "/dev/xvda"),
                "Ebs": {"VolumeSize": 8, "Encrypted": encrypted},
            }
        ],
    }

    # SubnetId and NetworkInterfaces can't be combined, so choose one path.
    if public_ip:
        nic = {
            "DeviceIndex": 0,
            "SubnetId": subnet_id,
            "AssociatePublicIpAddress": True,
        }
        if sg_id:
            nic["Groups"] = [sg_id]
        kwargs["NetworkInterfaces"] = [nic]
    else:
        kwargs["SubnetId"] = subnet_id
        if sg_id:
            kwargs["SecurityGroupIds"] = [sg_id]

    return ec2.run_instances(**kwargs)["Instances"][0]["InstanceId"]


def make_bucket(
    s3,
    env,
    purpose,
    *,
    public_access_block=False,
    encryption=False,
    owner_enforced=False,
    tls_policy=False,
    versioning=False,
):
    """Create a bucket named with the Terraform naming convention from the project, with only the settings you ask for."""
    name = f"aws-tf-platform-{env}-{purpose}-{ACCOUNT}"
    # us-west-2 REQUIRES a LocationConstraint, or create_bucket fails.
    s3.create_bucket(
        Bucket=name, CreateBucketConfiguration={"LocationConstraint": REGION}
    )
    if public_access_block:
        s3.put_public_access_block(
            Bucket=name,
            PublicAccessBlockConfiguration={
                "BlockPublicAcls": True,
                "IgnorePublicAcls": True,
                "BlockPublicPolicy": True,
                "RestrictPublicBuckets": True,
            },
        )
    if encryption:
        s3.put_bucket_encryption(
            Bucket=name,
            ServerSideEncryptionConfiguration={
                "Rules": [
                    {"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}
                ]
            },
        )
    if owner_enforced:
        s3.put_bucket_ownership_controls(
            Bucket=name,
            OwnershipControls={"Rules": [{"ObjectOwnership": "BucketOwnerEnforced"}]},
        )
    if tls_policy:
        policy = {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Sid": "EnforceTLS",
                    "Effect": "Deny",
                    "Principal": "*",
                    "Action": "s3:*",
                    "Resource": [f"arn:aws:s3:::{name}", f"arn:aws:s3:::{name}/*"],
                    "Condition": {"Bool": {"aws:SecureTransport": "false"}},
                }
            ],
        }
        s3.put_bucket_policy(Bucket=name, Policy=json.dumps(policy))
    if versioning:
        s3.put_bucket_versioning(
            Bucket=name, VersioningConfiguration={"Status": "Enabled"}
        )
    return name


# ---------------------------------------------------------------------------
# 3. Tests
# ---------------------------------------------------------------------------


# --- check_no_public_ip ---
def test_flags_instance_with_public_ip(ec2):
    # ARRANGE:
    instance_id = launch_instance(ec2, "dev", public_ip=True)

    # ACT:
    failures = cc.check_no_public_ip(ec2, "dev")

    # ASSERT:
    assert len(failures) == 1
    assert instance_id in failures[0]


def test_passes_instance_without_public_ip(ec2):
    launch_instance(ec2, "dev", public_ip=False)

    assert cc.check_no_public_ip(ec2, "dev") == []


def test_ignores_instances_from_other_environments(ec2):
    # ARRANGE:
    instance_id = launch_instance(ec2, "prod", public_ip=True)

    # ACT: Check only the "dev" environment
    failures = cc.check_no_public_ip(ec2, "dev")

    # ASSERT:
    assert len(failures) == 1
    assert "dev" in failures[0]
    assert instance_id not in failures[0]


# --- IMDSv2 ---
def test_flags_imdsv2_not_required(ec2):
    # ARRANGE: The default
    instance_id = launch_instance(ec2, "dev", http_tokens="optional")

    # ACT:
    failures = cc.check_imdsv2_required(ec2, "dev")

    # ASSERT:
    assert len(failures) == 1
    assert instance_id in failures[0]


def test_passes_imdsv2_required(ec2):

    launch_instance(ec2, "dev", http_tokens="required")

    assert cc.check_imdsv2_required(ec2, "dev") == []


# --- Root volume encryption ---
def test_flags_unencrypted_root_volume(ec2):
    # ARRANGE:
    instance_id = launch_instance(ec2, "dev", encrypted=False)

    # ACT:
    failures = cc.check_root_volume_encryption(ec2, "dev")

    # ASSERT:
    assert len(failures) == 1
    assert instance_id in failures[0]


def test_passes_encrypted_root_volume(ec2):
    # ARRANGE:
    launch_instance(ec2, "dev", encrypted=True)

    # ASSERT:
    assert cc.check_root_volume_encryption(ec2, "dev") == []


# --- No inbound rules on the instance's security group ---
def test_flags_security_group_with_inbound_rule(ec2):
    vpc_id, _subnet_id = get_network(ec2)

    sg = ec2.create_security_group(
        GroupName="test1-security-group",
        Description="Allow inbound access through port 22.",
        VpcId=vpc_id,
    )

    ec2.authorize_security_group_ingress(
        GroupId=sg["GroupId"],
        IpPermissions=[
            {
                "IpProtocol": "tcp",
                "FromPort": 22,
                "ToPort": 22,
                "IpRanges": [{"CidrIp": "0.0.0.0/0"}],
            }
        ],
    )

    instance_id = launch_instance(ec2, "dev", public_ip=False, sg_id=sg["GroupId"])

    # ACT:
    failures = cc.check_inbound_rules(ec2, "dev")

    assert len(failures) == 1
    assert instance_id in failures[0]


def test_passes_security_group_without_inbound_rules(ec2):
    vpc_id, _subnet_id = get_network(ec2)

    sg = ec2.create_security_group(
        GroupName="empty-security-group",
        Description="No inbound rules and a default all-outbound rule (0.0.0.0/0 and ::/0)",
        VpcId=vpc_id,
    )

    launch_instance(ec2, "dev", public_ip=False, sg_id=sg["GroupId"])

    assert cc.check_inbound_rules(ec2, "dev") == []


@pytest.mark.parametrize(
    "source",
    [
        {"IpRanges": [{"CidrIp": "0.0.0.0/0"}]},
        {"Ipv6Ranges": [{"CidrIpv6": "::/0"}]},
    ],
    ids=["ipv4", "ipv6"],
)
# --- No inbound rules through ranges on the instance's security group ---
def test_flags_open_inbound_rule(ec2, source):
    vpc_id, _subnet_id = get_network(ec2)

    sg = ec2.create_security_group(
        GroupName="test2-security-group",
        Description="Allow inbound access through port 22.",
        VpcId=vpc_id,
    )

    ec2.authorize_security_group_ingress(
        GroupId=sg["GroupId"],
        IpPermissions=[
            {
                "IpProtocol": "tcp",
                "FromPort": 22,
                "ToPort": 22,
                **source,
            }
        ],
    )

    instance_id = launch_instance(ec2, "dev", public_ip=False, sg_id=sg["GroupId"])

    # ACT:
    failures = cc.check_inbound_rules(ec2, "dev")

    # ASSERT:
    assert len(failures) == 1
    assert instance_id in failures[0]


# --- S3: public access block ---
def test_flags_bucket_without_public_access_block(s3):
    # ARRANGE:
    bucket = make_bucket(s3, "dev", "logs")

    # ACT:
    failures = cc.check_public_access_block(s3, "dev")

    # ASSERT:
    assert len(failures) == 1
    assert bucket in failures[0]


@pytest.mark.parametrize("off_setting", cc.REQUIRED_SETTINGS)
def test_flags_partially_disabled_public_access_block(s3, off_setting):
    # ARRANGE: no flags, so nothing is configured yet
    bucket = make_bucket(s3, "dev", "logs")

    # Build the config: start with all four settings True, then flip ONE to False.
    config = {name: True for name in cc.REQUIRED_SETTINGS}
    config[off_setting] = False

    s3.put_public_access_block(Bucket=bucket, PublicAccessBlockConfiguration=config)

    # ACT:
    failures = cc.check_public_access_block(s3, "dev")

    # ASSERT:
    assert len(failures) == 1
    assert bucket and off_setting in failures[0]


def test_passes_bucket_with_full_public_access_block(s3):
    # ARRANGE:
    make_bucket(s3, "dev", "logs", public_access_block=True)

    # ASSERT:
    assert cc.check_public_access_block(s3, "dev") == []


# --- S3: encryption ---
def test_flags_bucket_without_encryption(s3):
    # ARRANGE:
    bucket = make_bucket(s3, "dev", "logs", encryption=False)

    failures = cc.check_bucket_encryption(s3, "dev")

    # ASSERT:
    assert len(failures) == 1
    assert bucket in failures[0]


def test_passes_bucket_with_aes256_encryption(s3):
    # ARRANGE:
    make_bucket(s3, "dev", "logs", encryption=True)

    # ASSERT:
    assert cc.check_bucket_encryption(s3, "dev") == []


def test_flags_bucket_with_kms_encryption(s3):
    bucket = make_bucket(s3, "dev", "logs")

    s3.put_bucket_encryption(
        Bucket=bucket,
        ServerSideEncryptionConfiguration={
            "Rules": [
                {"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "aws:kms"}}
            ]
        },
    )

    failures = cc.check_bucket_encryption(s3, "dev")

    assert len(failures) == 1
    assert bucket in failures[0]
    assert "aws:kms" in failures[0]


# --- S3: ownership controls ---
@pytest.mark.parametrize(
    "ownership",
    [None, "BucketOwnerPreferred"],
    ids=["not-configured", "bucket-owner-preferred"],
)  # Two bad cases, no setting at all and a different value such as BucketOwnerPreferred.
def test_flags_bucket_without_owner_enforced(s3, ownership):

    # ARRANGE:
    bucket = make_bucket(s3, "dev", "logs", owner_enforced=False)

    if ownership is not None:
        s3.put_bucket_ownership_controls(
            Bucket=bucket, OwnershipControls={"Rules": [{"ObjectOwnership": ownership}]}
        )

    # ACT:
    failures = cc.check_owner_enforcement(s3, "dev")

    # ASSERT:
    assert len(failures) == 1
    assert bucket in failures[0]


def test_passes_bucket_with_owner_enforced(s3):
    make_bucket(s3, "dev", "logs", owner_enforced=True)

    assert cc.check_owner_enforcement(s3, "dev") == []


# --- S3: TLS-only policy ---
def test_flags_bucket_without_any_policy(s3):
    # ARRANGE:
    bucket = make_bucket(s3, "dev", "logs")

    # ACT:
    failures = cc.check_tls_only(s3, "dev")

    # ASSERT:
    assert len(failures) == 1
    assert bucket in failures[0]


def test_flags_policy_missing_tls_deny(s3):
    # ARRANGE
    bucket = make_bucket(s3, "dev", "logs")

    unrelated_policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "AllowFlowLogDelivery",
                "Effect": "Allow",
                "Principal": {"Service": "delivery.logs.amazonaws.com"},
                "Action": "s3:PutObject",
                "Resource": f"arn:aws:s3:::{bucket}/*",
            }
        ],
    }

    s3.put_bucket_policy(Bucket=bucket, Policy=json.dumps(unrelated_policy))

    # ACT:
    failures = cc.check_tls_only(s3, "dev")

    # ASSERT:
    assert len(failures) == 1
    assert bucket in failures[0]


def test_passes_bucket_with_tls_deny_policy(s3):
    make_bucket(s3, "dev", "logs", tls_policy=True)

    assert cc.check_tls_only(s3, "dev") == []


# --- S3: versioning depends on the bucket's purpose ---
# Backups must be Enabled. Logs must NOT be versioned (a missing "Status" key means never versioned).
def test_backups_bucket_must_have_versioning_enabled(s3):
    # ARRANGE:
    backup_bucket = make_bucket(s3, "dev", "backups", versioning=False)

    # ACT:
    failures = cc.check_versioning(s3, "dev")

    # ASSERT:
    assert len(failures) == 1
    assert backup_bucket in failures[0]


def test_logs_bucket_must_not_have_versioning_enabled(s3):
    # ARRANGE:
    logs_bucket = make_bucket(s3, "dev", "logs", versioning=True)

    # ACT:
    failures = cc.check_versioning(s3, "dev")

    # ASSERT:
    assert len(failures) == 1
    assert logs_bucket in failures[0]


def test_passes_correct_versioning_for_each_purpose(s3):
    make_bucket(s3, "dev", "backups", versioning=True)

    make_bucket(s3, "dev", "logs", versioning=False)

    assert cc.check_versioning(s3, "dev") == []


# --- Private route tables must not route to an internet gateway ---
def test_flags_private_route_table_with_igw_route(ec2):
    # ARRANGE:
    vpc_id, _subnet_id = get_network(ec2)

    # Create an internet gateway and attach it to the VPC
    igw = ec2.create_internet_gateway()
    igw_id = igw.get("InternetGateway", {}).get("InternetGatewayId")
    assert igw_id is not None

    ec2.attach_internet_gateway(InternetGatewayId=igw_id, VpcId=vpc_id)

    # Create a private route table with the required tags
    response = ec2.create_route_table(
        VpcId=vpc_id,
        TagSpecifications=[
            {
                "ResourceType": "route-table",
                "Tags": [
                    {
                        "Key": "Name",
                        "Value": "aws-tf-platform-dev-privatert-us-west-2a",
                    },
                    {"Key": "Environment", "Value": "dev"},
                ],
            }
        ],
    )

    route_table_id = response.get("RouteTable", {}).get("RouteTableId")
    assert route_table_id is not None

    # Add a default route pointing to the internet gateway
    ec2.create_route(
        RouteTableId=route_table_id, DestinationCidrBlock="0.0.0.0/0", GatewayId=igw_id
    )

    # ACT:
    failures = cc.check_private_routes_avoid_igw(ec2, "dev")

    # ASSERT:
    assert len(failures) == 1
    assert route_table_id in failures[0]
    assert "0.0.0.0/0" in failures[0]


def test_passes_private_route_table_with_nat_route(ec2):
    # ARRANGE:
    vpc_id, subnet_id = get_network(ec2)

    # Allocate an Elastic IP for the NAT gateway
    allocation = ec2.allocate_address(Domain="vpc")
    allocation_id = allocation.get("AllocationId")
    assert allocation_id is not None

    # Create the NAT gateway
    nat = ec2.create_nat_gateway(SubnetId=subnet_id, AllocationId=allocation_id)

    nat_id = nat.get("NatGateway", {}).get("NatGatewayId")
    assert nat_id is not None

    # Create a private route table with the required tags
    response = ec2.create_route_table(
        VpcId=vpc_id,
        TagSpecifications=[
            {
                "ResourceType": "route-table",
                "Tags": [
                    {
                        "Key": "Name",
                        "Value": "aws-tf-platform-dev-privatert-us-west-2a",
                    },
                    {"Key": "Environment", "Value": "dev"},
                ],
            }
        ],
    )

    route_table_id = response.get("RouteTable", {}).get("RouteTableId")
    assert route_table_id is not None

    # Add a default route pointing to the NAT gateway
    ec2.create_route(
        RouteTableId=route_table_id,
        DestinationCidrBlock="0.0.0.0/0",
        NatGatewayId=nat_id,
    )

    # ASSERT:
    assert cc.check_private_routes_avoid_igw(ec2, "dev") == []


# --- Flow log ---
def test_flags_vpc_without_flow_log(ec2):
    # ARRANGE:
    vpc_id, _subnet_id = get_network(ec2)

    ec2.create_tags(Resources=[vpc_id], Tags=[{"Key": "Environment", "Value": "dev"}])

    # ACT:
    failures = cc.check_flowlog_status(ec2, "dev")

    # ASSERT:
    assert len(failures) == 1
    assert vpc_id in failures[0]


def test_passes_vpc_with_active_flow_log(ec2, s3):
    # ARRANGE:
    vpc_id, _ = get_network(ec2)

    ec2.create_tags(Resources=[vpc_id], Tags=[{"Key": "Environment", "Value": "dev"}])

    logs_bucket = make_bucket(s3, "dev", "logs")

    ec2.create_flow_logs(
        ResourceIds=[vpc_id],
        ResourceType="VPC",
        TrafficType="ALL",
        LogDestinationType="s3",
        LogDestination=f"arn:aws:s3:::{logs_bucket}",
    )

    # ASSERT:
    assert cc.check_flowlog_status(ec2, "dev") == []


# --- main() and exit codes ---
def fail_check(client, env):
    return ["Intentional test failure."]


def pass_check(client, env):
    return []


def crash_check(client, env):
    raise RuntimeError("AccessDenied simulated")

    # Test #1: A failing check


def test_run_checks_reports_failure(capsys):

    # ACT:
    result = cc.run_checks({"ec2": None}, "dev", [("test_failure", "ec2", fail_check)])

    # ASSERT:
    output = capsys.readouterr().out

    assert result is False
    assert "FAIL  test_failure" in output
    assert "Intentional test failure." in output

    # Test #2: A passing check


def test_run_checks_reports_pass(capsys):
    checks = [("test_pass", "ec2", pass_check)]

    result = cc.run_checks({"ec2": None}, "dev", checks)

    output = capsys.readouterr().out

    assert result is True
    assert "PASS  test_pass" in output

    # Test #3: A failure doesn't stop later checks


def test_run_checks_continues_after_a_failure(capsys):
    checks = [("a", "ec2", fail_check), ("b", "ec2", pass_check)]

    # ACT:
    result = cc.run_checks({"ec2": None}, "dev", checks)

    # ASSERT:
    output = capsys.readouterr().out

    assert result is False
    assert "FAIL  a" in output
    assert "PASS  b" in output

    # Test #4: Guards against a bug that only reports the last check's status.


def test_run_checks_remembers_earlier_failure(capsys):
    # ARRANGE:
    checks = [("a", "ec2", fail_check), ("b", "ec2", pass_check)]

    # ACT:
    result = cc.run_checks({"ec2": None}, "dev", checks)

    # ASSERT:
    output = capsys.readouterr().out

    assert result is False
    assert output.index("FAIL  a") < output.index("PASS  b")

    # Test #5: A crashing check


def test_run_checks_continues_after_a_crash(capsys):
    # ARRANGE:
    checks = [("boom", "ec2", crash_check), ("ok", "ec2", pass_check)]

    # ACT:
    result = cc.run_checks({"ec2": None}, "dev", checks)

    # ASSERT:
    output = capsys.readouterr().out

    assert result is False
    assert "FAIL  boom" in output
    assert "RuntimeError" in output
    assert "AccessDenied simulated" in output
    assert "PASS  ok" in output

    # Test #6: An empty fake AWS account


def test_main_exits_1_against_an_empty_account(ec2, s3, monkeypatch, capsys):
    # STEP 1: Make sure the session has a region
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-west-2")

    # STEP 2: Run main with the real CHECKS list
    code = cc.main(["--env", "dev"])

    # STEP 3: Assert
    output = capsys.readouterr().out

    assert code == 1
    assert "FAIL" in output

    # Test #7: Exit 0 when everything passes


def test_main_exits_0_when_all_checks_pass(ec2, s3, monkeypatch):
    # STEP 1: Configure region
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-west-2")

    # STEP 2: Replace CHECKS with one passing check
    monkeypatch.setattr(cc, "CHECKS", [("ok", "ec2", pass_check)])

    # STEP 3: Run main
    code = cc.main(["--env", "dev"])

    # STEP 4: Assert
    assert code == 0

    # Test #8: An invalid environment


def test_invalid_env_exits_with_argparse_code_2():
    # ACT:
    with pytest.raises(SystemExit) as exc:
        cc.main(["--env", "qa"])

    # ASSERT:
    assert exc.value.code == 2

    # Test #9: No region configured


def test_main_returns_1_when_no_region(monkeypatch, capsys, tmp_path):
    # STEP 1: Remove region environment variables
    monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
    monkeypatch.delenv("AWS_REGION", raising=False)

    # STEP 2: Isolate from your real AWS configuration
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "missing-config"))
    monkeypatch.setenv(
        "AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "missing-credentials")
    )

    # STEP 3: Run main
    code = cc.main(["--env", "dev"])

    # STEP 4: Assert
    error = capsys.readouterr().err
    assert code == 1
    assert "region" in error.lower()


# @pytest.mark.parametrize() lets one test body run over every check.
@pytest.mark.parametrize(
    "check_name, client_fixture",
    [
        ("check_no_public_ip", "ec2"),
        ("check_imdsv2_required", "ec2"),
        ("check_root_volume_encryption", "ec2"),
        ("check_inbound_rules", "ec2"),
        ("check_public_access_block", "s3"),
        ("check_bucket_encryption", "s3"),
        ("check_owner_enforcement", "s3"),
        ("check_tls_only", "s3"),
        ("check_versioning", "s3"),
        ("check_private_routes_avoid_igw", "ec2"),
        ("check_flowlog_status", "ec2"),
    ],
)

# Guards the most dangerous bug, an empty account.
def test_every_check_fails_when_nothing_exists(check_name, client_fixture, request):
    """An empty account must NEVER pass silently. Each check returns at least one failure."""

    check = getattr(cc, check_name, None)
    if check is None:
        pytest.skip(f"{check_name} not written yet")

    # ARRANGE
    client = request.getfixturevalue(client_fixture)

    # ACT:  Call each check against the empty fake account
    failures = check(client, "dev")

    # ASSERT:  len(failures) >= 1 for every check
    assert len(failures) >= 1
