/**
 * app.js — Greenhouse Monitor dashboard logic.
 * Connects to the API Gateway REST API backed by AWS Lambda + DynamoDB.
 */

// ── DOM refs ───────────────────────────────────────────────────
const temperatureEl   = document.getElementById("temperature");
const humidityEl      = document.getElementById("humidity");
const pressureEl      = document.getElementById("pressure");
const vpdEl           = document.getElementById("vpd");
const vpdStatusSubEl  = document.getElementById("vpd-status-sub");
const tempTrendSubEl  = document.getElementById("temp-trend-sub");
const humidTrendSubEl = document.getElementById("humid-trend-sub");
const pressTrendSubEl = document.getElementById("press-trend-sub");
const warningBannerEl = document.getElementById("warning-banner");
const warningPanelEl  = document.getElementById("warning-panel");
const warningsEl      = document.getElementById("warnings");
const settingsForm    = document.getElementById("settings-form");
const settingsResult  = document.getElementById("settings-result");
const alertsTbodyEl   = document.getElementById("alerts-tbody");
const suddenChangeEl  = document.getElementById("sudden-change");
const trendEl         = document.getElementById("trend");
const humidityTrendEl = document.getElementById("humidity-trend");
const vpdBadgeEl      = document.getElementById("vpd-badge");
const moldRiskEl      = document.getElementById("mold-risk");
const heatStressEl    = document.getElementById("heat-stress");
const weatherPredEl   = document.getElementById("weather-prediction");
const predictionEl    = document.getElementById("prediction");
const tempCardEl      = document.getElementById("temp-card");
const humidCardEl     = document.getElementById("humid-card");
const pressCardEl     = document.getElementById("press-card");
const vpdCardEl       = document.getElementById("vpd-card");
const userEmailEl     = document.getElementById("user-email");
const logoutBtn       = document.getElementById("logout-btn");
const lastUpdateEl    = document.getElementById("last-update");

let tempChart, humidChart, pressChart;
let currentThresholds = null;
const deviceId = () => window.APP_CONFIG.defaultDeviceId;

// ── Init ───────────────────────────────────────────────────────

function init() {
    if (!requireAuth()) return;
    if (userEmailEl) userEmailEl.textContent = localStorage.getItem("env_user_email") || "User";
    if (logoutBtn) logoutBtn.addEventListener("click", logout);
    if (settingsForm) settingsForm.addEventListener("submit", onSaveSettings);
    document.getElementById("export-btn")?.addEventListener("click", onExport);
    refreshLoop();
    setInterval(refreshLoop, 5000);
}

// ── Charts ─────────────────────────────────────────────────────

function thresholdLine(labels, value) {
    return {
        data: labels.map(() => value),
        borderColor: "rgba(248,81,73,0.45)",
        backgroundColor: "transparent",
        borderWidth: 1,
        borderDash: [5, 4],
        pointRadius: 0,
        fill: false,
        tension: 0,
    };
}

function makeChartConfig(label, color, bg, labels, values, minVal, maxVal) {
    const tick = { color: "#7d8590" };
    const grid = { color: "rgba(48,54,61,0.8)" };
    const datasets = [{ label, data: values, borderColor: color, backgroundColor: bg, borderWidth: 2, fill: true, pointRadius: 1.5, tension: 0.25 }];
    if (minVal != null) {
        datasets.push(thresholdLine(labels, minVal));
        datasets.push(thresholdLine(labels, maxVal));
    }
    return {
        type: "line",
        data: { labels, datasets },
        options: {
            responsive: true, maintainAspectRatio: false, color: "#7d8590",
            scales: { x: { ticks: { ...tick, maxTicksLimit: 6 }, grid }, y: { ticks: tick, grid } },
            plugins: { legend: { display: false } },
        },
    };
}

function updateCharts(items) {
    const labels = items.map((r) => r.timestamp.slice(11));
    const tv = items.map((r) => r.temperature);
    const hv = items.map((r) => r.humidity);
    const pv = items.map((r) => r.pressure);
    const th = currentThresholds;

    if (!tempChart) {
        tempChart  = new Chart(document.getElementById("tempChart"),  makeChartConfig("Temperature", "#f85149", "rgba(248,81,73,0.12)",  labels, tv, th?.temperature_min, th?.temperature_max));
        humidChart = new Chart(document.getElementById("humidChart"), makeChartConfig("Humidity",    "#58a6ff", "rgba(88,166,255,0.12)", labels, hv, th?.humidity_min,    th?.humidity_max));
        pressChart = new Chart(document.getElementById("pressChart"), makeChartConfig("Pressure",    "#3ddbbf", "rgba(61,219,191,0.12)", labels, pv, th?.pressure_min,    th?.pressure_max));
        return;
    }
    const infos = [
        { chart: tempChart,  vals: tv, minK: "temperature_min", maxK: "temperature_max" },
        { chart: humidChart, vals: hv, minK: "humidity_min",    maxK: "humidity_max" },
        { chart: pressChart, vals: pv, minK: "pressure_min",    maxK: "pressure_max" },
    ];
    infos.forEach(({ chart, vals, minK, maxK }) => {
        chart.data.labels = labels;
        chart.data.datasets[0].data = vals;
        if (th && chart.data.datasets.length >= 3) {
            chart.data.datasets[1].data = labels.map(() => th[minK]);
            chart.data.datasets[2].data = labels.map(() => th[maxK]);
        }
        chart.update();
    });
}

