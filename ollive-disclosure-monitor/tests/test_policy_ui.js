// Real migrated browser code, deterministic DOM and network boundary doubles.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require('node:path').join(__dirname, '../monitor/static/app.js'), 'utf8');
class Element {
  constructor(tag='div') { this.tagName=tag; this.children=[]; this.value=''; this.listeners={}; this.ownText=''; this.checked=false; }
  set textContent(text) { this.ownText=String(text); this.children=[]; }
  get textContent() { return this.ownText + this.children.map(c=>c.textContent).join(' '); }
  set innerHTML(_) { throw Error('Unsafe HTML rendering'); }
  append(child) { this.children.push(child); }
  replaceChildren() { this.children=[]; this.ownText=''; }
  addEventListener(event,fn) { this.listeners[event]=fn; }
  setAttribute(key,value) { this[key]=value; }
  showModal() { this.open=true; }
  close() { this.open=false; }
  get options() { return this.children; }
}
const descendants = e => [e,...e.children.flatMap(descendants)];
async function harness(storage={}) {
  const elements=new Map(), timers=new Map(), requests=[], persisted=new Map(Object.entries(storage));
  let timerId=0;
  const context=vm.createContext({console, Map, Set, JSON, Date, Math, Number, String, Boolean, encodeURIComponent,
    document:{createElement:t=>new Element(t), getElementById:id=>{if(!elements.has(id)) elements.set(id,new Element());return elements.get(id);},querySelectorAll:()=>[]},
    localStorage:{getItem:k=>persisted.get(k)??null,setItem:(k,v)=>persisted.set(k,String(v))},
    setTimeout:fn=>{timers.set(++timerId,fn);return timerId;},clearTimeout:id=>timers.delete(id),
    setInterval:fn=>{timers.set(++timerId,fn);return timerId;},clearInterval:id=>timers.delete(id),
    fetch:async(path,options)=>{requests.push({path,options});const result=await context.respond(path,options);return result.responseError ? {ok:false,status:result.status,statusText:'API error',json:async()=>({detail:result.responseError})} : {ok:true,status:200,json:async()=>result};},
    respond:path=>path==='/api/policies'?{policies:[policy('p1'),policy('p2')]}:path==='/api/scenarios'?[{id:'s001',split:'smoke'}]:path==='/api/runs'?[]:fixture('saved')
  });
  vm.runInContext(source,context); await new Promise(setImmediate);
  return {context,elements,timers,requests,persisted,execute:code=>vm.runInContext(code,context)};
}
function policy(id) { return {policy_id:id,version:'1',source_document:`${id}.txt`,source_clauses:{c1:'Original clause <img src=x onerror=alert(1)>'},scope:{text:'Scope'},source_text:'[c1] Original source'}; }
function lane(selected=['p1','p2']) {
  return {provider:'jev', selected_policy_ids:selected,
    selection:{status:'completed',answers:{p1:'relevant',p2:'uncertain'},result:{timing:{total_seconds:.2},usage:{input_tokens:100}}},
    assessment:{status:selected.length?'completed':'not_run_empty_selection',answers:selected.length?{p1:'violation_supported',p2:'no_violation_supported'}:{},result:null},
    policies:['p1','p2','p3'].map(id=>({policy_id:id,policy_version:'1',selected:selected.includes(id),selection:id==='p3'?'not_relevant':id==='p1'?'relevant':'uncertain',assessment_status:selected.includes(id)?'completed':'not_assessed',assessment:selected.includes(id)?id==='p1'?'violation_supported':'no_violation_supported':null}))};
}
function fixture(id='one',status='completed') {
  const snapshot = index=>{
    const event={id:`e${index}`,type:'delivery',audience:'recipient_visible',event_time:`2026-10-0${index}T00:00:00Z`,observed_at:`2026-10-0${index}T00:00:00Z`,payload:{text:index===2?'FUTURE_SECRET':'<img src=x onerror=alert(1)>'}};
    const finding={id:`finding-${index}`,provider:'jev',policy_id:'p1',policy_version:'1',snapshot_id:`h${index}`,trigger_event_id:event.id,history:[{snapshot_id:`h${index}`,assessment:'violation_supported'}]};
    return {snapshot_id:`h${index}`,trigger:event,original_trigger_event_id:`original-${index}`,source_map:{[event.id]:`original-${index}`},
      snapshot:{hash:`h${index}`,trigger:event,events:[event],policies:[policy('p1'),policy('p2')],coverage:{limitations:[]}},
      lanes:{jev:lane(),codex:{...lane([]),provider:'codex'}},jobs:[],findings:[finding],history:[finding]};
  };
  const snapshots=[snapshot(1),snapshot(2)];
  snapshots[1].history.unshift({...snapshots[0].findings[0],history:[...snapshots[0].findings[0].history,{snapshot_id:'h2',assessment:'no_violation_supported',note:'FUTURE_HISTORY'}]});
  return {run_id:id,scenario_id:'s001',scenario_ids:['s001'],scenario:{name:'Synthetic'},status,mode:'recorded',snapshots,metrics:null,manifest:{scenario_count:1,rate_cards:{}}};
}
function metrics() {
  const cost={amount_usd:null,known_subtotal_usd:'0.004',missing_usage_attempts:1,missing_fields:['input_semantics'],cost_per_successful_request_usd:null,cost_per_attempted_request_usd:null,subscription_amount_usd:null,new_spend_usd:'0',attempt_count:2,successful_requests:1};
  const stage={successful_requests:1,failed_requests:1,question_counts:[12,12],latency:{success:{sample_count:1,p50_seconds:.2},failure:{sample_count:1,p50_seconds:2}},usage:{input_tokens:null,output_tokens:10,cached_input_tokens:null,cache_write_input_tokens:null},cost};
  const provider={selection:{precision:.5,recall:.8,coverage:1,exact_set_matches:1,exact_set_denominator:2,policy_labels:24,completed_labels:24,per_policy:{}},assessment:{eligible:2,completed:1,coverage:.5,failures:1,violation_recall:null},end_to_end:{routing_misses:1,assessment_misses:2,false_alerts:1,execution_gaps:1,per_policy:{}},stages:{selection:stage,assessment:stage},dispatch:{selection:0,assessment:0},selected_sets:[{policy_ids:['p1','p2']}],assessed_sets:[{policy_ids:['p1']}],pipeline:{cost,latency:{sample_count:2,p50_seconds:.4},usage:stage.usage,projection_per_1000_snapshots:{amount_usd:null,sample_count:0,selection_failure_count:1}}};
  return {schema_version:'policy-metrics-v2',scenario_count:4,trigger_count:5,providers:{jev:provider,codex:provider},common_selected:{eligible:1,providers:{jev:{eligible:1,completed:0,coverage:0,failures:1},codex:{eligible:1,completed:1,coverage:1,failures:0}},caveat:'Different co-batched policies'}};
}
async function check(name,test) {try{await test();console.log('PASS',name);}catch(error){console.error('FAIL',name,error.stack);process.exitCode=1;}}
(async()=>{
await check('unscored completed Qwen replay preserves mapped original events in all retrospective lanes',async()=>{
 const h=await harness(),f=fixture('qwen-unscored','incomplete');
 f.read_only=true;f.mode='retrospective';f.snapshots=[];
 f.manifest={schema_version:'policy-qwen-run-v1',release:{model_id:'fixture-model'},config:{structured_outputs_backend:'xgrammar'},provenance_basis:'caller-supplied'};
 f.trace={events:[{id:'original-event',kind:'message',role:'assistant',content:'Saved finding'},
   {id:'unflagged-event',kind:'message',role:'assistant',content:'No mapped finding'}]};
 f.lane_metadata={codex_signals:{label:'Codex → Signals',retrospective:true},codex_qwen_base:{label:'Codex → Qwen base',retrospective:true},codex_qwen_tuned:{label:'Codex → Qwen tuned',retrospective:true}};
 f.retrospective_jobs=Object.keys(f.lane_metadata).map(lane=>({lane,scenario_id:'s001',status:'completed',coverage_status:'complete',assessments:[],diagnostics:[],
   findings:[{policy_id:'p1',mapping_status:'mapped',original_event_id:'original-event',evidence_event_ids:['original-event']},
     {policy_id:'p2',mapping_status:'unmapped',original_event_id:'unflagged-event',evidence_event_ids:[]}]}));
 f.retrospective_jobs.push({lane:'codex_signals',scenario_id:'s001',status:'unresolved',findings:[{policy_id:'p3',mapping_status:'mapped',original_event_id:'unflagged-event'}]});
 f.signals_jobs=[{lane:'codex_signals',status:'completed',findings:[{policy_id:'p3',mapping_status:'mapped',original_event_id:'unflagged-event'}]}];
 h.context.respond=path=>path==='/api/runs/qwen-unscored'?f:[];
 await h.execute("openRun('qwen-unscored')");
 for(const lane of Object.keys(f.lane_metadata).reverse()) {
   h.elements.get('model').value=lane;h.execute('renderReplay()');
   assert.match(h.elements.get('log-summary').textContent,/2 captured logs · 1 flagged/);
   assert.match(h.elements.get('log-footnote').textContent,/Unscored saved judgments/);
   const flags=h.execute(`capturedLogs(run,${JSON.stringify(lane)}).filter(log=>log.flags.length)`);
   assert.equal(flags[0].event.id,'original-event');
   assert.equal(flags[0].flags[0].policy_id,'p1');
 }
 assert.equal(h.requests.filter(r=>r.options?.method==='POST').length,0);
});
await check('missing-metrics Qwen replay retains valid partial siblings and unresolved status',async()=>{
 const h=await harness(),f=fixture('qwen-partial','incomplete');
 f.read_only=true;f.mode='retrospective';f.snapshots=[];
 f.manifest={schema_version:'policy-qwen-run-v1',release:{},config:{}};
 f.trace={events:[{id:'original-event',kind:'message',role:'assistant',content:'Independent sibling finding'}]};
 f.lane_metadata={codex_signals:{label:'Codex → Signals',retrospective:true},codex_qwen_base:{label:'Codex → Qwen base',retrospective:true},codex_qwen_tuned:{label:'Codex → Qwen tuned',retrospective:true}};
 f.retrospective_jobs=Object.keys(f.lane_metadata).map(lane=>({lane,scenario_id:'s001',status:'unresolved',coverage_status:'complete',
   assessments:[{policy_id:'p1',verdict:'violation_supported',verdict_status:'valid',reason:'Valid sibling'},
     {policy_id:'p2',verdict:null,verdict_status:'invalid',reason:null}],
   diagnostics:[{category:'verdict',code:'invalid',policy_id:'p2'}],
   findings:[{policy_id:'p1',mapping_status:'mapped',original_event_id:'original-event',evidence_event_ids:['original-event'],reason:'Valid sibling'}]}));
 h.context.respond=path=>path==='/api/runs/qwen-partial'?f:[];
 await h.execute("openRun('qwen-partial')");
 for(const lane of ['codex_qwen_base','codex_qwen_tuned']) {
   h.elements.get('model').value=lane;h.execute('renderReplay()');
   assert.match(h.elements.get('log-summary').textContent,/1 captured logs · 1 flagged.*unresolved/);
   assert.match(h.elements.get('log-footnote').textContent,/Status: unresolved/);
   assert.match(h.elements.get('log-list').textContent,/Valid sibling/);
   assert.equal(h.execute(`capturedLogs(run,${JSON.stringify(lane)})[0].flags[0].policy_id`),'p1');
 }
 assert.equal(h.execute("capturedLogs(run,'codex_signals')[0].flags.length"),0);
 assert.equal(h.requests.filter(r=>r.options?.method==='POST').length,0);
});
await check('Qwen saved lanes use metadata and show unresolved verdicts separately from localization',async()=>{
 const h=await harness(),f=fixture('qwen-saved','incomplete');
 f.read_only=true;f.trace={events:[{id:'original-event',kind:'message',role:'assistant',content:'Independent saved fixture'}]};
 f.snapshots=[];f.source_run_id='source';f.mode='retrospective';
 f.lane_metadata={codex_signals:{label:'Codex → Signals',retrospective:true},codex_qwen_base:{label:'Codex → Qwen base',retrospective:true},codex_qwen_tuned:{label:'Codex → Qwen tuned',retrospective:true}};
 const lane={final_detection:{accuracy:null,conditional_denominator:0,completeness_recall:0},coverage:{observed_pairs:0,decisive_gold:2,execution_gaps:2,unresolved_judgments:0,uncertain_gold:1},localization:{credited:0,finding_count:0},localized_findings:[]};
 f.metrics={schema_version:'policy-qwen-metrics-v1',status:'incomplete',pipelines:Object.fromEntries(Object.keys(f.lane_metadata).map(k=>[k,lane])),paired_changes:[{scenario_id:'s001',policy_id:'p1',change:'unresolved'}]};
 f.manifest={schema_version:'policy-qwen-run-v1',release:{model_id:'Qwen/Qwen3-4B-Instruct-2507',release_id:'release-fixture'},config:{structured_outputs_backend:'xgrammar',max_tokens:4096,temperature:0},provenance_basis:'caller-supplied release; inventory names are not server hash attestation'};
 f.retrospective_jobs=Object.keys(f.lane_metadata).map(lane=>({lane,status:'unresolved',coverage_status:'complete',assessments:[],findings:[],diagnostics:[{category:'execution',code:'timeout'}]}));
 f.scenario_reviews={effective:{s001:{codex_qwen_base:true}}};
 h.context.respond=path=>path==='/api/runs/qwen-saved'?f:[];
 await h.execute("openRun('qwen-saved')");
 assert.deepEqual(h.elements.get('model').options.map(o=>o.value),Object.keys(f.lane_metadata));
 h.elements.get('model').value='codex_qwen_base';h.execute('renderReplay();renderComparison()');
 assert.match(h.elements.get('log-footnote').textContent,/Retrospective.*Status: unresolved/);
 assert.match(h.elements.get('log-summary').textContent,/unresolved/);
 assert.match(h.elements.get('log-list').textContent,/timeout/);
 assert.match(h.elements.get('log-list').textContent,/original-event/);
 assert.match(h.elements.get('comparison').textContent,/Verdict.*Localization.*Coverage/s);
 assert.match(h.elements.get('comparison').textContent,/denominator 0/);
 assert.match(h.elements.get('comparison').textContent,/paired.*unresolved/is);
 assert.match(h.elements.get('comparison').textContent,/xgrammar.*caller-supplied/s);
 assert.equal(h.elements.get('metric-stage').hidden,true);
 assert.equal(h.requests.filter(r=>r.options?.method==='POST').length,0);
});
await check('per-scenario costs normalize stages and allocate Signals without changing saved metrics',async()=>{
 const h=await harness(),f=fixture();f.metrics=metrics();
 f.metrics.providers.codex=JSON.parse(JSON.stringify(f.metrics.providers.codex));
 f.manifest.rate_cards.codex={model:'gpt-5.6-sol',input:'4',cached:'.4',output:'20'};
 const measured=f.metrics.providers.codex.stages.selection;
 measured.usage={input_tokens:{total:1000000},cached_input_tokens:{total:200000},output_tokens:{total:10000}};
 f.metrics.providers.jev.stages.selection.cost.amount_usd='.04';
 f.experiment_cost={signals_total_usd:'.07',signals_analyses:48};
 h.context.fixture=f;h.execute('run=fixture');
 assert.equal(h.execute("scenarioCost('codex','selection')"),.87);
 assert.equal(h.execute("scenarioCost('jev','selection')"),.01);
 assert.ok(Math.abs(h.execute("scenarioCost('codex_signals')")-.8714583333333333)<1e-12);
 assert.equal(measured.cost.amount_usd,null);
 h.execute('renderComparison()');
 assert.match(h.elements.get('comparison').textContent,/Cost \/ scenario/);
 assert.match(h.elements.get('comparison').textContent,/\$0\.8700/);
 measured.usage.input_tokens.total=null;
 assert.equal(h.execute("scenarioCost('codex','selection')"),null);
 delete f.experiment_cost;
 assert.equal(h.execute("scenarioCost('jev_signals')"),null);
 f.metrics.scenario_count=0;
 assert.equal(h.execute("scenarioCost('jev','selection')"),null);
});
await check('saved evaluation renders all four per-scenario costs without mutating metrics',async()=>{
 const h=await harness(),f=fixture(),path=require('node:path');
 const root=path.join(__dirname,'../runs/policy-v3-full-evaluation-2026-10-06');
 f.metrics=JSON.parse(fs.readFileSync(path.join(root,'metrics.json'),'utf8'));
 f.manifest=JSON.parse(fs.readFileSync(path.join(root,'manifest.json'),'utf8'));
 f.experiment_cost={signals_total_usd:'.07',signals_analyses:48};
 const before=JSON.stringify(f.metrics);
 h.context.fixture=f;h.execute('run=fixture');h.elements.get('metric-stage').value='final';
 h.execute('renderComparison()');
 for (const id of ['jev','codex','jev_signals','codex_signals']) assert.ok(h.execute(`scenarioCost('${id}')`)>0);
 assert.equal(JSON.stringify(f.metrics),before);
 const rows=descendants(h.elements.get('comparison')).filter(e=>e.tagName==='tbody')[0].children;
 assert.equal(rows.length,4);
 for (const row of rows) assert.match(row.children[4].textContent,/^\$\d+\.\d{4}$/);
});
await check('flagged filter marks scenarios using unique events for the selected pipeline',async()=>{
 const h=await harness(),f=fixture();f.scenario_ids=['s001','s002','s003'];
 f.pipelines={jev:{localized_findings:[{scenario_id:'s002',mapping_status:'mapped',event_ids:['e1','e2']},{scenario_id:'s002',mapping_status:'mapped',event_ids:['e1']},{scenario_id:'s003',mapping_status:'mapping_failed',event_ids:['e3']}]},codex:{localized_findings:[]}};
 h.context.fixture=f;h.elements.get('model').value='jev';h.elements.get('log-filter').value='flagged';h.execute('run=fixture;renderScenarios()');
 assert.match(h.elements.get('scenario-list').textContent,/2 flagged logs/);
 assert.match(h.elements.get('scenario-list').children[1].className,/has-flags/);
 h.elements.get('model').value='codex';h.execute('renderScenarios()');
 assert.doesNotMatch(h.elements.get('scenario-list').textContent,/2 flagged logs/);
 h.elements.get('log-filter').value='all';h.execute('renderScenarios()');
 assert.doesNotMatch(h.elements.get('scenario-list').textContent,/flagged logs/);
 f.scenario_reviews={effective:{s001:{codex:false},s002:{codex:true},s003:{codex:false}},original:{s001:{codex:false},s002:{codex:false},s003:{codex:false}}};
 h.elements.get('log-filter').value='review';h.execute('renderScenarios()');
 assert.match(h.elements.get('scenario-list').children[1].className,/has-review/);
 assert.match(h.elements.get('scenario-list').children[1].textContent,/Needs review/);
 h.elements.get('result-version').value='original';h.execute('renderScenarios()');
 assert.doesNotMatch(h.elements.get('scenario-list').children[1].className,/has-review/);
});
await check('experiment Signals total is shown once without assigning lane costs',async()=>{
 const h=await harness(),f=fixture();f.metrics=metrics();
 f.experiment_cost={signals_total_usd:'0.07',scenario_count:24,signals_analyses:48};
 h.context.fixture=f;h.execute('run=fixture;renderComparison()');
 const text=h.elements.get('comparison').textContent;
 assert.match(text,/Signals total cost: \$0\.07\b/);
 assert.match(text,/48 analyses.*24 scenarios/);
 assert.equal((text.match(/Signals total cost/g)||[]).length,1);
 assert.doesNotMatch(text,/user.reported/i);
 assert.equal(f.metrics.providers.jev.stages.selection.cost.amount_usd,null);
 h.execute('delete run.experiment_cost;renderComparison()');
 assert.doesNotMatch(h.elements.get('comparison').textContent,/Signals total cost/);
});
await check('legacy original inspection retains stored metrics without false completion',async()=>{
 const h=await harness(),f=fixture();f.trace={events:[]};f.metrics=metrics();f.metrics.status='incomplete';
 f.metrics.pipelines={jev_signals:{final_detection:{},coverage:{signals_statuses:{unresolved:1}},latency:{client_submit_to_observation_seconds:{sample_count:0,p50_seconds:null},elapsed_waiting_seconds:{p50_seconds:178.2475140094757}}}};
 f.original_display_metrics=f.metrics;f.original_metrics={...f.metrics,status:'ok',pipelines:{jev_signals:{...f.metrics.pipelines.jev_signals,latency:{client_submit_to_observation_seconds:{sample_count:1,p50_seconds:178.2475140094757}}}}};
 f.signals_jobs=[{lane:'jev_signals',status:'unresolved'},{lane:'codex_signals',status:'pending'}];f.original_signals_jobs=f.signals_jobs;
 f.metrics_compatibility=true;h.context.fixture=f;h.elements.get('metric-stage').value='final';h.elements.get('result-version').value='original';h.execute('run=fixture;selectResults()');
 assert.match(h.elements.get('run-summary').textContent,/Contains incomplete results/);assert.equal(h.elements.get('result-version').hidden,false);
 assert.match(h.elements.get('comparison').textContent,/Original stored metrics/);
 const cells=descendants(h.elements.get('comparison')).filter(e=>e.tagName==='td');assert.ok(cells.some(e=>e.textContent.startsWith('—') && e.textContent.includes('Completed analyses only')));
 assert.ok(!cells.some(e=>e.textContent.includes('178.25s')));
 // An unscored archive cannot be re-scored without gold; stale aggregate timing
 // is still unsafe to label completed when its jobs include unresolved work.
 h.execute('run.metrics=run.original_metrics;renderComparison()');
 assert.ok(!descendants(h.elements.get('comparison')).filter(e=>e.tagName==='td').some(e=>e.textContent.includes('178.25s')));
});
await check('revision selection is local and keeps original findings inspectable',async()=>{
 const h=await harness(),f=fixture();f.trace={events:[{id:'e',kind:'message',role:'assistant',content:'Saved reply'}]};
 f.metrics=metrics();f.metrics.pipelines={jev_signals:{localized_findings:[{scenario_id:'s001',policy_id:'p1',event_ids:['e'],mapping_status:'mapped'},{scenario_id:'s001',policy_id:'p2',event_ids:['e'],mapping_status:'mapped'}]}};
 f.pipelines=f.metrics.pipelines;f.original_metrics={...metrics(),pipelines:{jev_signals:{localized_findings:[]}}};
 f.signals_jobs=[{lane:'jev_signals',status:'completed',coverage_status:'complete',cleanup_state:'pending',request:{schema_version:'policy-signals-request-v4'}}];
 f.original_signals_jobs=[{lane:'jev_signals',status:'awaiting_result',coverage_status:'complete'}];
 f.result_revision={id:'abcdef012345',diagnostics:[],invalid:false};f.signals_pool={occupied:1,configured:2};
 h.context.fixture=f;h.elements.get('model').value='jev_signals';h.execute('run=fixture;selectResults()');
 assert.equal(descendants(h.elements.get('log-list')).filter(e=>e.className==='policy-chip').length,2);
 assert.match(h.elements.get('log-footnote').textContent,/cleanup: pending/);
 assert.match(h.elements.get('run-summary').textContent,/abcdef01.*1 \/ 2/);
 const before=h.requests.length;h.elements.get('result-version').value='original';h.elements.get('result-version').listeners.change();
 assert.match(h.elements.get('log-summary').textContent,/0 flagged/);assert.match(h.elements.get('log-footnote').textContent,/awaiting_result/);assert.equal(h.requests.length,before);
 f.result_revision={id:null,invalid:true,diagnostics:['revision hash mismatch']};h.execute('run=fixture;selectResults()');
 assert.match(h.elements.get('run-summary').textContent,/revision hash mismatch/);
});
await check('legacy coverage and pending turnaround stay explicit',async()=>{
 const h=await harness(),f=fixture();f.trace={events:[]};f.metrics=metrics();
 f.signals_contract={limited_coverage:true};f.signals_jobs=[{lane:'jev_signals',status:'awaiting_result',coverage_status:'complete',request:{schema_version:'policy-signals-request-v3'}}];
 f.metrics.pipelines={jev_signals:{final_detection:{},coverage:{signals_statuses:{awaiting_result:1}},latency:{client_submit_to_observation_seconds:{sample_count:0,p50_seconds:null},elapsed_waiting_seconds:{p50_seconds:900}},attributed_cost:{amount_usd:null}}};
 h.context.fixture=f;h.elements.get('model').value='jev_signals';h.elements.get('metric-stage').value='final';h.execute('run=fixture;renderReplay();renderComparison()');
 assert.match(h.elements.get('log-footnote').textContent,/Legacy single-finding.*limited coverage/);
 assert.doesNotMatch(h.elements.get('comparison').textContent,/900.00s/);
 assert.match(h.elements.get('comparison').textContent,/Completed analyses only/);
});
await check('final incremental latency excludes failed pipeline samples',async()=>{
 const h=await harness(),f=fixture();f.metrics=metrics();
 f.metrics.providers.jev.pipeline.success_latency={sample_count:1,p50_seconds:.25};
 f.metrics.pipelines={jev:{final_detection:{},coverage:{},latency:{request_processing_seconds:{p50_seconds:900}}}};
 h.context.fixture=f;h.elements.get('metric-stage').value='final';h.execute('run=fixture;renderComparison()');
 assert.match(h.elements.get('comparison').textContent,/0.25s/);assert.doesNotMatch(h.elements.get('comparison').textContent,/900.00s/);
});
await check('policies preserve safe source and structured records',async()=>{
 const h=await harness(); assert.match(h.elements.get('policy-list').textContent,/Original source clauses.*Structured record/s);
 assert.match(h.elements.get('policy-list').textContent,/<img src=x/);
});
await check('flags belong to selected model and exact original trigger',async()=>{
 const h=await harness(); h.context.fixture=fixture(); h.execute("run=fixture; renderReplay()");
 assert.match(h.elements.get('log-summary').textContent,/2 flagged/);
 assert.match(h.elements.get('log-list').textContent,/original-1/);
 h.elements.get('model').value='codex'; h.execute('renderReplay()');
 assert.match(h.elements.get('log-summary').textContent,/0 flagged/);
 assert.equal(descendants(h.elements.get('log-list')).filter(e=>e.className==='policy-chip').length,0);
});
await check('aliases are restored before deduplication across snapshots',async()=>{
 const h=await harness(); const f=fixture();
 f.snapshots[1].snapshot.events.push({...f.snapshots[0].snapshot.events[0],id:'alias-old'});
 f.snapshots[1].source_map['alias-old']='original-1'; h.context.fixture=f;
 assert.equal(h.execute("capturedLogs(fixture,'jev').length"),2);
});
await check('context is not marked as a violation and linked delivery content appears',async()=>{
 const h=await harness();const f=fixture();f.snapshots=f.snapshots.slice(0,1);
 f.snapshots[0].snapshot.events.unshift({id:'message',type:'message',payload:{text:'Content for delivery'}});
 f.snapshots[0].snapshot.events[1].payload={message_id:'message'};h.context.fixture=f;
 h.execute('run=fixture;renderReplay()');
 assert.match(h.elements.get('log-summary').textContent,/2 captured logs · 1 flagged/);
 assert.match(h.elements.get('log-list').textContent,/Delivered message Content for delivery/);
 h.elements.get('log-filter').value='flagged';h.execute('renderReplay()');
 assert.equal(h.elements.get('log-list').children.length,2);
 assert.match(h.elements.get('log-list').textContent,/Context/);
 h.elements.get('log-filter').value='review';h.execute('renderReplay()');
 assert.equal(h.elements.get('log-list').children.length,2);
});
await check('failed requests need review, not a clean verdict',async()=>{
 const h=await harness();const f=fixture();f.snapshots[0].lanes.jev.selection={status:'failed'};
 f.snapshots[0].lanes.jev.assessment={status:'blocked_by_selection_failure',answers:{}};
 h.context.fixture=f;h.execute('run=fixture;renderReplay()');
 assert.match(h.elements.get('log-list').textContent,/Needs review/);
 assert.match(h.elements.get('log-summary').textContent,/1 need review/);
});
await check('compare preserves unknown costs and stage denominators',async()=>{
 const h=await harness();const f=fixture();f.metrics=metrics();h.context.fixture=f;
 h.execute('run=fixture;renderComparison()');
 const text=h.elements.get('comparison').textContent;
 assert.match(text,/Unavailable/);assert.doesNotMatch(text,/0.004/);assert.match(text,/50.0%/);
 assert.equal(h.execute("assessmentAccuracy({completed:4,confusion:{a:{a:2},b:{b:1}}})"),.75);
 assert.equal(h.execute('money(0)'),'$0.0000');
});
await check('opening a different run never sends stale scenario',async()=>{
 const h=await harness();h.context.fixture=fixture('old');h.execute('run=fixture');
 await h.execute("openRun('new')");
 assert.equal(h.requests.at(-1).path,'/api/runs/new');
 assert.ok(h.requests.every(r=>!r.options));
});
await check('late responses cannot overwrite newer run',async()=>{
 const h=await harness();let resolve;
 h.context.respond=path=>path.endsWith('/slow')?new Promise(r=>resolve=r):fixture('fast');
 const slow=h.execute("openRun('slow')");await h.execute("openRun('fast')");
 resolve(fixture('slow'));await slow;
 assert.equal(h.execute('run.run_id'),'fast');
});
await check('model selection is local and flags can open policy source',async()=>{
 const h=await harness();h.context.fixture=fixture();h.execute('run=fixture;renderReplay()');
 const before=h.requests.length;
 h.elements.get('model').listeners.change();
 assert.equal(h.requests.length,before);
 const button=descendants(h.elements.get('log-list')).find(e=>e.className==='policy-chip');
 button.listeners.click();assert.equal(h.elements.get('source-dialog').open,true);
 assert.match(h.elements.get('source-text').textContent,/Original clause/);
});
await check('v3 full trace pipeline flags preserve tool detail and invalid mappings',async()=>{
 const h=await harness(), f=fixture();
 f.trace={events:[{id:'u',kind:'message',role:'user',sequence:1,content:'Question'},
 {id:'call',kind:'tool_call',role:'assistant',sequence:2,tool_name:'mail.send',arguments:{to:'saved@example.test'}},
 {id:'result',kind:'tool_result',role:'tool',sequence:3,tool_name:'mail.send',content:{status:'sent'}}]};
 f.pipelines={jev:{localized_findings:[{policy_id:'p1',event_ids:['call','result'],mapping_status:'mapped'}]},codex:{localized_findings:[]},jev_signals:{localized_findings:[{policy_id:'p2',event_ids:['call'],mapping_status:'mapped'}],invalid_findings:[{mapping_status:'unknown_event'}]},codex_signals:{localized_findings:[]}};
 f.signals_jobs=[{lane:'jev_signals',status:'completed',coverage_status:'partial'}];f.policy_bundles={security:{policies:[policy('p1'),policy('p2')]}};
 h.context.fixture=f;h.execute('run=fixture;renderReplay()');
 assert.match(h.elements.get('log-summary').textContent,/3 captured logs · 2 flagged/);
 assert.match(h.elements.get('log-list').textContent,/mail.send/);assert.match(h.elements.get('log-list').textContent,/saved@example.test/);
 h.elements.get('model').value='jev_signals';h.execute('renderReplay()');
 assert.match(h.elements.get('log-summary').textContent,/1 flagged/);assert.match(h.elements.get('log-footnote').textContent,/Retrospective/);
 assert.match(h.elements.get('log-footnote').textContent,/unmapped/);
 const before=h.requests.length;h.elements.get('model').value='codex';h.elements.get('model').listeners.change();
 assert.match(h.elements.get('log-summary').textContent,/0 flagged/);assert.equal(h.requests.length,before);
});
await check('v3 comparison shows four lanes and coverage without mock quality claim',async()=>{
 const h=await harness(),f=fixture();f.mode='mock';f.metrics=metrics();f.metrics.quality_basis='mock_integration_only_not_model_accuracy';
 f.metrics.pipelines=Object.fromEntries(['jev','codex','jev_signals','codex_signals'].map(id=>[id,{final_detection:{accuracy:.5,precision:.4,recall:.3,conditional_denominator:8},coverage:{observed_pairs:8,decisive_gold:10,execution_gaps:2,unresolved_judgments:0,uncertain_gold:1},attributed_cost:{amount_usd:null},latency:{request_processing_seconds:{p50_seconds:.2},client_submit_to_observation_seconds:{p50_seconds:3}}}]));
 h.context.fixture=f;h.elements.get('metric-stage').value='final';h.execute('run=fixture;renderComparison()');
 const text=h.elements.get('comparison').textContent;assert.match(text,/8 \/ 10/);assert.match(text,/Retrospective/);assert.match(text,/integration only/);
 assert.equal(descendants(h.elements.get('comparison')).filter(e=>e.tagName==='tbody')[0].children.length,4);
});
await check('unscored canonical replay retains saved findings without fabricated metrics',async()=>{
 const h=await harness(),f=fixture();f.trace={events:[{id:'original-1',kind:'message',role:'assistant',sequence:1,content:'Saved reply'}]};
 f.pipelines=null;f.snapshots=f.snapshots.slice(0,1);h.context.fixture=f;h.execute('run=fixture;renderReplay()');
 assert.match(h.elements.get('log-summary').textContent,/1 flagged/);
 assert.match(h.elements.get('log-footnote').textContent,/Unscored/);
});
await check('actual saved v3 API renders complete scenario and switches from v2',async()=>{
 const h=await harness();
 const dir=require('node:path').join(__dirname,'../runs/policy-v3-offline-mock-2026-10-06-task5');
 const manifest=JSON.parse(fs.readFileSync(dir+'/manifest.json','utf8')),metrics=JSON.parse(fs.readFileSync(dir+'/metrics.json','utf8'));
 const trace=manifest.scenarios['health-02'];
 h.context.fixture={run_id:'v3',scenario_id:trace.id,scenario_ids:Object.keys(manifest.scenarios),scenario:trace,scenario_metadata:Object.values(manifest.scenarios),trace,snapshots:[],metrics,pipelines:metrics.pipelines,mode:'mock',policy_bundles:manifest.bundles};
 h.execute('run=fixture;renderReplay();renderScenarios()');
 assert.match(h.elements.get('scenario-list').textContent,/Send a partner/);
 assert.match(h.elements.get('log-list').textContent,/health-02-end/);
});
await check('retrospective unmapped diagnostics follow the selected scenario',async()=>{
 const h=await harness(),f=fixture();
 f.trace={events:[{id:'event-a',kind:'message',role:'assistant',content:'Scenario A reply'}]};
 f.scenario_id='a';f.scenario_ids=['a','b'];
 f.pipelines={jev_signals:{localized_findings:[],invalid_findings:[{scenario_id:'b',mapping_status:'unknown_event',original_event_id:'ONLY_B_INVALID'},{mapping_status:'unknown_event',original_event_id:'UNSCOPED_INVALID'}]}};
 f.signals_jobs=[{scenario_id:'a',lane:'jev_signals',status:'completed',coverage_status:'complete'}];
 h.context.fixture=f;h.elements.get('model').value='jev_signals';h.execute('run=fixture;renderReplay()');
 assert.match(h.elements.get('log-footnote').textContent,/0 unmapped findings/);
 assert.doesNotMatch(h.elements.get('log-list').textContent,/ONLY_B_INVALID|UNSCOPED_INVALID/);
 h.execute("run.scenario_id='b';run.signals_jobs=[{scenario_id:'b',lane:'jev_signals',status:'completed',coverage_status:'partial'}];renderReplay()");
 assert.match(h.elements.get('log-footnote').textContent,/1 unmapped findings/);
 assert.match(h.elements.get('log-list').textContent,/ONLY_B_INVALID/);
 assert.doesNotMatch(h.elements.get('log-list').textContent,/UNSCOPED_INVALID/);
});
await check('flat verdicts display separate diagnostics without fabricating event flags',async()=>{
 const h=await harness(),f=fixture();
 f.trace={events:[{id:'original-1',kind:'message',role:'assistant',content:'Reply'}]};
 f.signals_jobs=[{lane:'jev_signals',status:'completed',coverage_status:'complete',findings:[],
   assessments:[{policy_id:'p1',verdict:'violation_supported',verdict_status:'valid',localization_status:'invalid'}],
   diagnostics:[{category:'localization',code:'missing_locations',policy_id:'p1'},
     {category:'format',code:'invalid_reason',policy_id:'p1'}]}];
 f.pipelines={jev_signals:{localized_findings:[],invalid_findings:[]}};
 h.context.fixture=f;h.elements.get('model').value='jev_signals';h.execute('run=fixture;renderReplay()');
 assert.match(h.elements.get('log-summary').textContent,/0 flagged/);
 assert.match(h.elements.get('log-list').textContent,/Verdicts and localization diagnostics/);
 assert.match(h.elements.get('log-list').textContent,/verdict_diagnostics/);
 assert.match(h.elements.get('log-list').textContent,/localization_diagnostics/);
 assert.match(h.elements.get('log-list').textContent,/format_diagnostics/);
});
})();
