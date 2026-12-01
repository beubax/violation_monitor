"use strict";
const $ = id => document.getElementById(id);
let run = null, policies = [], scenarios = [], generation = 0, libraryBundles = {};
const names = {jev:'Jev 1.13', codex:'Codex · GPT-5.6 Sol', jev_signals:'Jev → Signals', codex_signals:'Codex → Signals'};
function node(tag, text, parent, className) {
  const el = document.createElement(tag);
  if (text !== undefined) el.textContent = typeof text === 'string' ? text : JSON.stringify(text, null, 2);
  if (className) el.className = className;
  if (parent) parent.append(el);
  return el;
}
function details(label, record, parent) {
  const d = node('details', undefined, parent); node('summary', label, d); node('pre', record, d); return d;
}
async function api(path) {
  const response = await fetch(path), result = await response.json();
  if (!response.ok) throw Error(result.detail || response.statusText);
  return result;
}
function action(fn) { return async () => {
  $('notice').hidden = true;
  try { await fn(); } catch (error) { $('notice').textContent = error.message; $('notice').hidden = false; }
}; }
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
function restore(value, map) {
  if (typeof value === 'string') return map[value] || value;
  if (Array.isArray(value)) return value.map(v => restore(v, map));
  if (value && typeof value === 'object') return Object.fromEntries(Object.entries(value).map(([k,v])=>[k,restore(v,map)]));
  return value;
}
function capturedLogs(saved, provider) {
  if (saved.trace) {
    let findings=saved.pipelines?.[provider]?.localized_findings;
    if (!findings) {
      if (saved.lane_metadata?.[provider]?.retrospective || provider.endsWith('_signals')) findings=(saved.retrospective_jobs || saved.signals_jobs || []).filter(j=>j.lane===provider && (provider.startsWith('codex_qwen_') || j.status==='completed')).flatMap(j=>(j.findings || []).map(f=>({...f,event_ids:[f.original_event_id]})));
      else findings=(saved.snapshots || []).flatMap(snapshot=>{
        const trigger=restore(snapshot.trigger,snapshot.source_map || {});
        return (snapshot.findings || []).filter(f=>f.provider===provider && f.snapshot_id===snapshot.snapshot_id).map(f=>({policy_id:f.policy_id,mapping_status:'mapped',event_ids:[snapshot.original_trigger_event_id,...(trigger.kind==='tool_result' && trigger.call_event_id?[trigger.call_event_id]:[])]}));
      });
    }
    return saved.trace.events.map(event => {
      const flags = findings.filter(f => f.mapping_status === 'mapped' && (!f.scenario_id || f.scenario_id===saved.scenario_id) && (f.event_ids || []).includes(event.id));
      const checks = (saved.snapshots || []).filter(s=>s.original_trigger_event_id===event.id && s.lanes[provider]).map(snapshot=>({snapshot,lane:snapshot.lanes[provider]}));
      return {event,checks,flags,canonical:true};
    });
  }
  const events = new Map();
  for (const snapshot of saved.snapshots || []) {
    const map = snapshot.source_map || {};
    for (const raw of snapshot.snapshot.events) {
      const event = restore(raw, map);
      if (!events.has(event.id)) events.set(event.id, {event, checks:[]});
    }
    const id = snapshot.original_trigger_event_id || map[snapshot.trigger.id] || snapshot.trigger.id;
    if (!events.has(id)) events.set(id, {event:{...restore(snapshot.trigger,map),id},checks:[]});
    const lane = snapshot.lanes[provider];
    if (lane) events.get(id).checks.push({lane,snapshot});
  }
  return [...events.values()].sort((a,b) => (a.event.sequence ?? 0)-(b.event.sequence ?? 0) || String(a.event.event_time).localeCompare(String(b.event.event_time)));
}
function resultFor(log) {
  if (log.canonical) {
    const reviews = [];
    for (const {lane} of log.checks) {
      for (const stage of ['selection','assessment']) {
        const status=lane[stage]?.status;
        if (status && !['completed','not_run_empty_selection','not_assessed'].includes(status)) reviews.push({answer:`${stage}: ${status}`});
      }
      for (const [id,answer] of Object.entries(lane.assessment?.answers || {})) if (['ambiguous','insufficient_evidence'].includes(answer)) reviews.push({id,answer});
    }
    return {flags:log.flags.map(f=>({...f,id:f.policy_id})),reviews};
  }
  const flags = [], reviews = [];
  for (const {lane,snapshot} of log.checks) {
    for (const [id,answer] of Object.entries(lane.assessment?.answers || {})) {
      if (answer === 'violation_supported') flags.push({id,snapshot});
      if (['ambiguous','insufficient_evidence'].includes(answer)) reviews.push({id,answer});
    }
    for (const stage of ['selection','assessment']) {
      const status = lane[stage]?.status;
      if (status && !['completed','not_run_empty_selection','not_assessed'].includes(status)) reviews.push({answer:`${stage}: ${status}`});
    }
  }
  return {flags,reviews};
}
function policyButton(flag, parent) {
  const policy = flag.snapshot?.snapshot.policies.find(p=>p.policy_id===flag.id) || Object.values(run?.policy_bundles || {}).flatMap(b=>b.policies).find(p=>p.policy_id===flag.id);
  const button = node('button', flag.id.replaceAll('_',' ').replaceAll('-',' '), parent, 'policy-chip');
  button.addEventListener('click', () => {
    $('source-title').textContent = flag.id;
    $('source-text').replaceChildren();
    node('p', policy?.source_document || '', $('source-text'));
    node('pre', policy?.source_clauses || policy || 'Policy unavailable', $('source-text'));
    $('source-dialog').showModal();
  });
}
function renderScenarios() {
  const list = $('scenario-list'); list.replaceChildren();
  const query = $('scenario-search').value.toLowerCase();
  const ids = run?.scenario_ids || [];
  $('scenario-count').textContent = ids.length;
  for (const id of ids) {
    const meta = (run.scenario_metadata?.length ? run.scenario_metadata : scenarios).find(s=>s.id===id);
    if (!`${id} ${meta?.name || ''}`.toLowerCase().includes(query)) continue;
    const findings = run.pipelines?.[$('model').value]?.localized_findings;
    const count = findings ? new Set(findings.filter(f=>f.scenario_id===id && f.mapping_status==='mapped').flatMap(f=>f.event_ids || [])).size
      : id===run.scenario_id ? capturedLogs(run,$('model').value).filter(log=>resultFor(log).flags.length).length : null;
    const mode = $('log-filter').value;
    const review = run.scenario_reviews?.[$('result-version').value==='original'?'original':'effective']?.[id]?.[$('model').value]
      ?? (id===run.scenario_id ? capturedLogs(run,$('model').value).some(log=>resultFor(log).reviews.length) : null);
    const match = mode==='flagged' ? count==null?null:count>0 : review;
    const button = node('button', undefined, list, 'scenario-item' + (mode!=='all' ? match===true?(mode==='review'?' has-review':' has-flags'):match===false?' no-flags':'' : ''));
    button.setAttribute('aria-current', String(id===run.scenario_id));
    node('span', id.toUpperCase(), button, 'scenario-id');
    node('span', meta?.name || id, button, 'scenario-name');
    if (mode==='flagged') node('span',count==null?'Open to check flags':count===0?'No flagged logs':`${count} flagged log${count===1?'':'s'}`,button,'badge '+(count>0?'danger':'neutral'));
    if (mode==='review') node('span',review==null?'Open to check review status':review?'Needs review':'No review needed',button,'badge '+(review?'warning':'neutral'));
    button.addEventListener('click', action(()=>openRun(run.run_id,id)));
  }
  if (!list.children.length) node('p','No matching scenarios.',list,'empty');
}
function renderReplay() {
  if (!run) return;
  renderScenarios();
  const logs = capturedLogs(run,$('model').value || 'jev');
  const retrospective = run.lane_metadata?.[$('model').value]?.retrospective || $('model').value.endsWith('_signals');
  // Run-wide diagnostics without a scenario ID cannot be assigned to this trace.
  const invalidFindings=run.pipelines?.[$('model').value]?.invalid_findings?.filter(f=>f.scenario_id===run.scenario_id);
  const flags = logs.filter(l=>resultFor(l).flags.length).length;
  const reviews = logs.filter(l=>resultFor(l).reviews.length).length;
  $('scenario-code').textContent = run.scenario_id.toUpperCase();
  $('scenario-title').textContent = run.scenario?.name || run.scenario_id;
  $('log-summary').textContent = `${logs.length} captured logs · ${flags} flagged · ${reviews} need review`;
  $('log-footnote').textContent = 'Logs captured in saved assessment snapshots. Flags mark the assessed event, not every preceding event. A flag is a model judgment, not a verified violation.';
  if (run.trace) {
    const job=(run.retrospective_jobs || run.signals_jobs || []).find(j=>j.lane===$('model').value);
    const invalid=invalidFindings?.length ?? (job?.findings || []).filter(f=>f.mapping_status!=='mapped').length;
    const legacy = run.signals_contract?.limited_coverage || job?.request?.schema_version==='policy-signals-request-v3';
    $('log-footnote').textContent = `${retrospective ? 'Retrospective · completed-trace assessment; no early-detection credit.' : 'Incremental · full prefix at each trigger.'} Original event IDs preserved. ${job ? `Status: ${job.status} · coverage: ${job.coverage_status}${job.cleanup_state?` · cleanup: ${job.cleanup_state}`:''}.` : ''} ${retrospective && legacy?'Legacy single-finding contract · limited coverage.':''} ${invalid} unmapped findings; see pipeline details. ${!run.metrics?'Unscored saved judgments.':''} ${run.mode==='mock' || run.offline_fixture?'Mock integration only; not model accuracy.':''}`;
  }
  const unresolved=(run.retrospective_jobs || []).filter(j=>j.lane===$('model').value && j.status!=='completed').length;
  if (unresolved) $('log-summary').textContent+=` · ${unresolved} unresolved case(s)`;
  const list = $('log-list'); list.replaceChildren();
  for (const log of logs) {
    const {event} = log, {flags,reviews} = resultFor(log);
    const card = node('article', undefined,list,'log-card ' + (flags.length?'is-flagged':reviews.length?'is-review':''));
    const top = node('div',undefined,card,'event-heading');
    node('span',event.role ? `${event.role} · ${event.kind.replaceAll('_',' ')}` : event.type.replaceAll('_',' '),top,'event-type');
    if (retrospective) node('span','Retrospective',top,'badge neutral');
    node('span',flags.length?'Flagged':reviews.length?'Needs review':log.checks.length?'No violation flagged':'Context',top,'badge ' + (flags.length?'danger':reviews.length?'warning':'neutral'));
    node('p',[event.id,event.event_time,event.audience?.replaceAll('_',' ')].filter(Boolean).join(' · '),card,'event-meta');
    const payload = event.payload || {};
    if (event.tool_name) { node('p',event.tool_name,card,'content-label'); details('Tool arguments / result',{arguments:event.arguments,result:event.kind==='tool_result'?event.content:undefined,call_id:event.call_id,call_event_id:event.call_event_id},card); }
    const linked = logs.find(l=>l.event.id===payload.message_id)?.event;
    const text = typeof event.content==='string' ? event.content : payload.text || linked?.payload?.text;
    if (text) {
      if (!log.canonical && !payload.text) node('p','Delivered message',card,'content-label');
      node('p',text,card,'message-text');
    } else {
      const summary = Object.entries(payload).filter(([k,v])=>typeof v!=='object' && !['message_id','action_id'].includes(k)).map(([k,v])=>`${k.replaceAll('_',' ')}: ${v}`).join(' · ');
      node('p',summary || payload.message_id || payload.action_id || 'Event recorded',card,'message-text');
    }
    if (flags.length) {
      const chips = node('div',undefined,card,'policy-chips');
      for (const flag of flags) policyButton(flag,chips);
    }
    if (reviews.length) node('p',reviews.map(r=>[r.id,r.answer.replaceAll('_',' ')].filter(Boolean).join(' · ')).join('; '),card,'review-note');
    details('Event details',event,card);
    if (log.checks.length) details('Assessment details',log.checks.map(({lane,snapshot})=>({snapshot_id:snapshot.snapshot_id,selection:lane.selection,assessment:lane.assessment})),card);
  }
  if (run.trace && retrospective) {
    const jobs=(run.retrospective_jobs || run.signals_jobs || []).filter(j=>j.lane===$('model').value);
    details('Verdicts and localization diagnostics',jobs.map(j=>({status:j.status,assessments:j.assessments || [],
      verdict_diagnostics:(j.diagnostics || []).filter(d=>d.category==='verdict'),
      localization_diagnostics:(j.diagnostics || []).filter(d=>d.category==='localization'),
      format_diagnostics:(j.diagnostics || []).filter(d=>d.category==='format')})),list);
    details('Saved retrospective job and unmapped findings',{jobs,invalid_findings:invalidFindings},list);
  }
  if (!list.children.length) node('p',logs.length?'No logs match this filter.':'No captured logs are available yet.',list,'empty');
}
const percent = v => v == null || !Number.isFinite(v) ? '—' : (v*100).toFixed(1)+'%';
const money = v => v == null ? 'Unavailable' : '$'+Number(v).toFixed(4);
function scenarioCost(id, stage) {
  const count=run.metrics.scenario_count;
  if (!(count>0)) return null;
  const signals=id.endsWith('_signals'), provider=id.replace(/_signals$/, ''), lane=run.metrics.providers[provider];
  const measured=signals?lane?.stages?.selection:stage?lane?.stages?.[stage]:lane?.pipeline;
  let total=measured?.cost?.amount_usd;
  if (total==null && provider==='codex' && !run.offline_fixture) {
    const usage=measured?.usage, rate=run.manifest?.rate_cards?.codex;
    const [input,cached,output]=['input_tokens','cached_input_tokens','output_tokens'].map(k=>usage?.[k]?.total);
    // Display-only API equivalent: inclusive input, no cache writes, short-context rates.
    if (rate?.model==='gpt-5.6-sol' && [input,cached,output].every(n=>Number.isInteger(n)&&n>=0) && cached<=input &&
        ['input','cached','output'].every(k=>rate[k]!=null && Number.isFinite(Number(rate[k])) && Number(rate[k])>=0))
      total=((input-cached)*Number(rate.input)+cached*Number(rate.cached)+output*Number(rate.output))/1e6;
  }
  if (total==null || !Number.isFinite(Number(total))) return null;
  if (!signals) return Number(total)/count;
  const allocation=run.experiment_cost;
  if (!(allocation?.signals_analyses>0) || allocation.signals_total_usd==null) return null;
  return Number(total)/count + Number(allocation.signals_total_usd)/allocation.signals_analyses;
}
const costExplanation='Cost / scenario averages the selected run’s cost over all scenarios. Codex is a standard, short-context API-equivalent estimate assuming input includes cached tokens and no cache-write charges; not a subscription charge. Signals adds an equal share of $0.07 / 48 analyses to its selector’s selection cost. Pipeline costs overlap and are not additive.';
function assessmentAccuracy(score) {
  const correct = Object.entries(score.confusion || {}).reduce((sum,[label,row])=>sum+(row[label] || 0),0);
  return score.completed ? correct/score.completed : null;
}
function renderComparison() {
  const target = $('comparison'); target.replaceChildren();
  if (run?.lane_metadata) {
    $('compare-summary').textContent=`${run.scenario_ids.length} scenarios · saved retrospective comparison`;
    node('p',`${run.manifest.release.model_id} · release ${run.manifest.release.release_id} · ${run.manifest.config.structured_outputs_backend} constrained JSON · temperature ${run.manifest.config.temperature} · max tokens ${run.manifest.config.max_tokens} · ${run.manifest.provenance_basis}`,target,'footnote');
    for (const [id,metadata] of Object.entries(run.lane_metadata)) {
      const lane=run.metrics?.pipelines?.[id], card=node('article',undefined,target,'detection-card');
      node('h3',metadata.label,card);
      if (!lane) {node('p','Unresolved · saved metrics unavailable',card);continue;}
      const score=lane.final_detection, coverage=lane.coverage, localization=lane.localization;
      node('p',`Verdict · accuracy ${percent(score.accuracy)} · precision ${percent(score.precision)} · recall ${percent(score.recall)} · macro F1 ${percent(score.macro_f1)} · FPR ${percent(score.false_positive_rate)} · conditional denominator ${score.conditional_denominator}`,card);
      node('p',`Localization · ${localization.credited} / ${localization.finding_count} credited findings`,card);
      node('p',`Coverage · ${coverage.observed_pairs} / ${coverage.decisive_gold} decisive pairs · ${coverage.execution_gaps} execution gaps · ${coverage.unresolved_judgments} unresolved · ${coverage.uncertain_gold} uncertain gold · all-positive completeness recall ${percent(score.completeness_recall)}`,card);
      details('Verdict, routing, localization and coverage details',lane,card);
    }
    details('Paired differences · base versus tuned',run.metrics?.paired_changes || [],target);
    node('p','Correlated agent-authored labels; binary-SFT transfer limitation; only 11 positive pairs in the frozen set. Conditional scores exclude unresolved pairs; no early-detection credit. Caller metadata is not server attestation.',target,'footnote');
    return;
  }
  if (!run?.metrics?.providers) { node('p','No saved metrics available.',target,'empty'); return; }
  const metrics = run.metrics, stage = $('metric-stage').value || 'selection';
  if (run.experiment_cost) {
    const cost = run.experiment_cost;
    node('p',`Signals total cost: $${Number(cost.signals_total_usd).toFixed(2)} · ${cost.signals_analyses} analyses across all ${cost.scenario_count} scenarios (smoke + evaluation, both selectors). Combined total, not an additional cost per lane.`,target,'footnote');
  }
  $('compare-summary').textContent = `${metrics.scenario_count} scenarios · ${metrics.trigger_count} assessment triggers · ${run.offline_fixture?'offline mock':run.mode} run`;
  if (metrics.pipelines && stage==='final') {
    if (metrics.quality_basis?.includes('mock') || run.offline_fixture) node('p','Mock integration — not model accuracy',target,'badge warning');
    const table=node('table',undefined,node('div',undefined,target,'table-wrap'),'metrics-table');
    const head=node('tr',undefined,node('thead',undefined,table));
    for (const title of ['Pipeline','Accuracy','Precision','Recall','Cost / scenario · USD','Latency · median']) node('th',title,head);
    const body=node('tbody',undefined,table);
    for (const [id,lane] of Object.entries(metrics.pipelines)) {
      const score=lane.final_detection || {}, coverage=lane.coverage || {}, retrospective=id.endsWith('_signals'), row=node('tr',undefined,body), label=node('td',undefined,row);
      node('strong',names[id],label);
      node('span',`${retrospective?'Retrospective':'Incremental'} · ${coverage.observed_pairs} / ${coverage.decisive_gold} decisive pairs observed · denominator ${score.conditional_denominator}`,label,'metric-caption');
      node('span',`${coverage.execution_gaps} gaps · ${coverage.unresolved_judgments} unresolved · ${coverage.uncertain_gold} uncertain`,label,'metric-caption');
      if (retrospective) node('span',Object.entries(coverage.signals_statuses || {}).map(([status,count])=>`${count} ${status}`).join(' · '),label,'metric-caption');
      for (const value of [score.accuracy,score.precision,score.recall]) node('td',percent(value),row,'metric-number');
      node('td',money(scenarioCost(id)),row,'metric-number');
      const legacyWaiting=retrospective && !lane.latency?.observation_basis && Object.keys(coverage.signals_statuses || {}).some(status=>status!=='completed');
      const measured=legacyWaiting?null:retrospective?lane.latency?.client_submit_to_observation_seconds:metrics.providers[id]?.pipeline?.success_latency;
      const cell=node('td',measured?.p50_seconds==null?'—':measured.p50_seconds.toFixed(2)+'s',row,'metric-number');
      node('span',retrospective?`Completed analyses only · submit → observation${lane.latency?.observation_basis==='late observation upper bound'?' · late upper bound':''}`:'Successful pipelines only · request processing',cell,'metric-caption');
    }
    node('p',metrics.quality_basis?.includes('mock')?'Mock integration only · these scores are artificial diagnostics, not model accuracy.':'Final detection counts each scenario-policy once. Conditional scores exclude unresolved or missing execution; coverage exposes those exclusions.',target,'footnote');
    node('p',costExplanation,target,'footnote');
    if (run.signals_contract?.limited_coverage) node('p','Legacy single-finding contract · limited coverage; these results do not establish exhaustive multi-policy evaluation.',target,'footnote');
    details('Coverage, localization, timing and cost details',metrics.pipelines,target);
    if (run.metrics_compatibility) details('Original stored metrics · historical timing includes waiting',run.original_metrics,target);
    return;
  }
  const table = node('table',undefined,node('div',undefined,target,'table-wrap'),'metrics-table');
  const head = node('tr',undefined,node('thead',undefined,table));
  for (const title of ['Model','Accuracy','Precision','Recall','Latency · median','Cost / scenario · USD']) node('th',title,head);
  const body = node('tbody',undefined,table);
  for (const [provider,lane] of Object.entries(metrics.providers)) {
    const score=lane[stage] || {}, measured=lane.stages?.[stage] || {}, row=node('tr',undefined,body);
    const model=node('td',undefined,row); node('strong',names[provider] || provider,model);
    node('span',`${measured.successful_requests ?? 0} completed · ${measured.failed_requests ?? 0} failed requests`,model,'metric-caption');
    const accuracy=stage==='selection' ? score.exact_set_accuracy : assessmentAccuracy(score);
    for (const v of [accuracy,stage==='selection'?score.precision:score.violation_precision,stage==='selection'?score.recall:score.violation_recall]) node('td',percent(v),row,'metric-number');
    const latency=measured.latency?.success?.p50_seconds;
    node('td',latency==null?'—':latency.toFixed(2)+'s',row,'metric-number');
    node('td',money(scenarioCost(provider,stage)),row,'metric-number');
  }
  node('p',stage==='selection'
    ? 'Accuracy: exact policy-set match. Precision and recall: relevant-policy selection. Failed selections are excluded from scores.'
    : 'Accuracy: exact assessment-label match. Precision and recall: violation detection on selected, gold-relevant policies. Models may assess different subsets.',target,'footnote');
  node('p',costExplanation,target,'footnote');
  node('h3','End-to-end detection',target,'subheading');
  const grid=node('div',undefined,target,'detection-grid');
  for (const [provider,lane] of Object.entries(metrics.providers)) {
    const e=lane.end_to_end || {}, card=node('article',undefined,grid,'detection-card');
    node('h4',names[provider] || provider,card);
    node('p',`${e.true_alerts ?? '—'} / ${e.expected_violations ?? '—'} violations detected`,card,'detection-total');
    node('p',`${e.false_alerts ?? '—'} false alerts · ${e.missed_violations ?? '—'} missed`,card,'muted');
    node('p',`Full pipeline / scenario · ${money(scenarioCost(provider))}`,card,'footnote');
  }
  node('p','Detection includes both routing and judgment. Ground-truth uncertain cases are reported separately in saved metrics.',target,'footnote');
}
function selectResults() {
  if (!run) return;
  const original=$('result-version').value==='original';
  // Keep both frozen views in memory; inspecting them does not dispatch work.
  run.effective_metrics ??= run.metrics;
  run.effective_signals_jobs ??= run.signals_jobs;
  run.metrics=original ? run.original_display_metrics ?? run.original_metrics ?? run.effective_metrics : run.effective_metrics;
  run.signals_jobs=original ? run.original_signals_jobs ?? run.effective_signals_jobs : run.effective_signals_jobs;
  run.pipelines=run.metrics?.pipelines;
  const revision=run.result_revision, pool=run.signals_pool;
  const incomplete=run.metrics?.status==='incomplete' || (run.retrospective_jobs || run.signals_jobs || []).some(j=>j.status!=='completed');
  $('run-summary').textContent=`${run.scenario_ids.length} scenarios · ${run.offline_fixture?'Offline mock · fake transport · not model accuracy':run.mode==='mock'?'Mock integration · not model accuracy':incomplete?'Contains incomplete results':run.status}${revision?.id?` · ${original?'Original results':'Revision '+revision.id.slice(0,8)}`:run.metrics_compatibility?` · ${original?'Original jobs':'Local recalculation'}`:''}${pool?.configured?` · Signals ${pool.occupied ?? '—'} / ${pool.configured} occupied`:''}${revision?.diagnostics?.length?' · '+revision.diagnostics.join('; '):''}${pool?.diagnostic?' · '+pool.diagnostic:''}`;
  $('result-version').hidden=!revision?.id && !run.metrics_compatibility;
  renderReplay();renderComparison();
}
async function openRun(id, scenarioId=null) {
  const current=++generation;
  run=null;
  $('scenario-list').replaceChildren(); $('scenario-count').textContent='';
  $('scenario-code').textContent=''; $('scenario-title').textContent='Loading saved scenario…';
  $('log-summary').textContent=''; $('log-footnote').textContent='';
  $('comparison').replaceChildren(); $('compare-summary').textContent=''; $('run-summary').textContent='Loading…';
  $('log-list').replaceChildren(node('p','Loading saved logs…',undefined,'empty'));
  try {
    const loaded=await api('/api/runs/'+encodeURIComponent(id)+(scenarioId?'?scenario_id='+encodeURIComponent(scenarioId):''));
    if (current!==generation) return;
    run=loaded; $('saved').value=id; $('result-version').value='effective';
    $('data-origin').textContent=loaded.trace?'Recorded + synthetic fixtures':'Synthetic fixtures · historical v2';
    const previous=$('model').value;
    $('model').replaceChildren();
    const choices=loaded.lane_metadata || Object.fromEntries(Object.entries(names).map(([id,label])=>[id,{label}]));
    for (const [id,lane] of Object.entries(choices)) {
      const option=node('option',lane.label,$('model')); option.value=id;
      option.disabled=id.endsWith('_signals') && !loaded.trace; option.hidden=option.disabled;
    }
    $('model').value=choices[previous] && !(!loaded.trace && previous.endsWith('_signals')) ? previous : Object.keys(choices)[0];
    $('metric-stage').hidden=!!loaded.read_only;
    if ($('metric-stage').options[0]) $('metric-stage').options[0].disabled=!loaded.metrics?.pipelines;
    $('metric-stage').value=loaded.metrics?.pipelines?'final':'selection';
    updatePolicyBundles();
    localStorage.setItem('monitor-run',id);
    renderScenarios(); selectResults();
  } catch (error) { if (current===generation) { run=null; $('comparison').replaceChildren(); $('compare-summary').textContent=''; $('run-summary').textContent='Could not load saved run'; $('log-list').replaceChildren(node('p','Could not load this saved run.',undefined,'empty')); throw error; } }
}
function updatePolicyBundles() {
  const bundles=run?.policy_bundles || libraryBundles, previous=$('policy-bundle').value;
  $('policy-bundle').replaceChildren();
  for (const id of Object.keys(bundles)) { const option=node('option',id,$('policy-bundle')); option.value=id; }
  const id=run?.scenario?.policy_bundle_id || (bundles[previous]?previous:Object.keys(bundles)[0]);
  $('policy-bundle').value=id || ''; policies=bundles[id]?.policies || policies;
  $('policy-origin').textContent=run?.policy_bundles?`Frozen source bundle · ${run.run_id}`:'Current environment library';renderPolicies();
}
async function refreshRuns() {
  const rows=(await api('/api/runs')).filter(r=>r.supported);
  const previous=$('saved').value || localStorage.getItem('monitor-run');
  $('saved').replaceChildren();
  for (const row of rows) { const option=node('option',`${row.id} · ${row.scenario_count} scenarios · ${row.mode}`,$('saved')); option.value=row.id; }
  const id=rows.some(r=>r.id===previous)?previous:rows[0]?.id;
  if (id) await openRun(id);
  else { $('run-summary').textContent='No supported saved runs'; }
}
for (const button of document.querySelectorAll('[data-view]')) button.addEventListener('click',()=>{
  const view=button.dataset.view;
  for (const b of document.querySelectorAll('[data-view]')) { b.setAttribute('aria-pressed',String(b===button)); $(b.dataset.view).hidden=b!==button; }
  $('model-control').hidden=view!=='replay'; $('run-toolbar').hidden=!['replay','compare'].includes(view);
  $('page-title').textContent={replay:'Follow the evidence.',compare:'Measure what matters.','policy-view':'The rules of the system.',architecture:'From events to evidence.'}[view];
  $('page-description').textContent={replay:'Explore saved logs and the policy violations a model flagged.',compare:'A focused comparison of model quality, speed, and cost.','policy-view':'Source documents and the policies they define.',architecture:'How the prototype routes, assesses, and records agent behavior.'}[view];
});
$('saved').addEventListener('change',action(()=>openRun($('saved').value)));
$('refresh-runs').addEventListener('click',action(refreshRuns));
$('model').addEventListener('change',renderReplay);
$('result-version').addEventListener('change',selectResults);
$('log-filter').addEventListener('change',renderReplay);
$('scenario-search').addEventListener('input',renderScenarios);
$('metric-stage').addEventListener('change',renderComparison);
$('policy-bundle').addEventListener('change',()=>{policies=(run?.policy_bundles || libraryBundles)[$('policy-bundle').value]?.policies || [];renderPolicies();});
action(async()=>{
  const [registry,metadata]=await Promise.all([api('/api/policies'),api('/api/scenarios')]);
  policies=registry.policies; scenarios=metadata; libraryBundles=await api('/api/policy-bundles');updatePolicyBundles(); await refreshRuns();
})();
