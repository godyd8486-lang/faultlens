/* FaultLens live demo — browser glue and English report renderer.
 *
 * Loads the repository's own Python package into Pyodide (CPython 3.12 -> WASM),
 * calls the same Orchestrator the Flask app calls, and renders its report in
 * English using webdemo/i18n_en.json (the Korean report strings are the primary
 * output of the pipeline; the dictionary is the presentation layer for this page).
 */
const $ = (id) => document.getElementById(id);
const PYODIDE_URL = "https://cdn.jsdelivr.net/pyodide/v0.26.4/full/";
const APP_DIR = "/home/pyodide/app/";

let TR = {};
let FAULTS = {};
let PY = null;          // callables: overview, diagnose, feedback, faults, demoMeasurements
let lastCaseId = null;
let ready = false;

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const tr = (s) => (s && Object.prototype.hasOwnProperty.call(TR, s)) ? TR[s] : (s || "");
const trTitle = (s) => {
  if (s && Object.prototype.hasOwnProperty.call(TR, s)) return TR[s];
  const m = String(s || "").match(/\(([^)]*[A-Za-z][^)]*)\)/);
  if (m) { const x = m[1].trim(); return x.charAt(0).toUpperCase() + x.slice(1); }
  return s || "";
};

const PRESETS = [
  { label: "M-204 bearing · STOP_AND_HOLD", query: "M-204 motor: high-frequency vibration and noise; bearing temperature 78 C. Fault code M-VB-07.", meas: "vibration" },
  { label: "AHU-05 coil · PERMITS", query: "AHU-05 air handling unit: cooling capacity dropped and coil temperature difference fell. Fault code A-CO-02.", meas: "" },
  { label: "P-101 cavitation · STOP_AND_HOLD", query: "P-101 cooling-water pump: vibration rising and discharge pressure fluctuating. Suction strainer differential pressure 0.5 bar. Fault code P-AL-01.", meas: "" },
  { label: "PNL-02 ELCB trips · imbalance tool", query: "PNL-02 distribution panel: the earth leakage breaker trips repeatedly after rain.", meas: JSON.stringify({ phases: [139, 141, 152] }) },
];

function setStatus(t) { $("status").textContent = t; }

function buildPresetButtons() {
  const box = $("presets");
  PRESETS.forEach((p, i) => {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = p.label;
    b.dataset.idx = String(i);
    b.addEventListener("click", () => runPreset(i));
    box.appendChild(b);
  });
}

function fillPreset(i) {
  const p = PRESETS[i];
  $("query").value = p.query;
  $("measure").value = p.meas === "vibration" ? (PY ? String(PY.demoMeasurements()) : "") : p.meas;
}

async function runPreset(i) {
  if (!ready) return;
  fillPreset(i);
  await runDiagnosis();
}

async function initEngine() {
  const t0 = performance.now();
  const [i18nRes, manifestRes] = await Promise.all([fetch("i18n_en.json"), fetch("engine/manifest.json")]);
  TR = await i18nRes.json();
  const manifest = await manifestRes.json();

  $("engine").textContent = "Python 3.12 (Pyodide) · loading…";
  const pyodide = await loadPyodide({ indexURL: PYODIDE_URL });
  await pyodide.loadPackage(["numpy", "sqlite3"]);

  for (const rel of manifest) {
    const r = await fetch(rel);
    if (!r.ok) throw new Error("could not fetch " + rel + " (" + r.status + ")");
    const text = await r.text();
    const full = APP_DIR + rel;
    pyodide.FS.mkdirTree(full.split("/").slice(0, -1).join("/"));
    pyodide.FS.writeFile(full, text, { encoding: "utf8" });
  }
  const glueRes = await fetch("glue.py");
  const glue = await glueRes.text();
  await pyodide.runPythonAsync(glue);

  const g = pyodide.globals;
  PY = {
    overview: g.get("overview"),
    faults: g.get("faults_json"),
    diagnose: g.get("diagnose"),
    feedback: g.get("feedback"),
    demoMeasurements: g.get("demo_measurements"),
  };
  const list = JSON.parse(String(PY.faults()));
  FAULTS = {};
  for (const f of list) FAULTS[f.id] = f;

  ready = true;
  const ms = Math.round(performance.now() - t0);
  $("engine").textContent = `Python 3.12 · Pyodide ready in ${(ms / 1000).toFixed(1)} s`;
  $("engine").className = "pill ok";
  $("run").disabled = false;
  window.__fl = { ready: true, loadMs: ms };
  await refreshStats();
  await runPreset(0);   // first screen: one real diagnosis, STOP_AND_HOLD under SR-01
}

