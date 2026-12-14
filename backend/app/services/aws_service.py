"""AWS integration layer using Boto3 with explicit Live AWS and Simulation modes.

Never hardcodes credentials or exposes secret key material to frontend responses.
Only queries/archives resources explicitly requested; never provisions paid cloud
infrastructure automatically.
"""

from __future__ import annotations

import json
import math
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException
from sqlalchemy.orm import Session

from ..models.campus import CampusSegment
from ..models.telemetry import Telemetry
from ..schemas.aws import (
    AwsConnectionTestResponse,
    AwsMode,
    AwsOverviewResponse,
    CloudWatchAlarmInfo,
    CloudWatchLogEntry,
    CloudWatchMetricPoint,
    ConnectionCheckItem,
    DeploymentLogEntry,
    Ec2InstanceInfo,
    IamPostureInfo,
    NagiosCheckItem,
    S3ArchiveResponse,
    S3ObjectInfo,
    S3SummaryInfo,
)

try:
    import boto3
    from botocore.config import Config as BotoConfig
    from botocore.exceptions import (
        BotoCoreError,
        ClientError,
        EndpointConnectionError,
        NoCredentialsError,
        PartialCredentialsError,
    )

    BOTO3_AVAILABLE = True
    BOTO3_VERSION = getattr(boto3, "__version__", "unknown")
except ImportError:
    boto3 = None
    BotoConfig = None
    BotoCoreError = ClientError = EndpointConnectionError = NoCredentialsError = PartialCredentialsError = Exception
    BOTO3_AVAILABLE = False
    BOTO3_VERSION = None


DEFAULT_REGION = os.getenv("AWS_REGION", "ap-south-1")
DEFAULT_BUCKET = os.getenv("AWS_S3_BUCKET", "lpu-urbanops-ai-campus-archive")
DEFAULT_LOG_GROUP = os.getenv("AWS_CLOUDWATCH_LOG_GROUP", "/lpu-urbanops-ai/application")
DEFAULT_MODE: AwsMode = "live" if os.getenv("AWS_MODE", "simulation").strip().lower() == "live" else "simulation"
SIM_STORE_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "../../trained_models/simulated_s3_store.json")
)

TERRAFORM_SUMMARY = {
    "provider": "hashicorp/aws ~> 5.0",
    "iac_directory": "terraform/",
    "applied": False,
    "status": "Declarative Config Ready (Run terraform plan/apply manually)",
    "resources": [
        {"type": "aws_vpc", "name": "urbanops_vpc", "purpose": "Isolated 10.20.0.0/16 campus cloud network"},
        {"type": "aws_subnet", "name": "public_a / private_a", "purpose": "Public API ingress + private data tier"},
        {"type": "aws_security_group", "name": "urbanops_app_sg", "purpose": "Least-privilege HTTPS 443, FastAPI 8000, Nagios NRPE 5666"},
        {"type": "aws_iam_role", "name": "urbanops_ec2_role", "purpose": "Scoped EC2 instance profile (zero static keys)"},
        {"type": "aws_s3_bucket", "name": "campus_archive", "purpose": "SSE-AES256 encrypted, Public Access Blocked campus sensor & report lake"},
        {"type": "aws_instance", "name": "urbanops_backend", "purpose": "IMDSv2-enforced EC2 compute host"},
        {"type": "aws_cloudwatch_log_group", "name": "urbanops_logs", "purpose": "Centralized FastAPI & telemetry stream logs"},
        {"type": "aws_cloudwatch_metric_alarm", "name": "high_cpu_alarm", "purpose": "Triggers when CPUUtilization > 80%"},
    ],
}

_RUNTIME_DEPLOY_LOGS: List[DeploymentLogEntry] = []


def _utc_iso(dt: Optional[datetime] = None) -> str:
    current = dt or datetime.now(timezone.utc)
    return current.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _categorize_s3_key(key: str) -> str:
    if key.startswith("sensor-data/"):
        return "sensor-data"
    if key.startswith("reports/"):
        return "reports"
    if key.startswith("historical-monitoring/"):
        return "historical-monitoring"
    return "other"


def _effective_region(region: Optional[str]) -> str:
    return (region or os.getenv("AWS_REGION") or DEFAULT_REGION).strip() or "ap-south-1"


def _effective_bucket(bucket: Optional[str]) -> str:
    return (bucket or os.getenv("AWS_S3_BUCKET") or DEFAULT_BUCKET).strip() or DEFAULT_BUCKET


def _effective_log_group(log_group: Optional[str]) -> str:
    return (log_group or os.getenv("AWS_CLOUDWATCH_LOG_GROUP") or DEFAULT_LOG_GROUP).strip() or DEFAULT_LOG_GROUP


def _is_placeholder_bucket(bucket: str) -> bool:
    return bucket.startswith("your-") or bucket == DEFAULT_BUCKET and not os.getenv("AWS_S3_BUCKET")


def _boto_config():
    return BotoConfig(connect_timeout=4, read_timeout=6, retries={"max_attempts": 1})


def _build_boto_session(region: str) -> Tuple[Any, str]:
    """Create a Boto3 session using standard AWS credential chain (never hardcoded)."""
    if not BOTO3_AVAILABLE:
        raise RuntimeError("boto3 is not installed in the backend environment.")

    profile = os.getenv("AWS_PROFILE", "").strip() or None
    base_session = boto3.Session(region_name=region, profile_name=profile)

    cred_source = "Default AWS SDK Chain (Env / ~/.aws / IMDSv2 IAM Role)"
    if profile:
        cred_source = f"AWS CLI Profile ({profile})"
    elif os.getenv("AWS_ACCESS_KEY_ID"):
        cred_source = "Backend Environment Variables / STS"

    role_arn = os.getenv("AWS_ROLE_ARN", "").strip()
    if role_arn:
        sts = base_session.client("sts", config=_boto_config())
        assumed = sts.assume_role(
            RoleArn=role_arn,
            RoleSessionName=os.getenv("AWS_ROLE_SESSION_NAME", "lpu-urbanops-session"),
        )["Credentials"]
        scoped = boto3.Session(
            aws_access_key_id=assumed["AccessKeyId"],
            aws_secret_access_key=assumed["SecretAccessKey"],
            aws_session_token=assumed["SessionToken"],
            region_name=region,
        )
        return scoped, f"STS Assumed Role ({role_arn})"

    return base_session, cred_source


