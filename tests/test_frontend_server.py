"""Unit tests for the WeatherConsensus Operational Dashboard local SigV4 proxy server."""

from __future__ import annotations

from http.server import ThreadingHTTPServer
import json
import subprocess
import threading
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

from frontend import server as dashboard_server


class TestFrontendServer(unittest.TestCase):
    def test_static_asset_resolution_blocks_path_traversal(self) -> None:
        index_asset = dashboard_server.resolve_static_asset("/")
        self.assertIsNotNone(index_asset)
        assert index_asset is not None
        self.assertEqual(index_asset.name, "index.html")

        self.assertIsNone(dashboard_server.resolve_static_asset("/../../README.md"))
        self.assertIsNone(dashboard_server.resolve_static_asset("/../server.py"))
        self.assertIsNone(dashboard_server.resolve_static_asset("/nonexistent.file"))
        self.assertFalse((dashboard_server.ROOT_DIR / "frontend" / "archive").exists())

    def test_execute_consulta_and_reporte_proxy_envelopes(self) -> None:
        settings = dashboard_server.ProxySettings(
            env="local",
            region="us-east-1",
            api_endpoint_override="http://example.localhost:4566",
            bucket_override="wc-data-local",
            table_override="wc-results",
        )

        fake_consulta_resp = {
            "request_id": "req-123",
            "empresa": "acme",
            "day": "2026-12-11",
            "s3_raw_key": "raw/acme/2026-12-11/req-123.json",
            "summary": {
                "PK": "TENANT#acme#DAY#2026-12-11",
                "SK": "req-123",
                "median_c": 20.0,
                "range_c": 3.0,
                "sources_valid": 3,
                "partial_coverage": False,
                "within_threshold": True,
            },
        }
        with patch.object(
            dashboard_server.test_flow,
            "signed_request",
            return_value=(200, fake_consulta_resp, 34.5),
        ) as signed_mock:
            status, env = dashboard_server.execute_consulta_proxy(
                settings,
                {
                    "payload": {"case": "A", "lat": -33.4489, "lon": -70.6693},
                    "tenant": "acme",
                },
            )

        self.assertEqual(status, 200)
        self.assertTrue(env["ok"])
        self.assertEqual(env["upstream_status"], 200)
        self.assertEqual(env["latency_ms"], 34.5)
        self.assertEqual(env["tenant_header"], "acme")
        self.assertIsInstance(env["summary_bytes"], int)
        self.assertLessEqual(env["summary_bytes"], 1024)
        signed_mock.assert_called_once_with(
            method="POST",
            url="http://example.localhost:4566/consultas",
            env="local",
            region="us-east-1",
            body_dict={"case": "A", "lat": -33.4489, "lon": -70.6693},
            tenant_header="acme",
        )

        fake_report_resp = {
            "empresa": "acme",
            "day": "2026-12-11",
            "count": 3,
            "limit": 100,
            "truncated": False,
            "avg_range_c": 4.67,
            "within_3c_count": 2,
            "within_3c_ratio": 0.6667,
            "partial_coverage_count": 0,
            "s3_report_key": "reports/acme/2026-12-11/reporte.json",
        }
        with patch.object(
            dashboard_server.test_flow,
            "signed_request",
            return_value=(200, fake_report_resp, 12.2),
        ) as rep_mock:
            rep_status, rep_env = dashboard_server.execute_reporte_proxy(
                settings,
                {"day": ["2026-12-11"], "tenant": ["acme"]},
            )

        self.assertEqual(rep_status, 200)
        self.assertTrue(rep_env["ok"])
        self.assertEqual(rep_env["upstream_status"], 200)
        self.assertEqual(rep_env["data"]["within_3c_ratio"], 0.6667)
        rep_mock.assert_called_once_with(
            method="GET",
            url="http://example.localhost:4566/reportes?day=2026-12-11",
            env="local",
            region="us-east-1",
            tenant_header="acme",
        )

    def test_http_endpoints_serve_ui_config_and_handle_503_upstream(self) -> None:
        settings = dashboard_server.ProxySettings(
            env="local",
            region="us-east-1",
            api_endpoint_override="http://example.localhost:4566",
            bucket_override="wc-data-local",
            table_override="wc-results",
        )
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), dashboard_server.make_handler(settings))
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as resp:
                html = resp.read().decode("utf-8")
                self.assertEqual(resp.status, 200)
                self.assertIn("Pronóstico de Consenso", html)
                self.assertIn('id="loading-banner"', html)
                self.assertIn('id="partial-coverage-banner"', html)
                self.assertIn('id="hero-request-id"', html)
                self.assertIn('id="btn-retry"', html)

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config", timeout=5) as resp:
                cfg = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(cfg["api_endpoint"], "http://example.localhost:4566")
                self.assertEqual(cfg["s3_bucket_name"], "wc-data-local")

            upstream_503 = {
                "request_id": "req-503",
                "error": "INSUFFICIENT_SOURCES",
                "cause": "Only 1 of 3 sources responded validly",
                "sources_valid": 1,
            }
            with patch.object(
                dashboard_server.test_flow,
                "signed_request",
                return_value=(503, upstream_503, 21.0),
            ):
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/consultas",
                    data=json.dumps({"payload": {"case": "A"}}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(resp.status, 200)
                    self.assertFalse(body["ok"])
                    self.assertEqual(body["upstream_status"], 503)
                    self.assertEqual(body["data"]["error"], "INSUFFICIENT_SOURCES")

            bad_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/consultas",
                data=b"{not-valid-json",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(bad_req, timeout=5)
            self.assertEqual(ctx.exception.code, 400)
            ctx.exception.close()
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_frontend_autoload_behavior_suite(self) -> None:
        result = subprocess.run(
            ["node", "--test", "tests/test_frontend_autoload.mjs"],
            cwd=dashboard_server.ROOT_DIR,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            result.returncode,
            0,
            msg=f"Node autoload suite failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}",
        )


if __name__ == "__main__":
    unittest.main()