// ── Badge helpers ──────────────────────────────────────────────

function applyBadge(el, text, cls) {
    if (!el) return;
    el.className = `badge ${cls}`;
    el.textContent = text;
}

function trendBadge(trend) {
    const MAP = {
        rising:             ["badge-up",      "↑ Rising"],
        falling:            ["badge-down",     "↓ Falling"],
        stable:             ["badge-stable",   "→ Stable"],
        insufficient_data:  ["badge-neutral",  "Insufficient data"],
    };
    return MAP[trend] || ["badge-neutral", trend || "--"];
}

function vpdBadgeClass(vpd) {
    if (vpd === null || vpd === undefined) return "badge-neutral";
    if (vpd < 0.4)  return "badge-down";
    if (vpd < 0.8)  return "badge-neutral";
    if (vpd < 1.5)  return "badge-stable";
    return "badge-up";
}

function riskBadgeClass(text) {
    if (!text) return "badge-neutral";
    const lc = text.toLowerCase();
    if (lc.startsWith("high"))     return "badge-up";
    if (lc.startsWith("moderate")) return "badge-warn";
    return "badge-stable";
}

// ── Rendering ──────────────────────────────────────────────────

function fmt(v) { return v == null ? "--" : String(v); }

function renderStatus(data) {
    if (!data.latest) return;
    const latest   = data.latest;
    const analysis = data.analysis || {};

    temperatureEl.textContent = fmt(latest.temperature);
    humidityEl.textContent    = fmt(latest.humidity);
    pressureEl.textContent    = fmt(latest.pressure);

    // VPD card
    const vpd = latest.vpd ?? analysis.vpd;
    if (vpdEl) vpdEl.textContent = vpd != null ? vpd.toFixed(2) : "--";
    if (vpdStatusSubEl) vpdStatusSubEl.textContent = analysis.vpd_status || "";

    // Sub-trend labels under metric cards
    if (tempTrendSubEl)  tempTrendSubEl.textContent  = trendBadge(analysis.temperature_trend)[1];
    if (humidTrendSubEl) humidTrendSubEl.textContent = trendBadge(analysis.humidity_trend)[1];
    if (pressTrendSubEl) pressTrendSubEl.textContent = analysis.pressure_trend || "";

    // Last update timestamp
    if (lastUpdateEl) lastUpdateEl.textContent = `Last: ${latest.timestamp?.slice(11) || "--"} UTC`;

    currentThresholds = data.thresholds;

    const warnings = data.warnings || [];
    renderWarnings(warnings);

    const isWarn = (metric) => warnings.some((w) => w.toLowerCase().includes(metric));
    tempCardEl?.classList.toggle("warning",  isWarn("temperature"));
    humidCardEl?.classList.toggle("warning", isWarn("humidity"));
    pressCardEl?.classList.toggle("warning", isWarn("pressure"));

    // VPD card warning when outside comfortable zone
    const vpdVal = vpd ?? 0;
    vpdCardEl?.classList.toggle("warning", vpdVal < 0.4 || vpdVal > 1.5);

    // Sudden change badge
    const sc = analysis.sudden_change || "none";
    if (suddenChangeEl) {
        if (sc === "none")                  applyBadge(suddenChangeEl, "No sudden change", "badge badge-stable");
        else if (sc.startsWith("sudden_spike")) applyBadge(suddenChangeEl, sc, "badge badge-up");
        else                                applyBadge(suddenChangeEl, sc, "badge badge-down");
    }

    // Trend badges
    const [tCls, tLabel] = trendBadge(analysis.temperature_trend);
    applyBadge(trendEl, tLabel, `badge ${tCls}`);

    const [hCls, hLabel] = trendBadge(analysis.humidity_trend);
    applyBadge(humidityTrendEl, hLabel, `badge ${hCls}`);

    // VPD badge
    applyBadge(vpdBadgeEl, analysis.vpd_status || "--", `badge ${vpdBadgeClass(vpd)}`);

    // Mould risk
    const moldText = analysis.mold_risk || "--";
    applyBadge(moldRiskEl, moldText, `badge ${riskBadgeClass(moldText)}`);

    // Heat stress
    const heatText = analysis.heat_stress || "--";
    applyBadge(heatStressEl, heatText, `badge ${riskBadgeClass(heatText)}`);

    // Text predictions
    if (weatherPredEl) weatherPredEl.textContent = analysis.weather_prediction || "--";
    if (predictionEl)  predictionEl.textContent  = analysis.minutes_to_threshold || "--";

    // Pre-fill settings form
    if (settingsForm && data.thresholds) {
        Object.entries(data.thresholds).forEach(([k, v]) => {
            const inp = settingsForm.elements.namedItem(k);
            if (inp) inp.value = v;
        });
    }
}