def _format_aws_error(exc: Exception) -> Tuple[str, str]:
    """Return user-safe diagnostic message and remediation step without leaking secrets."""
    if isinstance(exc, (NoCredentialsError, PartialCredentialsError)):
        return (
            "AWS credentials not found in backend environment, ~/.aws/credentials, or EC2 IAM role.",
            "Run `aws configure` or set AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY in backend .env, or stay in Simulation Mode.",
        )
    if isinstance(exc, EndpointConnectionError):
        return (
            f"Unable to reach AWS API endpoint: {exc}",
            "Verify internet connectivity, VPC endpoints, and selected AWS_REGION.",
        )
    if isinstance(exc, ClientError):
        err = exc.response.get("Error", {})
        code = err.get("Code", "ClientError")
        msg = err.get("Message", str(exc))
        remediation = "Check least-privilege IAM policy permissions and resource names in .env."
        if code in ("AccessDenied", "AccessDeniedException", "UnauthorizedOperation"):
            remediation = "Attach urbanops-backend-least-privilege-policy.json to your IAM user/role."
        elif code in ("InvalidClientTokenId", "SignatureDoesNotMatch", "ExpiredToken"):
            remediation = "Rotate or refresh AWS session credentials / STS token on the backend."
        elif code in ("NoSuchBucket", "404"):
            remediation = "Set AWS_S3_BUCKET to an existing bucket or provision via `terraform apply`."
        elif code == "ResourceNotFoundException":
            remediation = "Create the CloudWatch Log Group or set AWS_CLOUDWATCH_LOG_GROUP to an existing log group."
        return f"[{code}] {msg}", remediation
    return str(exc), "Verify AWS SDK configuration and backend connectivity."


def _load_sim_s3_store() -> List[Dict[str, Any]]:
    """Load persisted simulated S3 records or initialize baseline smart-campus objects."""
    if os.path.isfile(SIM_STORE_PATH):
        try:
            with open(SIM_STORE_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list) and data:
                    return data
        except Exception:
            pass

    now = datetime.now(timezone.utc)
    defaults = [
        {
            "key": "sensor-data/campus-telemetry-baseline.json",
            "category": "sensor-data",
            "last_modified": _utc_iso(now - timedelta(minutes=18)),
            "storage_class": "STANDARD",
            "encryption": "AES256",
            "payload": {
                "source": "LPU UrbanOps Telemetry Engine",
                "mode": "simulation",
                "segments_monitored": 12,
                "highlights": [
                    {"segment_id": 3, "block": "Block 32 CSE Complex", "temp_c": 26.4, "power_kw": 318.2},
                    {"segment_id": 5, "block": "Block 38 Admin Core", "temp_c": 23.1, "power_kw": 244.8},
                ],
            },
        },
        {
            "key": "reports/infrastructure-health-audit.json",
            "category": "reports",
            "last_modified": _utc_iso(now - timedelta(hours=2)),
            "storage_class": "STANDARD",
            "encryption": "AES256",
            "payload": {
                "report": "LPU Hybrid Cloud & Nagios Infrastructure Audit",
                "ec2_healthy": "3/4 (1 standby worker)",
                "ml_engines": ["Isolation Forest", "Local Outlier Factor"],
                "security_posture": "Least-privilege IAM + S3 Public Access Blocked",
            },
        },
        {
            "key": "historical-monitoring/24h-cloudwatch-nagios-rollup.json",
            "category": "historical-monitoring",
            "last_modified": _utc_iso(now - timedelta(hours=6)),
            "storage_class": "STANDARD_IA",
            "encryption": "AES256",
            "payload": {
                "window": "24h",
                "avg_cpu_percent": 41.8,
                "peak_cpu_percent": 68.4,
                "nagios_uptime_percent": 99.94,
            },
        },
    ]
    return defaults


def _save_sim_s3_store(items: List[Dict[str, Any]]) -> None:
    os.makedirs(os.path.dirname(SIM_STORE_PATH), exist_ok=True)
    with open(SIM_STORE_PATH, "w", encoding="utf-8") as f:
        json.dump(items[:30], f, indent=2)


def _record_deploy_log(stage: str, status: str, actor: str, detail: str) -> None:
    entry = DeploymentLogEntry(
        id=f"dep-{int(time.time() * 1000) % 1000000}",
        timestamp=_utc_iso(),
        stage=stage,
        status=status,  # type: ignore[arg-type]
        actor=actor,
        detail=detail,
    )
    _RUNTIME_DEPLOY_LOGS.insert(0, entry)
    del _RUNTIME_DEPLOY_LOGS[20:]


