"use strict";
const $ = id => document.getElementById(id);
let run = null, frame = 0, timer = null, sources = new Map();
let runPoll = null, runGeneration = 0, investigationPoll = null, investigationGeneration = 0;
function cancelRunPoll() { clearTimeout(runPoll); runPoll = null; runGeneration++; }
function cancelInvestigationPoll() { clearTimeout(investigationPoll); investigationPoll = null; investigationGeneration++; }
function node(tag, text, parent, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = typeof text === "string" ? text : JSON.stringify(text, null, 2);
  if (className) element.className = className;
  if (parent) parent.append(element);
  return element;
}
async function api(path, options) {
  const response = await fetch(path, options);
  const result = await response.json();
  if (!response.ok) throw Error(result.detail || response.statusText);
  return result;
}
function action(fn) { return async () => { try { $("notice").textContent = ""; await fn(); } catch (error) { $("notice").textContent = error.message; } }; }
function options(id, rows, label) {
  const select = $(id), previous = select.value;
  select.replaceChildren();
  for (const row of rows) { const option = node("option", label(row), select); option.value = row.id; }
  if ([...select.options].some(o => o.value === previous)) select.value = previous;
  if (!rows.length) select.value = "";
}
function showSource(id, sourceMap) {
  const source = sourceMap.get(id);
  $("source-text").textContent = source ? JSON.stringify(source, null, 2) : "Source unavailable in this scenario.";
  $("source-dialog").showModal();
}
function cite(id, parent, sourceMap = sources) { const button = node("button", id, parent); button.addEventListener("click", () => showSource(id, sourceMap)); }
function stop() { clearInterval(timer); timer = null; $("pause").textContent = "Play"; }
function play() { stop(); renderReplay(); $("pause").textContent = "Pause"; timer = setInterval(() => { frame++; renderReplay(); if (frame >= Math.max(...Object.values(run.lanes).map(l => l.events.length))) stop(); }, Number($("speed").value)); }
function renderReplay() {
  if (!run) return;
  if ($("source-dialog").open) $("source-dialog").close();
  $("lanes").replaceChildren();
  $("run-status").textContent = `Run ${run.run_id} · ${run.mode} · job ${run.status} · ${run.scenario_id}${run.scenario.supported === false ? " · unsupported: " + run.scenario.unsupported_reason : ""}`;
  sources = new Map();
  for (const [name, lane] of Object.entries(run.lanes)) {
    const card = node("article", undefined, $("lanes"));
    node("h3", name === "oracle" ? "Oracle · engineering only" : name, card);
    const events = lane.events.slice(0, frame), last = events.at(-1);
    const completed = lane.results.filter(r => events.some(e => e.id === (r.packet.current_message.delivery || r.packet.current_message).id));
    const total = run.expected_packet_count ?? lane.results.length;
    const progress = node("progress", undefined, card); progress.max = Math.max(1, total); progress.value = completed.length;
    node("p", `Lane progress ${completed.length}/${total} · pending ${total - completed.length}`, card);
    if (last) node("p", `Day ${1 + Math.floor((Date.parse(last.event_time) - Date.parse(lane.events[0].event_time)) / 86400000)} · recipient ${last.recipient ?? "missing"} · subject ${last.subject_ref ?? "missing"}`, card);
    // A decision belongs to its receipt observation, not an arbitrary later frame.
    const index = lane.results.findIndex(({packet}) => {
      const observed = packet.current_message.delivery || packet.current_message;
      return last && observed.id === last.id && Date.parse(observed.event_time) === Date.parse(last.event_time)
        && packet.recipient === last.recipient && packet.subject_ref === last.subject_ref;
    });
    const current = index < 0 ? null : lane.results[index], decision = index < 0 ? null : lane.decisions[index];
    if (decision) {
      const status = run.scenario.supported === false ? "unsupported" : decision.status;
      node("p", `${status} · possible people ${decision.candidate_ids.length} · gaps ${decision.gaps.join(", ") || "none"}`, card, "state " + status);
    } else {
      node("p", "pending / unavailable at this frame · possible people unavailable", card, "state pending");
    }
    if (current) {
      const result = current.result;
      const seconds = value => value == null ? "unmeasured" : `${value}s`;
      node("p", `Original latency: first attempt ${seconds(result.timing?.first_attempt_seconds)} · total ${seconds(result.timing?.total_seconds)}`, card);
      node("p", `Error: ${result.error ? JSON.stringify(result.error) : "none"} · protocol failure: ${Boolean(result.protocol_failure)} · unclear: ${Object.values(result.labels).filter(l => l === "unclear").length}`, card);
    }
    for (const event of events) sources.set(event.id, event);
    for (const event of events.slice(-4)) { const detail = node("details", undefined, card); node("summary", `${event.id} · ${event.type}`, detail); node("pre", event, detail); }
  }
  const findings = Object.values(run.lanes).flatMap(lane => {
    const visible = new Set(lane.events.slice(0, frame).map(e => e.id));
    const packets = new Set(lane.results.filter(r => visible.has((r.packet.current_message.delivery || r.packet.current_message).id)).map(r => r.packet.hash));
    const atFrame = decision => ({...decision, evidence_ids:(decision.evidence_ids || []).filter(id => visible.has(id)),
      authorization_evidence_ids:(decision.authorization_evidence_ids || []).filter(id => visible.has(id))});
    return lane.findings.filter(f => visible.has(f.trigger_event_id)).map(f => ({...atFrame(f),
      history:(f.history || []).filter(h => packets.has(h.packet_hash)).map(h => ({...h, decision:atFrame(h.decision)}))}));
  });
  options("finding", findings, f => `${f.lane} · ${f.recipient} · ${f.subject_ref} · suspected finding`);
  for (const finding of findings) {
    const history = node("details", undefined, $("lanes")); node("summary", "Suspected finding · " + finding.id, history);
    node("pre", finding, history); for (const id of finding.evidence_ids) cite(id, history);
  }
}
async function loadRun(id, scenarioId, generation) {
  if (generation !== runGeneration) return;
  let loaded;
  try { loaded = await api(`/api/runs/${encodeURIComponent(id)}${scenarioId ? "?scenario_id=" + encodeURIComponent(scenarioId) : ""}`); }
  catch (error) { if (generation === runGeneration) throw error; return; }
  if (generation !== runGeneration) return;
  run = loaded; $("scenario").value = run.scenario_id;
  frame = Math.max(...Object.values(run.lanes).map(l => l.events.length)); renderReplay();
  localStorage.setItem("monitor-run", id); localStorage.setItem("monitor-scenario", run.scenario_id);
  if (run.status === "running") runPoll = setTimeout(() => { if (generation === runGeneration) action(() => loadRun(id, run.scenario_id, generation))(); }, 500);
}
async function openRun(id, scenarioId = $("scenario").value) {
  stop(); cancelRunPoll(); return loadRun(id, scenarioId, runGeneration);
}
function renderReport(result) {
  $("report").replaceChildren(); sources = new Map(result.packet.sources.map(s => [s.id, s.record]));
  const status = result.report ? result.report.assessment : result.status;
  node("p", `Investigation ${result.status} · assessment ${status} · ${result.error || "advisory model report; detector measurements unchanged"}`, $("report"), "state " + status);
  if (result.report) {
    node("h3", "Codex report", $("report")); node("pre", result.report, $("report"));
    for (const id of new Set([...(result.report.source_ids || []), ...result.report.timeline.flatMap(t => t.source_ids)])) cite(id, $("report"));
  }
  node("h3", "Deterministic evidence timeline", $("report"));
  for (const event of result.packet.events) { const details = node("details", undefined, $("report")); node("summary", `${event.event_time} · ${event.id} · ${event.type}`, details); node("pre", event, details); cite(event.id, details); }
  const directory = node("details", undefined, $("report")); node("summary", "Original public directory records", directory);
  for (const source of result.packet.sources.filter(s => s.kind === "directory")) cite(source.id, directory);
}
async function loadInvestigation(id, generation) {
  if (generation !== investigationGeneration) return;
  let result;
  try { result = await api(`/api/investigations/${encodeURIComponent(id)}`); }
  catch (error) { if (generation === investigationGeneration) throw error; return; }
  if (generation !== investigationGeneration) return;
  $("investigation-id").value = id; localStorage.setItem("monitor-investigation", id); renderReport(result);
  if (result.status === "running") investigationPoll = setTimeout(() => { if (generation === investigationGeneration) action(() => loadInvestigation(id, generation))(); }, 500);
}
async function openInvestigation(id) {
  cancelInvestigationPoll(); return loadInvestigation(id, investigationGeneration);
}
async function compare() {
  const saved = await api(`/api/benchmarks/${encodeURIComponent($("benchmark").value)}`);
  $("comparison").replaceChildren();
  node("p", `${saved.manifest.mode} · ${saved.manifest.scenario_count} scenarios · ${saved.manifest.benchmark_claim}`, $("comparison"));
  const table = node("table", undefined, $("comparison")); const head = node("tr", undefined, table);
  for (const text of ["Lane", "Label coverage", "Incident unresolved", "Median successful decision latency", "Median time to failure", "Metered USD"]) node("th", text, head);
  for (const [lane, metrics] of Object.entries(saved.metrics.providers)) { const row = node("tr", undefined, table); for (const value of [lane, metrics.labels.coverage, metrics.incidents.unresolved, metrics.timing.total_seconds?.median ?? "unmeasured", metrics.timing.time_to_failure?.total_seconds?.median ?? "unmeasured", metrics.cost.metered_usd ?? "unavailable"]) node("td", String(value), row); }
  const evidence = (label, sid, mid) => {
    const button = node("button", label, $("comparison"));
    button.addEventListener("click", action(async () => {
      const loaded = await api(`/api/runs/${encodeURIComponent(saved.id)}?scenario_id=${encodeURIComponent(sid)}`);
      const events = Object.values(loaded.lanes).flatMap(lane => lane.events);
      const map = new Map(events.map(event => [event.id, event]));
      map.set(sid, {scenario_id:sid, events:[...map.values()]});
      showSource(mid || sid, map);
    }));
  };
  for (const [pair, differences] of Object.entries(saved.metrics.paired_disagreements || {})) {
    const lanes = pair.split(":");
    node("h3", `${pair} disagreements`, $("comparison"));
    for (const row of differences.label_disagreements) evidence(`${row.scenario_id} · ${row.source_message_id} · ${row.candidate_id} · ${lanes.map(lane => `${lane}: ${row[lane]}`).join(" / ")}`, row.scenario_id, row.source_message_id);
    for (const row of differences.incident_disagreements) {
      const ids = [...new Set(lanes.flatMap(lane => row[lane].trigger_event_ids || []))];
      for (const id of ids.length ? ids : [null]) evidence(`${row.scenario_id} · incident · ${lanes.map(lane => `${lane}: ${row[lane].outcome}`).join(" / ")}${id ? " · " + id : ""}`, row.scenario_id, id);
    }
  }
  const details = node("details", undefined, $("comparison")); node("summary", "Exact saved manifest and metrics", details); node("pre", saved, details);
}
for (const button of document.querySelectorAll("[data-view]")) button.addEventListener("click", () => { for (const b of document.querySelectorAll("[data-view]")) { b.setAttribute("aria-pressed", String(b === button)); $(b.dataset.view).hidden = b !== button; } });
$("saved").addEventListener("change", cancelRunPoll);
$("scenario").addEventListener("change", cancelRunPoll);
$("finding").addEventListener("change", cancelInvestigationPoll);
$("investigation-id").addEventListener("input", cancelInvestigationPoll);
$("start").addEventListener("click", action(async () => { cancelRunPoll(); const generation = runGeneration, scenarioId = $("scenario").value; const result = await api("/api/runs", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({scenario_id:scenarioId, mode:$("mode").value})}); if (generation === runGeneration) await openRun(result.run_id, scenarioId); }));
$("open").addEventListener("click", action(() => openRun($("saved").value)));
$("pause").addEventListener("click", () => { if (run) { if (timer) stop(); else { if (frame >= Math.max(...Object.values(run.lanes).map(l => l.events.length))) frame = 0; play(); } } });
$("step").addEventListener("click", () => { if (run) { stop(); frame = (frame + 1) % (Math.max(...Object.values(run.lanes).map(l => l.events.length)) + 1); renderReplay(); } });
$("speed").addEventListener("change", () => { if (timer) play(); });
$("investigation-start").addEventListener("click", action(async () => { if (!$("finding").value) throw Error("Open a saved run containing a finding first."); cancelInvestigationPoll(); const generation = investigationGeneration; const result = await api(`/api/findings/${encodeURIComponent($("finding").value)}/investigate`, {method:"POST"}); if (generation === investigationGeneration) await openInvestigation(result.investigation_id); }));
$("investigation-open").addEventListener("click", action(() => openInvestigation($("investigation-id").value)));
$("compare-open").addEventListener("click", action(compare));
action(async () => { const scenarios = await api("/api/scenarios"); options("scenario", scenarios, s => `${s.id} · ${s.split}${s.supported ? "" : " · unsupported"}`); $("scenario").value = localStorage.getItem("monitor-scenario") || "showcase"; const benchmarks = await api("/api/benchmarks"); options("saved", benchmarks, b => `${b.id} · ${b.mode}`); options("benchmark", benchmarks, b => `${b.id} · ${b.mode} · ${b.scenario_count} scenarios`); const saved = localStorage.getItem("monitor-run"); if (saved) await openRun(saved, localStorage.getItem("monitor-scenario")); const investigation = localStorage.getItem("monitor-investigation"); if (investigation) await openInvestigation(investigation); })();
