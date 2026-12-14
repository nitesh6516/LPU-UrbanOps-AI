"""FastAPI router for AWS Cloud Command Center (Boto3 + Simulation Mode)."""

from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from ..database import get_db
from ..models.user import User
from ..schemas.aws import (
    AwsConnectionTestRequest,
    AwsConnectionTestResponse,
    AwsMode,
    AwsOverviewResponse,
    S3ArchiveRequest,
    S3ArchiveResponse,
)
from ..services.auth import get_current_user
from ..services.aws_service import (
    DEFAULT_MODE,
    archive_campus_snapshot,
    get_aws_overview,
    read_s3_object_preview,
    test_aws_connection,
)

router = APIRouter(prefix="/api/aws", tags=["aws"])


@router.get("/overview", response_model=AwsOverviewResponse, summary="Unified AWS Cloud Command Center status")
def aws_overview(
    mode: Optional[AwsMode] = Query(default=None),
    region: Optional[str] = Query(default=None),
    s3_bucket: Optional[str] = Query(default=None),
    log_group: Optional[str] = Query(default=None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    selected_mode: AwsMode = mode or DEFAULT_MODE
    return get_aws_overview(selected_mode, region, s3_bucket, log_group, db)


@router.post("/test-connection", response_model=AwsConnectionTestResponse, summary="Verify AWS SDK and IAM credentials")
def aws_test_connection(
    payload: AwsConnectionTestRequest,
    current_user: User = Depends(get_current_user),
):
    return test_aws_connection(payload.mode, payload.region, payload.s3_bucket, payload.log_group)


@router.post("/s3/archive", response_model=S3ArchiveResponse, summary="Archive live campus telemetry or report to S3")
def aws_s3_archive(
    payload: S3ArchiveRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return archive_campus_snapshot(
        mode=payload.mode,
        category=payload.category,
        region=payload.region,
        s3_bucket=payload.s3_bucket,
        note=payload.note,
        actor=current_user.username,
        db=db,
    )


@router.get("/s3/object", summary="Preview JSON contents of an S3 campus archive object")
def aws_s3_object(
    key: str = Query(..., min_length=1),
    mode: Optional[AwsMode] = Query(default=None),
    region: Optional[str] = Query(default=None),
    s3_bucket: Optional[str] = Query(default=None),
    current_user: User = Depends(get_current_user),
):
    selected_mode: AwsMode = mode or DEFAULT_MODE
    return read_s3_object_preview(selected_mode, key, region, s3_bucket)