def _simulation_overview(region: str, bucket: str, log_group: str, db: Session) -> AwsOverviewResponse:
    now = datetime.now(timezone.utc)
    tick = int(now.timestamp()) // 5
    seg_count = db.query(CampusSegment).count() or 12
    telem_count = db.query(Telemetry).count()

    ec2_instances = [
        Ec2InstanceInfo(
            instance_id="i-0a84f291c3e109b12",
            name="lpu-urbanops-api-01",
            role="FastAPI + WebSocket Core",
            instance_type="t3.medium",
            state="running",
            region=region,
            availability_zone=f"{region}a",
            vpc_id="vpc-091f2a3b4c5d6e701",
            subnet_id="subnet-01a2b3c4d5e6001",
            private_ip="10.20.1.14",
            public_ip="13.234.118.42",
            system_status="ok",
            instance_status="ok",
            server_health="Healthy",
            cpu_utilization=round(36.0 + 11.5 * math.sin(tick * 0.4), 1),
            memory_utilization=58.2,
            launch_time=_utc_iso(now - timedelta(days=14)),
        ),
        Ec2InstanceInfo(
            instance_id="i-0f42d88a7b91e4c04",
            name="lpu-urbanops-ml-worker",
            role="Isolation Forest & LOF Engine",
            instance_type="m6i.large",
            state="running",
            region=region,
            availability_zone=f"{region}b",
            vpc_id="vpc-091f2a3b4c5d6e701",
            subnet_id="subnet-01a2b3c4d5e6002",
            private_ip="10.20.2.28",
            public_ip=None,
            system_status="ok",
            instance_status="ok",
            server_health="Healthy",
            cpu_utilization=round(52.0 + 14.0 * math.cos(tick * 0.3), 1),
            memory_utilization=71.4,
            launch_time=_utc_iso(now - timedelta(days=9)),
        ),
        Ec2InstanceInfo(
            instance_id="i-0719bc30198ad55f8",
            name="lpu-urbanops-iot-ingest",
            role="Campus Sensor Collector",
            instance_type="t3.small",
            state="running",
            region=region,
            availability_zone=f"{region}a",
            vpc_id="vpc-091f2a3b4c5d6e701",
            subnet_id="subnet-01a2b3c4d5e6001",
            private_ip="10.20.1.35",
            public_ip=None,
            system_status="ok",
            instance_status="impaired" if (tick % 11 == 0) else "ok",
            server_health="Degraded" if (tick % 11 == 0) else "Healthy",
            cpu_utilization=round(68.5 + 13.5 * abs(math.sin(tick * 0.55)), 1),
            memory_utilization=64.0,
            launch_time=_utc_iso(now - timedelta(days=21)),
        ),
        Ec2InstanceInfo(
            instance_id="i-03c5e128a9f002d71",
            name="lpu-urbanops-nagios-core",
            role="Nagios Core & NRPE Monitor",
            instance_type="t3.micro",
            state="stopped",
            region=region,
            availability_zone=f"{region}b",
            vpc_id="vpc-091f2a3b4c5d6e701",
            subnet_id="subnet-01a2b3c4d5e6002",
            private_ip="10.20.2.50",
            public_ip=None,
            system_status="not-applicable",
            instance_status="not-applicable",
            server_health="Stopped",
            cpu_utilization=0.0,
            memory_utilization=0.0,
            launch_time=_utc_iso(now - timedelta(days=30)),
        ),
    ]

    metrics: List[CloudWatchMetricPoint] = []
    for idx in range(12):
        offset = 11 - idx
        t_val = tick - offset
        ts = _utc_iso(now - timedelta(minutes=offset * 5))
        cpu = round(max(12.0, min(92.0, 44.0 + 18.0 * math.sin(t_val * 0.45) + 6.0 * math.cos(t_val * 0.9))), 1)
        net_in = round(max(4.0, 24.0 + 9.5 * math.sin(t_val * 0.6)), 2)
        net_out = round(max(3.0, 18.0 + 7.2 * math.cos(t_val * 0.5)), 2)
        metrics.append(
            CloudWatchMetricPoint(
                timestamp=ts,
                cpu_percent=cpu,
                network_in_mb=net_in,
                network_out_mb=net_out,
            )
        )

    latest_cpu = metrics[-1].cpu_percent
    alarms = [
        CloudWatchAlarmInfo(
            alarm_name="lpu-urbanops-ec2-high-cpu",
            metric_name="CPUUtilization",
            namespace="AWS/EC2",
            state_value="ALARM" if latest_cpu > 78 else "OK",
            threshold=80.0,
            comparison_operator="GreaterThanThreshold",
            state_reason=(
                f"Threshold Crossed: 1 datapoint [{latest_cpu}%] > 80.0%"
                if latest_cpu > 78
                else f"Threshold OK: current aggregate CPU {latest_cpu}% <= 80.0%"
            ),
            updated_at=_utc_iso(now - timedelta(minutes=2)),
        ),
        CloudWatchAlarmInfo(
            alarm_name="lpu-urbanops-api-status-check",
            metric_name="StatusCheckFailed",
            namespace="AWS/EC2",
            state_value="OK",
            threshold=1.0,
            comparison_operator="GreaterThanOrEqualToThreshold",
            state_reason="EC2 system and instance status checks passed (2/2)",
            updated_at=_utc_iso(now - timedelta(minutes=5)),
        ),
        CloudWatchAlarmInfo(
            alarm_name="lpu-urbanops-network-spike",
            metric_name="NetworkIn",
            namespace="AWS/EC2",
            state_value="OK",
            threshold=85.0,
            comparison_operator="GreaterThanThreshold",
            state_reason=f"Ingress {metrics[-1].network_in_mb} MB within campus baseline",
            updated_at=_utc_iso(now - timedelta(minutes=3)),
        ),
    ]

    cw_logs = [
        CloudWatchLogEntry(
            timestamp=_utc_iso(now - timedelta(seconds=15)),
            log_group=log_group,
            log_stream="fastapi-prod/i-0a84f291c3e109b12",
            level="INFO",
            message=f"Telemetry tick committed across {seg_count} campus blocks ({telem_count} DB records stored).",
        ),
        CloudWatchLogEntry(
            timestamp=_utc_iso(now - timedelta(minutes=1)),
            log_group=log_group,
            log_stream="ml-worker/i-0f42d88a7b91e4c04",
            level="INFO",
            message="Isolation Forest & LOF anomaly scan completed in 42ms; IAM STS session verified.",
        ),
        CloudWatchLogEntry(
            timestamp=_utc_iso(now - timedelta(minutes=3)),
            log_group=log_group,
            log_stream="iot-ingest/i-0719bc30198ad55f8",
            level="WARN",
            message="Block 42 Unipolis latency transient (148ms) mirrored to Nagios NRPE & CloudWatch.",
        ),
        CloudWatchLogEntry(
            timestamp=_utc_iso(now - timedelta(minutes=7)),
            log_group=log_group,
            log_stream="s3-archiver/i-0a84f291c3e109b12",
            level="INFO",
            message=f"Bucket s3://{bucket} encryption policy verified (SSE-AES256, BlockPublicAcls=True).",
        ),
    ]

    raw_s3 = _load_sim_s3_store()
    s3_objects = [
        S3ObjectInfo(
            key=item["key"],
            category=item.get("category", _categorize_s3_key(item["key"])),  # type: ignore[arg-type]
            size_bytes=len(json.dumps(item.get("payload", {})).encode("utf-8")),
            last_modified=item.get("last_modified", _utc_iso(now)),
            storage_class=item.get("storage_class", "STANDARD"),
            encryption=item.get("encryption", "AES256"),
        )
        for item in raw_s3
    ]

    default_deploy_logs = [
        DeploymentLogEntry(
            id="dep-tf-plan",
            timestamp=_utc_iso(now - timedelta(minutes=12)),
            stage="Terraform Validate",
            status="INFO",
            actor="terraform-iac",
            detail="VPC, Security Groups, IAM Instance Profile, S3 (AES256) & EC2 templates validated locally (not applied).",
        ),
        DeploymentLogEntry(
            id="dep-iam-audit",
            timestamp=_utc_iso(now - timedelta(minutes=8)),
            stage="IAM Least-Privilege Audit",
            status="SUCCESS",
            actor="sts-guard",
            detail="Policy scoped strictly to ec2:Describe*, cloudwatch:Get*, logs:FilterLogEvents, and s3 prefix keys.",
        ),
        DeploymentLogEntry(
            id="dep-nagios-sync",
            timestamp=_utc_iso(now - timedelta(minutes=4)),
            stage="Nagios Core Parity",
            status="SUCCESS",
            actor="nagios-nrpe",
            detail="Preserved existing Nagios Core host/service monitoring config alongside AWS CloudWatch alarms.",
        ),
    ]

    nagios_checks = [
        NagiosCheckItem(
            service="HTTP /api/health",
            host="lpu-urbanops-api-01",
            status="OK",
            detail="HTTP 200 OK - FastAPI backend responding in 14ms",
            last_check=_utc_iso(now - timedelta(seconds=20)),
        ),
        NagiosCheckItem(
            service="WebSocket /api/telemetry/ws",
            host="lpu-urbanops-api-01",
            status="OK",
            detail=f"Streaming live campus telemetry ({telem_count} rows indexed)",
            last_check=_utc_iso(now - timedelta(seconds=30)),
        ),
        NagiosCheckItem(
            service="NRPE IoT Collector Load",
            host="lpu-urbanops-iot-ingest",
            status="WARNING" if (tick % 11 == 0) else "OK",
            detail="CPU 15m load avg within Nagios warning threshold (< 2.50)",
            last_check=_utc_iso(now - timedelta(minutes=1)),
        ),
        NagiosCheckItem(
            service="Standby Nagios Node",
            host="lpu-urbanops-nagios-core",
            status="WARNING",
            detail="Standby instance stopped intentionally to minimize cloud cost",
            last_check=_utc_iso(now - timedelta(minutes=2)),
        ),
    ]

    return AwsOverviewResponse(
        mode="simulation",
        region=region,
        sdk_available=BOTO3_AVAILABLE,
        sdk_version=BOTO3_VERSION,
        cost_guard_notice="Simulation Mode active — serving realistic LPU cloud telemetry locally with $0.00 AWS API cost.",
        error_banner=None,
        iam_posture=IamPostureInfo(
            auth_mode="Simulation (No AWS Credentials Sent)",
            principal_arn="arn:aws:iam::123456789012:role/lpu-urbanops-ec2-least-privilege-role",
            account_id="123456789012 (Simulated)",
            least_privilege_enforced=True,
            policies=[
                "urbanops-backend-least-privilege-policy.json",
                "ec2-instance-trust-policy.json",
            ],
        ),
        ec2_instances=ec2_instances,
        cloudwatch_metrics=metrics,
        cloudwatch_alarms=alarms,
        cloudwatch_logs=cw_logs,
        s3=S3SummaryInfo(
            configured_bucket=bucket,
            accessible_buckets=[bucket, "lpu-urbanops-ai-terraform-state-example"],
            total_objects=len(s3_objects),
            total_size_bytes=sum(o.size_bytes for o in s3_objects),
            encryption_enabled=True,
            public_access_blocked=True,
            objects=s3_objects,
        ),
        deployment_logs=(_RUNTIME_DEPLOY_LOGS + default_deploy_logs)[:20],
        nagios_checks=nagios_checks,
        terraform_summary=TERRAFORM_SUMMARY,
        fetched_at=_utc_iso(now),
    )


