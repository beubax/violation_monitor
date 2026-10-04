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
  await check('selected policy assessment and failed/empty lanes remain distinct',async()=>{
    const h=await harness(); h.context.fixture=fixture(); h.context.fixture.snapshots[0].lanes.codex=lane([]);
    h.execute('run=fixture; frame=1; renderReplay()');
    const text=h.elements.get('lanes').textContent;
    assert.match(text,/p1.*relevant.*violation_supported/);assert.match(text,/p2.*uncertain.*no_violation_supported/);
    assert.match(text,/p3.*not assessed/);assert.match(text,/not_run_empty_selection/);
    h.context.fixture.snapshots[0].lanes.jev.selection={status:'failed',answers:{},error:{kind:'timeout'}};
    h.context.fixture.snapshots[0].lanes.jev.assessment={status:'blocked_by_selection_failure',answers:{}};
    h.execute('renderReplay()');assert.match(h.elements.get('lanes').textContent,/failed.*timeout/);assert.match(h.elements.get('lanes').textContent,/blocked_by_selection_failure/);
  });
  await check('replay shows exact trigger and linked raw evidence without future findings',async()=>{
    const h=await harness(); h.context.fixture=fixture();h.execute('run=fixture;frame=0;renderReplay()');
    assert.doesNotMatch(h.elements.get('finding-list').textContent,/finding-/);
    h.execute('frame=1;renderReplay()');
    assert.match(h.elements.get('trigger').textContent,/original-1/);assert.match(h.elements.get('trigger').textContent,/2026-10-01/);
    assert.match(h.elements.get('finding-list').textContent,/finding-1/);assert.doesNotMatch(h.elements.get('finding-list').textContent,/FUTURE|finding-2/);
    const button=descendants(h.elements.get('evidence')).find(e=>e.tagName==='button');await button.listeners.click();
    assert.match(h.elements.get('source-text').textContent,/<img src=x/);assert.match(h.elements.get('source-text').textContent,/recipient_visible/);
    assert.doesNotMatch(h.elements.get('source-text').textContent,/FUTURE/);
    h.execute('frame=2;renderReplay()');assert.match(h.elements.get('finding-list').textContent,/FUTURE_HISTORY/);
    h.execute('frame=0;renderReplay()');assert.equal(h.elements.get('source-dialog').open,false);
  });
  await check('policy sources and structured records appear beside each other as safe text',async()=>{
    const h=await harness();h.execute('renderPolicies()');const text=h.elements.get('policy-list').textContent;
    assert.match(text,/Original source clauses/);assert.match(text,/Structured record/);assert.match(text,/<img src=x/);
  });
  await check('new current trigger cannot borrow a previous assessment',async()=>{
    const h=await harness();h.context.fixture=fixture();h.context.fixture.snapshots[1].lanes.jev=lane([]);
    h.execute('run=fixture;frame=2;renderReplay()');
    assert.match(h.elements.get('trigger').textContent,/original-2/);
    const jev=h.elements.get('lanes').children[0];assert.match(jev.textContent,/not_run_empty_selection/);
    assert.doesNotMatch(jev.textContent,/p1.*selected.*violation_supported/);
  });
  await check('comparison exposes three scores, denominators, stage usage and unknown costs',async()=>{
    const h=await harness();h.context.fixture=fixture();h.context.fixture.metrics=metrics();h.context.fixture.manifest.rate_cards={jev:{retrieved_on:'2026-10-04'},codex:{retrieved_on:'2026-10-04'}};
    h.execute('run=fixture; renderComparison()');const text=h.elements.get('comparison').textContent;
    for(const pattern of [/4 scenarios/,/Policy selection/,/Conditional assessment/,/Common-selected/,/End-to-end/,/routing_misses/,/assessment_misses/,/false_alerts/,/eligible.*2/,/coverage.*0.5/,/Estimated API spend/,/API-equivalent estimate/,/known subtotal.*0.004/,/unknown/,/input_semantics/,/2026-10-04/,/Subscription charge.*null/,/successful request/,/12/,/cache/,/Selected sets/]) assert.match(text,pattern);
    h.elements.get('provider-filter').value='jev';h.execute('renderComparison()');assert.doesNotMatch(h.elements.get('comparison').textContent,/API-equivalent estimate/);
    h.elements.get('provider-filter').value='all';h.elements.get('stage-filter').value='assessment';h.execute('renderComparison()');
    assert.doesNotMatch(h.elements.get('comparison').textContent,/selection requests/);
  });
  await check('stale poll and late responses cannot replace a newly selected run',async()=>{
    const h=await harness();h.context.respond=path=>fixture(path.includes('old')?'old':'new',path.includes('old')?'running':'completed');
    await h.execute('openRun("old")');const stale=[...h.timers.values()][0];await h.execute('openRun("new")');await stale();assert.equal(h.execute('run.run_id'),'new');
    let resolveOld;h.context.respond=path=>path.includes('old')?new Promise(resolve=>resolveOld=resolve):fixture('new');
    const old=h.execute('openRun("old")');await h.execute('openRun("new")');resolveOld(fixture('old'));await old;assert.equal(h.execute('run.run_id'),'new');
    assert.equal(h.persisted.get('monitor-run'),'new');
  });
  await check('poll follows new snapshots at the end while preserving an earlier inspection frame',async()=>{
    const h=await harness();let loaded=fixture('active','running');loaded.snapshots=[];h.context.respond=()=>loaded;
    await h.execute('openRun("active")');assert.equal(h.execute('frame'),0);
    loaded=fixture('active','running');await h.execute('loadRun("active","s001",runGeneration)');assert.equal(h.execute('frame'),2);
    h.execute('frame=1');await h.execute('loadRun("active","s001",runGeneration)');assert.equal(h.execute('frame'),1);
  });
  await check('run/scenario selector changes cancel pending polling and playback',async()=>{
    const h=await harness();h.context.respond=()=>fixture('old','running');await h.execute('openRun("old")');
    const stale=[...h.timers.values()][0],count=h.requests.length;h.elements.get('saved').listeners.change();await stale();
    assert.equal(h.timers.size,0);assert.equal(h.requests.length,count);
  });
  await check('active polling reports a transient error and recovers without losing the selected run',async()=>{
    const h=await harness();h.context.respond=()=>fixture('active','running');await h.execute('openRun("active")');
    async function fire() {const [id,fn]=[...h.timers.entries()][0];h.timers.delete(id);await fn();await new Promise(setImmediate);}
    h.context.respond=()=>{throw Error('temporary network failure');};await fire();
    assert.equal(h.execute('run.run_id'),'active');assert.match(h.elements.get('notice').textContent,/temporary network failure/);
    assert.equal(h.timers.size,1,'An active run must schedule another inspection after a transient failure');
    h.context.respond=()=>fixture('active','completed');await fire();
    assert.equal(h.execute('run.status'),'completed');assert.equal(h.timers.size,0);assert.equal(h.elements.get('notice').textContent,'');
  });
  await check('completed archive corruption is visible and never retried as a pending result',async()=>{
    const h=await harness();h.context.respond=()=>({responseError:'incomplete/corrupt snapshot inventory',status:400});
    await h.execute('action(()=>openRun("archive"))()');
    assert.match(h.elements.get('notice').textContent,/incomplete\/corrupt/);assert.equal(h.timers.size,0);
  });
  await check('pending artifact publication keeps polling until a complete snapshot becomes inspectable',async()=>{
    const h=await harness();const pending=fixture('active','running');pending.snapshots=[];pending.metrics=null;pending.manifest=null;
    h.context.respond=()=>pending;await h.execute('openRun("active")');
    assert.equal(h.execute('frame'),0);assert.equal(h.timers.size,1);
    const [id,fn]=[...h.timers.entries()][0];h.timers.delete(id);
    h.context.respond=()=>fixture('active','completed');await fn();
    assert.equal(h.execute('frame'),2);assert.equal(h.execute('run.status'),'completed');assert.equal(h.timers.size,0);
  });
  await check('original source-run cost stays separately attributed to its scenario sample',async()=>{
    const h=await harness();h.context.fixture=fixture();h.context.fixture.metrics=metrics();
    h.context.fixture.original_run_metrics=metrics();h.context.fixture.source_run_id='original';
    h.context.fixture.original_run_metrics.providers.jev.pipeline.cost.amount_usd='0.02';
    h.execute('run=fixture;renderComparison()');
    assert.match(h.elements.get('comparison').textContent,/Original source run.*original.*4 scenarios/);
    assert.match(h.elements.get('comparison').textContent,/0.02/);
  });
  await check('refresh and compare inspection never POST; explicit start carries authorization and caps',async()=>{
    const h=await harness({'monitor-run':'saved','monitor-scenario':'s001'});
    assert(h.requests.some(r=>r.path==='/api/runs/saved?scenario_id=s001'));assert(h.requests.every(r=>!r.options?.method));
    h.execute('$("scenario").value="s001";$("mode").value="live";$("source-run").value="original";$("authorize-live").checked=true;$("call-cap").value="8";$("usd-cap").value="1";');
    h.context.respond=(path,opts)=>opts?.method==='POST'?{run_id:'explicit'}:path==='/api/runs'?[]:fixture('explicit');
    await h.elements.get('start').listeners.click();
    const post=h.requests.find(r=>r.options?.method==='POST');assert(post);const body=JSON.parse(post.options.body);
    assert.equal(body.live_authorized,true);assert.equal(body.call_cap,8);assert.equal(body.metered_cost_cap_usd,1);
    assert.equal('source_run_id' in body,false,'Live execution must not carry the recorded source selector');
  });
  await check('recorded execution carries its source selector and completes inspection without authorization',async()=>{
    const h=await harness();h.execute('$("scenario").value="s001";$("mode").value="recorded";$("source-run").value="original";');
    h.context.respond=(path,opts)=>opts?.method==='POST'?{run_id:'recorded-copy'}:path==='/api/runs'?[]:fixture('recorded-copy');
    await h.elements.get('start').listeners.click();
    const body=JSON.parse(h.requests.find(r=>r.options?.method==='POST').options.body);
    assert.equal(body.source_run_id,'original');assert.equal(body.live_authorized,false);
    assert.equal(h.execute('run.run_id'),'recorded-copy');assert.equal(h.elements.get('notice').textContent,'');
  });
})();
