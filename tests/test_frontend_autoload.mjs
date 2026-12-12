import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT_DIR = path.resolve(__dirname, "..");
const INDEX_HTML_PATH = path.join(ROOT_DIR, "frontend", "static", "index.html");
const APP_JS_PATH = path.join(ROOT_DIR, "frontend", "static", "app.js");

const indexHtml = fs.readFileSync(INDEX_HTML_PATH, "utf8");
const appJsSource = fs.readFileSync(APP_JS_PATH, "utf8");

function parseHtmlElements(html) {
  const specs = new Map();
  const tagRegex = /<([a-zA-Z0-9-]+)\b([^>]*)>/g;
  for (const match of html.matchAll(tagRegex)) {
    const tagName = match[1].toLowerCase();
    const attrs = match[2];
    const idMatch = attrs.match(/\bid="([^"]+)"/);
    if (!idMatch) continue;
    const id = idMatch[1];
    const classMatch = attrs.match(/\bclass="([^"]*)"/);
    const valueMatch = attrs.match(/\bvalue="([^"]*)"/);
    specs.set(id, {
      tagName,
      className: classMatch ? classMatch[1] : "",
      value: valueMatch ? valueMatch[1] : "",
    });
  }
  return specs;
}

class StubClassList {
  constructor(el) {
    this.el = el;
  }

  _tokens() {
    return this.el._className.split(/\s+/).filter(Boolean);
  }

  _save(tokens) {
    this.el._className = [...new Set(tokens)].join(" ");
  }

  add(...names) {
    const tokens = this._tokens();
    for (const name of names) {
      if (name && !tokens.includes(name)) tokens.push(name);
    }
    this._save(tokens);
  }

  remove(...names) {
    const removeSet = new Set(names);
    this._save(this._tokens().filter((t) => !removeSet.has(t)));
  }

  toggle(name, force) {
    const has = this.contains(name);
    const shouldAdd = force === undefined ? !has : Boolean(force);
    if (shouldAdd) {
      this.add(name);
    } else {
      this.remove(name);
    }
    return shouldAdd;
  }

  contains(name) {
    return this._tokens().includes(name);
  }
}

class StubElement {
  constructor(tagName = "div", { id = "", className = "", value = "" } = {}) {
    this.tagName = tagName.toUpperCase();
    this.id = id;
    this._className = className;
    this.classList = new StubClassList(this);
    this.value = value;
    this.disabled = false;
    this.textContent = "";
    this.innerHTML = "";
    this.style = {};
    this.dataset = {};
    this.attributes = {};
    this.children = [];
    this.listeners = new Map();
  }

  get className() {
    return this._className;
  }

  set className(val) {
    this._className = String(val ?? "");
  }

  setAttribute(name, val) {
    this.attributes[name] = String(val);
  }

  getAttribute(name) {
    return Object.prototype.hasOwnProperty.call(this.attributes, name)
      ? this.attributes[name]
      : null;
  }

  appendChild(child) {
    this.children.push(child);
    return child;
  }

  remove() {}

  addEventListener(type, fn) {
    if (!this.listeners.has(type)) {
      this.listeners.set(type, []);
    }
    this.listeners.get(type).push(fn);
  }

  async dispatchEvent(event) {
    const evt = {
      type: event.type,
      target: event.target || this,
      currentTarget: this,
      preventDefault() {},
      ...event,
    };
    const handlers = this.listeners.get(evt.type) || [];
    for (const fn of handlers) {
      await fn(evt);
    }
  }

  async click() {
    await this.dispatchEvent({ type: "click" });
  }

  querySelectorAll(selector) {
    if (selector === ".recent-item") {
      const items = [];
      for (const m of this.innerHTML.matchAll(/data-id="([^"]+)"/g)) {
        const el = new StubElement("button");
        el.dataset.id = m[1];
        items.push(el);
      }
      return items;
    }
    if (selector.startsWith(".")) {
      const cls = selector.slice(1);
      if (this.innerHTML.includes(cls)) {
        return [new StubElement("div", { className: cls })];
      }
    }
    return [];
  }
}

