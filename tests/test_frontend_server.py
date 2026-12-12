"""Unit tests for the WeatherConsensus Operational Dashboard local SigV4 proxy server."""

from __future__ import annotations

from http.server import ThreadingHTTPServer
import http.client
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
                self.assertIn('id="demo-data-banner"', html)
                self.assertIn('id="report-error"', html)
                self.assertIn('id="rep-truncated-banner"', html)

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

    def test_origin_host_fetch_site_and_content_type_reject_before_signing(self) -> None:
        settings = dashboard_server.ProxySettings(
            env="aws",
            region="us-east-1",
            api_endpoint_override="https://example.execute-api.us-east-1.amazonaws.com",
            bucket_override="wc-data-aws",
            table_override="wc-results",
        )
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), dashboard_server.make_handler(settings))
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            with patch.object(dashboard_server.test_flow, "signed_request") as signed_mock:
                # 1. Simple CORS-style POST with untrusted Host/Origin and text/plain -> 403
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request(
                    "POST",
                    "/api/consultas",
                    body='{"payload":{"lat":-33.4,"lon":-70.6}}',
                    headers={
                        "Host": "untrusted.example",
                        "Origin": "https://untrusted.example",
                        "Content-Type": "text/plain",
                    },
                )
                resp = conn.getresponse()
                resp.read()
                conn.close()
                self.assertEqual(resp.status, 403)

                # 2. Valid Host + untrusted Origin -> 403
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request(
                    "POST",
                    "/api/consultas",
                    body='{"payload":{"lat":-33.4,"lon":-70.6}}',
                    headers={
                        "Host": f"127.0.0.1:{port}",
                        "Origin": "https://untrusted.example",
                        "Content-Type": "application/json",
                    },
                )
                resp = conn.getresponse()
                resp.read()
                conn.close()
                self.assertEqual(resp.status, 403)

                # 3. Valid Host + Content-Type: text/plain -> 415
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request(
                    "POST",
                    "/api/consultas",
                    body='{"payload":{"lat":-33.4,"lon":-70.6}}',
                    headers={
                        "Host": f"127.0.0.1:{port}",
                        "Content-Type": "text/plain",
                    },
                )
                resp = conn.getresponse()
                resp.read()
                conn.close()
                self.assertEqual(resp.status, 415)

                # 4. GET /api/reportes with untrusted Origin / Sec-Fetch-Site / Host -> 403
                for headers in (
                    {"Host": f"127.0.0.1:{port}", "Origin": "https://untrusted.example"},
                    {"Host": f"127.0.0.1:{port}", "Sec-Fetch-Site": "cross-site"},
                    {"Host": "untrusted.example"},
                ):
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    conn.request("GET", "/api/reportes?day=2026-12-11", headers=headers)
                    resp = conn.getresponse()
                    resp.read()
                    conn.close()
                    self.assertEqual(resp.status, 403)

                signed_mock.assert_not_called()
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_ui_handles_fixture_attribution_report_error_and_truncated_csv(self) -> None:
        node_script = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const html = fs.readFileSync("frontend/static/index.html", "utf8");
const appJs = fs.readFileSync("frontend/static/app.js", "utf8");

