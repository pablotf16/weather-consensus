"use strict";

const DEFAULT_LOCATION = Object.freeze({
  label: "Santiago Centro",
  optionValue: "Santiago Centro|-33.4489|-70.6693",
  lat: -33.4489,
  lon: -70.6693,
});

const KNOWN_PROVIDERS = {
  open_meteo_gfs: { title: "Open-Meteo", subtitle: "Modelo numérico GFS" },
  open_meteo: { title: "Open-Meteo", subtitle: "Proveedor meteorológico" },
  met_norway: { title: "MET Norway", subtitle: "Modelo europeo ECMWF" },
  weatherapi: { title: "WeatherAPI", subtitle: "Pronóstico horario comercial" },
  openweather: { title: "OpenWeather", subtitle: "Proveedor meteorológico" },
};

const SLOT_LABELS = {
  source_1: "Fuente 1",
  source_2: "Fuente 2",
  source_3: "Fuente 3",
};

function describeProvider(reading, slot, isDemo) {
  const providerId = reading && reading.provider ? String(reading.provider).trim() : "";
  const known = providerId ? KNOWN_PROVIDERS[providerId] : null;
  if (known) {
    return {
      title: known.title,
      subtitle: isDemo ? `Fuente de demostración (${providerId})` : known.subtitle,
    };
  }
  if (providerId) {
    return {
      title: providerId,
      subtitle: isDemo ? "Fuente de demostración" : "Proveedor consultado",
    };
  }
  return {
    title: SLOT_LABELS[slot] || slot,
    subtitle: isDemo ? "Fuente de demostración" : "Proveedor meteorológico",
  };
}

const STATION_NAMES = {
  "-33.4489,-70.6693": "Santiago Centro",
  "-33.0472,-71.6127": "Valparaíso",
  "-23.6509,-70.3975": "Antofagasta",
  "-36.8201,-73.0444": "Concepción",
  "-53.1638,-70.9171": "Punta Arenas",
};

const state = {
  empresa: "",
  activeDay: "",
  dailyReport: null,
  dailyReportDay: null,
  reportRequestSeq: 0,
  history: [],
  activeId: null,
  eventsBound: false,
  initialAutoLoadStarted: false,
  inFlightPromise: null,
};

function $(id) {
  return document.getElementById(id);
}

function escapeHtml(val) {
  return String(val ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function todayUtc() {
  return new Date().toISOString().slice(0, 10);
}

function shiftDay(dayStr, delta) {
  const [y, m, d] = dayStr.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d + delta)).toISOString().slice(0, 10);
}

function formatUtcPretty(isoStr) {
  if (!isoStr) return "Actualización continua";
  const dt = new Date(isoStr);
  if (Number.isNaN(dt.getTime())) return String(isoStr);
  return dt.toISOString().slice(0, 16).replace("T", " ") + " UTC";
}

function formatLocation(lat, lon) {
  if (typeof lat !== "number" || typeof lon !== "number") return "Ubicación personalizada";
  const key = `${lat.toFixed(4)},${lon.toFixed(4)}`;
  return STATION_NAMES[key] ? `${STATION_NAMES[key]} (${lat.toFixed(2)}, ${lon.toFixed(2)})` : `${lat.toFixed(4)}, ${lon.toFixed(4)}`;
}

function getAlignedCurrentUtc(now = new Date()) {
  const dt = now instanceof Date && !Number.isNaN(now.getTime()) ? now : new Date();
  const date = dt.toISOString().slice(0, 10);
  const hh = String(dt.getUTCHours()).padStart(2, "0");
  const hour = `${hh}:00:00Z`;
  return {
    date,
    hour,
    targetTimeUtc: `${date}T${hour}`,
  };
}

function initTimeInputs() {
  const hourSel = $("input-hour");
  if (!hourSel) return;
  hourSel.innerHTML = "";
  for (let h = 0; h < 24; h += 1) {
    const hh = String(h).padStart(2, "0");
    const opt = document.createElement("option");
    opt.value = `${hh}:00:00Z`;
    opt.textContent = `${hh}:00 UTC`;
    hourSel.appendChild(opt);
  }
  setNowUtc();
}

function setNowUtc(now = new Date()) {
  const aligned = getAlignedCurrentUtc(now);
  const dateInput = $("input-date");
  const hourInput = $("input-hour");
  if (dateInput) dateInput.value = aligned.date;
  if (hourInput) hourInput.value = aligned.hour;
  return aligned;
}

