"""Unit tests for Lambda Consulta and Lambda Reporte handlers."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR / "functions" / "consulta"))
sys.path.insert(0, str(ROOT_DIR / "functions" / "reporte"))

import importlib.util


def _load_module(name: str, file_path: Path):
    spec = importlib.util.spec_from_file_location(name, str(file_path))
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


consulta_handler = _load_module(
    "consulta_handler", ROOT_DIR / "functions" / "consulta" / "handler.py"
)
reporte_handler = _load_module(
    "reporte_handler", ROOT_DIR / "functions" / "reporte" / "handler.py"
)


def _iam_event(user_arn: str = "arn:aws:iam::123456789012:user/acme") -> dict:
    return {
        "requestContext": {
            "authorizer": {
                "iam": {
                    "userArn": user_arn,
                }
            }
        }
    }


class TestConsultaHandler(unittest.TestCase):
    def setUp(self) -> None:
        self.env_patch = patch.dict(
            os.environ,
            {
                "S3_BUCKET": "wc-bucket-test",
                "DDB_TABLE": "wc-results",
                "WEATHER_ADAPTER": "fixture",
                "FIXTURES_DIR": str(ROOT_DIR / "fixtures"),
            },
            clear=False,
        )
        self.env_patch.start()
        os.environ.pop("FAIL_SOURCES", None)

    def tearDown(self) -> None:
        self.env_patch.stop()

    def _run_consulta(self, case_name: str, day: str = "2026-12-09", fail_sources: str = ""):
        s3_mock = MagicMock()
        ddb_mock = MagicMock()

        def client_factory(service_name: str):
            return s3_mock if service_name == "s3" else ddb_mock

        event = _iam_event()
        event["body"] = json.dumps({"case": case_name, "day": day})
        extra_env = {"FAIL_SOURCES": fail_sources} if fail_sources else {}
        with patch.dict(os.environ, extra_env, clear=False):
            with patch.object(consulta_handler, "_build_aws_client", side_effect=client_factory):
                resp = consulta_handler.lambda_handler(event, None)
        return resp, s3_mock, ddb_mock

    def test_case_a_consensus_limit(self) -> None:
        resp, s3_mock, ddb_mock = self._run_consulta("A", day="2026-12-09")
        self.assertEqual(resp["statusCode"], 200)
        body = json.loads(resp["body"])
        self.assertEqual(body["empresa"], "acme")
        self.assertEqual(body["summary"]["median_c"], 20.0)
        self.assertEqual(body["summary"]["range_c"], 3.0)
        self.assertTrue(body["summary"]["within_threshold"])
        self.assertFalse(body["summary"]["partial_coverage"])
        self.assertLessEqual(len(json.dumps(body["summary"]).encode("utf-8")), 1024)

        req_id = body["request_id"]
        self.assertEqual(body["s3_raw_key"], f"raw/acme/2026-12-09/{req_id}.json")
        self.assertEqual(body["summary"]["PK"], "TENANT#acme#DAY#2026-12-09")
        s3_mock.put_object.assert_called_once()
        ddb_mock.put_item.assert_called_once()

    def test_case_b_narrow_consensus(self) -> None:
        resp, _, _ = self._run_consulta("B")
        self.assertEqual(resp["statusCode"], 200)
        body = json.loads(resp["body"])
        self.assertEqual(body["summary"]["median_c"], 19.0)
        self.assertEqual(body["summary"]["range_c"], 2.0)
        self.assertTrue(body["summary"]["within_threshold"])

    def test_case_c_high_dispersion(self) -> None:
        resp, _, _ = self._run_consulta("C")
        self.assertEqual(resp["statusCode"], 200)
        body = json.loads(resp["body"])
        self.assertEqual(body["summary"]["median_c"], 20.0)
        self.assertEqual(body["summary"]["range_c"], 9.0)
        self.assertFalse(body["summary"]["within_threshold"])

    def test_one_source_fails_partial_coverage(self) -> None:
        resp, s3_mock, ddb_mock = self._run_consulta("A", fail_sources="source_1")
        self.assertEqual(resp["statusCode"], 200)
        body = json.loads(resp["body"])
        self.assertTrue(body["summary"]["partial_coverage"])
        self.assertEqual(body["summary"]["sources_valid"], 2)
        self.assertEqual(body["raw"]["coverage"], "partial")
        s3_mock.put_object.assert_called_once()
        ddb_mock.put_item.assert_called_once()

    def test_two_sources_fail_returns_503(self) -> None:
        resp, s3_mock, ddb_mock = self._run_consulta("A", fail_sources="source_1,source_2")
        self.assertEqual(resp["statusCode"], 503)
        body = json.loads(resp["body"])
        self.assertEqual(body["error"], "INSUFFICIENT_SOURCES")
        self.assertIn("request_id", body)
        self.assertIn("cause", body)
        s3_mock.put_object.assert_not_called()
        ddb_mock.put_item.assert_not_called()

    def test_storage_failure_returns_503(self) -> None:
        s3_mock = MagicMock()
        s3_mock.put_object.side_effect = RuntimeError("S3 unavailable")
        ddb_mock = MagicMock()

        def client_factory(service_name: str):
            return s3_mock if service_name == "s3" else ddb_mock

        event = _iam_event()
        event["body"] = json.dumps({"case": "A", "day": "2026-12-09"})
        with patch.object(consulta_handler, "_build_aws_client", side_effect=client_factory):
            resp = consulta_handler.lambda_handler(event, None)

        self.assertEqual(resp["statusCode"], 503)
        body = json.loads(resp["body"])
        self.assertEqual(body["error"], "STORAGE_ERROR")
        self.assertIn("request_id", body)
        self.assertIn("S3 unavailable", body["cause"])
        ddb_mock.put_item.assert_not_called()


class TestReporteHandler(unittest.TestCase):
    def setUp(self) -> None:
        self.env_patch = patch.dict(
            os.environ,
            {
                "S3_BUCKET": "wc-bucket-test",
                "DDB_TABLE": "wc-results",
            },
            clear=False,
        )
        self.env_patch.start()

    def tearDown(self) -> None:
        self.env_patch.stop()

    def test_report_with_three_items_and_truncation(self) -> None:
        ddb_mock = MagicMock()
        ddb_mock.query.return_value = {
            "Items": [
                {"range_c": {"N": "3.0"}, "partial_coverage": {"BOOL": False}},
                {"range_c": {"N": "2.0"}, "partial_coverage": {"BOOL": True}},
                {"range_c": {"N": "9.0"}, "partial_coverage": {"BOOL": False}},
            ],
            "LastEvaluatedKey": {"PK": {"S": "TENANT#acme#DAY#2026-12-09"}, "SK": {"S": "id3"}},
        }
        s3_mock = MagicMock()

        def client_factory(service_name: str):
            return s3_mock if service_name == "s3" else ddb_mock

        event = _iam_event()
        event["queryStringParameters"] = {"day": "2026-12-09"}
        with patch.object(reporte_handler, "_build_aws_client", side_effect=client_factory):
            resp = reporte_handler.lambda_handler(event, None)

        self.assertEqual(resp["statusCode"], 200)
        body = json.loads(resp["body"])
        self.assertEqual(body["count"], 3)
        self.assertTrue(body["truncated"])
        self.assertEqual(body["avg_range_c"], 4.67)
        self.assertEqual(body["within_3c_count"], 2)
        self.assertEqual(body["within_3c_ratio"], 0.6667)
        self.assertEqual(body["partial_coverage_count"], 1)
        self.assertEqual(body["s3_report_key"], "reports/acme/2026-12-09/reporte.json")
        s3_mock.put_object.assert_called_once()
        self.assertEqual(s3_mock.put_object.call_args.kwargs["Key"], "reports/acme/2026-12-09/reporte.json")

    def test_report_empty_day(self) -> None:
        ddb_mock = MagicMock()
        ddb_mock.query.return_value = {"Items": []}
        s3_mock = MagicMock()

        def client_factory(service_name: str):
            return s3_mock if service_name == "s3" else ddb_mock

        event = _iam_event()
        event["queryStringParameters"] = {"day": "2026-12-09"}
        with patch.object(reporte_handler, "_build_aws_client", side_effect=client_factory):
            resp = reporte_handler.lambda_handler(event, None)

        self.assertEqual(resp["statusCode"], 200)
        body = json.loads(resp["body"])
        self.assertEqual(body["count"], 0)
        self.assertFalse(body["truncated"])
        self.assertEqual(body["avg_range_c"], 0.0)
        self.assertEqual(body["within_3c_ratio"], 0.0)
        s3_mock.put_object.assert_called_once()

    def test_report_ddb_failure_returns_503(self) -> None:
        ddb_mock = MagicMock()
        ddb_mock.query.side_effect = RuntimeError("DynamoDB timeout")
        s3_mock = MagicMock()

        def client_factory(service_name: str):
            return s3_mock if service_name == "s3" else ddb_mock

        event = _iam_event()
        event["queryStringParameters"] = {"day": "2026-12-09"}
        with patch.object(reporte_handler, "_build_aws_client", side_effect=client_factory):
            resp = reporte_handler.lambda_handler(event, None)

        self.assertEqual(resp["statusCode"], 503)
        body = json.loads(resp["body"])
        self.assertEqual(body["error"], "STORAGE_ERROR")
        self.assertIn("request_id", body)
        self.assertIn("DynamoDB timeout", body["cause"])
        s3_mock.put_object.assert_not_called()


if __name__ == "__main__":
    unittest.main()