async function refreshStats() {
  try {
    const d = JSON.parse(String(PY.overview()));
    $("stats").textContent = `${d.equipment} equipment · ${d.faults} faults · ${d.safety_rules} rules · ${d.memory.total} cases`;
  } catch (e) { /* leave default text */ }
}

async function runDiagnosis() {
  if (!ready) return;
  const query = $("query").value.trim();
  if (!query) { setStatus("Enter a complaint first."); return; }
  const t0 = performance.now();
  setStatus("Running…");
  const out = JSON.parse(String(PY.diagnose(query, $("measure").value)));
  if (out.error) { setStatus(out.error); return; }
  render(out);
  const wall = Math.round(performance.now() - t0);
  setStatus(`${out.elapsed_ms} ms in Python (${wall} ms wall) · case #${out.case_id}`);
  await refreshStats();
}

/* ---------- English rendering of the report ---------- */

function headline(safety) {
  const b = safety.blocked_steps || [];
  if (!b.length) return "Safety gate: no steps blocked (permits only).";
  const f = b[0];
  return `Safety gate: ${b.length} step${b.length > 1 ? "s" : ""} blocked — "${tr(f.step)}" must not start until the ${f.rule} (${tr(f.rule_title)}) precondition is met.`;
}

function summaryText(report) {
  const top = report.diagnosis.top;
  if (!top) return "No registered fault type matched the input.";
  const f = FAULTS[top.id];
  const checks = f ? f.checks.slice(0, 3).map(tr).join(" → ") : "";
  const fix = f ? tr(f.fix) : "";
  return `Most likely cause: ${trTitle(top.title)} (${top.code}). Checks: ${checks}. Action: ${fix}`;
}

function evidenceText(e) {
  if (e.type === "tool_error") return `${e.tool} failed: ${e.text}`;
  const r = e.result || {};
  switch (e.tool) {
    case "fault_code_lookup":
      return r.found ? `Fault code ${r.code} → ${trTitle(r.title)}` : `Fault code ${r.code} is not in the library`;
    case "vibration_fft": {
      const peaks = (r.peaks || []).map((p) => `${Number(p.freq_hz).toFixed(1)} Hz` + (p.order !== undefined ? ` (${Number(p.order).toFixed(2)}X)` : "")).join(", ");
      const hints = (r.hints || []).map(tr).join("; ");
      return `Peaks ${peaks}; RMS ${r.rms}${hints ? "; " + hints : ""}`;
    }
    case "temperature_trend": {
      const eta = (r.hours_to_limit === null || r.hours_to_limit === undefined)
        ? (r.exceeded ? "limit already exceeded" : "no upward trend to the limit")
        : `${r.hours_to_limit} h to ${r.limit_c} °C`;
      return `current ${r.last_c} °C, ${r.slope_c_per_h} °C/h (${tr(r.trend)}), ${eta}`;
    }
    case "current_balance":
      return `average ${r.avg_a} A, imbalance ${r.imbalance_pct}% → ${tr(r.verdict)}`;
    case "spare_parts":
      if (r.found && r.parts) return "Parts: " + Object.entries(r.parts).map(([k, v]) => `${k}=${v}`).join(", ");
      return `No parts on file for ${r.equipment_id || "this asset"}`;
    case "unit_convert":
      return `${r.value} ${r.to}`;
  }
  return tr(e.text);
}

function nextActions(report) {
  const out = [];
  const planner = (report.trace || []).find((t) => t.agent === "Planner");
  const missing = planner && planner.detail && planner.detail.missing ? planner.detail.missing : [];
  if (missing.length) out.push("Missing measurement: " + missing.map(tr).join(", "));
  const blocked = report.safety.blocked_steps || [];
  if (blocked.length) out.push("Precondition to release the hold: " + tr(blocked[0].precondition));
  if ((report.safety.permits || []).length) out.push("Check permits: " + report.safety.permits.map(tr).join(", "));
  return out;
}

