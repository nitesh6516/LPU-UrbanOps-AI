from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field

AwsMode = Literal["simulation", "live"]


class ConnectionCheckItem(BaseModel):
    service: str
    status: Literal["ok", "warning", "error", "skipped"]
    latency_ms: Optional[int] = None
    message: str
    remediation: Optional[str] = None


class AwsConnectionTestRequest(BaseModel):
    mode: AwsMode = "simulation"
    region: Optional[str] = None
    s3_bucket: Optional[str] = None
    log_group: Optional[str] = None


class AwsConnectionTestResponse(BaseModel):
    mode: AwsMode
    region: str
    connected: bool
    sdk_available: bool
    sdk_version: Optional[str] = None
    credential_source: str
    iam_account: Optional[str] = None
    iam_arn: Optional[str] = None
    checks: List[ConnectionCheckItem]
    checked_at: str


class Ec2InstanceInfo(BaseModel):
    instance_id: str
    name: str
    role: str
    instance_type: str
    state: str
    region: str
    availability_zone: str
    vpc_id: Optional[str] = None
    subnet_id: Optional[str] = None
    private_ip: Optional[str] = None
    public_ip: Optional[str] = None
    system_status: str
    instance_status: str
    server_health: Literal["Healthy", "Degraded", "Stopped", "Pending"]
    cpu_utilization: float
    memory_utilization: Optional[float] = None
    launch_time: Optional[str] = None


class CloudWatchMetricPoint(BaseModel):
    timestamp: str
    cpu_percent: float
    network_in_mb: float
    network_out_mb: float


class CloudWatchAlarmInfo(BaseModel):
    alarm_name: str
    metric_name: str
    namespace: str
    state_value: Literal["OK", "ALARM", "INSUFFICIENT_DATA"]
    threshold: float
    comparison_operator: str
    state_reason: str
    updated_at: str


class CloudWatchLogEntry(BaseModel):
    timestamp: str
    log_group: str
    log_stream: str
    level: Literal["INFO", "WARN", "ERROR"]
    message: str


class S3ObjectInfo(BaseModel):
    key: str
    category: Literal["sensor-data", "reports", "historical-monitoring", "other"]
    size_bytes: int
    last_modified: str
    storage_class: str = "STANDARD"
    encryption: str = "AES256"
    etag: Optional[str] = None


class S3SummaryInfo(BaseModel):
    configured_bucket: str
    accessible_buckets: List[str]
    total_objects: int
    total_size_bytes: int
    encryption_enabled: bool
    public_access_blocked: bool
    objects: List[S3ObjectInfo]


class S3ArchiveRequest(BaseModel):
    mode: AwsMode = "simulation"
    category: Literal["sensor-data", "reports", "historical-monitoring"] = "sensor-data"
    region: Optional[str] = None
    s3_bucket: Optional[str] = None
    note: Optional[str] = Field(default=None, max_length=200)


class S3ArchiveResponse(BaseModel):
    mode: AwsMode
    bucket: str
    key: str
    size_bytes: int
    archived_at: str
    storage_backend: str
    message: str
    record_count: int


class DeploymentLogEntry(BaseModel):
    id: str
    timestamp: str
    stage: str
    status: Literal["SUCCESS", "WARNING", "INFO", "ERROR"]
    actor: str
    detail: str


class NagiosCheckItem(BaseModel):
    service: str
    host: str
    status: Literal["OK", "WARNING", "CRITICAL"]
    detail: str
    last_check: str


class IamPostureInfo(BaseModel):
    auth_mode: str
    principal_arn: str
    account_id: str
    least_privilege_enforced: bool
    policies: List[str]
    mfa_recommended: bool = True
    credentials_exposed_to_frontend: bool = False


class AwsOverviewResponse(BaseModel):
    mode: AwsMode
    region: str
    sdk_available: bool
    sdk_version: Optional[str] = None
    cost_guard_notice: str
    error_banner: Optional[str] = None
    iam_posture: IamPostureInfo
    ec2_instances: List[Ec2InstanceInfo]
    cloudwatch_metrics: List[CloudWatchMetricPoint]
    cloudwatch_alarms: List[CloudWatchAlarmInfo]
    cloudwatch_logs: List[CloudWatchLogEntry]
    s3: S3SummaryInfo
    deployment_logs: List[DeploymentLogEntry]
    nagios_checks: List[NagiosCheckItem]
    terraform_summary: Dict[str, Any]
    fetched_at: str
