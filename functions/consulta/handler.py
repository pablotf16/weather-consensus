"""Lambda Consulta handler for WeatherConsensus (Hito 3).

Handles synchronous POST /consultas requests from API Gateway HTTP API (AWS_IAM):
1. Derives tenant (empresa) from IAM authorizer context.
2. Queries 3 weather sources in parallel (fixture or live) with a 2s timeout.
3. Computes median and range if >= 2 sources succeed; otherwise returns 503.
4. Persists raw payload to S3 and compact summary (<= 1 KB) to DynamoDB.
"""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
import statistics
import time
from typing import Any
import urllib.request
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
SOURCE_KEYS = ("source_1", "source_2", "source_3")
CONSENSUS_THRESHOLD_C = 3.0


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


def _parse_body(event: dict[str, Any]) -> dict[str, Any]:
    """Decode and parse JSON request body from API Gateway event."""
    raw_body = event.get("body")
    if raw_body is None or raw_body == "":
        return {}
    if event.get("isBase64Encoded"):
        raw_body = base64.b64decode(raw_body).decode("utf-8")
    if isinstance(raw_body, dict):
        return raw_body
    parsed = json.loads(raw_body)
    if not isinstance(parsed, dict):
        raise ValueError("Request body must be a JSON object")
    return parsed


def _resolve_fixtures_dir() -> Path:
    """Locate fixtures directory in Lambda package or repository root."""
    env_dir = os.environ.get("FIXTURES_DIR")
    if env_dir:
        return Path(env_dir)
    local_dir = Path(__file__).resolve().parent / "fixtures"
    if local_dir.is_dir():
        return local_dir
    return Path(__file__).resolve().parents[2] / "fixtures"


def _parse_fail_sources(body: dict[str, Any]) -> set[str]:
    """Combine FAIL_SOURCES env var and optional request fail_sources field."""
    failed: set[str] = set()
    env_raw = os.environ.get("FAIL_SOURCES", "")
    for item in env_raw.split(","):
        if item.strip():
            failed.add(item.strip().lower())

    body_fail = body.get("fail_sources")
    if isinstance(body_fail, str):
        for item in body_fail.split(","):
            if item.strip():
                failed.add(item.strip().lower())
    elif isinstance(body_fail, list):
        for item in body_fail:
            if str(item).strip():
                failed.add(str(item).strip().lower())
    return failed


def _fetch_fixture_source(
    source_key: str,
    fixture_data: dict[str, Any],
    fail_sources: set[str],
) -> dict[str, Any]:
    """Read a single source reading from fixture JSON or raise simulated failure."""
    sources = fixture_data.get("sources", {})
    if source_key not in sources:
        raise KeyError(f"Missing {source_key} in fixture")

    entry = sources[source_key]
    provider = str(entry.get("provider", source_key))
    if source_key.lower() in fail_sources or provider.lower() in fail_sources:
        raise RuntimeError(f"Simulated failure for {source_key} ({provider})")

    temp = float(entry["temperature_c"])
    return {
        "source": source_key,
        "provider": provider,
        "temperature_c": temp,
    }


def _fetch_live_source(source_key: str, deadline: float) -> dict[str, Any]:
    """Fetch a single source temperature over HTTP JSON within the remaining deadline."""
    env_key = f"{source_key.upper()}_URL"
    url = os.environ.get(env_key, "").strip()
    if not url:
        raise RuntimeError(f"Missing {env_key} for live adapter")

    remaining = max(0.05, deadline - time.monotonic())
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=remaining) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    if "temperature_c" in data:
        temp = float(data["temperature_c"])
    elif isinstance(data.get("current"), dict) and "temperature_2m" in data["current"]:
        temp = float(data["current"]["temperature_2m"])
    else:
        raise ValueError(f"Unsupported payload format from {source_key}")

    provider = str(data.get("provider", source_key))
    return {
        "source": source_key,
        "provider": provider,
        "temperature_c": temp,
    }