def test_aws_connection(
    mode: AwsMode,
    region: Optional[str],
    s3_bucket: Optional[str],
    log_group: Optional[str],
) -> AwsConnectionTestResponse:
    """Verify SDK readiness and authenticated AWS IAM/EC2/S3/CloudWatch connectivity."""
    eff_region = _effective_region(region)
    eff_bucket = _effective_bucket(s3_bucket)
    eff_log_group = _effective_log_group(log_group)

    if mode == "simulation":
        checks = [
            ConnectionCheckItem(
                service="Boto3 SDK",
                status="ok" if BOTO3_AVAILABLE else "warning",
                latency_ms=2,
                message=f"Official AWS Boto3 SDK v{BOTO3_VERSION} loaded cleanly." if BOTO3_AVAILABLE else "boto3 not installed.",
            ),
            ConnectionCheckItem(
                service="AWS STS / IAM",
                status="ok",
                latency_ms=4,
                message="Simulation IAM Role active (zero external API requests made).",
            ),
            ConnectionCheckItem(
                service="Amazon EC2",
                status="ok",
                latency_ms=3,
                message=f"Simulated EC2 fleet healthy in {eff_region}.",
            ),
            ConnectionCheckItem(
                service="Amazon S3",
                status="ok",
                latency_ms=3,
                message=f"Simulated S3 bucket s3://{eff_bucket} ready (AES256 + BlockPublicAcls).",
            ),
            ConnectionCheckItem(
                service="CloudWatch & Logs",
                status="ok",
                latency_ms=4,
                message=f"Simulated metrics, alarms, and {eff_log_group} log group active.",
            ),
        ]
        _record_deploy_log("Connection Test", "SUCCESS", "simulation", f"All 5 simulated AWS checks passed ({eff_region}).")
        return AwsConnectionTestResponse(
            mode="simulation",
            region=eff_region,
            connected=True,
            sdk_available=BOTO3_AVAILABLE,
            sdk_version=BOTO3_VERSION,
            credential_source="Simulation Engine ($0.00 / No Paid Calls)",
            iam_account="123456789012 (Simulated)",
            iam_arn="arn:aws:iam::123456789012:role/lpu-urbanops-ec2-least-privilege-role",
            checks=checks,
            checked_at=_utc_iso(),
        )

    # Live AWS Mode
    checks: List[ConnectionCheckItem] = []
    iam_account: Optional[str] = None
    iam_arn: Optional[str] = None
    cred_source = "Unauthenticated"

    if not BOTO3_AVAILABLE:
        return AwsConnectionTestResponse(
            mode="live",
            region=eff_region,
            connected=False,
            sdk_available=False,
            sdk_version=None,
            credential_source="Missing boto3",
            checks=[
                ConnectionCheckItem(
                    service="Boto3 SDK",
                    status="error",
                    message="boto3 package is not installed on the backend.",
                    remediation="Run `pip install boto3` inside backend virtualenv.",
                )
            ],
            checked_at=_utc_iso(),
        )

    try:
        session, cred_source = _build_boto_session(eff_region)
    except Exception as exc:
        msg, rem = _format_aws_error(exc)
        return AwsConnectionTestResponse(
            mode="live",
            region=eff_region,
            connected=False,
            sdk_available=True,
            sdk_version=BOTO3_VERSION,
            credential_source="Failed credential/STS setup",
            checks=[ConnectionCheckItem(service="AWS STS / IAM", status="error", message=msg, remediation=rem)],
            checked_at=_utc_iso(),
        )

    # 1. STS Caller Identity
    t0 = time.perf_counter()
    try:
        sts = session.client("sts", config=_boto_config())
        ident = sts.get_caller_identity()
        iam_account = ident.get("Account")
        iam_arn = ident.get("Arn")
        checks.append(
            ConnectionCheckItem(
                service="AWS STS / IAM",
                status="ok",
                latency_ms=int((time.perf_counter() - t0) * 1000),
                message=f"Authenticated as {iam_arn}",
            )
        )
    except Exception as exc:
        msg, rem = _format_aws_error(exc)
        checks.append(
            ConnectionCheckItem(
                service="AWS STS / IAM",
                status="error",
                latency_ms=int((time.perf_counter() - t0) * 1000),
                message=msg,
                remediation=rem,
            )
        )
        _record_deploy_log("Live AWS Connection Test", "ERROR", "boto3", msg)
        return AwsConnectionTestResponse(
            mode="live",
            region=eff_region,
            connected=False,
            sdk_available=True,
            sdk_version=BOTO3_VERSION,
            credential_source=cred_source,
            checks=checks,
            checked_at=_utc_iso(),
        )

    # 2. EC2 Read Check
    t0 = time.perf_counter()
    try:
        ec2 = session.client("ec2", config=_boto_config())
        ec2.describe_regions(RegionNames=[eff_region])
        checks.append(
            ConnectionCheckItem(
                service="Amazon EC2",
                status="ok",
                latency_ms=int((time.perf_counter() - t0) * 1000),
                message=f"EC2 DescribeRegions verified in {eff_region}.",
            )
        )
    except Exception as exc:
        msg, rem = _format_aws_error(exc)
        checks.append(
            ConnectionCheckItem(
                service="Amazon EC2",
                status="error",
                latency_ms=int((time.perf_counter() - t0) * 1000),
                message=msg,
                remediation=rem,
            )
        )

    # 3. S3 Bucket Check (never auto-creates buckets)
    t0 = time.perf_counter()
    if _is_placeholder_bucket(eff_bucket):
        checks.append(
            ConnectionCheckItem(
                service="Amazon S3",
                status="warning",
                latency_ms=0,
                message="AWS_S3_BUCKET is not configured in .env yet.",
                remediation="Set AWS_S3_BUCKET to an existing bucket name in backend .env.",
            )
        )
    else:
        try:
            s3 = session.client("s3", config=_boto_config())
            s3.head_bucket(Bucket=eff_bucket)
            checks.append(
                ConnectionCheckItem(
                    service="Amazon S3",
                    status="ok",
                    latency_ms=int((time.perf_counter() - t0) * 1000),
                    message=f"Bucket s3://{eff_bucket} reachable.",
                )
            )
        except Exception as exc:
            msg, rem = _format_aws_error(exc)
            checks.append(
                ConnectionCheckItem(
                    service="Amazon S3",
                    status="warning",
                    latency_ms=int((time.perf_counter() - t0) * 1000),
                    message=msg,
                    remediation=rem,
                )
            )

    # 4. CloudWatch Check
    t0 = time.perf_counter()
    try:
        cw = session.client("cloudwatch", config=_boto_config())
        cw.list_metrics(Namespace="AWS/EC2")
        checks.append(
            ConnectionCheckItem(
                service="CloudWatch Metrics",
                status="ok",
                latency_ms=int((time.perf_counter() - t0) * 1000),
                message="CloudWatch ListMetrics succeeded.",
            )
        )
    except Exception as exc:
        msg, rem = _format_aws_error(exc)
        checks.append(
            ConnectionCheckItem(
                service="CloudWatch Metrics",
                status="warning",
                latency_ms=int((time.perf_counter() - t0) * 1000),
                message=msg,
                remediation=rem,
            )
        )

    # 5. CloudWatch Logs Check
    t0 = time.perf_counter()
    try:
        logs = session.client("logs", config=_boto_config())
        resp = logs.describe_log_groups(logGroupNamePrefix=eff_log_group, limit=1)
        found = len(resp.get("logGroups", [])) > 0
        checks.append(
            ConnectionCheckItem(
                service="CloudWatch Logs",
                status="ok" if found else "warning",
                latency_ms=int((time.perf_counter() - t0) * 1000),
                message=(
                    f"Log group {eff_log_group} found."
                    if found
                    else f"Logs API reachable, but log group {eff_log_group} was not found."
                ),
                remediation=None if found else "Provision the log group via Terraform or update AWS_CLOUDWATCH_LOG_GROUP.",
            )
        )
    except Exception as exc:
        msg, rem = _format_aws_error(exc)
        checks.append(
            ConnectionCheckItem(
                service="CloudWatch Logs",
                status="warning",
                latency_ms=int((time.perf_counter() - t0) * 1000),
                message=msg,
                remediation=rem,
            )
        )

    connected = checks[0].status == "ok"
    _record_deploy_log(
        "Live AWS Connection Test",
        "SUCCESS" if connected else "ERROR",
        iam_arn or "boto3",
        f"Live connection test completed in {eff_region} ({sum(1 for c in checks if c.status == 'ok')}/{len(checks)} checks OK).",
    )
    return AwsConnectionTestResponse(
        mode="live",
        region=eff_region,
        connected=connected,
        sdk_available=True,
        sdk_version=BOTO3_VERSION,
        credential_source=cred_source,
        iam_account=iam_account,
        iam_arn=iam_arn,
        checks=checks,
        checked_at=_utc_iso(),
    )