function syncDefaultInputs(now = new Date()) {
  const aligned = getAlignedCurrentUtc(now);
  const locSel = $("input-location");
  const latInput = $("input-lat");
  const lonInput = $("input-lon");
  const dateInput = $("input-date");
  const hourInput = $("input-hour");
  const customCoords = $("custom-coords");

  if (locSel) locSel.value = DEFAULT_LOCATION.optionValue;
  if (latInput) latInput.value = String(DEFAULT_LOCATION.lat);
  if (lonInput) lonInput.value = String(DEFAULT_LOCATION.lon);
  if (customCoords) customCoords.classList.add("hidden");
  if (dateInput) dateInput.value = aligned.date;
  if (hourInput) hourInput.value = aligned.hour;

  return aligned;
}

async function loadServiceStatus() {
  try {
    const res = await fetch("/api/config");
    const cfg = await res.json();
    const online = Boolean(cfg.api_endpoint);
    $("hdr-dot").classList.toggle("offline", !online);
    $("hdr-service-text").textContent = online ? "Servicio activo" : "Sin conexión";
  } catch (_) {
    $("hdr-dot").classList.add("offline");
    $("hdr-service-text").textContent = "Sin conexión";
  }
}

function renderIdleProviders() {
  const grid = $("providers-grid");
  if (!grid) return;
  grid.innerHTML = ["source_1", "source_2", "source_3"]
    .map((slot) => {
      const label = SLOT_LABELS[slot] || slot;
      return `
        <article class="provider-card">
          <div class="prov-top">
            <div>
              <div class="prov-name">${escapeHtml(label)}</div>
              <div class="prov-sub">Proveedor meteorológico</div>
            </div>
            <span class="mini-pill pill-gray">En espera</span>
          </div>
          <div class="prov-temp-row">
            <span class="prov-temp">— °C</span>
            <span class="prov-delta">Diferencia: —</span>
          </div>
          <div class="prov-times">
            <div class="time-row"><span>Emisión del modelo</span><span>—</span></div>
            <div class="time-row"><span>Hora de consulta</span><span>—</span></div>
          </div>
        </article>`;
    })
    .join("");
}

function renderSkeletonProviders() {
  const grid = $("providers-grid");
  if (!grid) return;
  grid.innerHTML = ["source_1", "source_2", "source_3"]
    .map((slot) => {
      const label = SLOT_LABELS[slot] || slot;
      return `
        <article class="provider-card is-skeleton" aria-hidden="true">
          <div class="prov-top">
            <div>
              <div class="prov-name">${escapeHtml(label)}</div>
              <div class="prov-sub">Proveedor meteorológico</div>
            </div>
            <span class="mini-pill pill-gray">Consultando…</span>
          </div>
          <div class="prov-temp-row">
            <span class="prov-temp">— °C</span>
            <span class="prov-delta">Obteniendo lectura…</span>
          </div>
          <div class="prov-times">
            <div class="time-row"><span>Emisión del modelo</span><span>—</span></div>
            <div class="time-row"><span>Hora de consulta</span><span>—</span></div>
          </div>
        </article>`;
    })
    .join("");
}

function setLoadingState(isLoading) {
  const loading = Boolean(isLoading);
  const loadingBanner = $("loading-banner");
  const consensusCard = $("consensus-card");
  const btnConsultar = $("btn-consultar");
  const btnConsultarLabel = $("btn-consultar-label");
  const btnRetry = $("btn-retry");

  if (loadingBanner) {
    loadingBanner.classList.toggle("hidden", !loading);
  }
  if (consensusCard) {
    consensusCard.classList.toggle("is-loading", loading);
    consensusCard.setAttribute("aria-busy", loading ? "true" : "false");
  }
  if (btnConsultar) {
    btnConsultar.disabled = loading;
  }
  if (btnRetry) {
    btnRetry.disabled = loading;
  }
  if (btnConsultarLabel) {
    btnConsultarLabel.textContent = loading ? "Consultando pronóstico…" : "Consultar pronóstico";
  }
  if (loading) {
    renderSkeletonProviders();
  }
}