function createHarness({ fetchImpl, disableAutoBoot = true, readyState = "complete" }) {
  const specs = parseHtmlElements(indexHtml);
  const elements = new Map();
  for (const [id, spec] of specs.entries()) {
    elements.set(id, new StubElement(spec.tagName, { id, ...spec }));
  }

  const docListeners = new Map();
  const document = {
    readyState,
    body: new StubElement("body"),
    getElementById(id) {
      return elements.get(id) || null;
    },
    createElement(tag) {
      return new StubElement(tag);
    },
    addEventListener(type, fn) {
      if (!docListeners.has(type)) {
        docListeners.set(type, []);
      }
      docListeners.get(type).push(fn);
    },
    async dispatchEvent(event) {
      const handlers = docListeners.get(event.type) || [];
      for (const fn of handlers) {
        await fn(event);
      }
    },
  };

  const sandbox = {
    document,
    fetch: fetchImpl,
    URL,
    Blob: class StubBlob {
      constructor(parts, opts) {
        this.parts = parts;
        this.opts = opts;
      }
    },
    URLSearchParams,
    console,
    setTimeout,
    clearTimeout,
    Promise,
    Error,
    Number,
    String,
    Boolean,
    Object,
    Array,
    JSON,
    Math,
    Date,
    __WC_DISABLE_AUTO_BOOT__: disableAutoBoot,
  };
  sandbox.globalThis = sandbox;
  sandbox.window = sandbox;
  sandbox.self = sandbox;

  vm.createContext(sandbox);
  vm.runInContext(appJsSource, sandbox, { filename: APP_JS_PATH });

  return {
    sandbox,
    document,
    app: sandbox.__WC_APP__,
    $(id) {
      return elements.get(id) || null;
    },
  };
}

function jsonResponse(body, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    async json() {
      return body;
    },
  };
}

function makeFull200Envelope(overrides = {}) {
  return {
    ok: true,
    upstream_status: 200,
    latency_ms: 42.3,
    data: {
      request_id: "req-full-200",
      empresa: "acme",
      day: "2026-12-11",
      target_time_utc: "2026-12-11T21:00:00Z",
      summary: {
        request_id: "req-full-200",
        median_c: 21.5,
        range_c: 1.4,
        sources_valid: 3,
        partial_coverage: false,
        within_threshold: true,
        target_time_utc: "2026-12-11T21:00:00Z",
        retrieved_at_utc: "2026-12-11T21:05:00Z",
      },
      raw: {
        readings: [
          {
            source: "source_1",
            temperature_c: 21.0,
            issued_at_utc: "2026-12-11T18:00:00Z",
            retrieved_at_utc: "2026-12-11T21:05:00Z",
          },
          {
            source: "source_2",
            temperature_c: 21.5,
            issued_at_utc: "2026-12-11T18:00:00Z",
            retrieved_at_utc: "2026-12-11T21:05:00Z",
          },
          {
            source: "source_3",
            temperature_c: 22.4,
            issued_at_utc: "2026-12-11T18:00:00Z",
            retrieved_at_utc: "2026-12-11T21:05:00Z",
          },
        ],
        errors: [],
      },
      ...overrides,
    },
  };
}

function makeReportEnvelope() {
  return {
    ok: true,
    upstream_status: 200,
    latency_ms: 15.0,
    data: {
      empresa: "acme",
      day: "2026-12-11",
      count: 1,
      within_3c_count: 1,
      within_3c_ratio: 1.0,
      avg_range_c: 1.4,
      partial_coverage_count: 0,
      generated_at_utc: "2026-12-11T21:05:00Z",
    },
  };
}

test("HTML contains required autoload and feedback IDs", () => {
  const specs = parseHtmlElements(indexHtml);
  for (const requiredId of [
    "consensus-card",
    "loading-banner",
    "partial-coverage-banner",
    "hero-target-utc",
    "hero-retrieved-utc",
    "hero-request-id",
    "btn-retry",
    "alert-card",
    "providers-grid",
    "search-form",
    "input-location",
    "input-lat",
    "input-lon",
    "input-date",
    "input-hour",
    "btn-consultar",
  ]) {
    assert.ok(specs.has(requiredId), `Missing #${requiredId} in frontend/static/index.html`);
  }
});

