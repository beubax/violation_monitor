"use strict";
const $ = id => document.getElementById(id);
let run = null, frame = 0, timer = null, runPoll = null, runGeneration = 0, policies = [];
function node(tag, text, parent, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = typeof text === 'string' ? text : JSON.stringify(text, null, 2);
  if (className) element.className = className;
  if (parent) parent.append(element);
  return element;
}
async function api(path, options) {
  const response = await fetch(path, options), result = await response.json();
  if (!response.ok) { const error = Error(result.detail || response.statusText); error.status = response.status; throw error; }
  return result;
}
function action(fn) { return async () => { try { $('notice').textContent = ''; await fn(); } catch (error) { $('notice').textContent = error.message; } }; }
function options(id, rows, label) {
  const select = $(id), previous = select.value;
  select.replaceChildren();
  for (const row of rows) { const option = node('option', label(row), select); option.value = row.id; }
  select.value = rows.some(row => row.id === previous) ? previous : rows[0]?.id || '';
}
const value = v => v == null ? 'unknown / not measured' : typeof v === 'object' ? JSON.stringify(v) : String(v);
function details(label, record, parent) { const d = node('details', undefined, parent); node('summary', label, d); node('pre', record, d); return d; }
function showEvidence(snapshot, policyId = null) {
  const selectedPolicy = snapshot.snapshot.policies.find(p => p.policy_id === policyId);
  $('source-text').textContent = JSON.stringify({label:'Available evidence; model-selected proof or citations are not supplied',
    trigger:snapshot.trigger, packet_reference:snapshot.snapshot_id, source_map_reference:snapshot.snapshot.source_map_ref,
    source_map:snapshot.source_map, raw_events:snapshot.snapshot.events, coverage:snapshot.snapshot.coverage,
    policy:selectedPolicy || null}, null, 2);
  $('source-dialog').showModal();
}
function evidenceButton(label, snapshot, parent, policyId = null) {
  const button = node('button', label, parent); button.addEventListener('click', () => showEvidence(snapshot, policyId));
}
function renderPolicies() {
  $('policy-list').replaceChildren();
  for (const policy of policies) {
    const article = node('article', undefined, $('policy-list'));
    node('h3', `${policy.policy_id} · version ${policy.version}`, article);
    const columns = node('div', undefined, article, 'policy-columns');
    const source = node('div', undefined, columns); node('h4', 'Original source clauses', source);
    node('p', policy.source_document, source); node('pre', policy.source_clauses, source);
    const record = node('div', undefined, columns); node('h4', 'Structured record', record);
    node('pre', Object.fromEntries(Object.entries(policy).filter(([key]) => !['source_text','source_clauses'].includes(key))), record);
  }
}
function stop() { clearInterval(timer); timer = null; $('pause').textContent = 'Play'; }
function cancelRunPoll() { clearTimeout(runPoll); runPoll = null; runGeneration++; stop(); }
function play() {
  stop(); $('pause').textContent = 'Pause';
  timer = setInterval(() => { frame = Math.min(frame + 1, run.snapshots.length); renderReplay(); if (frame === run.snapshots.length) stop(); }, Number($('speed').value) || 1000);
}
function renderReplay() {
  if (!run) return;
  if ($('source-dialog').open) $('source-dialog').close();
  for (const id of ['lanes','trigger','evidence','finding-list']) $(id).replaceChildren();
  $('run-status').textContent = `${run.run_id} · ${run.mode} · ${run.status} · ${run.scenario_id}${run.error ? ' · ' + run.error : ''}`;
  $('frame-status').textContent = `Trigger snapshot ${frame}/${run.snapshots.length}`;
  const current = run.snapshots[frame - 1];
  if (!current) { node('p', 'No trigger selected. No assessment or findings visible.', $('lanes')); return; }
  const trigger = current.trigger;
  node('h3', `Current trigger ${current.original_trigger_event_id || trigger.id} · ${trigger.type}`, $('trigger'));
  node('p', `Event time ${trigger.event_time} · observed ${trigger.observed_at} · audience ${trigger.audience}`, $('trigger'));
  details('Exact current event and provenance', trigger, $('trigger'));
  evidenceButton('Available evidence · raw snapshot and source mapping', current, $('evidence'));
  details('Linked history · original events, audience and provenance', current.snapshot.events, $('evidence'));
  details('Review period and source coverage', current.snapshot.coverage, $('evidence'));
  for (const [provider, lane] of Object.entries(current.lanes)) {
    const article = node('article', undefined, $('lanes'));
    node('h3', provider, article);
    node('p', `Selection ${lane.selection.status} · ${lane.selection.error ? value(lane.selection.error) : 'no error'}; Assessment ${lane.assessment.status} · ${lane.assessment.error ? value(lane.assessment.error) : 'no error'}`, article, 'state');
    node('p', `${lane.selected_policy_ids.length} selected policies · ${Object.keys(lane.assessment.answers).length} assessed questions`, article);
    const table = node('table', undefined, article), head = node('tr', undefined, table);
    for (const label of ['Policy / version','Selection','Assessment']) node('th', label, head);
    for (const policy of lane.policies) {
      const row = node('tr', undefined, table);
      evidenceButton(`${policy.policy_id} / ${policy.policy_version}`, current, node('td', undefined, row), policy.policy_id);
      node('span', `${policy.selection || lane.selection.status}${policy.selected ? ' · selected' : ''}`, node('td', undefined, row), 'badge ' + (policy.selection || 'pending'));
      node('span', policy.selected ? policy.assessment || lane.assessment.status : 'not assessed', node('td', undefined, row), 'badge ' + (policy.selected ? policy.assessment || 'pending' : 'not_assessed'));
    }
    for (const stage of ['selection','assessment']) {
      const result = lane[stage].result;
      node('p', `${stage} original latency ${value(result?.timing?.total_seconds)} seconds · first attempt ${value(result?.timing?.first_attempt_seconds)}`, article);
      details(`${stage} measured usage / model provenance`, result, article);
      const jobs = current.jobs.filter(j => j.provider === provider && j.stage === stage);
      details(`${stage} durable job / attempts / request references`, jobs, article);
      const measurement = current.measurements?.[provider]?.[stage];
      if (measurement) {
        node('p', `${stage} requests ${measurement.request_count} · new calls ${measurement.new_calls} · questions ${measurement.question_count}`, article);
        renderCost(provider, measurement.cost, `${stage} snapshot total`, article);
        details(`${stage} snapshot token/cache accounting`, measurement, article);
      }
    }
    const snapshotMetrics = run.metrics?.providers?.[provider]?.pipeline?.snapshots?.find(s => s.snapshot_id === current.snapshot_id);
    if (snapshotMetrics) renderCost(provider, snapshotMetrics.cost, 'Snapshot pipeline', article);
  }
  const visible = new Map(run.snapshots.slice(0, frame).map(s => [s.snapshot_id,s]));
  for (const finding of current.history || []) {
    const original = visible.get(finding.snapshot_id);
    if (!original || original.trigger.id !== finding.trigger_event_id) continue;
    const history = (finding.history || []).filter(h => visible.has(h.snapshot_id));
    const card = node('article', undefined, $('finding-list'));
    node('h3', `${finding.provider} · ${finding.policy_id} / ${finding.policy_version} · model finding`, card);
    node('p', `Trigger ${original.original_trigger_event_id || finding.trigger_event_id} · snapshot ${finding.snapshot_id}`, card);
    evidenceButton('Available evidence and policy at the original trigger', original, card, finding.policy_id);
    details(`Finding ${finding.id} · historical assessments available at this frame`, {...finding, history}, card);
  }
}
function fields(record, parent, omit = []) {
  const table = node('table', undefined, parent);
  for (const [name, item] of Object.entries(record || {})) {
    if (omit.includes(name)) continue;
    const row = node('tr', undefined, table); node('th', name, row); node('td', value(item), row);
  }
}
function renderCost(provider, cost, label, parent) {
  if (!cost) { node('p', `${label} cost unknown`, parent); return; }
  const basis = provider === 'jev' ? 'Estimated API spend' : 'API-equivalent estimate';
  node('h4', `${label} · ${basis}`, parent);
  node('p', `USD ${value(cost.amount_usd)} · known subtotal USD ${value(cost.known_subtotal_usd)} · missing usage attempts ${value(cost.missing_usage_attempts)}`, parent);
  node('p', `Per successful request USD ${value(cost.cost_per_successful_request_usd)} · per attempted request USD ${value(cost.cost_per_attempted_request_usd)}`, parent);
  node('p', `Original attributed cost above; new spend USD ${value(cost.new_spend_usd)}`, parent);
  if (provider === 'codex') node('p', 'Subscription charge: null (not measured); API equivalent is hypothetical workload pricing.', parent);
  details('Rate date, rates, sources and accounting coverage', {...cost,
    frozen_rate_card:run.manifest?.rate_cards?.[provider]}, parent);
}
function renderComparison() {
  $('comparison').replaceChildren();
  if (!run?.metrics) { node('p', 'Saved metrics unavailable / pending.', $('comparison')); return; }
  const metrics = run.metrics, providerFilter = $('provider-filter').value || 'all', stageFilter = $('stage-filter').value || 'all';
  node('h3', `${metrics.scenario_count} scenarios · ${metrics.trigger_count} triggers · ${run.mode}`, $('comparison'));
  node('p', 'Triggers within scenarios are correlated. Run totals remain the denominators; filters select displayed provider and stage.', $('comparison'));
  if (run.original_run_metrics) {
    const original = node('details', undefined, $('comparison'));
    node('summary', `Original source run ${run.source_run_id} · ${run.original_run_metrics.scenario_count} scenarios · preserved full-run attribution`, original);
    node('p', 'Original sample totals include its failed and retried attempts. Replay request counts and new spend are displayed separately below.', original);
    for (const [provider, lane] of Object.entries(run.original_run_metrics.providers)) {
      if (providerFilter !== 'all' && providerFilter !== provider) continue;
      renderCost(provider, lane.pipeline.cost, 'Original source run total', original);
      details(`${provider} original stage and pipeline measurements`, lane, original);
    }
  }
  for (const [provider, lane] of Object.entries(metrics.providers)) {
    if (providerFilter !== 'all' && providerFilter !== provider) continue;
    const article = node('article', undefined, $('comparison'));
    node('h3', provider, article);
    for (const [title,key] of [['Policy selection · 12 policies','selection'],['Conditional assessment · selected gold-relevant policies','assessment'],['End-to-end detection · routing and judgment','end_to_end']]) {
      const section = node('section', undefined, article, 'score'); node('h4', title, section);
      fields(lane[key], section, ['per_policy','first_supported_triggers']);
      if (lane[key]?.per_policy) details('Per-policy counts · undefined violation recall is not measured', lane[key].per_policy, section);
    }
    const paired = node('section', undefined, article, 'score'); node('h4', 'Common-selected conditional assessment', paired);
    fields(metrics.common_selected.providers[provider], paired); node('p', `Eligible ${metrics.common_selected.eligible} · ${metrics.common_selected.caveat}`, paired);
    details('Gold-uncertain applicability (reported separately)', lane.gold_uncertain || [], article);
    details('Irrelevant-policy assessment diagnostics', lane.irrelevant_assessments || [], article);
    node('p', `Selected sets ${lane.selected_sets.length} · selected questions ${lane.selected_sets.reduce((n,s)=>n+s.policy_ids.length,0)}; Assessed sets ${lane.assessed_sets.length} · answered questions ${lane.assessed_sets.reduce((n,s)=>n+s.policy_ids.length,0)}`, article);
    details('Selected and assessed sets', {selected:lane.selected_sets,assessed:lane.assessed_sets}, article);
    for (const [stage, measurement] of Object.entries(lane.stages)) {
      if (stageFilter !== 'all' && stageFilter !== stage) continue;
      const section = node('section', undefined, article, 'measurement'); node('h4', `${stage} requests`, section);
      node('p', `New provider calls ${value(lane.dispatch[stage])} · invoked attempts ${value(measurement.cost?.attempt_count)} · successful requests ${measurement.successful_requests} · failed requests ${measurement.failed_requests} · question counts ${value(measurement.question_counts)}`, section);
      fields({successful_latency:measurement.latency.success, failed_latency:measurement.latency.failure,
        first_attempt_latency:measurement.first_attempt_latency, tokens_and_cache:measurement.usage,
        cache_observation:measurement.cache_observation}, section);
      renderCost(provider, measurement.cost, `${stage} total`, section);
      details('Attempt accounting, raw token fields and mapping', measurement.attempts, section);
    }
    node('h4', 'Pipeline latency and tokens/cache', article); fields({latency:lane.pipeline.latency,usage:lane.pipeline.usage}, article);
    renderCost(provider, lane.pipeline.cost, 'Pipeline total', article);
    details('1,000-snapshot extrapolation from complete sample; not additional spend', lane.pipeline.projection_per_1000_snapshots, article);
    details('First supported trigger and detection lag', lane.end_to_end.first_supported_triggers, article);
  }
}
function scheduleRunPoll(id, scenarioId, generation) {
  clearTimeout(runPoll);
  runPoll = setTimeout(() => {
    runPoll = null;
    if (generation === runGeneration) return action(() => loadRun(id, scenarioId, generation))();
  }, 500);
}
async function loadRun(id, scenarioId, generation) {
  if (generation !== runGeneration) return;
  let loaded;
  try { loaded = await api(`/api/runs/${encodeURIComponent(id)}${scenarioId ? '?scenario_id=' + encodeURIComponent(scenarioId) : ''}`); }
  catch (error) {
    if (generation !== runGeneration) return;
    if (run?.run_id === id && run.status === 'running' && (error.status == null || error.status >= 500)) scheduleRunPoll(id, scenarioId, generation);
    throw error;
  }
  if (generation !== runGeneration) return;
  const same = run?.run_id === loaded.run_id && run?.scenario_id === loaded.scenario_id;
  const atEnd = frame === run?.snapshots.length;
  run = loaded; $('scenario').value = loaded.scenario_id;
  frame = same && !atEnd ? Math.min(frame, run.snapshots.length) : run.snapshots.length;
  renderReplay(); renderComparison();
  localStorage.setItem('monitor-run', id); localStorage.setItem('monitor-scenario', run.scenario_id);
  if (run.status === 'running') scheduleRunPoll(id, scenarioId, generation);
}
async function openRun(id, scenarioId = $('scenario').value) { cancelRunPoll(); return loadRun(id, scenarioId, runGeneration); }
async function refreshRuns() {
  const saved = await api('/api/runs');
  options('saved', saved, s => `${s.id} · ${s.mode || 'archive'} · ${s.status}`);
  options('source-run', saved.filter(s => s.supported && ['live','recorded'].includes(s.mode)), s => `${s.id} · ${s.mode}`);
}
for (const button of document.querySelectorAll('[data-view]')) button.addEventListener('click', () => {
  for (const b of document.querySelectorAll('[data-view]')) { b.setAttribute('aria-pressed', String(b === button)); $(b.dataset.view).hidden = b !== button; }
});
for (const id of ['saved','scenario','source-run','mode']) $(id).addEventListener('change', cancelRunPoll);
$('start').addEventListener('click', action(async () => {
  cancelRunPoll(); const generation = runGeneration, scenarioId = $('scenario').value;
  const body = {scenario_id:scenarioId,mode:$('mode').value,
    live_authorized:$('authorize-live').checked,call_cap:Number($('call-cap').value),metered_cost_cap_usd:Number($('usd-cap').value)};
  if (body.mode === 'recorded') body.source_run_id = $('source-run').value || null;
  const started = await api('/api/runs', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  if (generation !== runGeneration) return;
  await openRun(started.run_id, scenarioId); await refreshRuns();
}));
$('open').addEventListener('click', action(() => openRun($('saved').value)));
$('refresh-runs').addEventListener('click', action(refreshRuns));
$('pause').addEventListener('click', () => { if (run?.snapshots.length) { if (timer) stop(); else { if (frame >= run.snapshots.length) { frame=0;renderReplay(); } play(); } } });
$('step').addEventListener('click', () => { if (run?.snapshots.length) { stop(); frame=(frame+1)%(run.snapshots.length+1);renderReplay(); } });
$('speed').addEventListener('change', () => { if (timer) play(); });
for (const id of ['provider-filter','stage-filter']) $(id).addEventListener('change', renderComparison);
action(async () => {
  const registry = await api('/api/policies'); policies=registry.policies; renderPolicies();
  options('scenario', await api('/api/scenarios'), s=>`${s.id} · ${s.split} · ${s.name || ''}`);
  await refreshRuns();
  const saved=localStorage.getItem('monitor-run'); if (saved) await openRun(saved, localStorage.getItem('monitor-scenario'));
})();