function renderProviders(readings, errors, medianC, isDemo = false) {
  const bySource = {};
  for (const r of readings || []) {
    if (r && r.source) bySource[r.source] = r;
  }
  const errBySource = {};
  for (const e of errors || []) {
    if (e && e.source) errBySource[e.source] = e.error || "";
  }

  $("providers-grid").innerHTML = ["source_1", "source_2", "source_3"]
    .map((slot) => {
      const r = bySource[slot];
      const meta = describeProvider(r, slot, isDemo);
      if (r) {
        const temp = Number(r.temperature_c);
        const delta = typeof medianC === "number" ? temp - medianC : null;
        const deltaText =
          delta === null
            ? "—"
            : `${delta >= 0 ? "+" : ""}${delta.toFixed(1)} °C vs consenso`;
        const optBadge =
          r.cache_hit === true
            ? `<span class="mini-pill pill-sky">Respuesta optimizada</span>`
            : "";
        return `
          <article class="provider-card is-ok">
            <div class="prov-top">
              <div>
                <div class="prov-name">${escapeHtml(meta.title)}</div>
                <div class="prov-sub">${escapeHtml(meta.subtitle)}</div>
              </div>
              <div class="prov-badges">
                ${optBadge}
                <span class="mini-pill pill-green">${isDemo ? "Simulada" : "Disponible"}</span>
              </div>
            </div>
            <div class="prov-temp-row">
              <span class="prov-temp">${temp.toFixed(1)} °C</span>
              <span class="prov-delta">${escapeHtml(deltaText)}</span>
            </div>
            <div class="prov-times">
              <div class="time-row">
                <span>Emisión del modelo</span>
                <span class="mono">${escapeHtml(formatUtcPretty(r.issued_at_utc))}</span>
              </div>
              <div class="time-row">
                <span>Hora de consulta</span>
                <span class="mono">${escapeHtml(formatUtcPretty(r.retrieved_at_utc))}</span>
              </div>
            </div>
          </article>`;
      }

      const reason = errBySource[slot] ? "Temporalmente no disponible" : "Sin respuesta a tiempo";
      return `
        <article class="provider-card is-down">
          <div class="prov-top">
            <div>
              <div class="prov-name">${escapeHtml(SLOT_LABELS[slot] || slot)}</div>
              <div class="prov-sub">Sin respuesta</div>
            </div>
            <span class="mini-pill pill-coral">No disponible</span>
          </div>
          <div class="prov-temp-row">
            <span class="prov-temp" style="color:#be123c;">— °C</span>
            <span class="prov-delta">Excluida del cálculo</span>
          </div>
          <div class="prov-unavail">${escapeHtml(reason)}</div>
        </article>`;
    })
    .join("");
}

function renderConvergenceChart(readings, medianC, withinThreshold, isDemo = false) {
  const wrap = $("convergence-svg-wrap");
  if (!Array.isArray(readings) || readings.length < 2 || typeof medianC !== "number") {
    wrap.innerHTML = `<div class="conv-empty">Sin lecturas suficientes para trazar la convergencia.</div>`;
    return;
  }

  const temps = readings.map((r) => Number(r.temperature_c));
  const minT = Math.min(...temps);
  const maxT = Math.max(...temps);
  const tolLow = medianC - 1.5;
  const tolHigh = medianC + 1.5;

  const domainMin = Math.floor(Math.min(minT, tolLow) - 2);
  const domainMax = Math.ceil(Math.max(maxT, tolHigh) + 2);
  const span = Math.max(1, domainMax - domainMin);

  const width = 760;
  const height = 112;
  const padX = 44;
  const trackY = 54;
  const innerW = width - padX * 2;
  const xOf = (v) => padX + ((v - domainMin) / span) * innerW;

  const bandX = xOf(tolLow);
  const bandW = Math.max(4, xOf(tolHigh) - bandX);
  const rangeX = xOf(minT);
  const rangeW = Math.max(4, xOf(maxT) - rangeX);
  const medX = xOf(medianC);
  const rangeColor = withinThreshold ? "#0284c7" : "#d97706";

  const step = span <= 10 ? 1 : span <= 20 ? 2 : 5;
  const ticks = [];
  for (let t = Math.ceil(domainMin / step) * step; t <= domainMax; t += step) {
    const tx = xOf(t);
    ticks.push(`
      <line x1="${tx.toFixed(1)}" y1="${trackY + 18}" x2="${tx.toFixed(1)}" y2="${trackY + 24}" stroke="#cbd5e1" stroke-width="1" />
      <text x="${tx.toFixed(1)}" y="${trackY + 37}" text-anchor="middle" fill="#64748b" font-size="11" font-family="monospace">${t}°</text>
    `);
  }

  const counts = {};
  const dots = readings
    .map((r) => {
      const val = Number(r.temperature_c);
      const key = val.toFixed(1);
      const idx = counts[key] || 0;
      counts[key] = idx + 1;
      const px = xOf(val);
      const py = trackY + (idx % 2 === 0 ? 0 : -13);
      const name = describeProvider(r, r.source, isDemo).title;
      const shortName = name.split(" ")[0];
      return `
        <g>
          <circle cx="${px.toFixed(1)}" cy="${py}" r="6.5" fill="#ffffff" stroke="#0284c7" stroke-width="2.5" />
          <text x="${px.toFixed(1)}" y="${py - 12}" text-anchor="middle" fill="#0f172a" font-size="11" font-weight="700" font-family="sans-serif">
            ${escapeHtml(shortName)} ${val.toFixed(1)}°
          </text>
        </g>`;
    })
    .join("");

  wrap.innerHTML = `
    <svg viewBox="0 0 ${width} ${height}" width="100%" height="112" role="img" aria-label="Gráfico de convergencia térmica">
      <rect x="${padX}" y="${trackY - 5}" width="${innerW}" height="10" rx="5" fill="#e2e8f0" />
      <rect x="${bandX.toFixed(1)}" y="${trackY - 15}" width="${bandW.toFixed(1)}" height="30" rx="6"
            fill="#d1fae5" stroke="#34d399" stroke-dasharray="4 3" />
      <rect x="${rangeX.toFixed(1)}" y="${trackY - 4}" width="${rangeW.toFixed(1)}" height="8" rx="4"
            fill="${rangeColor}" opacity="0.9" />
      <line x1="${medX.toFixed(1)}" y1="${trackY - 22}" x2="${medX.toFixed(1)}" y2="${trackY + 18}"
            stroke="#0f172a" stroke-width="2.2" />
      ${dots}
      ${ticks.join("")}
    </svg>`;
}

