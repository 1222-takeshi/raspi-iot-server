/* ── Config ── */
const MAX_POINTS = 60;
const WS_URL = `ws://${location.host}/ws`;
const API_BASE = "/api/sensors";

/* ── Chart setup ── */
const chartDefaults = {
  type: "line",
  options: {
    animation: false,
    responsive: true,
    maintainAspectRatio: true,
    aspectRatio: 2.5,
    plugins: { legend: { display: false } },
    scales: {
      x: {
        ticks: { color: "#8892a4", maxTicksLimit: 6, maxRotation: 0 },
        grid: { color: "#2e3248" },
      },
      y: {
        ticks: { color: "#8892a4" },
        grid: { color: "#2e3248" },
      },
    },
    elements: { point: { radius: 0 }, line: { tension: 0.3, borderWidth: 2 } },
  },
};

function makeChart(id, color) {
  const ctx = document.getElementById(id).getContext("2d");
  return new Chart(ctx, {
    ...chartDefaults,
    data: {
      labels: [],
      datasets: [{ data: [], borderColor: color, backgroundColor: color + "22", fill: true }],
    },
    options: { ...chartDefaults.options },
  });
}

const tempChart = makeChart("chart-temp", "#f97316");
const humiChart = makeChart("chart-humi", "#38bdf8");

/* ── DOM helpers ── */
const $ = (id) => document.getElementById(id);

function fmt(v, dec = 1) {
  return v != null ? Number(v).toFixed(dec) : "--";
}

function parseTimestamp(ts) {
  // Treat bare ISO strings (no UTC offset) as UTC to match DB storage
  const normalized = /Z|[+-]\d{2}:\d{2}$/.test(ts) ? ts : ts.replace(" ", "T") + "Z";
  return new Date(normalized);
}

function timeLabel(ts) {
  const d = parseTimestamp(ts);
  return d.toLocaleTimeString("ja-JP", {
    hour: "2-digit", minute: "2-digit", second: "2-digit",
    timeZone: "Asia/Tokyo",
  });
}

function selectedDevice() {
  return $("device-select").value;
}

/* ── Device online/offline tracking ── */
// Matches the WARN threshold in scripts/diagnose-device.sh
const OFFLINE_THRESHOLD_MS = 90 * 1000;
const deviceLastSeen = {}; // device_id -> Date

function noteDeviceSeen(deviceId, ts) {
  if (!deviceId || !ts) return;
  const d = parseTimestamp(ts);
  const prev = deviceLastSeen[deviceId];
  if (!prev || d > prev) deviceLastSeen[deviceId] = d;
}

function updateDeviceStatusBadge() {
  const badge = $("device-status");
  if (!badge) return;
  const device = selectedDevice();
  const lastSeen = device ? deviceLastSeen[device] : null;
  if (!device || !lastSeen) {
    badge.hidden = true;
    return;
  }
  const ageMs = Date.now() - lastSeen.getTime();
  badge.hidden = false;
  if (ageMs <= OFFLINE_THRESHOLD_MS) {
    badge.textContent = "● オンライン";
    badge.className = "badge badge-online";
  } else {
    badge.textContent = "● オフライン";
    badge.className = "badge badge-offline";
  }
}

/* ── Update UI with a reading ── */
function applyReading(r) {
  $("temp-value").textContent = fmt(r.temperature);
  $("humi-value").textContent = fmt(r.humidity);
  $("last-updated").textContent = timeLabel(r.timestamp);
}

/* ── Push a point onto a chart ── */
function pushPoint(chart, label, value) {
  const { labels, datasets } = chart.data;
  labels.push(label);
  datasets[0].data.push(value);
  if (labels.length > MAX_POINTS) {
    labels.shift();
    datasets[0].data.shift();
  }
  chart.update("none");
}

function clearCharts() {
  for (const chart of [tempChart, humiChart]) {
    chart.data.labels = [];
    chart.data.datasets[0].data = [];
    chart.update("none");
  }
}