test("single call on mount + double-mount guard + DOMContentLoaded auto-boot", async () => {
  const consultaCalls = [];
  const harness = createHarness({
    fetchImpl: async (url, init = {}) => {
      if (url === "/api/config") {
        return jsonResponse({ api_endpoint: "http://127.0.0.1:4566" });
      }
      if (url === "/api/consultas") {
        consultaCalls.push(JSON.parse(init.body));
        return jsonResponse(makeFull200Envelope());
      }
      if (url.startsWith("/api/reportes")) {
        return jsonResponse(makeReportEnvelope());
      }
      throw new Error(`Unexpected URL: ${url}`);
    },
  });

  await Promise.all([harness.app.bootstrapApp(), harness.app.bootstrapApp()]);

  assert.equal(consultaCalls.length, 1, "Double bootstrapApp() must dispatch exactly 1 POST /api/consultas");
  assert.equal(harness.$("input-location").value, "Santiago Centro|-33.4489|-70.6693");
  assert.equal(Number(harness.$("input-lat").value), -33.4489);
  assert.equal(Number(harness.$("input-lon").value), -70.6693);
  assert.match(harness.$("input-date").value, /^\d{4}-\d{2}-\d{2}$/);
  assert.match(harness.$("input-hour").value, /^\d{2}:00:00Z$/);

  assert.deepEqual(consultaCalls[0], {
    payload: {
      lat: -33.4489,
      lon: -70.6693,
      target_time_utc: `${harness.$("input-date").value}T${harness.$("input-hour").value}`,
    },
  });

  // Also verify DOMContentLoaded auto-boot path when __WC_DISABLE_AUTO_BOOT__ is false
  const autoBootCalls = [];
  const autoHarness = createHarness({
    disableAutoBoot: false,
    readyState: "loading",
    fetchImpl: async (url, init = {}) => {
      if (url === "/api/config") {
        return jsonResponse({ api_endpoint: "http://127.0.0.1:4566" });
      }
      if (url === "/api/consultas") {
        autoBootCalls.push(JSON.parse(init.body));
        return jsonResponse(makeFull200Envelope());
      }
      if (url.startsWith("/api/reportes")) {
        return jsonResponse(makeReportEnvelope());
      }
      throw new Error(`Unexpected URL: ${url}`);
    },
  });

  await autoHarness.document.dispatchEvent({ type: "DOMContentLoaded" });
  await autoHarness.document.dispatchEvent({ type: "DOMContentLoaded" });
  assert.equal(autoBootCalls.length, 1, "DOMContentLoaded auto-boot must dispatch exactly 1 POST /api/consultas");
});

test("loading state toggles indicators while POST /api/consultas is pending and clears on completion", async () => {
  let resolveConsulta;
  const consultaPending = new Promise((resolve) => {
    resolveConsulta = resolve;
  });

  const harness = createHarness({
    fetchImpl: async (url) => {
      if (url === "/api/config") {
        return jsonResponse({ api_endpoint: "http://127.0.0.1:4566" });
      }
      if (url === "/api/consultas") {
        return consultaPending;
      }
      if (url.startsWith("/api/reportes")) {
        return jsonResponse(makeReportEnvelope());
      }
      throw new Error(`Unexpected URL: ${url}`);
    },
  });

  const bootPromise = harness.app.bootstrapApp();

  // Wait a microtask tick for fetch("/api/consultas") to start
  await new Promise((r) => setTimeout(r, 10));

  assert.equal(harness.$("loading-banner").classList.contains("hidden"), false);
  assert.equal(harness.$("consensus-card").classList.contains("is-loading"), true);
  assert.equal(harness.$("consensus-card").getAttribute("aria-busy"), "true");
  assert.ok(harness.$("providers-grid").innerHTML.includes("is-skeleton"));
  assert.equal(harness.$("btn-consultar").disabled, true);

  resolveConsulta(jsonResponse(makeFull200Envelope()));
  await bootPromise;

  assert.equal(harness.$("loading-banner").classList.contains("hidden"), true);
  assert.equal(harness.$("consensus-card").classList.contains("is-loading"), false);
  assert.equal(harness.$("consensus-card").getAttribute("aria-busy"), "false");
  assert.equal(harness.$("btn-consultar").disabled, false);
});