function render(report) {
  $("result").classList.remove("hidden");
  lastCaseId = report.case_id || null;

  const vmap = { STOP_AND_HOLD: ["STOP AND HOLD", ""], PROCEED_WITH_PERMITS: ["PERMITS REQUIRED", "warn"], PROCEED: ["PROCEED", "go"] };
  const [label, cls] = vmap[report.safety.verdict] || [report.safety.verdict, "warn"];
  const v = $("verdict");
  v.className = `verdict ${cls}`;
  v.innerHTML = `<strong>${esc(label)}</strong><div class="head">${esc(headline(report.safety))}</div>` +
    `<em>confidence ${Math.round((report.diagnosis.confidence || 0) * 100)}% · ${esc(tr(report.diagnosis.confidence_note))}</em>`;

  const top = report.diagnosis.top;
  $("diagnosis").innerHTML = top
    ? `<p class="big">${esc(trTitle(top.title))}</p>
       <p class="mono">${esc(top.code)} · severity ${esc(top.severity)} · score ${Number(top.score).toFixed(1)}</p>
       <p class="hint">${esc(summaryText(report))}</p>
       <p class="hint">Alternatives: ${report.diagnosis.alternatives.map((a) => esc(trTitle(a.title))).join(" / ") || "none"}</p>`
    : `<p class="hint">${esc(tr(report.summary)) || "No registered fault type matched the input."}</p>`;

  const blocked = report.safety.blocked_steps || [];
  $("safety").innerHTML = `
    <p class="mono">verdict: ${esc(report.safety.verdict)} · ${report.system.rules_evaluated} rules evaluated</p>
    <p class="hint"><b>Required permits</b></p>
    <ul>${report.safety.permits.map((p) => `<li>${esc(tr(p))}</li>`).join("") || "<li>none</li>"}</ul>
    <p class="hint"><b>Blocked steps</b></p>
    <ul>${blocked.map((b) => `<li><span class="rule">${esc(b.rule)}</span> ${esc(tr(b.step))}<br><span class="hint">Precondition: ${esc(tr(b.precondition))}</span></li>`).join("") || "<li>none</li>"}</ul>`;

  $("plan").innerHTML = report.safety.findings.map((f) =>
    `<li class="${f.blocked ? "blocked" : ""}">${esc(tr(f.step))}${f.rules.length ? `<span class="rule">${esc(f.rules.join(","))}</span>` : ""}</li>`).join("");

  const na = nextActions(report);
  $("nextActions").innerHTML = na.length
    ? `<p class="hint"><b>Next actions</b></p><ul>${na.map((a) => `<li>${esc(a)}</li>`).join("")}</ul>` : "";

  $("evidence").innerHTML = (report.evidence || []).map((e) =>
    `<li><span class="tool">${esc(e.tool || e.type)}</span>${esc(evidenceText(e))}</li>`).join("");

  $("trace").innerHTML = `<tr><th>Agent</th><th>Action &amp; detail</th><th>ms</th></tr>` +
    (report.trace || []).map((t) => {
      let detail = "";
      if (t.detail) {
        const d = { ...t.detail };
        if (Array.isArray(d.missing)) d.missing = d.missing.map(tr);
        detail = " — " + JSON.stringify(d);
      }
      return `<tr><td>${esc(t.agent)}</td><td class="mono">${esc(t.action)}${esc(detail)}</td><td class="mono">${t.ms ?? ""}</td></tr>`;
    }).join("");

  $("fb").textContent = "";
  window.__fl = window.__fl || {};
  window.__fl.lastReport = report;
}

/* ---------- wiring ---------- */

document.querySelectorAll("#feedbackPanel .feedback button, #feedbackPanel button[data-outcome]").forEach((btn) => {
  btn.addEventListener("click", async () => {
    if (!lastCaseId || !PY) { $("fb").textContent = "Run a diagnosis first."; return; }
    const d = JSON.parse(String(PY.feedback(lastCaseId, btn.dataset.outcome)));
    $("fb").textContent = d.ok ? "Recorded. Case memory updated." : (d.error || "Failed to record.");
    await refreshStats();
  });
});

$("run").addEventListener("click", runDiagnosis);

function showFallback(err) {
  const box = $("fallback");
  box.classList.remove("hidden");
  box.innerHTML = `<b>The in-browser Python runtime could not start.</b> This page loads Pyodide from cdn.jsdelivr.net, so a blocked CDN or offline browser stops it (${esc(String(err)).slice(0, 160)}). ` +
    `You can still run the same build locally: <code>pip install -r requirements.txt</code>, <code>python -m faultlens.app</code> → <code>http://127.0.0.1:7860</code>, ` +
    `or watch the 2:25 walkthrough at <code>https://youtu.be/CrHqQMgwBtE</code>.`;
  $("engine").textContent = "Python engine · not loaded";
  $("engine").className = "pill err";
  setStatus("engine unavailable — see the note on the left");
}

buildPresetButtons();
$("query").value = PRESETS[0].query;
initEngine().catch((e) => { console.error(e); window.__fl = { ready: false, error: String(e) }; showFallback(e); });
