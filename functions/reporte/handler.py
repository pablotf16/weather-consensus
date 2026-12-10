"""Lambda Reporte handler for WeatherConsensus (Hito 3).

Handles synchronous GET /reportes requests from API Gateway HTTP API (AWS_IAM):
1. Derives tenant (empresa) from IAM authorizer context.
2. Reads `day` from queryStringParameters (defaults to UTC today).
3. Queries DynamoDB (Limit=100) for PK=TENANT#{empresa}#DAY#{day}.
4. Computes count, avg_range_c, and ratio of records with range_c <= 3 C.
5. Saves aggregated report to S3 reports/{empresa}/{day}/reporte.json and returns 200.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import os
import re
from typing import Any
import uuid

logger = logging.getLogger(__name__)
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

DAY_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TENANT_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
IAM_PRINCIPAL_PATTERN = re.compile(
    r"arn:aws(?:-[a-z0-9-]+)?:iam::[0-9]{12}:(?:root|(?:user|role)/[A-Za-z0-9_+=,.@/-]+)"
)
STS_PRINCIPAL_PATTERN = re.compile(
    r"arn:aws(?:-[a-z0-9-]+)?:sts::[0-9]{12}:assumed-role/[A-Za-z0-9_+=,.@-]+/[A-Za-z0-9_+=,.@-]+"
)
CONSENSUS_THRESHOLD_C = 3.0
QUERY_LIMIT = 100


class TenantAuthorizationError(Exception):
    """Raised when the IAM principal or local header is not authorized for a tenant."""


class TenantConfigError(Exception):
    """Raised when TENANT_MAP_JSON configuration is invalid."""


def _build_aws_client(service_name: str) -> Any:
    """Create a boto3 client with optional local MiniStack endpoint and path-style S3."""
    import boto3
    from botocore.config import Config

    region = os.environ.get("AWS_REGION", "us-east-1")
    endpoint_url = os.environ.get("AWS_ENDPOINT_URL") or None
    kwargs: dict[str, Any] = {"region_name": region}
    if endpoint_url:
        kwargs["endpoint_url"] = endpoint_url
    if service_name == "s3" and endpoint_url:
        kwargs["config"] = Config(s3={"addressing_style": "path"})
    return boto3.client(service_name, **kwargs)


def _json_response(status_code: int, payload: dict[str, Any]) -> dict[str, Any]:
    """Format an API Gateway HTTP API v2 JSON response."""
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(payload),
    }


def _validate_tenant_id(tenant_id: str) -> str:
    """Validate explicit tenant identifier without lossy normalization."""
    if not isinstance(tenant_id, str) or not TENANT_ID_PATTERN.fullmatch(tenant_id):
        raise TenantAuthorizationError(
            "Tenant identifier must match ^[a-z0-9][a-z0-9_-]{0,63}$"
        )
    return tenant_id


def _load_tenant_map() -> dict[str, str]:
    """Load explicit IAM principal -> tenant_id mapping from TENANT_MAP_JSON."""
    raw = os.environ.get("TENANT_MAP_JSON", "{}").strip() or "{}"
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise TenantConfigError(f"Invalid TENANT_MAP_JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise TenantConfigError("TENANT_MAP_JSON must be a JSON object")
    tenant_map: dict[str, str] = {}
    for principal, tenant_id in parsed.items():
        if not (IAM_PRINCIPAL_PATTERN.fullmatch(principal) or STS_PRINCIPAL_PATTERN.fullmatch(principal)):
            raise TenantConfigError("Tenant map keys must be IAM ARNs or full STS session ARNs")
        try:
            _validate_tenant_id(tenant_id)
        except TenantAuthorizationError as exc:
            raise TenantConfigError(f"Invalid tenant ID for {principal}") from exc
        keys = [principal]
        if ":iam::" in principal and ":role/" in principal:
            _, partition, _, _, account, resource = principal.split(":", 5)
            role_name = resource.rsplit("/", 1)[-1]
            # STS session ARNs omit the IAM role path; role names are unique per account.
            keys.append(f"arn:{partition}:sts::{account}:assumed-role/{role_name}")
        for key in keys:
            if key in tenant_map and tenant_map[key] != tenant_id:
                raise TenantConfigError("Conflicting tenant assignments for the same role")
            tenant_map[key] = tenant_id
    return tenant_map


def resolve_tenant(event: dict[str, Any]) -> str:
    """Resolve and authorize tenant (empresa) from IAM principal or local header."""
    tenant_map = _load_tenant_map()
    iam_ctx = (
        event.get("requestContext", {})
        .get("authorizer", {})
        .get("iam", {})
    )
    if isinstance(iam_ctx, dict):
        user_arn = iam_ctx.get("userArn") or ""
        if isinstance(user_arn, str) and (
            IAM_PRINCIPAL_PATTERN.fullmatch(user_arn) or STS_PRINCIPAL_PATTERN.fullmatch(user_arn)
        ):
            if user_arn in tenant_map:
                return _validate_tenant_id(tenant_map[user_arn])
            if STS_PRINCIPAL_PATTERN.fullmatch(user_arn):
                role_key = user_arn.rsplit("/", 1)[0]
                if role_key in tenant_map:
                    return tenant_map[role_key]

    environment = os.environ.get("ENVIRONMENT", "aws").strip().lower()
    allow_header = os.environ.get("ALLOW_TENANT_HEADER", "false").strip().lower() == "true"
    if environment == "local" and allow_header:
        headers = event.get("headers") or {}
        if isinstance(headers, dict):
            lower_headers = {str(k).lower(): v for k, v in headers.items()}
            for header_name in ("x-empresa", "x-tenant-id"):
                val = lower_headers.get(header_name)
                if isinstance(val, str) and val.strip():
                    return _validate_tenant_id(val.strip())

    raise TenantAuthorizationError("IAM principal is not authorized for any tenant")


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """AWS Lambda entrypoint for GET /reportes."""
    request_id = getattr(context, "aws_request_id", None) or str(uuid.uuid4())
    generated_at_utc = datetime.now(timezone.utc).isoformat()

    bucket_name = os.environ.get("S3_BUCKET", "").strip()
    table_name = os.environ.get("DDB_TABLE", "wc-results").strip()
    if not bucket_name:
        return _json_response(
            503,
            {
                "request_id": request_id,
                "error": "CONFIG_ERROR",
                "cause": "S3_BUCKET environment variable is not configured",
            },
        )

    query_params = event.get("queryStringParameters") or {}
    day = str(
        query_params.get("day") or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    ).strip()
    if not DAY_PATTERN.match(day):
        return _json_response(
            400,
            {
                "request_id": request_id,
                "error": "INVALID_DAY",
                "cause": "day must follow YYYY-MM-DD format",
            },
        )

    try:
        empresa = resolve_tenant(event)
    except TenantConfigError as exc:
        return _json_response(
            503,
            {
                "request_id": request_id,
                "error": "CONFIG_ERROR",
                "cause": str(exc),
            },
        )
    except TenantAuthorizationError as exc:
        return _json_response(
            403,
            {
                "request_id": request_id,
                "error": "UNAUTHORIZED_TENANT",
                "cause": str(exc),
            },
        )
    pk = f"TENANT#{empresa}#DAY#{day}"
    s3_report_key = f"reports/{empresa}/{day}/reporte.json"

    try:
        ddb_client = _build_aws_client("dynamodb")
        response = ddb_client.query(
            TableName=table_name,
            KeyConditionExpression="PK = :pk",
            ExpressionAttributeValues={":pk": {"S": pk}},
            Limit=QUERY_LIMIT,
        )
    except Exception as exc:
        logger.exception("DynamoDB query failed for request_id=%s", request_id)
        return _json_response(
            503,
            {
                "request_id": request_id,
                "empresa": empresa,
                "day": day,
                "error": "STORAGE_ERROR",
                "cause": str(exc),
            },
        )

    items = response.get("Items", [])
    truncated = "LastEvaluatedKey" in response
    count = len(items)

    ranges = [float(item["range_c"]["N"]) for item in items if "range_c" in item]
    avg_range_c = round(sum(ranges) / count, 2) if count > 0 else 0.0
    within_3c_count = sum(1 for r in ranges if r <= CONSENSUS_THRESHOLD_C)
    within_3c_ratio = round(within_3c_count / count, 4) if count > 0 else 0.0
    partial_coverage_count = sum(
        1 for item in items if item.get("partial_coverage", {}).get("BOOL", False)
    )

    report = {
        "request_id": request_id,
        "empresa": empresa,
        "day": day,
        "generated_at_utc": generated_at_utc,
        "count": count,
        "limit": QUERY_LIMIT,
        "truncated": truncated,
        "avg_range_c": avg_range_c,
        "within_3c_count": within_3c_count,
        "within_3c_ratio": within_3c_ratio,
        "partial_coverage_count": partial_coverage_count,
        "s3_report_key": s3_report_key,
    }

    try:
        s3_client = _build_aws_client("s3")
        s3_client.put_object(
            Bucket=bucket_name,
            Key=s3_report_key,
            Body=json.dumps(report).encode("utf-8"),
            ContentType="application/json",
        )
    except Exception as exc:
        logger.exception("S3 put_object failed for request_id=%s", request_id)
        return _json_response(
            503,
            {
                "request_id": request_id,
                "empresa": empresa,
                "day": day,
                "error": "STORAGE_ERROR",
                "cause": str(exc),
            },
        )

    return _json_response(200, report)