test("HTTP 200 full coverage (3/3) renders consensus metrics, trace IDs, and hides banners", async () => {
  const harness = createHarness({
    fetchImpl: async (url) => {
      if (url === "/api/config") {
        return jsonResponse({ api_endpoint: "http://127.0.0.1:4566" });
      }
      if (url === "/api/consultas") {
        return jsonResponse(makeFull200Envelope());
      }
      if (url.startsWith("/api/reportes")) {
        return jsonResponse(makeReportEnvelope());
      }
      throw new Error(`Unexpected URL: ${url}`);
    },
  });

  await harness.app.bootstrapApp();

  assert.equal(harness.$("hero-median").textContent, "21.5");
  assert.equal(harness.$("hero-range").textContent, "1.4 °C");
  assert.equal(harness.$("hero-sources").textContent, "3 de 3");
  assert.ok(harness.$("hero-target-utc").textContent.includes("2026-12-11"));
  assert.ok(harness.$("hero-retrieved-utc").textContent.includes("2026-12-11"));
  assert.equal(harness.$("hero-request-id").textContent, "req-full-200");
  assert.equal(harness.$("partial-coverage-banner").classList.contains("hidden"), true);
  assert.equal(harness.$("alert-card").classList.contains("hidden"), true);
});

test("HTTP 200 partial coverage (2/3) shows partial banner and moderate confidence badge", async () => {
  const partialEnv = makeFull200Envelope({
    request_id: "req-partial-200",
    summary: {
      request_id: "req-partial-200",
      median_c: 19.2,
      range_c: 0.8,
      sources_valid: 2,
      partial_coverage: true,
      within_threshold: true,
      target_time_utc: "2026-12-11T21:00:00Z",
      retrieved_at_utc: "2026-12-11T21:05:00Z",
    },
    raw: {
      readings: [
        {
          source: "source_1",
          temperature_c: 18.8,
          issued_at_utc: "2026-12-11T18:00:00Z",
          retrieved_at_utc: "2026-12-11T21:05:00Z",
        },
        {
          source: "source_2",
          temperature_c: 19.6,
          issued_at_utc: "2026-12-11T18:00:00Z",
          retrieved_at_utc: "2026-12-11T21:05:00Z",
        },
      ],
      errors: [{ source: "source_3", error: "timeout" }],
    },
  });

  const harness = createHarness({
    fetchImpl: async (url) => {
      if (url === "/api/config") {
        return jsonResponse({ api_endpoint: "http://127.0.0.1:4566" });
      }
      if (url === "/api/consultas") {
        return jsonResponse(partialEnv);
      }
      if (url.startsWith("/api/reportes")) {
        return jsonResponse(makeReportEnvelope());
      }
      throw new Error(`Unexpected URL: ${url}`);
    },
  });

  await harness.app.bootstrapApp();

  assert.equal(harness.$("partial-coverage-banner").classList.contains("hidden"), false);
  assert.equal(harness.$("hero-sources").textContent, "2 de 3");
  assert.ok(harness.$("confidence-badge").className.includes("conf-moderate"));
  assert.match(harness.$("confidence-badge").textContent, /moderada|parcial/i);
});