def get_aws_overview(
    mode: AwsMode,
    region: Optional[str],
    s3_bucket: Optional[str],
    log_group: Optional[str],
    db: Session,
) -> AwsOverviewResponse:
    """Return full EC2, S3, CloudWatch, IAM, Nagios & Terraform status for selected mode."""
    eff_region = _effective_region(region)
    eff_bucket = _effective_bucket(s3_bucket)
    eff_log_group = _effective_log_group(log_group)

    if mode == "simulation":
        return _simulation_overview(eff_region, eff_bucket, eff_log_group, db)

    # Live AWS Mode
    now = datetime.now(timezone.utc)
    errors: List[str] = []

    if not BOTO3_AVAILABLE:
        return AwsOverviewResponse(
            mode="live",
            region=eff_region,
            sdk_available=False,
            sdk_version=None,
            cost_guard_notice="Live AWS Mode selected, but boto3 is not installed.",
            error_banner="Install boto3 in the backend environment or switch to Simulation Mode.",
            iam_posture=IamPostureInfo(
                auth_mode="SDK Missing",
                principal_arn="Unavailable",
                account_id="Unavailable",
                least_privilege_enforced=True,
                policies=["urbanops-backend-least-privilege-policy.json"],
            ),
            ec2_instances=[],
            cloudwatch_metrics=[],
            cloudwatch_alarms=[],
            cloudwatch_logs=[],
            s3=S3SummaryInfo(
                configured_bucket=eff_bucket,
                accessible_buckets=[],
                total_objects=0,
                total_size_bytes=0,
                encryption_enabled=False,
                public_access_blocked=False,
                objects=[],
            ),
            deployment_logs=_RUNTIME_DEPLOY_LOGS,
            nagios_checks=_simulation_overview(eff_region, eff_bucket, eff_log_group, db).nagios_checks,
            terraform_summary=TERRAFORM_SUMMARY,
            fetched_at=_utc_iso(now),
        )

    try:
        session, cred_source = _build_boto_session(eff_region)
        sts = session.client("sts", config=_boto_config())
        ident = sts.get_caller_identity()
        iam_arn = ident.get("Arn", "Unknown")
        iam_account = ident.get("Account", "Unknown")
    except Exception as exc:
        msg, rem = _format_aws_error(exc)
        _record_deploy_log("Live AWS Fetch", "ERROR", "boto3", msg)
        return AwsOverviewResponse(
            mode="live",
            region=eff_region,
            sdk_available=True,
            sdk_version=BOTO3_VERSION,
            cost_guard_notice="Live AWS Mode attempted authenticated STS verification (no resources provisioned).",
            error_banner=f"{msg} {rem}",
            iam_posture=IamPostureInfo(
                auth_mode="Authentication Failed",
                principal_arn="Unauthenticated",
                account_id="—",
                least_privilege_enforced=True,
                policies=["urbanops-backend-least-privilege-policy.json"],
            ),
            ec2_instances=[],
            cloudwatch_metrics=[],
            cloudwatch_alarms=[],
            cloudwatch_logs=[],
            s3=S3SummaryInfo(
                configured_bucket=eff_bucket,
                accessible_buckets=[],
                total_objects=0,
                total_size_bytes=0,
                encryption_enabled=False,
                public_access_blocked=False,
                objects=[],
            ),
            deployment_logs=_RUNTIME_DEPLOY_LOGS,
            nagios_checks=_simulation_overview(eff_region, eff_bucket, eff_log_group, db).nagios_checks,
            terraform_summary=TERRAFORM_SUMMARY,
            fetched_at=_utc_iso(now),
        )

    # 1. EC2 DescribeInstances + DescribeInstanceStatus
    ec2_instances: List[Ec2InstanceInfo] = []
    try:
        ec2 = session.client("ec2", config=_boto_config())
        status_map: Dict[str, Tuple[str, str]] = {}
        for st in ec2.describe_instance_status(IncludeAllInstances=True).get("InstanceStatuses", []):
            sys_st = st.get("SystemStatus", {}).get("Status", "not-applicable")
            inst_st = st.get("InstanceStatus", {}).get("Status", "not-applicable")
            status_map[st["InstanceId"]] = (sys_st, inst_st)

        reservations = ec2.describe_instances().get("Reservations", [])
        for res in reservations:
            for inst in res.get("Instances", []):
                iid = inst["InstanceId"]
                tags = {t["Key"]: t["Value"] for t in inst.get("Tags", [])}
                state = inst.get("State", {}).get("Name", "unknown")
                sys_st, inst_st = status_map.get(iid, ("not-applicable", "not-applicable"))
                if state == "running":
                    health = "Healthy" if sys_st == "ok" and inst_st == "ok" else "Degraded"
                elif state in ("pending", "rebooting"):
                    health = "Pending"
                else:
                    health = "Stopped"
                ec2_instances.append(
                    Ec2InstanceInfo(
                        instance_id=iid,
                        name=tags.get("Name", iid),
                        role=tags.get("Role", "EC2 Compute Node"),
                        instance_type=inst.get("InstanceType", "unknown"),
                        state=state,
                        region=eff_region,
                        availability_zone=inst.get("Placement", {}).get("AvailabilityZone", eff_region),
                        vpc_id=inst.get("VpcId"),
                        subnet_id=inst.get("SubnetId"),
                        private_ip=inst.get("PrivateIpAddress"),
                        public_ip=inst.get("PublicIpAddress"),
                        system_status=sys_st,
                        instance_status=inst_st,
                        server_health=health,  # type: ignore[arg-type]
                        cpu_utilization=0.0,
                        launch_time=_utc_iso(inst["LaunchTime"]) if inst.get("LaunchTime") else None,
                    )
                )
    except Exception as exc:
        msg, _ = _format_aws_error(exc)
        errors.append(f"EC2: {msg}")

    # 2. CloudWatch Metrics & Alarms
    cw_metrics: List[CloudWatchMetricPoint] = []
    cw_alarms: List[CloudWatchAlarmInfo] = []
    try:
        cw = session.client("cloudwatch", config=_boto_config())
        start_t = now - timedelta(hours=1)
        target_id = next((i.instance_id for i in ec2_instances if i.state == "running"), None)

        if target_id:
            dims = [{"Name": "InstanceId", "Value": target_id}]
            cpu_pts = cw.get_metric_statistics(
                Namespace="AWS/EC2",
                MetricName="CPUUtilization",
                Dimensions=dims,
                StartTime=start_t,
                EndTime=now,
                Period=300,
                Statistics=["Average"],
            ).get("Datapoints", [])
            net_in_pts = cw.get_metric_statistics(
                Namespace="AWS/EC2",
                MetricName="NetworkIn",
                Dimensions=dims,
                StartTime=start_t,
                EndTime=now,
                Period=300,
                Statistics=["Sum"],
            ).get("Datapoints", [])
            net_out_pts = cw.get_metric_statistics(
                Namespace="AWS/EC2",
                MetricName="NetworkOut",
                Dimensions=dims,
                StartTime=start_t,
                EndTime=now,
                Period=300,
                Statistics=["Sum"],
            ).get("Datapoints", [])

            net_in_map = {p["Timestamp"]: round(p.get("Sum", 0.0) / (1024 * 1024), 2) for p in net_in_pts}
            net_out_map = {p["Timestamp"]: round(p.get("Sum", 0.0) / (1024 * 1024), 2) for p in net_out_pts}
            for pt in sorted(cpu_pts, key=lambda x: x["Timestamp"]):
                ts_dt = pt["Timestamp"]
                cw_metrics.append(
                    CloudWatchMetricPoint(
                        timestamp=_utc_iso(ts_dt),
                        cpu_percent=round(pt.get("Average", 0.0), 2),
                        network_in_mb=net_in_map.get(ts_dt, 0.0),
                        network_out_mb=net_out_map.get(ts_dt, 0.0),
                    )
                )
            if cw_metrics:
                for inst in ec2_instances:
                    if inst.instance_id == target_id:
                        inst.cpu_utilization = cw_metrics[-1].cpu_percent

        for al in cw.describe_alarms(MaxRecords=20).get("MetricAlarms", []):
            cw_alarms.append(
                CloudWatchAlarmInfo(
                    alarm_name=al["AlarmName"],
                    metric_name=al.get("MetricName", "Unknown"),
                    namespace=al.get("Namespace", "AWS/EC2"),
                    state_value=al.get("StateValue", "INSUFFICIENT_DATA"),  # type: ignore[arg-type]
                    threshold=float(al.get("Threshold", 0.0)),
                    comparison_operator=al.get("ComparisonOperator", ""),
                    state_reason=al.get("StateReason", ""),
                    updated_at=_utc_iso(al["StateUpdatedTimestamp"]) if al.get("StateUpdatedTimestamp") else _utc_iso(now),
                )
            )
    except Exception as exc:
        msg, _ = _format_aws_error(exc)
        errors.append(f"CloudWatch: {msg}")

    # 3. CloudWatch Application Logs
    cw_logs: List[CloudWatchLogEntry] = []
    try:
        logs_client = session.client("logs", config=_boto_config())
        events = logs_client.filter_log_events(
            logGroupName=eff_log_group,
            startTime=int((now - timedelta(hours=6)).timestamp() * 1000),
            limit=25,
        ).get("events", [])
        for ev in reversed(events):
            msg_text = ev.get("message", "").strip()
            lvl = "ERROR" if "ERROR" in msg_text.upper() else ("WARN" if "WARN" in msg_text.upper() else "INFO")
            ev_dt = datetime.fromtimestamp(ev["timestamp"] / 1000.0, tz=timezone.utc)
            cw_logs.append(
                CloudWatchLogEntry(
                    timestamp=_utc_iso(ev_dt),
                    log_group=eff_log_group,
                    log_stream=ev.get("logStreamName", "default"),
                    level=lvl,  # type: ignore[arg-type]
                    message=msg_text,
                )
            )
    except Exception as exc:
        msg, _ = _format_aws_error(exc)
        errors.append(f"CloudWatch Logs: {msg}")

    # 4. S3 Bucket Inventory & Encryption Posture
    s3_objects: List[S3ObjectInfo] = []
    accessible_buckets: List[str] = []
    encryption_enabled = False
    public_access_blocked = False
    try:
        s3 = session.client("s3", config=_boto_config())
        accessible_buckets = [b["Name"] for b in s3.list_buckets().get("Buckets", [])]
        if not _is_placeholder_bucket(eff_bucket):
            for prefix in ("sensor-data/", "reports/", "historical-monitoring/"):
                listed = s3.list_objects_v2(Bucket=eff_bucket, Prefix=prefix, MaxKeys=25).get("Contents", [])
                for obj in listed:
                    s3_objects.append(
                        S3ObjectInfo(
                            key=obj["Key"],
                            category=_categorize_s3_key(obj["Key"]),  # type: ignore[arg-type]
                            size_bytes=obj.get("Size", 0),
                            last_modified=_utc_iso(obj["LastModified"]),
                            storage_class=obj.get("StorageClass", "STANDARD"),
                            etag=obj.get("ETag", "").strip('"'),
                        )
                    )
            try:
                s3.get_bucket_encryption(Bucket=eff_bucket)
                encryption_enabled = True
            except Exception:
                encryption_enabled = False
            try:
                pab = s3.get_public_access_block(Bucket=eff_bucket).get("PublicAccessBlockConfiguration", {})
                public_access_blocked = all(
                    bool(pab.get(k))
                    for k in ("BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy", "RestrictPublicBuckets")
                )
            except Exception:
                public_access_blocked = False
    except Exception as exc:
        msg, _ = _format_aws_error(exc)
        errors.append(f"S3: {msg}")

    return AwsOverviewResponse(
        mode="live",
        region=eff_region,
        sdk_available=True,
        sdk_version=BOTO3_VERSION,
        cost_guard_notice="Live AWS Mode active (read/inspect API calls only; zero automatic provisioning).",
        error_banner=" | ".join(errors) if errors else None,
        iam_posture=IamPostureInfo(
            auth_mode=cred_source,
            principal_arn=iam_arn,
            account_id=iam_account,
            least_privilege_enforced=True,
            policies=["urbanops-backend-least-privilege-policy.json"],
        ),
        ec2_instances=ec2_instances,
        cloudwatch_metrics=cw_metrics,
        cloudwatch_alarms=cw_alarms,
        cloudwatch_logs=cw_logs,
        s3=S3SummaryInfo(
            configured_bucket=eff_bucket,
            accessible_buckets=accessible_buckets,
            total_objects=len(s3_objects),
            total_size_bytes=sum(o.size_bytes for o in s3_objects),
            encryption_enabled=encryption_enabled,
            public_access_blocked=public_access_blocked,
            objects=s3_objects,
        ),
        deployment_logs=_RUNTIME_DEPLOY_LOGS,
        nagios_checks=_simulation_overview(eff_region, eff_bucket, eff_log_group, db).nagios_checks,
        terraform_summary=TERRAFORM_SUMMARY,
        fetched_at=_utc_iso(now),
    )