class StubClassList {
  constructor(el) { this.el = el; }
  _t() { return this.el._cls.split(/\s+/).filter(Boolean); }
  add(...xs) { this.el._cls = [...new Set([...this._t(), ...xs])].join(" "); }
  remove(...xs) { const s = new Set(xs); this.el._cls = this._t().filter((c) => !s.has(c)).join(" "); }
  toggle(n, f) { const on = f === undefined ? !this.contains(n) : Boolean(f); on ? this.add(n) : this.remove(n); return on; }
  contains(n) { return this._t().includes(n); }
}
class StubEl {
  constructor(id, cls = "") {
    this.id = id; this._cls = cls; this.classList = new StubClassList(this);
    this.value = ""; this.textContent = ""; this.innerHTML = ""; this.style = {}; this.listeners = {};
  }
  get className() { return this._cls; }
  set className(v) { this._cls = String(v); }
  setAttribute(name, value) { (this.attributes ||= {})[name] = String(value); }
  addEventListener(t, fn) { (this.listeners[t] ||= []).push(fn); }
  appendChild() {} remove() {}
  querySelectorAll() { return []; }
  async click() { for (const fn of (this.listeners.click || [])) await fn({ preventDefault() {} }); }
}
const els = new Map();
for (const m of html.matchAll(/<([a-z0-9-]+)\b([^>]*)>/gi)) {
  const idm = m[2].match(/\bid="([^"]+)"/);
  if (idm) {
    const cm = m[2].match(/\bclass="([^"]*)"/);
    els.set(idm[1], new StubEl(idm[1], cm ? cm[1] : ""));
  }
}
let downloadedCsv = "";
const doc = {
  readyState: "loading",
  addEventListener() {},
  getElementById: (id) => els.get(id) || null,
  createElement: () => new StubEl("tmp"),
  body: new StubEl("body"),
};
let reportMode = "ok-11";
const sandbox = {
  document: doc,
  URL: { createObjectURL: (b) => { downloadedCsv = b.parts.join(""); return "blob:1"; }, revokeObjectURL() {} },
  Blob: class { constructor(parts) { this.parts = parts; } },
  URLSearchParams, Date, Math, JSON, Number, String, Boolean, Object, Array, Promise, Error, setTimeout, clearTimeout,
  fetch: async (url) => {
    if (url.includes("day=2026-12-11")) {
      return { ok: true, status: 200, async json() { return { ok: true, upstream_status: 200, data: { empresa: "acme", day: "2026-12-11", count: 100, limit: 100, truncated: true, avg_range_c: 2.0, within_3c_count: 100, within_3c_ratio: 1.0, partial_coverage_count: 0, s3_report_key: "reports/acme/2026-12-11/reporte.json", request_id: "r11" } }; } };
    }
    if (url.includes("day=2026-12-12")) {
      return { ok: false, status: 503, async json() { return { ok: false, upstream_status: 503, data: { cause: "Storage down" } }; } };
    }
    return { ok: true, status: 200, async json() { return {}; } };
  },
};
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
vm.runInContext(appJs, sandbox);

(async () => {
  // 1. Fixture response with source_2.provider = weatherapi must show demo banner & real provider attribution
  sandbox.applyConsultationResult({
    id: "fix-1", status: 200, latencyMs: 12, locationText: "Santiago",
    data: {
      empresa: "acme",
      summary: { median_c: 20.0, range_c: 3.0, sources_valid: 3, partial_coverage: false, within_threshold: true, target_time_utc: "2026-12-11T15:00:00Z" },
      raw: {
        adapter: "fixture",
        readings: [
          { source: "source_1", provider: "open_meteo", temperature_c: 18.0 },
          { source: "source_2", provider: "weatherapi", temperature_c: 20.0 },
          { source: "source_3", provider: "openweather", temperature_c: 21.0 },
        ],
        errors: [],
      },
    },
  });
  assert.equal(els.get("demo-data-banner").classList.contains("hidden"), false);
  assert.notEqual(els.get("confidence-badge").textContent, "Alta confianza");
  assert.equal(els.get("providers-grid").innerHTML.includes("MET Norway"), false);
  assert.equal(els.get("providers-grid").innerHTML.includes("ECMWF"), false);
  assert.equal(els.get("providers-grid").innerHTML.includes("WeatherAPI"), true);

  // 2. Truncated report on Dec 11 shows truncated banner and exports truncated=true in CSV
  await sandbox.loadDailyReport("2026-12-11");
  assert.equal(els.get("rep-truncated-banner").classList.contains("hidden"), false);
  assert.equal(els.get("rep-count").textContent, "100 / 100");
  sandbox.exportCsv();
  assert.equal(downloadedCsv.includes('"truncated"'), true);
  assert.equal(downloadedCsv.includes('"true"'), true);

  // 3. Failing Dec 12 report must clear Dec 11 KPIs and show #report-error
  await sandbox.loadDailyReport("2026-12-12");
  assert.equal(els.get("report-error").classList.contains("hidden"), false);
  assert.equal(els.get("rep-ratio-pct").textContent, "—%");
  assert.equal(els.get("rep-count").textContent, "—");
  assert.equal(els.get("rep-truncated-banner").classList.contains("hidden"), true);
})().catch((e) => { console.error(e); process.exit(1); });
"""
        result = subprocess.run(
            ["node", "-e", node_script],
            cwd=dashboard_server.ROOT_DIR,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            result.returncode,
            0,
            msg=f"Node UI checks failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}",
        )


if __name__ == "__main__":
    unittest.main()