function renderWarnings(warnings) {
    if (!warningsEl) return;
    warningsEl.innerHTML = "";
    if (!warnings.length) {
        warningBannerEl?.classList.replace("alert", "safe") || warningBannerEl?.classList.add("safe");
        warningBannerEl?.classList.remove("alert");
        if (warningBannerEl) warningBannerEl.textContent = "Greenhouse status is normal";
        warningPanelEl?.classList.remove("warning");
        const li = document.createElement("li");
        li.textContent = "No active alerts"; li.className = "safe";
        warningsEl.appendChild(li);
        return;
    }
    warningBannerEl?.classList.remove("safe");
    warningBannerEl?.classList.add("alert");
    if (warningBannerEl) warningBannerEl.textContent = `Active alerts: ${warnings.join(" | ")}`;
    warningPanelEl?.classList.add("warning");
    warnings.forEach((w) => {
        const li = document.createElement("li");
        li.textContent = w; li.className = "alert";
        warningsEl.appendChild(li);
    });
}

function renderAlerts(items) {
    if (!alertsTbodyEl) return;
    alertsTbodyEl.innerHTML = "";
    if (!items?.length) {
        const tr = document.createElement("tr");
        tr.innerHTML = '<td colspan="2" style="color:var(--muted)">No alert events recorded</td>';
        alertsTbodyEl.appendChild(tr);
        return;
    }
    items.forEach((item) => {
        const tr = document.createElement("tr");
        tr.innerHTML = `<td>${item.timestamp}</td><td class="alert">${item.message || item.warnings || ""}</td>`;
        alertsTbodyEl.appendChild(tr);
    });
}

// ── API calls ──────────────────────────────────────────────────

async function loadStatus() {
    const resp = await apiFetch(`/api/status?device_id=${deviceId()}`);
    if (!resp.ok) throw new Error("Status fetch failed");
    renderStatus(await resp.json());
}

async function loadHistory() {
    const resp = await apiFetch(`/api/readings?device_id=${deviceId()}&limit=120`);
    if (!resp.ok) throw new Error("History fetch failed");
    const { items = [] } = await resp.json();
    updateCharts(items);
}

async function loadAlerts() {
    const resp = await apiFetch(`/api/alerts?device_id=${deviceId()}&limit=20`);
    if (!resp.ok) return;
    const { items = [] } = await resp.json();
    renderAlerts(items);
}

async function onSaveSettings(event) {
    event.preventDefault();
    if (settingsResult) settingsResult.textContent = "Saving…";
    const payload = { device_id: deviceId() };
    new FormData(settingsForm).forEach((v, k) => { payload[k] = v; });
    const resp = await apiFetch("/api/settings", {
        method: "POST",
        body: JSON.stringify(payload),
    });
    const result = await resp.json();
    if (settingsResult) {
        settingsResult.textContent = resp.ok
            ? "Thresholds saved and synced to device"
            : (result.error || "Save failed");
    }
    if (resp.ok) await loadStatus();
}

async function onExport() {
    const resp = await apiFetch(`/api/export?device_id=${deviceId()}`);
    if (!resp.ok) { alert("Export failed"); return; }
    const csv = await resp.text();
    const blob = new Blob([csv], { type: "text/csv" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url; a.download = `${deviceId()}-readings.csv`;
    a.click(); URL.revokeObjectURL(url);
}

async function refreshLoop() {
    try {
        await Promise.all([loadStatus(), loadHistory(), loadAlerts()]);
    } catch (err) {
        if (settingsResult) settingsResult.textContent = String(err);
    }
}

// ── Bootstrap ──────────────────────────────────────────────────
document.addEventListener("DOMContentLoaded", init);
