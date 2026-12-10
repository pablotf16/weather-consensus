"""Unit tests for strict assertions in scripts/test_flow.py."""

from __future__ import annotations

import importlib.util
import contextlib
import io
import json
import math
import os
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

ROOT_DIR = Path(__file__).resolve().parents[1]


def _load_test_flow():
    spec = importlib.util.spec_from_file_location(
        "test_flow", str(ROOT_DIR / "scripts" / "test_flow.py")
    )
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


test_flow = _load_test_flow()


class TestFlowAssertions(unittest.TestCase):
    def test_live_cli_matches_backend_without_fixture_controls(self) -> None:
        spec = importlib.util.spec_from_file_location("live_consulta", ROOT_DIR / "functions/consulta/handler.py")
        handler = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(handler)
        target = "2026-12-15T15:00:00Z"
        requests = []
        def invoke(**kwargs):
            payload = kwargs["body_dict"]
            requests.append(payload)
            event = {"body": json.dumps(payload), "requestContext": {"authorizer": {"iam": {
                "userArn": "arn:aws:iam::123456789012:user/acme",
            }}}}
            response = handler.lambda_handler(event, None)
            return response["statusCode"], json.loads(response["body"]), 1.0
        def urlopen(request, timeout):
            payload = {"temperature_c": 27.5, "target_time_utc": (
                "2026-12-14T15:00:00Z" if request.full_url.endswith("/1") else target
            )}
            response = MagicMock()
            response.__enter__.return_value.read.return_value = json.dumps(payload).encode()
            return response
        env = {
            "WEATHER_ADAPTER": "live", "ENVIRONMENT": "aws", "S3_BUCKET": "test",
            "TENANT_MAP_JSON": json.dumps({"arn:aws:iam::123456789012:user/acme": "acme"}),
            **{f"SOURCE_{i}_URL": f"https://weather.invalid/{i}" for i in (1, 2, 3)},
        }
        with patch.dict(os.environ, env), patch.object(handler.urllib.request, "urlopen", side_effect=urlopen), patch.object(
            handler, "_build_aws_client", return_value=MagicMock(),
        ), patch.object(test_flow, "signed_request", side_effect=invoke), patch.object(
            test_flow, "_read_terraform_outputs", return_value={},
        ), contextlib.redirect_stdout(io.StringIO()):
            code = test_flow.main([
                "--env", "aws", "--live", "--lat", "-33.45", "--lon", "-70.66",
                "--target-time-utc", target, "--api-endpoint", "https://api.invalid", "--skip-verify",
            ])
        self.assertEqual(code, 0)
        self.assertEqual(requests, [{"lat": -33.45, "lon": -70.66, "target_time_utc": target}])

    def test_live_cli_rejects_invalid_coordinates_and_failure_controls(self) -> None:
        base = ["--live", "--api-endpoint", "https://api.invalid", "--skip-verify"]
        for args in (
            [], ["--lat", "-33.4"], ["--lat", "nan", "--lon", "-70.6"],
            ["--lat", "-33.4", "--lon", "181"],
            ["--lat", "-33.4", "--lon", "-70.6", "--fail-sources", "source_1"],
        ):
            with patch.object(test_flow, "signed_request") as request:
                self.assertEqual(test_flow.main(base + args), 2)
                request.assert_not_called()

    def _report_exit(self, report: dict, expect_abc: bool = False) -> int:
        argv = ["--env", "local", "--report", "--api-endpoint", "http://fake", "--skip-verify"]
        if expect_abc:
            argv.append("--expect-abc-report")
        with patch.object(test_flow, "signed_request", return_value=(200, report, 10.0)):
            return test_flow.main(argv)

    def test_abc_report_and_empty_report_pass(self) -> None:
        report = {
            "count": 3, "avg_range_c": 4.67, "within_3c_count": 2,
            "within_3c_ratio": 0.6667, "partial_coverage_count": 0,
            "truncated": False, "s3_report_key": "reports/acme/day/reporte.json",
        }
        self.assertEqual(self._report_exit(report, expect_abc=True), 0)
        empty = dict(report, count=0, avg_range_c=0, within_3c_count=0, within_3c_ratio=0)
        self.assertEqual(self._report_exit(empty), 0)
        self.assertEqual(self._report_exit(empty, expect_abc=True), 1)

    def test_report_rejects_invalid_counts_numbers_and_ratios(self) -> None:
        report = {
            "count": 3, "avg_range_c": 4.67, "within_3c_count": 2,
            "within_3c_ratio": 0.6667, "partial_coverage_count": 0,
            "truncated": False, "s3_report_key": "reports/acme/day/reporte.json",
        }
        changes = (
            {"within_3c_count": 900, "avg_range_c": -999, "within_3c_ratio": 0.5},
            {"count": -1}, {"count": True}, {"count": "3"},
            {"within_3c_count": -1}, {"partial_coverage_count": 4},
            {"within_3c_ratio": 0.5}, {"within_3c_ratio": math.nan},
            {"avg_range_c": math.inf}, {"avg_range_c": -1},
            {"avg_range_c": "invalid"}, {"truncated": "false"}, {"s3_report_key": ""},
        )
        for change in changes:
            with self.subTest(change=change):
                self.assertEqual(self._report_exit(dict(report, **change)), 1)
        missing = dict(report)
        del missing["within_3c_ratio"]
        self.assertEqual(self._report_exit(missing), 1)

    def test_abc_report_rejects_plausible_but_wrong_aggregate_and_extra_records(self) -> None:
        report = {
            "count": 3, "avg_range_c": 4.67, "within_3c_count": 2,
            "within_3c_ratio": 0.6667, "partial_coverage_count": 0,
            "truncated": False, "s3_report_key": "reports/acme/day/reporte.json",
        }
        changes = (
            {"avg_range_c": 5.0},
            {"within_3c_count": 1, "within_3c_ratio": 0.3333},
            {"count": 4, "within_3c_ratio": 0.5},
            {"truncated": True}, {"partial_coverage_count": 1},
        )
        for change in changes:
            with self.subTest(change=change):
                self.assertEqual(self._report_exit(dict(report, **change), expect_abc=True), 1)

    def test_fail_two_sources_rejects_403_and_accepts_503(self) -> None:
        argv = [
            "--env",
            "local",
            "--case",
            "A",
            "--fail-sources",
            "source_1,source_2",
            "--api-endpoint",
            "http://fake",
            "--skip-verify",
        ]
        with patch.object(
            test_flow,
            "signed_request",
            return_value=(403, {"error": "UNAUTHORIZED_TENANT"}, 12.0),
        ):
            self.assertEqual(test_flow.main(argv), 1)

        with patch.object(
            test_flow,
            "signed_request",
            return_value=(
                503,
                {
                    "request_id": "req-1",
                    "error": "INSUFFICIENT_SOURCES",
                    "cause": "Only 1 of 3 sources responded",
                },
                12.0,
            ),
        ):
            self.assertEqual(test_flow.main(argv), 0)

    def test_fail_one_source_requires_200_with_partial_coverage(self) -> None:
        argv = [
            "--env",
            "local",
            "--case",
            "A",
            "--fail-sources",
            "source_1",
            "--api-endpoint",
            "http://fake",
            "--skip-verify",
        ]
        with patch.object(
            test_flow,
            "signed_request",
            return_value=(503, {"error": "INSUFFICIENT_SOURCES"}, 10.0),
        ):
            self.assertEqual(test_flow.main(argv), 1)

        with patch.object(
            test_flow,
            "signed_request",
            return_value=(
                200,
                {
                    "request_id": "req-2",
                    "summary": {
                        "sources_valid": 2,
                        "partial_coverage": True,
                    },
                },
                10.0,
            ),
        ):
            self.assertEqual(test_flow.main(argv), 0)


if __name__ == "__main__":
    unittest.main()