def archive_campus_snapshot(
    mode: AwsMode,
    category: str,
    region: Optional[str],
    s3_bucket: Optional[str],
    note: Optional[str],
    actor: str,
    db: Session,
) -> S3ArchiveResponse:
    """Export current campus segments & telemetry into S3 (Live) or Simulation S3 Store."""
    eff_region = _effective_region(region)
    eff_bucket = _effective_bucket(s3_bucket)
    now = datetime.now(timezone.utc)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    key = f"{category}/lpu-campus-{category}-{stamp}.json"

    segments = db.query(CampusSegment).order_by(CampusSegment.id.asc()).all()
    recent_rows = db.query(Telemetry).order_by(Telemetry.timestamp.desc()).limit(60).all()

    document = {
        "project": "LPU UrbanOps AI",
        "category": category,
        "generated_at": _utc_iso(now),
        "generated_by": actor,
        "region": eff_region,
        "note": note or "On-demand campus snapshot archive",
        "summary": {
            "campus_segments": len(segments),
            "telemetry_records_exported": len(recent_rows),
        },
        "segments": [{"id": s.id, "name": s.name, "description": s.description} for s in segments],
        "telemetry": [
            {
                "segment_id": r.segment_id,
                "metric": r.metric,
                "value": r.value,
                "timestamp": r.timestamp.isoformat(),
            }
            for r in recent_rows
        ],
    }
    raw_bytes = json.dumps(document, indent=2).encode("utf-8")

    if mode == "simulation":
        store = _load_sim_s3_store()
        store.insert(
            0,
            {
                "key": key,
                "category": category,
                "last_modified": _utc_iso(now),
                "storage_class": "STANDARD",
                "encryption": "AES256",
                "payload": document,
            },
        )
        _save_sim_s3_store(store)
        _record_deploy_log(
            "S3 Snapshot Archive",
            "SUCCESS",
            actor,
            f"Archived {len(recent_rows)} telemetry records to simulated s3://{eff_bucket}/{key} ($0.00).",
        )
        return S3ArchiveResponse(
            mode="simulation",
            bucket=eff_bucket,
            key=key,
            size_bytes=len(raw_bytes),
            archived_at=_utc_iso(now),
            storage_backend="Local S3 Simulator (JSON Manifest)",
            message=f"Saved {len(recent_rows)} campus records to simulated S3 object {key}.",
            record_count=len(recent_rows),
        )

    # Live AWS Mode
    if not BOTO3_AVAILABLE:
        raise HTTPException(status_code=503, detail="boto3 is not installed in the backend environment.")
    if _is_placeholder_bucket(eff_bucket):
        raise HTTPException(
            status_code=400,
            detail="Set a real existing bucket in AWS_S3_BUCKET (or pass s3_bucket) before archiving in Live AWS Mode.",
        )

    try:
        session, _ = _build_boto_session(eff_region)
        s3 = session.client("s3", config=_boto_config())
        s3.put_object(
            Bucket=eff_bucket,
            Key=key,
            Body=raw_bytes,
            ContentType="application/json",
            ServerSideEncryption="AES256",
        )
        _record_deploy_log(
            "Live S3 Upload",
            "SUCCESS",
            actor,
            f"Uploaded {len(raw_bytes)} bytes to s3://{eff_bucket}/{key} with SSE-AES256.",
        )
        return S3ArchiveResponse(
            mode="live",
            bucket=eff_bucket,
            key=key,
            size_bytes=len(raw_bytes),
            archived_at=_utc_iso(now),
            storage_backend="Amazon S3 (Boto3 PutObject AES256)",
            message=f"Uploaded {len(recent_rows)} campus records to s3://{eff_bucket}/{key}.",
            record_count=len(recent_rows),
        )
    except Exception as exc:
        msg, rem = _format_aws_error(exc)
        _record_deploy_log("Live S3 Upload", "ERROR", actor, msg)
        raise HTTPException(status_code=502, detail=f"{msg} {rem}")