test("HTTP 503 & network error do not auto-retry; manual retry and manual form submit work", async () => {
  const consultaBodies = [];
  let mode = "503";

  const harness = createHarness({
    fetchImpl: async (url, init = {}) => {
      if (url === "/api/config") {
        return jsonResponse({ api_endpoint: "http://127.0.0.1:4566" });
      }
      if (url === "/api/consultas") {
        consultaBodies.push(JSON.parse(init.body));
        if (mode === "503") {
          return jsonResponse({
            ok: false,
            upstream_status: 503,
            latency_ms: 19.0,
            data: {
              request_id: "req-503-err",
              error: "INSUFFICIENT_SOURCES",
              cause: "Only 1 of 3 sources responded validly",
              sources_valid: 1,
            },
          });
        }
        if (mode === "network-error") {
          throw new Error("ECONNREFUSED");
        }
        return jsonResponse(makeFull200Envelope());
      }
      if (url.startsWith("/api/reportes")) {
        return jsonResponse(makeReportEnvelope());
      }
      throw new Error(`Unexpected URL: ${url}`);
    },
  });

  // 1. Initial mount hits 503: must NOT auto-retry
  await harness.app.bootstrapApp();
  assert.equal(consultaBodies.length, 1, "Must NOT auto-retry on 503");
  assert.equal(harness.$("alert-card").classList.contains("hidden"), false);
  assert.ok(harness.$("alert-message").textContent.includes("Only 1 of 3 sources responded validly"));
  assert.ok(harness.$("alert-ref").textContent.includes("req-503-err"));

  // 2. Click #btn-retry -> transitions to 200
  mode = "200";
  await harness.$("btn-retry").click();
  assert.equal(consultaBodies.length, 2, "Manual retry must dispatch 1 POST /api/consultas");
  assert.equal(harness.$("alert-card").classList.contains("hidden"), true);
  assert.equal(harness.$("hero-median").textContent, "21.5");

  // 3. Network error on manual submit -> must NOT auto-retry
  mode = "network-error";
  await harness.$("search-form").dispatchEvent({ type: "submit" });
  assert.equal(consultaBodies.length, 3, "Must NOT auto-retry on network error");
  assert.equal(harness.$("alert-card").classList.contains("hidden"), false);

  // 4. Change inputs and submit #search-form -> sends new values
  mode = "200";
  harness.$("input-lat").value = "-36.8201";
  harness.$("input-lon").value = "-73.0444";
  harness.$("input-date").value = "2026-12-12";
  harness.$("input-hour").value = "15:00:00Z";
  await harness.$("search-form").dispatchEvent({ type: "submit" });

  assert.equal(consultaBodies.length, 4);
  assert.deepEqual(consultaBodies[3], {
    payload: {
      lat: -36.8201,
      lon: -73.0444,
      target_time_utc: "2026-12-12T15:00:00Z",
    },
  });
});

test("releases inFlightPromise before daily report finishes so manual submit is not blocked", async () => {
  let consultaCalls = 0;
  const pendingReportResolvers = [];

  const fetchImpl = async (url) => {
    if (url === "/api/config") {
      return jsonResponse({
        env: "local",
        empresa: "acme",
        actor: "local-user",
        adapter_mode: "fixture",
      });
    }
    if (url.startsWith("/api/reportes")) {
      return new Promise((resolve) => {
        pendingReportResolvers.push(resolve);
      });
    }
    if (url === "/api/consultas") {
      consultaCalls += 1;
      return jsonResponse(makeFull200Envelope());
    }
    throw new Error(`Unexpected URL: ${url}`);
  };

  const harness = createHarness({ fetchImpl, disableAutoBoot: true });
  const bootPromise = harness.app.bootstrapApp();

  // Wait for /api/config and the first POST /api/consultas to finish while GET /api/reportes stays pending.
  for (let i = 0; i < 6; i += 1) {
    await new Promise((r) => setTimeout(r, 0));
  }

  assert.equal(consultaCalls, 1);
  assert.equal(pendingReportResolvers.length, 1);
  assert.equal(harness.$("btn-consultar").disabled, false);

  harness.$("input-lat").value = "-33.0472";
  harness.$("input-lon").value = "-71.6127";
  const submitPromise = harness.$("search-form").dispatchEvent({ type: "submit" });

  for (let i = 0; i < 4; i += 1) {
    await new Promise((r) => setTimeout(r, 0));
  }

  assert.equal(
    consultaCalls,
    2,
    "Second POST /api/consultas must fire immediately before first GET /api/reportes resolves",
  );

  while (pendingReportResolvers.length > 0) {
    const resolveReport = pendingReportResolvers.shift();
    resolveReport(jsonResponse(makeReportEnvelope()));
  }
  await Promise.all([bootPromise, submitPromise]);
});

