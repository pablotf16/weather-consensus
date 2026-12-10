"""Unit tests for Lambda Consulta and Lambda Reporte handlers."""

from __future__ import annotations

from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import MagicMock, patch

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR / "functions" / "consulta"))
sys.path.insert(0, str(ROOT_DIR / "functions" / "reporte"))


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

DEFAULT_TENANT_MAP = {
    "arn:aws:iam::123456789012:user/acme": "acme",
    "arn:aws:iam::123456789012:user/acme.ops": "acme-dot-ops",
}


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


class TestTenantResolution(unittest.TestCase):
    def test_iam_role_authorizes_changing_sessions_in_both_handlers(self) -> None:
        for handler in (consulta_handler, reporte_handler):
            for role_path in ("WeatherClient", "team/weather/WeatherClient"):
                for partition in ("aws", "aws-us-gov"):
                    with self.subTest(handler=handler.__name__, path=role_path, partition=partition):
                        mapping = {f"arn:{partition}:iam::123456789012:role/{role_path}": "acme"}
                        with patch.dict(os.environ, {
                            "ENVIRONMENT": "aws", "ALLOW_TENANT_HEADER": "false",
                            "TENANT_MAP_JSON": json.dumps(mapping),
                        }):
                            for session in ("session-1", "session-2"):
                                event = _iam_event(
                                    f"arn:{partition}:sts::123456789012:assumed-role/WeatherClient/{session}"
                                )
                                self.assertEqual(handler.resolve_tenant(event), "acme")

    def test_other_account_partition_role_and_missing_session_are_denied(self) -> None:
        denied = (
            "arn:aws:sts::999999999999:assumed-role/WeatherClient/session-1",
            "arn:aws-us-gov:sts::123456789012:assumed-role/WeatherClient/session-1",
            "arn:aws:sts::123456789012:assumed-role/OtherRole/session-1",
            "arn:aws:sts::123456789012:assumed-role/WeatherClient",
        )
        for handler in (consulta_handler, reporte_handler):
            with patch.dict(os.environ, {
                "ENVIRONMENT": "aws", "ALLOW_TENANT_HEADER": "true",
                "TENANT_MAP_JSON": json.dumps({
                    "arn:aws:iam::123456789012:role/WeatherClient": "acme",
                }),
            }):
                for principal in denied:
                    with self.subTest(handler=handler.__name__, principal=principal):
                        event = _iam_event(principal)
                        event["headers"] = {"x-empresa": "acme"}
                        with self.assertRaises(handler.TenantAuthorizationError):
                            handler.resolve_tenant(event)

    def test_exact_sts_session_mapping_does_not_authorize_other_sessions(self) -> None:
        principal = "arn:aws:sts::123456789012:assumed-role/WeatherClient/session-1"
        for handler in (consulta_handler, reporte_handler):
            with patch.dict(os.environ, {
                "ENVIRONMENT": "aws", "ALLOW_TENANT_HEADER": "false",
                "TENANT_MAP_JSON": json.dumps({principal: "acme"}),
            }):
                self.assertEqual(handler.resolve_tenant(_iam_event(principal)), "acme")
                with self.assertRaises(handler.TenantAuthorizationError):
                    handler.resolve_tenant(_iam_event(principal.replace("session-1", "session-2")))

    def test_invalid_and_conflicting_maps_are_configuration_errors(self) -> None:
        invalid_maps = (
            {"not-an-arn": "acme"},
            {"arn:aws:iam::123456789012:user/acme": 123},
            {"arn:aws:iam::123456789012:user/acme": "acme\n"},
            {
                "arn:aws:iam::123456789012:role/WeatherClient": "acme",
                "arn:aws:iam::123456789012:role/team/WeatherClient": "other-company",
            },
        )
        for handler in (consulta_handler, reporte_handler):
            for mapping in invalid_maps:
                with self.subTest(handler=handler.__name__, mapping=mapping):
                    with patch.dict(os.environ, {"TENANT_MAP_JSON": json.dumps(mapping)}):
                        with self.assertRaises(handler.TenantConfigError):
                            handler.resolve_tenant(_iam_event())

    def test_distinct_users_keep_distinct_tenants_in_both_handlers(self) -> None:
        mapping = {
            "arn:aws:iam::123456789012:user/acme.ops": "acme-dot",
            "arn:aws:iam::123456789012:user/acme-ops": "acme-hyphen",
        }
        for handler in (consulta_handler, reporte_handler):
            with patch.dict(os.environ, {"TENANT_MAP_JSON": json.dumps(mapping)}):
                for principal, tenant in mapping.items():
                    self.assertEqual(handler.resolve_tenant(_iam_event(principal)), tenant)