function applyConsultationResult(entry) {
  state.activeId = entry.id;
  const { status, data = {}, envelope = {}, latencyMs, locationText } = entry;
  const summary = data.summary || null;
  const raw = data.raw || null;

  if (data.empresa) {
    state.empresa = data.empresa;
    if ($("hdr-empresa")) $("hdr-empresa").textContent = data.empresa;
  }

  if ($("hero-latency")) {
    $("hero-latency").textContent = latencyMs !== null && latencyMs !== undefined ? `${Number(latencyMs).toFixed(0)} ms` : "—";
  }

  const partialBanner = $("partial-coverage-banner");
  const targetUtcEl = $("hero-target-utc");
  const retrievedUtcEl = $("hero-retrieved-utc");
  const requestIdEl = $("hero-request-id");

  const demoBanner = $("demo-data-banner");
  const isDemo = Boolean(raw && raw.adapter === "fixture");

  if (status === 200 && summary) {
    if ($("alert-card")) $("alert-card").classList.add("hidden");
    if (demoBanner) demoBanner.classList.toggle("hidden", !isDemo);
    const median = Number(summary.median_c);
    const range = Number(summary.range_c);
    const within = Boolean(summary.within_threshold);
    const partial = Boolean(summary.partial_coverage);
    const valid = Number(summary.sources_valid || 0);

    if ($("hero-median")) $("hero-median").textContent = median.toFixed(1);
    if ($("hero-meta")) {
      $("hero-meta").textContent = `${locationText} · ${formatUtcPretty(summary.target_time_utc || data.target_time_utc)}`;
    }
    if ($("hero-range")) $("hero-range").textContent = `${range.toFixed(1)} °C`;
    if ($("hero-sources")) $("hero-sources").textContent = `${valid} de 3`;
    if (partialBanner) partialBanner.classList.toggle("hidden", !partial);

    const readings = (raw && raw.readings) || [];
    const errors = (raw && raw.errors) || [];
    const firstReading = Array.isArray(readings) ? readings.find((r) => r && r.retrieved_at_utc) : null;
    const targetUtcVal = summary.target_time_utc || data.target_time_utc || entry.targetTimeUtc;
    const retrievedUtcVal =
      summary.retrieved_at_utc ||
      data.retrieved_at_utc ||
      (firstReading && firstReading.retrieved_at_utc) ||
      entry.retrievedAtUtc ||
      new Date().toISOString();
    const requestIdVal = summary.request_id || data.request_id || entry.id || "—";

    if (targetUtcEl) targetUtcEl.textContent = formatUtcPretty(targetUtcVal);
    if (retrievedUtcEl) retrievedUtcEl.textContent = formatUtcPretty(retrievedUtcVal);
    if (requestIdEl) requestIdEl.textContent = requestIdVal;

    const badge = $("confidence-badge");
    const desc = $("confidence-desc");
    if (badge && desc) {
      if (isDemo) {
        badge.className = "confidence-pill conf-demo";
        badge.textContent = "Datos de demostración";
        desc.textContent = `Lecturas de demostración (variación simulada de ${range.toFixed(1)} °C entre ${valid} de 3 fuentes). No corresponde a un pronóstico operativo.`;
      } else if (within && !partial) {
        badge.className = "confidence-pill conf-high";
        badge.textContent = "Alta confianza";
        desc.textContent = `Los tres proveedores coinciden dentro del margen óptimo de 3.0 °C (variación de ${range.toFixed(1)} °C).`;
      } else if (partial && within) {
        badge.className = "confidence-pill conf-moderate";
        badge.textContent = "Confianza moderada · Respaldo parcial";
        desc.textContent = `Operando con ${valid} de 3 fuentes activas; ambas convergen dentro del margen de 3.0 °C.`;
      } else if (!within && partial) {
        badge.className = "confidence-pill conf-moderate";
        badge.textContent = "Precaución · Alta dispersión y respaldo parcial";
        desc.textContent = `Respondieron ${valid} de 3 fuentes y presentan una diferencia de ${range.toFixed(1)} °C entre modelos.`;
      } else {
        badge.className = "confidence-pill conf-moderate";
        badge.textContent = "Confianza moderada · Modelos divergentes";
        desc.textContent = `Los proveedores muestran una diferencia de ${range.toFixed(1)} °C (superior al margen de 3.0 °C).`;
      }
    }

    renderConvergenceChart(readings, median, within, isDemo);
    renderProviders(readings, errors, median, isDemo);
  } else {
    if (demoBanner) demoBanner.classList.add("hidden");
    if ($("hero-median")) $("hero-median").textContent = "—";
    if ($("hero-meta")) $("hero-meta").textContent = locationText;
    if ($("hero-range")) $("hero-range").textContent = "—";
    if ($("hero-sources")) $("hero-sources").textContent = `${data.sources_valid ?? 0} de 3`;
    if (partialBanner) partialBanner.classList.add("hidden");
    if (targetUtcEl) targetUtcEl.textContent = "—";
    if (retrievedUtcEl) retrievedUtcEl.textContent = "—";
    if (requestIdEl) requestIdEl.textContent = "—";

    const badge = $("confidence-badge");
    if (badge) {
      badge.className = "confidence-pill conf-low";
      badge.textContent = "Sin consenso disponible";
    }
    if ($("confidence-desc")) {
      $("confidence-desc").textContent =
        "No fue posible reunir al menos dos pronósticos válidos para emitir una temperatura confiable.";
    }

    if ($("alert-card")) $("alert-card").classList.remove("hidden");
    if ($("alert-title")) {
      $("alert-title").textContent =
        status === 0
          ? "Error de conexión"
          : status === 503
            ? "Sin consenso disponible en este momento"
            : `No se pudo completar la consulta (${status})`;
    }
    if ($("alert-ref")) {
      $("alert-ref").textContent = `Código de referencia: ${data.request_id || "N/D"}`;
    }
    if ($("alert-message")) {
      $("alert-message").textContent =
        data.cause ||
        envelope.cause ||
        (status === 0
          ? "No se pudo conectar con el servicio de pronóstico. Verifica tu conexión e intenta nuevamente."
          : "Intenta nuevamente en unos segundos o verifica los datos ingresados.");
    }

    renderConvergenceChart([], null, false, false);
    renderProviders(data.readings || [], data.errors || [], null, false);
  }

  renderRecentList();
}

