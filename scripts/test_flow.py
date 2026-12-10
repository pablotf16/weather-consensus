#!/usr/bin/env python3
"""End-to-end SigV4 verification script for WeatherConsensus (local & AWS).

Examples:
    python3 scripts/test_flow.py --env local --case A
    python3 scripts/test_flow.py --env local --case B
    python3 scripts/test_flow.py --env local --case C
    python3 scripts/test_flow.py --env local --report
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

ROOT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_MINISTACK_ENDPOINT = "http://localhost:4566"
EXPECTED_CASES: dict[str, tuple[float, float, bool]] = {
    "A": (20.0, 3.0, True),
    "B": (19.0, 2.0, True),
    "C": (20.0, 9.0, False),
}


def _load_boto_modules() -> tuple[Any, Any, Any, Any, Any]:
    """Import boto3 and botocore SigV4 helpers lazily."""
    try:
        import boto3
        from botocore.auth import SigV4Auth
        from botocore.awsrequest import AWSRequest
        from botocore.config import Config
        from botocore.credentials import Credentials
    except ImportError as exc:
        print(
            "Error: boto3/botocore is required to run SigV4 requests. "
            "Install dev dependencies with: pip install -r requirements-dev.txt",
            file=sys.stderr,
        )
        raise SystemExit(1) from exc

    return boto3, SigV4Auth, AWSRequest, Config, Credentials


def _read_terraform_outputs(env: str) -> dict[str, Any]:
    """Read Terraform outputs from infra/envs/<env>."""
    env_dir = ROOT_DIR / "infra" / "envs" / env
    if not env_dir.is_dir():
        return {}
    try:
        proc = subprocess.run(
            ["terraform", f"-chdir={env_dir}", "output", "-json"],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return {}
        raw = json.loads(proc.stdout)
        return {k: v.get("value") for k, v in raw.items() if isinstance(v, dict)}
    except OSError:
        return {}


def _get_credentials(env: str, region: str) -> Any:
    """Resolve AWS credentials (dummy test/test fallback for local MiniStack)."""
    boto3, _, _, _, Credentials = _load_boto_modules()
    session = boto3.Session(region_name=region)
    creds = session.get_credentials()
    if creds is not None:
        return creds.get_frozen_credentials()
    if env == "local":
        return Credentials("test", "test")
    raise RuntimeError(
        "No AWS credentials found. Configure AWS CLI or environment variables."
    )


def _build_aws_client(service: str, env: str, region: str, endpoint_url: str | None) -> Any:
    """Create a boto3 client for S3 or DynamoDB verification."""
    boto3, _, _, Config, _ = _load_boto_modules()
    kwargs: dict[str, Any] = {"region_name": region}
    if endpoint_url:
        kwargs["endpoint_url"] = endpoint_url
    if env == "local":
        kwargs["aws_access_key_id"] = os.environ.get("AWS_ACCESS_KEY_ID", "test")
        kwargs["aws_secret_access_key"] = os.environ.get("AWS_SECRET_ACCESS_KEY", "test")
    if service == "s3" and endpoint_url:
        kwargs["config"] = Config(s3={"addressing_style": "path"})
    return boto3.client(service, **kwargs)


def signed_request(
    method: str,
    url: str,
    env: str,
    region: str,
    body_dict: dict[str, Any] | None = None,
    tenant_header: str | None = None,
) -> tuple[int, dict[str, Any], float]:
    """Send an AWS SigV4-signed HTTP request and measure latency in milliseconds."""
    _, SigV4Auth, AWSRequest, _, _ = _load_boto_modules()
    credentials = _get_credentials(env, region)

    data_bytes: bytes | None = None
    headers: dict[str, str] = {"Accept": "application/json"}
    if body_dict is not None:
        data_bytes = json.dumps(body_dict).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if tenant_header:
        headers["x-empresa"] = tenant_header

    aws_req = AWSRequest(method=method, url=url, data=data_bytes, headers=headers)
    SigV4Auth(credentials, "execute-api", region).add_auth(aws_req)

    req = urllib.request.Request(
        url=url,
        data=data_bytes,
        headers=dict(aws_req.headers),
        method=method,
    )

    start = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            status = resp.status
            raw_body = resp.read().decode("utf-8")
    except urllib.error.HTTPError as err:
        status = err.code
        raw_body = err.read().decode("utf-8")
    latency_ms = round((time.perf_counter() - start) * 1000, 2)

    try:
        parsed_body = json.loads(raw_body) if raw_body else {}
    except json.JSONDecodeError:
        parsed_body = {"raw_body": raw_body}

    return status, parsed_body, latency_ms


def _verify_consulta(
    s3_client: Any,
    ddb_client: Any,
    bucket: str,
    table: str,
    body: dict[str, Any],
) -> bool:
    """Verify S3 raw object and DynamoDB summary item exist."""
    ok = True
    s3_key = body.get("s3_raw_key")
    summary = body.get("summary") or {}
    pk = summary.get("PK")
    sk = summary.get("SK")

    if not s3_key:
        print("[FAIL] S3 verification skipped: missing s3_raw_key in response")
        ok = False
    else:
        try:
            s3_client.head_object(Bucket=bucket, Key=s3_key)
            print(f"[OK]   S3 object exists: s3://{bucket}/{s3_key}")
        except Exception as exc:
            print(f"[FAIL] S3 object check failed (s3://{bucket}/{s3_key}): {exc}")
            ok = False

    if not pk or not sk:
        print("[FAIL] DynamoDB verification skipped: missing PK/SK in summary")
        ok = False
    else:
        try:
            res = ddb_client.get_item(
                TableName=table,
                Key={"PK": {"S": pk}, "SK": {"S": sk}},
            )
            if "Item" in res:
                print(f"[OK]   DynamoDB item exists: PK={pk}, SK={sk}")
            else:
                print(f"[FAIL] DynamoDB item not found: PK={pk}, SK={sk}")
                ok = False
        except Exception as exc:
            print(f"[FAIL] DynamoDB check failed: {exc}")
            ok = False

    return ok


def _verify_reporte(s3_client: Any, bucket: str, body: dict[str, Any]) -> bool:
    """Verify S3 report object exists."""
    s3_key = body.get("s3_report_key")
    if not s3_key:
        print("[FAIL] S3 verification skipped: missing s3_report_key in response")
        return False
    try:
        s3_client.head_object(Bucket=bucket, Key=s3_key)
        print(f"[OK]   S3 report exists: s3://{bucket}/{s3_key}")
        return True
    except Exception as exc:
        print(f"[FAIL] S3 report check failed (s3://{bucket}/{s3_key}): {exc}")
        return False


def _check_report(body: dict[str, Any], minimum_count: int, expect_abc: bool) -> bool:
    """Check report invariants and, optionally, the isolated A/B/C demo results."""
    required = (
        "count", "avg_range_c", "within_3c_count", "within_3c_ratio",
        "partial_coverage_count", "truncated", "s3_report_key",
    )
    missing = [key for key in required if key not in body]
    if missing:
        print(f"[FAIL] Missing report fields: {missing}")
        return False
    for key in ("count", "within_3c_count", "partial_coverage_count"):
        if type(body[key]) is not int or body[key] < 0:
            print(f"[FAIL] {key} must be a non-negative integer")
            return False
    count = body["count"]
    if count < minimum_count or any(
        body[key] > count for key in ("within_3c_count", "partial_coverage_count")
    ):
        print("[FAIL] Report counts are inconsistent or below the expected minimum")
        return False
    for key in ("avg_range_c", "within_3c_ratio"):
        value = body[key]
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            print(f"[FAIL] {key} must be a finite non-negative number")
            return False
    expected_ratio = round(body["within_3c_count"] / count, 4) if count else 0.0
    if body["within_3c_ratio"] != expected_ratio or (count == 0 and body["avg_range_c"] != 0):
        print("[FAIL] Report averages or ratios are inconsistent with its counts")
        return False
    if type(body["truncated"]) is not bool or not isinstance(body["s3_report_key"], str) or not body["s3_report_key"]:
        print("[FAIL] Invalid truncation flag or S3 report key")
        return False
    if expect_abc:
        expected = {
            "count": 3, "avg_range_c": 4.67, "within_3c_count": 2,
            "within_3c_ratio": 0.6667, "partial_coverage_count": 0, "truncated": False,
        }
        if any(body[key] != value for key, value in expected.items()):
            print(f"[FAIL] Expected isolated A/B/C report: {expected}")
            return False
    return True


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Send SigV4-signed requests to WeatherConsensus API and verify S3/DynamoDB."
    )
    parser.add_argument(
        "--env",
        choices=("local", "aws"),
        default="local",
        help="Target environment (default: local)",
    )
    consulta = parser.add_mutually_exclusive_group()
    consulta.add_argument(
        "--case",
        choices=("A", "B", "C", "a", "b", "c"),
        help="Run POST /consultas for fixture case A, B, or C",
    )
    consulta.add_argument(
        "--live", action="store_true",
        help="Run POST /consultas without fixture controls; requires --lat and --lon",
    )
    parser.add_argument(
        "--report",
        action="store_true",
        help="Run GET /reportes for the selected day",
    )
    parser.add_argument(
        "--day",
        default=None,
        help="Target day in YYYY-MM-DD format (default: API target time, or today UTC for reports)",
    )
    parser.add_argument(
        "--fail-sources",
        default="",
        help="Optional comma-separated sources to fail (e.g. source_1 or source_1,source_2)",
    )
    parser.add_argument("--api-endpoint", default="", help="Override API Gateway base URL")
    parser.add_argument("--bucket", default="", help="Override S3 bucket name")
    parser.add_argument("--table", default="", help="Override DynamoDB table name")
    parser.add_argument("--region", default="us-east-1", help="AWS region (default: us-east-1)")
    parser.add_argument(
        "--aws-endpoint-url",
        default="",
        help="Override AWS SDK endpoint URL (default in local: http://localhost:4566)",
    )
    parser.add_argument(
        "--tenant",
        default="",
        help="Optional x-empresa header for local requests without IAM userArn",
    )
    parser.add_argument(
        "--skip-verify",
        action="store_true",
        help="Skip S3/DynamoDB existence verification after HTTP response",
    )
    parser.add_argument(
        "--expected-status",
        type=int,
        default=None,
        help="Expected HTTP status code for POST /consultas (inferred if omitted)",
    )
    parser.add_argument(
        "--expected-min-count",
        type=int,
        default=0,
        help="Minimum expected record count for GET /reportes (default: 0)",
    )
    parser.add_argument(
        "--expect-abc-report",
        action="store_true",
        help="Require exactly the A/B/C report (3 records, average range 4.67, ratio 0.6667); use an isolated day",
    )
    parser.add_argument("--lat", type=float, default=None, help="Latitude (-90 to 90)")
    parser.add_argument("--lon", type=float, default=None, help="Longitude (-180 to 180)")
    parser.add_argument(
        "--target-time-utc",
        default="",
        help="Optional target hour in ISO-8601 UTC/offset format (e.g. 2026-12-15T15:00:00Z)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not args.case and not args.live and not args.report:
        print("Error: specify --case {A,B,C}, --live and/or --report", file=sys.stderr)
        return 2
    if args.expect_abc_report and not args.report:
        print("Error: --expect-abc-report requires --report", file=sys.stderr)
        return 2
    if (args.lat is None) != (args.lon is None) or (args.live and args.lat is None):
        print("Error: provide both --lat and --lon; both are required for --live", file=sys.stderr)
        return 2
    if args.lat is not None and not (-90 <= args.lat <= 90 and -180 <= args.lon <= 180):
        print("Error: coordinates must be finite and within latitude/longitude bounds", file=sys.stderr)
        return 2
    if args.live and args.fail_sources:
        print("Error: --fail-sources is only allowed with fixture cases", file=sys.stderr)
        return 2
    day = args.day or datetime.now(timezone.utc).strftime("%Y-%m-%d")

    tf_outputs = _read_terraform_outputs(args.env)
    api_endpoint = (args.api_endpoint or tf_outputs.get("api_endpoint") or "").rstrip("/")
    bucket = args.bucket or tf_outputs.get("s3_bucket_name") or (
        "wc-data-local" if args.env == "local" else ""
    )
    table = args.table or tf_outputs.get("ddb_table_name") or "wc-results"
    aws_endpoint_url = (
        args.aws_endpoint_url
        or (DEFAULT_MINISTACK_ENDPOINT if args.env == "local" else "")
        or None
    )

    if not api_endpoint:
        print(
            f"Error: could not resolve api_endpoint from Terraform outputs for env={args.env}. "
            "Deploy Terraform first or pass --api-endpoint.",
            file=sys.stderr,
        )
        return 1

    s3_client = None
    ddb_client = None
    if not args.skip_verify:
        s3_client = _build_aws_client("s3", args.env, args.region, aws_endpoint_url)
        ddb_client = _build_aws_client("dynamodb", args.env, args.region, aws_endpoint_url)

    all_ok = True

    if args.case or args.live:
        case_upper = args.case.upper() if args.case else None
        failed_sources = {
            s.strip().lower() for s in args.fail_sources.split(",") if s.strip()
        }
        expected_status = (
            args.expected_status
            if args.expected_status is not None
            else (503 if len(failed_sources) >= 2 else 200)
        )

        payload: dict[str, Any] = {}
        if args.case:
            payload["case"] = case_upper
        if args.day:
            payload["day"] = args.day
        if args.fail_sources:
            payload["fail_sources"] = args.fail_sources
        if args.lat is not None and args.lon is not None:
            payload["lat"] = args.lat
            payload["lon"] = args.lon
        if args.target_time_utc:
            payload["target_time_utc"] = args.target_time_utc

        url = f"{api_endpoint}/consultas"
        status, body, latency_ms = signed_request(
            method="POST",
            url=url,
            env=args.env,
            region=args.region,
            body_dict=payload,
            tenant_header=args.tenant or None,
        )
        mode = "live" if args.live else f"case={case_upper}"
        print(f"=== POST /consultas ({mode}) ===")
        print(f"HTTP Status : {status} (expected {expected_status})")
        print(f"Request ID  : {body.get('request_id', 'N/A')}")
        print(f"Latency     : {latency_ms} ms")
        print(json.dumps(body, indent=2, ensure_ascii=False))

        if status != expected_status:
            print(f"[FAIL] Expected HTTP {expected_status}, got {status}")
            all_ok = False
        elif status == 200:
            summary = body.get("summary") or {}
            valid = summary.get("sources_valid")
            expected_valid = 3 - len(failed_sources)
            valid_count_ok = type(valid) is int and (
                2 <= valid <= 3 if args.live else valid == expected_valid
            )
            if not valid_count_ok:
                print(
                    f"[FAIL] Invalid sources_valid={valid} for {mode}"
                )
                all_ok = False
            if valid_count_ok and summary.get("partial_coverage") != (valid < 3):
                print(
                    f"[FAIL] Expected partial_coverage={valid < 3}, got {summary.get('partial_coverage')}"
                )
                all_ok = False
            if args.case and not failed_sources and case_upper in EXPECTED_CASES:
                exp_med, exp_rng, exp_thr = EXPECTED_CASES[case_upper]
                if (
                    summary.get("median_c") != exp_med
                    or summary.get("range_c") != exp_rng
                    or summary.get("within_threshold") != exp_thr
                ):
                    print(
                        f"[FAIL] Case {case_upper} mismatch: expected ({exp_med}, {exp_rng}, {exp_thr}), "
                        f"got ({summary.get('median_c')}, {summary.get('range_c')}, {summary.get('within_threshold')})"
                    )
                    all_ok = False
            day = body.get("day") or day
            if summary and len(json.dumps(summary).encode("utf-8")) > 1024:
                print("[FAIL] DynamoDB summary exceeds 1024 bytes")
                all_ok = False
            raw = body.get("raw")
            if isinstance(raw, dict):
                if not raw.get("retrieved_at_utc"):
                    print("[FAIL] Missing raw.retrieved_at_utc")
                    all_ok = False
                for reading in raw.get("readings") or []:
                    if not reading.get("retrieved_at_utc") or "issued_at_utc" not in reading:
                        print("[FAIL] Reading missing retrieved_at_utc or issued_at_utc key")
                        all_ok = False

            if not args.skip_verify and s3_client and ddb_client:
                if not bucket:
                    print("[FAIL] S3 bucket name not resolved; pass --bucket")
                    all_ok = False
                else:
                    all_ok = _verify_consulta(s3_client, ddb_client, bucket, table, body) and all_ok
        elif status == 503:
            if (
                body.get("error") != "INSUFFICIENT_SOURCES"
                or not body.get("request_id")
                or not body.get("cause")
            ):
                print("[FAIL] Expected INSUFFICIENT_SOURCES with request_id and cause on 503")
                all_ok = False

    if args.report:
        query = urllib.parse.urlencode({"day": day})
        url = f"{api_endpoint}/reportes?{query}"
        status, body, latency_ms = signed_request(
            method="GET",
            url=url,
            env=args.env,
            region=args.region,
            tenant_header=args.tenant or None,
        )
        print(f"=== GET /reportes (day={day}) ===")
        print(f"HTTP Status : {status} (expected 200)")
        print(f"Request ID  : {body.get('request_id', 'N/A')}")
        print(f"Latency     : {latency_ms} ms")
        print(json.dumps(body, indent=2, ensure_ascii=False))

        if status != 200:
            print(f"[FAIL] Expected HTTP 200 on GET /reportes, got {status}")
            all_ok = False
        else:
            all_ok = _check_report(body, args.expected_min_count, args.expect_abc_report) and all_ok

            if not args.skip_verify and s3_client:
                if not bucket:
                    print("[FAIL] S3 bucket name not resolved; pass --bucket")
                    all_ok = False
                else:
                    all_ok = _verify_reporte(s3_client, bucket, body) and all_ok

    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