test("shows fixture demo banner, provider attribution, truncated report banner, and clears KPIs on report error", async () => {
  let reportShouldFail = false;

  const fetchImpl = async (url) => {
    if (url === "/api/config") {
      return jsonResponse({
        env: "aws",
        empresa: "acme",
        actor: "local-user",
        adapter_mode: "real",
      });
    }
    if (url.startsWith("/api/reportes")) {
      if (reportShouldFail) {
        return jsonResponse({ error: "Upstream unavailable" }, 500);
      }
      const report = makeReportEnvelope();
      report.data.count = 100;
      report.data.limit = 100;
      report.data.truncated = true;
      return jsonResponse(report);
    }
    if (url === "/api/consultas") {
      const envelope = makeFull200Envelope();
      envelope.data.raw = {
        ...envelope.data.raw,
        adapter: "fixture",
        fallback_reason: "synthetic",
        readings: [
          { source: "source_1", provider: "open_meteo", temperature_c: 21.0, valid: true },
          { source: "source_2", provider: "weatherapi", temperature_c: 21.5, valid: true },
          { source: "source_3", provider: "met_norway", temperature_c: 22.0, valid: true },
        ],
      };
      return jsonResponse(envelope);
    }
    throw new Error(`Unexpected URL: ${url}`);
  };

  const harness = createHarness({ fetchImpl, disableAutoBoot: true });
  await harness.app.bootstrapApp();

  assert.equal(harness.$("demo-data-banner").classList.contains("hidden"), false);
  assert.equal(harness.$("confidence-badge").textContent.includes("Alta confianza"), false);
  assert.equal(harness.$("providers-grid").innerHTML.includes("WeatherAPI"), true);
  assert.equal(harness.$("providers-grid").innerHTML.includes("MET Norway / ECMWF"), false);
  assert.equal(harness.$("rep-truncated-banner").classList.contains("hidden"), false);
  assert.notEqual(harness.$("rep-count").textContent, "—");

  reportShouldFail = true;
  harness.$("report-day").value = "2026-12-12";
  harness.$("report-day").dispatchEvent({ type: "change", target: harness.$("report-day") });
  await new Promise((r) => setTimeout(r, 0));

  assert.equal(harness.$("report-error").classList.contains("hidden"), false);
  assert.equal(harness.$("rep-count").textContent, "—");
});

test("asymmetric readings use max-minus-min agreement without a median-centered band", async () => {
  const envelope = makeFull200Envelope();
  Object.assign(envelope.data.summary, { median_c: 20, range_c: 3, within_threshold: true });
  envelope.data.raw.readings.forEach((r, i) => { r.temperature_c = [18, 20, 21][i]; });
  const harness = createHarness({
    fetchImpl: async (url) => {
      if (url === "/api/config") return jsonResponse({ env: "local" });
      if (url === "/api/consultas") return jsonResponse(envelope);
      if (url.startsWith("/api/reportes")) return jsonResponse(makeReportEnvelope());
      throw new Error(`Unexpected URL: ${url}`);
    },
  });
  await harness.app.bootstrapApp();

  assert.equal(harness.$("hero-range").textContent, "3.0 °C");
  assert.equal(harness.$("confidence-badge").textContent, "Acuerdo entre 3 fuentes");
  assert.match(harness.$("confidence-desc").textContent, /no mide exactitud/);
  const svg = harness.$("convergence-svg-wrap").innerHTML;
  assert.doesNotMatch(svg, /stroke-dasharray/);
  const dots = [...svg.matchAll(/<circle cx="([\d.]+)"/g)].map((m) => Number(m[1]));
  const range = svg.match(/<rect x="([\d.]+)" y="50" width="([\d.]+)" height="8"/);
  assert.equal(dots.length, 3);
  assert.equal(Number(range[1]), Math.min(...dots));
  assert.ok(Math.abs(Number(range[1]) + Number(range[2]) - Math.max(...dots)) < 0.2);
  const labelRows = [...svg.matchAll(/<text x="[\d.]+" y="([\d.]+)"[^>]*font-weight="700"/g)].map((m) => m[1]);
  assert.equal(new Set(labelRows).size, 3, "Provider labels use separate rows");
  assert.doesNotMatch(indexHtml, /±1\.5|fuentes meteorológicas independientes/);
});