function renderRecentList() {
  const list = $("recent-list");
  if (state.history.length === 0) {
    list.innerHTML = `<div class="recent-empty">Tus consultas aparecerán aquí para comparar ubicaciones y horarios fácilmente.</div>`;
    return;
  }

  list.innerHTML = state.history
    .map((item) => {
      const active = item.id === state.activeId ? "is-active" : "";
      let pill = `<span class="mini-pill pill-coral">Sin consenso</span>`;
      let tempStr = "N/D";
      if (item.status === 200 && item.data.summary) {
        const s = item.data.summary;
        const itemDemo = Boolean(item.data.raw && item.data.raw.adapter === "fixture");
        tempStr = `${Number(s.median_c).toFixed(1)} °C`;
        pill = itemDemo
          ? `<span class="mini-pill pill-sky">Demostración</span>`
          : s.within_threshold && !s.partial_coverage
            ? `<span class="mini-pill pill-green">Alta confianza</span>`
            : `<span class="mini-pill pill-sky">Moderada</span>`;
      }
      return `
        <button type="button" class="recent-item ${active}" data-id="${escapeHtml(item.id)}">
          <div>
            <div class="recent-loc">${escapeHtml(item.locationText)}</div>
            <div class="recent-time mono">${escapeHtml(item.targetTimeUtc)}</div>
          </div>
          <div class="recent-right">
            <span class="recent-temp">${escapeHtml(tempStr)}</span>
            ${pill}
          </div>
        </button>`;
    })
    .join("");

  list.querySelectorAll(".recent-item").forEach((btn) => {
    btn.addEventListener("click", () => {
      const found = state.history.find((h) => h.id === btn.dataset.id);
      if (found) applyConsultationResult(found);
    });
  });
}