class TestConsultaHandler(unittest.TestCase):
    def setUp(self) -> None:
        self.env_patch = patch.dict(
            os.environ,
            {
                "ENVIRONMENT": "aws",
                "ALLOW_TENANT_HEADER": "false",
                "TENANT_MAP_JSON": json.dumps(DEFAULT_TENANT_MAP),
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

    def test_tenant_isolation_no_collision_and_403(self) -> None:
        # acme.ops is authorized -> maps to acme-dot-ops
        s3_mock = MagicMock()
        ddb_mock = MagicMock()
        event_ok = _iam_event("arn:aws:iam::123456789012:user/acme.ops")
        event_ok["body"] = json.dumps({"case": "A", "day": "2026-12-09"})
        with patch.object(
            consulta_handler,
            "_build_aws_client",
            side_effect=lambda s: s3_mock if s == "s3" else ddb_mock,
        ):
            resp_ok = consulta_handler.lambda_handler(event_ok, None)
        self.assertEqual(resp_ok["statusCode"], 200)
        self.assertEqual(json.loads(resp_ok["body"])["empresa"], "acme-dot-ops")

        # acme-ops is NOT in TENANT_MAP_JSON -> must return 403 without collision
        event_denied = _iam_event("arn:aws:iam::123456789012:user/acme-ops")
        event_denied["body"] = json.dumps({"case": "A", "day": "2026-12-09"})
        resp_denied = consulta_handler.lambda_handler(event_denied, None)
        self.assertEqual(resp_denied["statusCode"], 403)
        self.assertEqual(json.loads(resp_denied["body"])["error"], "UNAUTHORIZED_TENANT")

    def test_header_rejected_in_aws_and_allowed_in_local(self) -> None:
        event_hdr = {"headers": {"x-empresa": "tenant-a"}, "body": json.dumps({"case": "A"})}
        resp_aws = consulta_handler.lambda_handler(event_hdr, None)
        self.assertEqual(resp_aws["statusCode"], 403)

        s3_mock = MagicMock()
        ddb_mock = MagicMock()
        with patch.dict(
            os.environ,
            {"ENVIRONMENT": "local", "ALLOW_TENANT_HEADER": "true"},
            clear=False,
        ):
            with patch.object(
                consulta_handler,
                "_build_aws_client",
                side_effect=lambda s: s3_mock if s == "s3" else ddb_mock,
            ):
                resp_local = consulta_handler.lambda_handler(event_hdr, None)
        self.assertEqual(resp_local["statusCode"], 200)
        self.assertEqual(json.loads(resp_local["body"])["empresa"], "tenant-a")

    def test_global_deadline_one_slow_source_returns_200_fast(self) -> None:
        s3_mock = MagicMock()
        ddb_mock = MagicMock()

        def slow_source(source_key: str, deadline: float, target_hour_utc: str):
            if source_key == "source_1":
                time.sleep(0.6)
                return {
                    "source": source_key,
                    "provider": "slow",
                    "temperature_c": 99.0,
                    "retrieved_at_utc": "2026-12-09T00:00:00+00:00",
                    "issued_at_utc": None,
                }
            return {
                "source": source_key,
                "provider": source_key,
                "temperature_c": 20.0,
                "retrieved_at_utc": "2026-12-09T00:00:00+00:00",
                "issued_at_utc": None,
            }

        event = _iam_event()
        event["body"] = json.dumps({"lat": -33.45, "lon": -70.66, "day": "2026-12-09"})
        start = time.monotonic()
        with patch.dict(
            os.environ,
            {"WEATHER_ADAPTER": "live", "SOURCE_TIMEOUT_SECONDS": "0.15"},
            clear=False,
        ):
            with patch.object(consulta_handler, "_fetch_live_source", side_effect=slow_source):
                with patch.object(
                    consulta_handler,
                    "_build_aws_client",
                    side_effect=lambda s: s3_mock if s == "s3" else ddb_mock,
                ):
                    resp = consulta_handler.lambda_handler(event, None)
        elapsed = time.monotonic() - start

        self.assertLess(elapsed, 0.4)
        self.assertEqual(resp["statusCode"], 200)
        body = json.loads(resp["body"])
        self.assertTrue(body["summary"]["partial_coverage"])
        self.assertEqual(body["summary"]["sources_valid"], 2)
        self.assertEqual(body["summary"]["median_c"], 20.0)
        time.sleep(0.5)
        self.assertEqual(body["summary"]["sources_valid"], 2)

    def test_global_deadline_two_slow_sources_return_503_fast(self) -> None:
        def slow_sources(source_key: str, deadline: float, target_hour_utc: str):
            if source_key in ("source_1", "source_2"):
                time.sleep(0.6)
            return {
                "source": source_key,
                "provider": source_key,
                "temperature_c": 20.0,
                "retrieved_at_utc": "2026-12-09T00:00:00+00:00",
                "issued_at_utc": None,
            }

        event = _iam_event()
        event["body"] = json.dumps({"lat": -33.45, "lon": -70.66, "day": "2026-12-09"})
        start = time.monotonic()
        with patch.dict(
            os.environ,
            {"WEATHER_ADAPTER": "live", "SOURCE_TIMEOUT_SECONDS": "0.15"},
            clear=False,
        ):
            with patch.object(consulta_handler, "_fetch_live_source", side_effect=slow_sources):
                resp = consulta_handler.lambda_handler(event, None)
        elapsed = time.monotonic() - start

        self.assertLess(elapsed, 0.4)
        self.assertEqual(resp["statusCode"], 503)
        self.assertEqual(json.loads(resp["body"])["error"], "INSUFFICIENT_SOURCES")

    def test_invalid_locations_return_400(self) -> None:
        bad_bodies = (
            {"lat": 95.0, "lon": -70.0},
            {"lat": -33.4, "lon": 181.0},
            {"lat": True, "lon": -70.0},
            {"lat": -33.4},
            {"lat": 10**400, "lon": -70.0},
            {"lat": -(10**400), "lon": -70.0},
            {"lat": -33.4, "lon": 10**400},
            {"lat": -33.4, "lon": -(10**400)},
            {"lat": float("nan"), "lon": -70.0},
            {"lat": -33.4, "lon": float("inf")},
        )
        for payload in bad_bodies:
            event = _iam_event()
            event["body"] = json.dumps(payload)
            resp = consulta_handler.lambda_handler(event, None)
            self.assertEqual(resp["statusCode"], 400)
            self.assertEqual(json.loads(resp["body"])["error"], "INVALID_LOCATION")

        # Live mode requires lat and lon
        event_live = _iam_event()
        event_live["body"] = json.dumps({"day": "2026-12-09"})
        with patch.dict(os.environ, {"WEATHER_ADAPTER": "live"}, clear=False):
            resp_live = consulta_handler.lambda_handler(event_live, None)
        self.assertEqual(resp_live["statusCode"], 400)
        self.assertEqual(json.loads(resp_live["body"])["error"], "INVALID_LOCATION")

    def test_target_time_validation_and_timezone_conversion(self) -> None:
        # Naive timestamp rejected
        event_naive = _iam_event()
        event_naive["body"] = json.dumps({"target_time_utc": "2026-12-09T22:00:00"})
        resp_naive = consulta_handler.lambda_handler(event_naive, None)
        self.assertEqual(resp_naive["statusCode"], 400)
        self.assertEqual(json.loads(resp_naive["body"])["error"], "INVALID_TARGET_TIME")

        # Mismatched day vs target_time_utc rejected
        event_mismatch = _iam_event()
        event_mismatch["body"] = json.dumps(
            {"day": "2026-12-09", "target_time_utc": "2026-12-09T22:30:00-03:00"}
        )
        resp_mismatch = consulta_handler.lambda_handler(event_mismatch, None)
        self.assertEqual(resp_mismatch["statusCode"], 400)

        # -03:00 crossing midnight converts to 2026-12-10T01:00:00Z
        s3_mock = MagicMock()
        ddb_mock = MagicMock()
        event_tz = _iam_event()
        event_tz["body"] = json.dumps({"target_time_utc": "2026-12-09T22:30:00-03:00"})
        with patch.object(
            consulta_handler,
            "_build_aws_client",
            side_effect=lambda s: s3_mock if s == "s3" else ddb_mock,
        ):
            resp_tz = consulta_handler.lambda_handler(event_tz, None)
        self.assertEqual(resp_tz["statusCode"], 200)
        body_tz = json.loads(resp_tz["body"])
        self.assertEqual(body_tz["day"], "2026-12-10")
        self.assertEqual(body_tz["target_time_utc"], "2026-12-10T01:00:00Z")
        self.assertLessEqual(len(json.dumps(body_tz["summary"]).encode("utf-8")), 1024)

    def test_test_controls_disabled_outside_fixture(self) -> None:
        for payload in (
            {"lat": -33.4, "lon": -70.6, "case": "A"},
            {"lat": -33.4, "lon": -70.6, "fail_sources": "source_1"},
        ):
            event = _iam_event()
            event["body"] = json.dumps(payload)
            with patch.dict(os.environ, {"WEATHER_ADAPTER": "live"}, clear=False):
                resp = consulta_handler.lambda_handler(event, None)
            self.assertEqual(resp["statusCode"], 400)
            self.assertEqual(json.loads(resp["body"])["error"], "TEST_CONTROLS_DISABLED")

    def test_non_finite_temp_and_missing_hour_mark_source_invalid(self) -> None:
        with self.assertRaises(ValueError):
            consulta_handler._validate_temperature(float("nan"), "source_1")
        with self.assertRaises(ValueError):
            consulta_handler._validate_temperature(200.0, "source_1")

        # Hourly payload missing requested hour raises ValueError
        hourly_payload = {
            "hourly": {
                "time": ["2026-12-09T14:00Z", "2026-12-09T16:00Z"],
                "temperature_2m": [19.0, 21.0],
            }
        }
        with self.assertRaises(ValueError):
            consulta_handler._extract_temperature_for_hour(
                hourly_payload, "source_1", "2026-12-09T15:00:00Z"
            )
        self.assertEqual(
            consulta_handler._extract_temperature_for_hour(
                hourly_payload, "source_1", "2026-12-09T14:00:00Z"
            ),
            19.0,
        )

    def test_direct_temperatures_require_matching_valid_time(self) -> None:
        target = "2026-12-10T15:00:00Z"
        for payload in ({"temperature_c": 20.0}, {"current": {"temperature_2m": 20.0}}):
            for valid_time in (None, "2026-12-09T15:00:00Z", "2026-12-10T15:30:00Z", "2026-12-10T15:00:00"):
                with self.subTest(payload=payload, valid_time=valid_time):
                    data = dict(payload, target_time_utc=valid_time)
                    with self.assertRaises(ValueError):
                        consulta_handler._extract_temperature_for_hour(data, "source_1", target)
            for valid_time in (target, "2026-12-10T12:00:00-03:00"):
                self.assertEqual(consulta_handler._extract_temperature_for_hour(
                    dict(payload, target_time_utc=valid_time), "source_1", target,
                ), 20.0)

    def test_hourly_matches_exact_instant_with_utc_or_offsets(self) -> None:
        target = "2026-12-10T15:00:00Z"
        for time_value in ("2026-12-10T15:00", target, "2026-12-10T12:00:00-03:00"):
            data = {"hourly": {"time": [time_value], "temperature_2m": [20.0]}}
            self.assertEqual(consulta_handler._extract_temperature_for_hour(data, "source_1", target), 20.0)
        for data in (
            {"hourly": {"time": ["2026-12-10T15:30Z"], "temperature_2m": [20.0]}},
            {"hourly_temperatures_c": {"2026-12-10T15:30Z": 20.0}},
        ):
            with self.assertRaises(ValueError):
                consulta_handler._extract_temperature_for_hour(data, "source_1", target)

    def test_live_stale_sources_reduce_coverage_and_prevent_invalid_storage(self) -> None:
        target = "2026-12-10T15:00:00Z"
        for stale_count in (1, 2):
            s3_mock, ddb_mock = MagicMock(), MagicMock()
            def urlopen(request, timeout):
                index = int(request.full_url.rsplit("/", 1)[-1])
                payload = {"temperature_c": 20.0, "target_time_utc": (
                    "2026-12-09T15:00:00Z" if index <= stale_count else target
                )}
                response = MagicMock()
                response.__enter__.return_value.read.return_value = json.dumps(payload).encode()
                return response
            event = _iam_event()
            event["body"] = json.dumps({"lat": -33.4, "lon": -70.6, "target_time_utc": target})
            env = {"WEATHER_ADAPTER": "live", **{
                f"SOURCE_{i}_URL": f"https://weather.invalid/{i}" for i in (1, 2, 3)
            }}
            with patch.dict(os.environ, env), patch.object(consulta_handler.urllib.request, "urlopen", side_effect=urlopen), patch.object(
                consulta_handler, "_build_aws_client", side_effect=lambda s: s3_mock if s == "s3" else ddb_mock,
            ):
                response = consulta_handler.lambda_handler(event, None)
            body = json.loads(response["body"])
            if stale_count == 1:
                self.assertEqual(response["statusCode"], 200)
                self.assertEqual(body["summary"]["sources_valid"], 2)
                self.assertTrue(body["summary"]["partial_coverage"])
                s3_mock.put_object.assert_called_once()
                ddb_mock.put_item.assert_called_once()
            else:
                self.assertEqual(response["statusCode"], 503)
                self.assertEqual(body["error"], "INSUFFICIENT_SOURCES")
                s3_mock.put_object.assert_not_called()
                ddb_mock.put_item.assert_not_called()

    def test_retrieved_at_and_issued_at_never_uses_last_updated_epoch(self) -> None:
        payload = {"current": {"temperature_2m": 20.0, "last_updated_epoch": 1700000000}}
        self.assertIsNone(consulta_handler._extract_issued_at_utc(payload))
        resp, _, _ = self._run_consulta("A", day="2026-12-09")
        body = json.loads(resp["body"])
        self.assertTrue(body["retrieved_at_utc"])
        for reading in body["raw"]["readings"]:
            self.assertTrue(reading["retrieved_at_utc"])
            self.assertIsNone(reading["issued_at_utc"])

    def test_providers_adapter_open_meteo_metno_cache_and_weatherapi(self) -> None:
        target = "2026-12-10T15:00:00Z"
        target_epoch = 1796914800  # 2026-12-10T15:00:00Z
        s3_mock = MagicMock()
        ddb_mock = MagicMock()
        ddb_mock.get_item.return_value = {}

        def fake_urlopen(request, timeout):
            url = request.full_url
            resp = MagicMock()
            if "open-meteo.com" in url:
                self.assertIn("models=gfs_seamless", url)
                payload = {
                    "hourly": {
                        "time": ["2026-12-10T15:00"],
                        "temperature_2m": [18.5],
                    }
                }
                resp.__enter__.return_value.read.return_value = json.dumps(payload).encode()
                return resp
            if "api.met.no" in url:
                self.assertTrue(request.get_header("User-agent"))
                payload = {
                    "properties": {
                        "meta": {"updated_at": "2026-12-10T12:00:00Z"},
                        "timeseries": [
                            {
                                "time": "2026-12-10T15:00:00Z",
                                "data": {"instant": {"details": {"air_temperature": 20.0}}},
                            }
                        ],
                    }
                }
                mock_ctx = resp.__enter__.return_value
                mock_ctx.read.return_value = json.dumps(payload).encode()
                mock_ctx.headers = {
                    "Expires": "Thu, 10 Dec 2026 16:00:00 GMT",
                    "Last-Modified": "Thu, 10 Dec 2026 12:00:00 GMT",
                }
                return resp
            if "weatherapi.com" in url:
                payload = {
                    "current": {"last_updated_epoch": target_epoch - 3600},
                    "forecast": {
                        "forecastday": [
                            {
                                "hour": [
                                    {"time_epoch": target_epoch, "temp_c": 21.5},
                                ]
                            }
                        ]
                    },
                }
                resp.__enter__.return_value.read.return_value = json.dumps(payload).encode()
                return resp
            raise AssertionError(f"Unexpected URL: {url}")

        event = _iam_event()
        event["body"] = json.dumps(
            {"lat": -33.4489, "lon": -70.6693, "target_time_utc": target}
        )
        with patch.dict(
            os.environ,
            {
                "WEATHER_ADAPTER": "providers",
                "WEATHERAPI_API_KEY": "secret-key",
                "METNO_USER_AGENT": "WeatherConsensusTest/1.0",
            },
            clear=False,
        ):
            with patch.object(
                consulta_handler.urllib.request, "urlopen", side_effect=fake_urlopen
            ):
                with patch.object(
                    consulta_handler,
                    "_build_aws_client",
                    side_effect=lambda s, **kwargs: s3_mock if s == "s3" else ddb_mock,
                ):
                    resp = consulta_handler.lambda_handler(event, None)

        self.assertEqual(resp["statusCode"], 200)
        body = json.loads(resp["body"])
        self.assertEqual(body["summary"]["median_c"], 20.0)
        self.assertEqual(body["summary"]["range_c"], 3.0)
        self.assertEqual(body["summary"]["sources_valid"], 3)
        by_provider = {r["provider"]: r for r in body["raw"]["readings"]}
        self.assertIsNone(by_provider["open_meteo_gfs"]["issued_at_utc"])
        self.assertEqual(
            by_provider["met_norway"]["issued_at_utc"], "2026-12-10T12:00:00+00:00"
        )
        self.assertIsNone(by_provider["weatherapi"]["issued_at_utc"])
        # 2 put_item calls: 1 for MET Norway cache, 1 for consensus summary
        self.assertEqual(ddb_mock.put_item.call_count, 2)

    def test_met_norway_cache_hit_and_304_revalidation(self) -> None:
        target = "2026-12-10T15:00:00Z"
        future_exp = int(time.time()) + 900
        ddb_mock = MagicMock()
        ddb_mock.get_item.return_value = {
            "Item": {
                "PK": {"S": "CACHE#metno#-33.4489#-70.6693"},
                "SK": {"S": "FORECAST"},
                "hourly_temps_json": {"S": json.dumps({target: 19.5})},
                "expires_at_epoch": {"N": str(future_exp)},
                "issued_at_utc": {"S": "2026-12-10T12:00:00+00:00"},
                "last_modified": {"S": "Thu, 10 Dec 2026 12:00:00 GMT"},
            }
        }
        with patch.object(consulta_handler, "_build_aws_client", return_value=ddb_mock):
            with patch.object(
                consulta_handler.urllib.request, "urlopen"
            ) as mock_urlopen:
                res = consulta_handler._fetch_met_norway(
                    -33.4489, -70.6693, time.monotonic() + 2.0, target, "wc-results"
                )
        self.assertTrue(res["cache_hit"])
        self.assertEqual(res["temperature_c"], 19.5)
        mock_urlopen.assert_not_called()

        # Expired cache -> sends If-Modified-Since and handles 304 Not Modified
        ddb_mock.get_item.return_value["Item"]["expires_at_epoch"]["N"] = "1"
        err_304 = consulta_handler.urllib.error.HTTPError(
            "https://api.met.no",
            304,
            "Not Modified",
            {"Cache-Control": "max-age=600"},
            None,
        )
        with patch.object(consulta_handler, "_build_aws_client", return_value=ddb_mock):
            with patch.object(
                consulta_handler.urllib.request, "urlopen", side_effect=err_304
            ) as mock_urlopen:
                res_304 = consulta_handler._fetch_met_norway(
                    -33.4489, -70.6693, time.monotonic() + 2.0, target, "wc-results"
                )
        sent_req = mock_urlopen.call_args.args[0]
        self.assertEqual(
            sent_req.get_header("If-modified-since"), "Thu, 10 Dec 2026 12:00:00 GMT"
        )
        self.assertTrue(res_304["cache_hit"])
        self.assertEqual(res_304["temperature_c"], 19.5)
        ddb_mock.put_item.assert_not_called()
        self.assertEqual(res_304["_cache_update"]["TableName"], "wc-results")
        self.assertEqual(res_304["_cache_update"]["Item"]["hourly_temps_json"]["S"], json.dumps({target: 19.5}))

    def test_explicit_cache_expiry_is_never_replaced_by_default(self) -> None:
        now = int(datetime(2026, 12, 10, tzinfo=timezone.utc).timestamp())
        cases = (
            (None, now + 1800),
            ({}, now + 1800),
            ({"Expires": "Thu, 10 Dec 2026 00:10:00 GMT"}, now + 600),
            ({"Expires": "Wed, 09 Dec 2026 23:59:00 GMT"}, now - 60),
            ({"Expires": "0"}, now),
            ({"Cache-Control": "max-age=0"}, now),
            ({"Expires": "Thu, 10 Dec 2026 00:10:00 GMT", "Cache-Control": "max-age=0"}, now),
            ({"Cache-Control": "public, max-age=600", "Age": "100"}, now + 500),
            ({"Cache-Control": "max-age=600", "Age": "700"}, now),
        )
        for headers, expected in cases:
            with self.subTest(headers=headers):
                self.assertEqual(consulta_handler._parse_http_cache_expiry(headers, now), expected)

    def test_cache_clients_have_short_timeouts_without_retries(self) -> None:
        with patch("boto3.client") as client:
            consulta_handler._build_aws_client("dynamodb", timeout_seconds=0.05)
        config = client.call_args.kwargs["config"]
        self.assertEqual(config.connect_timeout, 0.05)
        self.assertEqual(config.read_timeout, 0.05)
        self.assertEqual(config.retries["total_max_attempts"], 1)

    def test_expired_deadline_does_not_launch_met_norway_request(self) -> None:
        ddb_mock = MagicMock()
        def slow_read(**kwargs):
            time.sleep(0.06)
            return {}
        ddb_mock.get_item.side_effect = slow_read
        with patch.object(consulta_handler, "_build_aws_client", return_value=ddb_mock), patch.object(
            consulta_handler.urllib.request, "urlopen",
        ) as request:
            with self.assertRaises(TimeoutError):
                consulta_handler._fetch_met_norway(
                    -33.4, -70.6, time.monotonic() + 0.02, "2026-12-10T15:00:00Z", "wc-results",
                )
        request.assert_not_called()
        self.assertTrue(ddb_mock.get_item.call_args.kwargs["ConsistentRead"])

    def test_slow_or_failed_cache_write_does_not_discard_met_forecast(self) -> None:
        target = "2026-12-10T15:00:00Z"
        for failure_mode in ("slow", "failed"):
            s3_mock, ddb_mock = MagicMock(), MagicMock()
            ddb_mock.get_item.return_value = {}
            def put_item(**kwargs):
                if kwargs["Item"]["PK"]["S"].startswith("CACHE#"):
                    if failure_mode == "failed":
                        raise RuntimeError("Cache unavailable")
                    time.sleep(0.25)
            ddb_mock.put_item.side_effect = put_item
            response = MagicMock()
            response.__enter__.return_value.read.return_value = json.dumps({"properties": {
                "timeseries": [{"time": target, "data": {"instant": {"details": {"air_temperature": 20.0}}}}],
            }}).encode()
            response.__enter__.return_value.headers = {"Cache-Control": "max-age=600"}
            other_reading = {"source": "source_1", "provider": "open_meteo_gfs", "temperature_c": 18.0,
                             "retrieved_at_utc": target, "issued_at_utc": None}
            event = _iam_event()
            event["body"] = json.dumps({"lat": -33.4, "lon": -70.6, "target_time_utc": target})
            with patch.dict(os.environ, {"WEATHER_ADAPTER": "providers", "SOURCE_TIMEOUT_SECONDS": "0.15"}), patch.object(
                consulta_handler, "_build_aws_client", side_effect=lambda s, **kw: s3_mock if s == "s3" else ddb_mock,
            ) as client, patch.object(consulta_handler.urllib.request, "urlopen", return_value=response), patch.object(
                consulta_handler, "_fetch_open_meteo", return_value=other_reading,
            ), patch.object(consulta_handler, "_fetch_weatherapi", side_effect=RuntimeError("WeatherAPI unavailable")):
                result = consulta_handler.lambda_handler(event, None)
            with self.subTest(failure_mode=failure_mode):
                self.assertEqual(result["statusCode"], 200)
                body = json.loads(result["body"])
                self.assertEqual(body["summary"]["sources_valid"], 2)
                self.assertTrue(body["summary"]["partial_coverage"])
                self.assertEqual(body["summary"]["median_c"], 19.0)
                self.assertNotIn("_cache_update", result["body"])
                self.assertNotIn("_cache_update", s3_mock.put_object.call_args.kwargs["Body"].decode())
                s3_mock.put_object.assert_called_once()
                self.assertEqual(ddb_mock.put_item.call_count, 2)
                cache_calls = [call for call in client.call_args_list if "timeout_seconds" in call.kwargs]
                self.assertEqual(len(cache_calls), 2)
                self.assertTrue(all(0 < call.kwargs["timeout_seconds"] <= 0.1 for call in cache_calls))


class TestReporteHandler(unittest.TestCase):
    def setUp(self) -> None:
        self.env_patch = patch.dict(
            os.environ,
            {
                "ENVIRONMENT": "aws",
                "ALLOW_TENANT_HEADER": "false",
                "TENANT_MAP_JSON": json.dumps(DEFAULT_TENANT_MAP),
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

    def test_report_unauthorized_tenant_returns_403(self) -> None:
        event = _iam_event("arn:aws:iam::123456789012:user/acme-ops")
        event["queryStringParameters"] = {"day": "2026-12-09"}
        resp = reporte_handler.lambda_handler(event, None)
        self.assertEqual(resp["statusCode"], 403)
        self.assertEqual(json.loads(resp["body"])["error"], "UNAUTHORIZED_TENANT")


if __name__ == "__main__":
    unittest.main()