/* ── Load device list ── */
async function loadDevices() {
  try {
    const res = await fetch(`${API_BASE}/devices`);
    const devices = await res.json();
    const select = $("device-select");
    const current = select.value;

    select.innerHTML = '<option value="">デバイスを選択...</option>';
    for (const d of devices) {
      const opt = document.createElement("option");
      opt.value = d.device_id;
      opt.textContent = d.device_id;
      select.appendChild(opt);
      noteDeviceSeen(d.device_id, d.last_seen);
    }

    // Restore selection or pick first device
    if (current && devices.find((d) => d.device_id === current)) {
      select.value = current;
    } else if (devices.length > 0) {
      select.value = devices[0].device_id;
    }
    updateDeviceStatusBadge();
    return select.value;
  } catch (e) {
    console.error("loadDevices failed:", e);
    return "";
  }
}

/* ── Load latest reading (shown even when outside selected period) ── */
async function loadLatest() {
  const device = selectedDevice();
  if (!device) return;
  try {
    const res = await fetch(`${API_BASE}/latest?device_id=${encodeURIComponent(device)}`);
    const r = await res.json();
    if (r) {
      applyReading(r);
      noteDeviceSeen(device, r.timestamp);
      updateDeviceStatusBadge();
    }
  } catch (e) {
    console.error("loadLatest failed:", e);
  }
}

/* ── Load history from API ── */
async function loadHistory(minutes) {
  const device = selectedDevice();
  if (!device) return;
  try {
    const res = await fetch(`${API_BASE}/history?device_id=${encodeURIComponent(device)}&minutes=${minutes}`);
    const rows = await res.json();

    clearCharts();
    const slice = rows.slice(-MAX_POINTS);
    for (const r of slice) {
      const lbl = timeLabel(r.timestamp);
      tempChart.data.labels.push(lbl);
      tempChart.data.datasets[0].data.push(r.temperature);
      humiChart.data.labels.push(lbl);
      humiChart.data.datasets[0].data.push(r.humidity);
    }
    tempChart.update("none");
    humiChart.update("none");

    if (slice.length > 0) applyReading(slice[slice.length - 1]);
  } catch (e) {
    console.error("loadHistory failed:", e);
  }
}

/* ── Format a minute count as a human-readable Japanese duration ── */
function fmtDuration(minutes) {
  if (minutes < 60) return `${minutes}分`;
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return rest === 0 ? `${hours}時間` : `${hours}時間${rest}分`;
}

/* ── Load stats from API ── */
async function loadStats(minutes) {
  const device = selectedDevice();
  if (!device) return;
  try {
    const res = await fetch(`${API_BASE}/stats?device_id=${encodeURIComponent(device)}&minutes=${minutes}`);
    const s = await res.json();
    $("stat-temp-min").textContent = fmt(s.temperature.min) + " °C";
    $("stat-temp-avg").textContent = fmt(s.temperature.avg) + " °C";
    $("stat-temp-max").textContent = fmt(s.temperature.max) + " °C";
    $("stat-humi-min").textContent = fmt(s.humidity.min) + " %";
    $("stat-humi-avg").textContent = fmt(s.humidity.avg) + " %";
    $("stat-humi-max").textContent = fmt(s.humidity.max) + " %";

    // 選択期間より実データの方が短い場合、その旨を注記する
    const notice = $("stats-coverage-notice");
    if (notice) {
      const coverage = s.coverage_minutes;
      if (typeof coverage === "number" && coverage < minutes && s.count > 0) {
        notice.textContent = `⚠ 実際のデータは直近${fmtDuration(coverage)}のみです`;
        notice.hidden = false;
      } else {
        notice.hidden = true;
      }
    }
  } catch (e) {
    console.error("loadStats failed:", e);
  }
}

/* ── WebSocket ── */
let ws = null;
let wsRetryDelay = 2000;