function executeForecastQuery(options = {}) {
  if (state.inFlightPromise) {
    return state.inFlightPromise;
  }

  const run = (async () => {
    const latRaw = $("input-lat") ? $("input-lat").value : DEFAULT_LOCATION.lat;
    const lonRaw = $("input-lon") ? $("input-lon").value : DEFAULT_LOCATION.lon;
    const lat = Number(latRaw);
    const lon = Number(lonRaw);
    const alignedFallback = getAlignedCurrentUtc();
    const datePart = ($("input-date") && $("input-date").value) || alignedFallback.date;
    const hourPart = ($("input-hour") && $("input-hour").value) || alignedFallback.hour;
    const targetTimeUtc = `${datePart}T${hourPart}`;
    const locationText = formatLocation(lat, lon);

    if ($("alert-card")) {
      $("alert-card").classList.add("hidden");
    }
    setLoadingState(true);

    let reportDay = datePart;
    let resultEntry = null;

    try {
      const res = await fetch("/api/consultas", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          payload: {
            lat,
            lon,
            target_time_utc: targetTimeUtc,
          },
        }),
      });
      const envelope = (await res.json()) || {};
      const data = envelope.data || {};
      const upstreamStatus = envelope.upstream_status ?? (res.ok ? 200 : res.status || 502);

      resultEntry = {
        id: (data.summary && data.summary.request_id) || data.request_id || `req-${Date.now()}`,
        status: upstreamStatus,
        latencyMs: envelope.latency_ms ?? null,
        locationText,
        targetTimeUtc,
        retrievedAtUtc: new Date().toISOString(),
        envelope,
        data,
        source: options.source || "manual",
      };

      state.history.unshift(resultEntry);
      if (state.history.length > 20) state.history.pop();
      applyConsultationResult(resultEntry);

      if (data.day) {
        reportDay = data.day;
      }
    } catch (_err) {
      resultEntry = {
        id: `err-${Date.now()}`,
        status: 0,
        latencyMs: null,
        locationText,
        targetTimeUtc,
        envelope: {
          ok: false,
          cause: "No se pudo conectar con el servicio de pronóstico. Verifica tu conexión e intenta nuevamente.",
        },
        data: {},
        source: options.source || "manual",
      };
      applyConsultationResult(resultEntry);
    } finally {
      if (state.inFlightPromise === run) {
        state.inFlightPromise = null;
      }
      setLoadingState(false);
    }

    if (reportDay) {
      await loadDailyReport(reportDay);
    }

    return resultEntry;
  })();

  state.inFlightPromise = run;
  return run;
}

async function handleSearchSubmit(e) {
  if (e && typeof e.preventDefault === "function") {
    e.preventDefault();
  }
  return executeForecastQuery({ source: "manual" });
}

function clearDailyReportDisplay(dayStr) {
  $("rep-ratio-pct").textContent = "—%";
  const bar = $("rep-ratio-bar");
  bar.style.width = "0%";
  bar.style.background = "#cbd5e1";
  $("rep-avg-range").textContent = "— °C";
  $("rep-count").textContent = "—";
  $("rep-within-note").textContent = "En acuerdo: —";
  $("rep-partial").textContent = "—";
  $("rep-ratio-note").textContent = "Porcentaje de pronósticos dentro del margen óptimo de 3.0 °C.";
  $("rep-updated").textContent = `Consultando ${dayStr}…`;
  if ($("report-error")) $("report-error").classList.add("hidden");
  if ($("rep-truncated-banner")) $("rep-truncated-banner").classList.add("hidden");
}

function showDailyReportError(dayStr, message) {
  $("rep-ratio-pct").textContent = "—%";
  const bar = $("rep-ratio-bar");
  bar.style.width = "0%";
  bar.style.background = "#cbd5e1";
  $("rep-avg-range").textContent = "— °C";
  $("rep-count").textContent = "—";
  $("rep-within-note").textContent = "En acuerdo: —";
  $("rep-partial").textContent = "—";
  $("rep-updated").textContent = `Error al consultar ${dayStr}`;
  if ($("rep-truncated-banner")) $("rep-truncated-banner").classList.add("hidden");
  const errEl = $("report-error");
  if (errEl) {
    errEl.textContent = `No se pudo obtener el reporte del ${dayStr}: ${message}`;
    errEl.classList.remove("hidden");
  }
}