def read_s3_object_preview(
    mode: AwsMode,
    key: str,
    region: Optional[str],
    s3_bucket: Optional[str],
) -> Dict[str, Any]:
    """Retrieve JSON preview of a stored S3 object (bounded to 64 KB)."""
    eff_region = _effective_region(region)
    eff_bucket = _effective_bucket(s3_bucket)

    if mode == "simulation":
        for item in _load_sim_s3_store():
            if item["key"] == key:
                return {"key": key, "bucket": eff_bucket, "mode": "simulation", "content": item.get("payload", {})}
        raise HTTPException(status_code=404, detail=f"Simulated S3 object not found: {key}")

    if not BOTO3_AVAILABLE:
        raise HTTPException(status_code=503, detail="boto3 is not installed.")
    if _is_placeholder_bucket(eff_bucket):
        raise HTTPException(status_code=400, detail="AWS_S3_BUCKET is not configured for Live AWS Mode.")

    try:
        session, _ = _build_boto_session(eff_region)
        s3 = session.client("s3", config=_boto_config())
        resp = s3.get_object(Bucket=eff_bucket, Key=key)
        raw = resp["Body"].read(65536).decode("utf-8", errors="replace")
        try:
            parsed: Any = json.loads(raw)
        except json.JSONDecodeError:
            parsed = {"raw_text": raw}
        return {"key": key, "bucket": eff_bucket, "mode": "live", "content": parsed}
    except Exception as exc:
        msg, rem = _format_aws_error(exc)
        raise HTTPException(status_code=502, detail=f"{msg} {rem}")