function connectWS() {
  ws = new WebSocket(WS_URL);

  ws.onopen = () => {
    const el = $("ws-status");
    el.textContent = "● 接続中";
    el.className = "badge badge-connected";
    wsRetryDelay = 2000;
  };

  ws.onmessage = (ev) => {
    const r = JSON.parse(ev.data);
    // Camera events have their own shape — don't treat them as sensor readings
    if (r.type === "camera_event") {
      prependCameraEvent(r);
      return;
    }
    // Update device list if a new device appears
    const select = $("device-select");
    const exists = [...select.options].some((o) => o.value === r.device_id);
    if (!exists) {
      const opt = document.createElement("option");
      opt.value = r.device_id;
      opt.textContent = r.device_id;
      select.appendChild(opt);
      // Auto-select if no device is selected
      if (!select.value) select.value = r.device_id;
    }

    noteDeviceSeen(r.device_id, r.timestamp);

    // Only update charts for the currently selected device
    if (r.device_id !== selectedDevice()) {
      updateDeviceStatusBadge();
      return;
    }

    const lbl = timeLabel(r.timestamp);
    applyReading(r);
    pushPoint(tempChart, lbl, r.temperature);
    pushPoint(humiChart, lbl, r.humidity);
    updateDeviceStatusBadge();
    loadStats(Number($("period-select").value));
  };

  ws.onerror = (err) => {
    console.warn("WebSocket error", err);
  };

  ws.onclose = () => {
    const el = $("ws-status");
    el.textContent = "● 切断中";
    el.className = "badge badge-disconnected";
    setTimeout(connectWS, wsRetryDelay);
    wsRetryDelay = Math.min(wsRetryDelay * 2, 30000);
  };
}

/* ── Event listeners ── */
$("device-select").addEventListener("change", async () => {
  clearCharts();
  updateDeviceStatusBadge();
  const m = Number($("period-select").value);
  await loadLatest();
  await loadHistory(m);
  await loadStats(m);
});

$("period-select").addEventListener("change", (e) => {
  const m = Number(e.target.value);
  loadHistory(m);
  loadStats(m);
});

// Refresh device list every 30 s (picks up newly connected ESP32s)
setInterval(loadDevices, 30_000);

// Re-evaluate the online/offline badge every 5 s even with no new events,
// so a device that simply stops sending is reflected without a page reload
setInterval(updateDeviceStatusBadge, 5_000);

/* ── Camera events (person detection webhooks from server_for_esp32cam) ── */
const MAX_CAMERA_EVENTS_SHOWN = 20;

function cameraEventLine(e) {
  const li = document.createElement("li");
  const when = new Date(e.detected_at).toLocaleString("ja-JP", {
    timeZone: "Asia/Tokyo",
    month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit",
  });
  li.textContent = `👤 ${when} ${e.camera_id} 人物検知 (score ${Number(e.score).toFixed(2)})`;
  return li;
}

function prependCameraEvent(e) {
  const list = $("camera-events");
  if (!list) return;
  list.prepend(cameraEventLine(e));
  while (list.children.length > MAX_CAMERA_EVENTS_SHOWN) {
    list.removeChild(list.lastChild);
  }
}

async function loadCameraEvents() {
  const list = $("camera-events");
  if (!list) return;
  try {
    const res = await fetch(`/api/camera/events?limit=${MAX_CAMERA_EVENTS_SHOWN}`);
    if (!res.ok) return;
    const events = await res.json();
    list.replaceChildren(...events.map(cameraEventLine));
  } catch (err) {
    console.warn("camera events load failed", err);
  }
}

/* ── Init ── */
(async () => {
  await loadDevices();
  const minutes = Number($("period-select").value);
  await loadLatest();
  updateDeviceStatusBadge();
  await loadHistory(minutes);
  await loadStats(minutes);
  await loadCameraEvents();
  connectWS();
})();