async function loadDailyReport(dayStr) {
  const reqSeq = ++state.reportRequestSeq;
  state.activeDay = dayStr;
  state.dailyReport = null;
  state.dailyReportDay = null;
  $("report-day").value = dayStr;
  clearDailyReportDisplay(dayStr);

  try {
    const qs = new URLSearchParams({ day: dayStr });
    const res = await fetch(`/api/reportes?${qs.toString()}`);
    const envelope = await res.json();
    if (reqSeq !== state.reportRequestSeq || state.activeDay !== dayStr) {
      return;
    }

    if (envelope.upstream_status !== 200 || !envelope.data) {
      const cause =
        (envelope.data && envelope.data.cause) ||
        envelope.cause ||
        `HTTP ${envelope.upstream_status ?? res.status}`;
      showDailyReportError(dayStr, cause);
      return;
    }

    const rep = envelope.data;
    if (rep.day && rep.day !== dayStr) {
      showDailyReportError(dayStr, `La respuesta corresponde a ${rep.day} y no a ${dayStr}.`);
      return;
    }

    state.dailyReport = rep;
    state.dailyReportDay = dayStr;
    if ($("report-error")) $("report-error").classList.add("hidden");

    if (rep.empresa) {
      state.empresa = rep.empresa;
      $("hdr-empresa").textContent = rep.empresa;
    }

    const count = Number(rep.count ?? 0);
    const limit = Number(rep.limit ?? 100);
    const truncated = Boolean(rep.truncated);
    const ratio = Number(rep.within_3c_ratio ?? 0);
    const avgRange = Number(rep.avg_range_c ?? 0);
    const withinCount = Number(rep.within_3c_count ?? 0);
    const partialCount = Number(rep.partial_coverage_count ?? 0);

    const pct = count > 0 ? (ratio * 100).toFixed(1) : "0.0";
    $("rep-ratio-pct").textContent = `${pct}%`;
    const bar = $("rep-ratio-bar");
    bar.style.width = count > 0 ? `${Math.min(100, Math.max(0, ratio * 100)).toFixed(1)}%` : "0%";
    bar.style.background =
      count === 0 ? "#cbd5e1" : ratio >= 0.8 ? "#059669" : ratio >= 0.5 ? "#d97706" : "#e11d48";

    $("rep-avg-range").textContent = `${avgRange.toFixed(2)} °C`;
    $("rep-count").textContent = truncated ? `${count} / ${limit}` : String(count);
    $("rep-within-note").textContent = `En acuerdo (≤ 3 °C): ${withinCount}`;
    $("rep-partial").textContent = String(partialCount);
    $("rep-updated").textContent = `Actualizado: ${formatUtcPretty(rep.generated_at_utc)}`;

    const truncBanner = $("rep-truncated-banner");
    if (truncated) {
      $("rep-ratio-note").textContent = `Muestra parcial: primeros ${count} de ${limit} registros permitidos.`;
      if (truncBanner) {
        truncBanner.textContent = `Reporte truncado: se analizaron solo los primeros ${count} registros (límite diario ${limit}). Existen más consultas en esta fecha.`;
        truncBanner.classList.remove("hidden");
      }
    } else {
      $("rep-ratio-note").textContent = "Porcentaje de pronósticos dentro del margen óptimo de 3.0 °C.";
      if (truncBanner) truncBanner.classList.add("hidden");
    }
  } catch (err) {
    if (reqSeq !== state.reportRequestSeq || state.activeDay !== dayStr) {
      return;
    }
    showDailyReportError(dayStr, String(err && err.message ? err.message : err));
  }
}