def _query_sources_parallel(
    adapter: str,
    case_name: str,
    fail_sources: set[str],
    timeout_seconds: float,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Query all 3 weather sources concurrently under a single global deadline."""
    fixture_data: dict[str, Any] = {}
    if adapter == "fixture":
        fixture_path = _resolve_fixtures_dir() / f"case_{case_name.lower()}.json"
        if not fixture_path.is_file():
            raise FileNotFoundError(f"Fixture not found: {fixture_path}")
        fixture_data = json.loads(fixture_path.read_text(encoding="utf-8"))

    deadline = time.monotonic() + timeout_seconds
    readings: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []

    executor = ThreadPoolExecutor(max_workers=len(SOURCE_KEYS))
    try:
        future_to_source: dict[Any, str] = {}
        for source_key in SOURCE_KEYS:
            if adapter == "fixture":
                fut = executor.submit(
                    _fetch_fixture_source, source_key, fixture_data, fail_sources
                )
            else:
                fut = executor.submit(_fetch_live_source, source_key, deadline)
            future_to_source[fut] = source_key

        remaining = max(0.0, deadline - time.monotonic())
        done, not_done = wait(future_to_source.keys(), timeout=remaining)

        for fut in done:
            source_key = future_to_source[fut]
            try:
                readings.append(fut.result())
            except Exception as exc:
                errors.append({"source": source_key, "error": str(exc)})

        for fut in not_done:
            source_key = future_to_source[fut]
            fut.cancel()
            errors.append(
                {"source": source_key, "error": f"Timeout after {timeout_seconds}s"}
            )
    finally:
        executor.shutdown(wait=False, cancel_futures=True)

    return readings, errors


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """AWS Lambda entrypoint for POST /consultas."""
    request_id = str(uuid.uuid4())
    timestamp_utc = datetime.now(timezone.utc).isoformat()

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

    try:
        body = _parse_body(event)
    except Exception as exc:
        return _json_response(
            400,
            {
                "request_id": request_id,
                "error": "INVALID_REQUEST",
                "cause": f"Invalid JSON body: {exc}",
            },
        )

    case_name = str(body.get("case", "A")).strip().upper()
    day = str(body.get("day") or datetime.now(timezone.utc).strftime("%Y-%m-%d")).strip()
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
    adapter = os.environ.get("WEATHER_ADAPTER", "fixture").strip().lower()
    timeout_seconds = float(os.environ.get("SOURCE_TIMEOUT_SECONDS", "2.0"))
    fail_sources = _parse_fail_sources(body)

    try:
        readings, errors = _query_sources_parallel(
            adapter=adapter,
            case_name=case_name,
            fail_sources=fail_sources,
            timeout_seconds=timeout_seconds,
        )
    except Exception as exc:
        return _json_response(
            400,
            {
                "request_id": request_id,
                "error": "INVALID_CASE",
                "cause": str(exc),
            },
        )

    if len(readings) < 2:
        return _json_response(
            503,
            {
                "request_id": request_id,
                "empresa": empresa,
                "day": day,
                "error": "INSUFFICIENT_SOURCES",
                "cause": f"Only {len(readings)} of {len(SOURCE_KEYS)} sources responded validly (minimum 2 required)",
                "sources_valid": len(readings),
                "readings": readings,
                "errors": errors,
            },
        )

    temps = [r["temperature_c"] for r in readings]
    median_c = round(statistics.median(temps), 2)
    range_c = round(max(temps) - min(temps), 2)
    partial_coverage = len(readings) < len(SOURCE_KEYS)
    coverage = "partial" if partial_coverage else "complete"
    within_threshold = range_c <= CONSENSUS_THRESHOLD_C
    s3_raw_key = f"raw/{empresa}/{day}/{request_id}.json"

    raw_payload = {
        "request_id": request_id,
        "empresa": empresa,
        "day": day,
        "timestamp_utc": timestamp_utc,
        "adapter": adapter,
        "case": case_name,
        "coverage": coverage,
        "partial_coverage": partial_coverage,
        "sources_total": len(SOURCE_KEYS),
        "sources_valid": len(readings),
        "consensus": {
            "median_c": median_c,
            "range_c": range_c,
            "within_threshold": within_threshold,
        },
        "readings": readings,
        "errors": errors,
    }

    pk = f"TENANT#{empresa}#DAY#{day}"
    summary_plain = {
        "PK": pk,
        "SK": request_id,
        "empresa": empresa,
        "day": day,
        "request_id": request_id,
        "timestamp_utc": timestamp_utc,
        "median_c": median_c,
        "range_c": range_c,
        "sources_valid": len(readings),
        "partial_coverage": partial_coverage,
        "within_threshold": within_threshold,
        "s3_raw_key": s3_raw_key,
    }

    ddb_item = {
        "PK": {"S": pk},
        "SK": {"S": request_id},
        "empresa": {"S": empresa},
        "day": {"S": day},
        "request_id": {"S": request_id},
        "timestamp_utc": {"S": timestamp_utc},
        "median_c": {"N": str(median_c)},
        "range_c": {"N": str(range_c)},
        "sources_valid": {"N": str(len(readings))},
        "partial_coverage": {"BOOL": partial_coverage},
        "within_threshold": {"BOOL": within_threshold},
        "s3_raw_key": {"S": s3_raw_key},
    }

    try:
        s3_client = _build_aws_client("s3")
        s3_client.put_object(
            Bucket=bucket_name,
            Key=s3_raw_key,
            Body=json.dumps(raw_payload).encode("utf-8"),
            ContentType="application/json",
        )

        ddb_client = _build_aws_client("dynamodb")
        ddb_client.put_item(TableName=table_name, Item=ddb_item)
    except Exception as exc:
        logger.exception("Storage failure for request_id=%s", request_id)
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

    return _json_response(
        200,
        {
            "request_id": request_id,
            "empresa": empresa,
            "day": day,
            "s3_raw_key": s3_raw_key,
            "summary": summary_plain,
            "raw": raw_payload,
        },
    )