function downloadFile(filename, mime, content) {
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

function exportJson() {
  const day = state.activeDay || todayUtc();
  const reportForDay = state.dailyReportDay === day ? state.dailyReport : null;
  const payload = {
    exported_at_utc: new Date().toISOString(),
    empresa: state.empresa,
    day,
    daily_report: reportForDay,
    consultations: state.history.map((h) => h.data),
  };
  downloadFile(
    `pronostico-consenso-${day}.json`,
    "application/json;charset=utf-8",
    JSON.stringify(payload, null, 2)
  );
}

function csvCell(val) {
  return `"${String(val ?? "").replace(/"/g, '""')}"`;
}

function exportCsv() {
  const day = state.activeDay || todayUtc();
  const rep = state.dailyReportDay === day ? state.dailyReport : null;
  const lines = [];
  lines.push(["empresa", "day", "count", "limit", "truncated", "within_3c_count", "within_3c_ratio", "avg_range_c", "partial_coverage_count", "s3_report_key", "request_id"].map(csvCell).join(","));
  if (rep) {
    lines.push(
      [
        rep.empresa,
        rep.day,
        rep.count,
        rep.limit ?? 100,
        Boolean(rep.truncated),
        rep.within_3c_count,
        rep.within_3c_ratio,
        rep.avg_range_c,
        rep.partial_coverage_count,
        rep.s3_report_key,
        rep.request_id,
      ]
        .map(csvCell)
        .join(",")
    );
  }
  lines.push("");
  lines.push(["request_id", "target_time_utc", "location", "status", "median_c", "range_c", "within_threshold", "sources_valid", "s3_raw_key"].map(csvCell).join(","));
  for (const h of state.history) {
    const s = h.data.summary || {};
    lines.push(
      [
        h.id,
        h.targetTimeUtc,
        h.locationText,
        h.status,
        s.median_c ?? "",
        s.range_c ?? "",
        s.within_threshold ?? "",
        s.sources_valid ?? h.data.sources_valid ?? "",
        h.data.s3_raw_key ?? "",
      ]
        .map(csvCell)
        .join(",")
    );
  }
  downloadFile(`pronostico-consenso-${day}.csv`, "text/csv;charset=utf-8", lines.join("\n"));
}

function bindEvents() {
  if (state.eventsBound) return;
  state.eventsBound = true;

  const locationInput = $("input-location");
  if (locationInput) {
    locationInput.addEventListener("change", (e) => {
      const val = e.target.value;
      if (val === "custom") {
        if ($("custom-coords")) $("custom-coords").classList.remove("hidden");
      } else {
        if ($("custom-coords")) $("custom-coords").classList.add("hidden");
        const [, lat, lon] = val.split("|");
        if ($("input-lat")) $("input-lat").value = lat;
        if ($("input-lon")) $("input-lon").value = lon;
      }
    });
  }

  if ($("btn-now")) {
    $("btn-now").addEventListener("click", () => setNowUtc());
  }
  if ($("search-form")) {
    $("search-form").addEventListener("submit", handleSearchSubmit);
  }
  if ($("btn-retry")) {
    $("btn-retry").addEventListener("click", () => executeForecastQuery({ source: "retry" }));
  }

  if ($("btn-prev-day")) {
    $("btn-prev-day").addEventListener("click", () => loadDailyReport(shiftDay(state.activeDay || todayUtc(), -1)));
  }
  if ($("btn-next-day")) {
    $("btn-next-day").addEventListener("click", () => loadDailyReport(shiftDay(state.activeDay || todayUtc(), 1)));
  }
  if ($("report-day")) {
    $("report-day").addEventListener("change", (e) => {
      if (e.target.value) loadDailyReport(e.target.value);
    });
  }

  if ($("btn-export-csv")) {
    $("btn-export-csv").addEventListener("click", exportCsv);
  }
  if ($("btn-export-json")) {
    $("btn-export-json").addEventListener("click", exportJson);
  }
}

async function bootstrapApp(options = {}) {
  if (!state.eventsBound) {
    initTimeInputs();
    renderIdleProviders();
    bindEvents();
  }

  if (state.initialAutoLoadStarted) {
    return state.inFlightPromise || Promise.resolve(null);
  }

  state.initialAutoLoadStarted = true;
  syncDefaultInputs(options.now);

  loadServiceStatus();
  return executeForecastQuery({ source: "autoload" });
}

function resetForTests() {
  state.empresa = "";
  state.activeDay = "";
  state.dailyReport = null;
  state.history = [];
  state.activeId = null;
  state.eventsBound = false;
  state.initialAutoLoadStarted = false;
  state.inFlightPromise = null;
  setLoadingState(false);
}

globalThis.__WC_APP__ = {
  DEFAULT_LOCATION,
  getAlignedCurrentUtc,
  syncDefaultInputs,
  bootstrapApp,
  executeForecastQuery,
  state,
  resetForTests,
};

if (typeof document !== "undefined" && globalThis.__WC_DISABLE_AUTO_BOOT__ !== true) {
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => {
      bootstrapApp();
    });
  } else {
    bootstrapApp();
  }
}
