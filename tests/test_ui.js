// Deterministic DOM/timer checks for our UI, using only Node's standard library.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const source = fs.readFileSync(require("node:path").join(__dirname, "../monitor/static/app.js"), "utf8");
class Element {
  constructor(tag = "div") { this.tagName = tag; this.children = []; this.value = ""; this.listeners = {}; this.ownText = ""; }
  set textContent(text) { this.ownText = String(text); this.children = []; }
  get textContent() { return this.ownText + this.children.map(child => child.textContent).join(" "); }
  append(child) { this.children.push(child); }
  replaceChildren() { this.children = []; this.ownText = ""; }
  addEventListener(event, fn) { this.listeners[event] = fn; }
  get options() { return this.children; }
}
async function harness(storage = {}) {
  const elements = new Map(), timers = new Map(), requests = [], persisted = new Map(Object.entries(storage));
  let timerId = 0;
  const context = vm.createContext({console, Map, Set, JSON, Date, Math, Number, String, Boolean, encodeURIComponent,
    document: {createElement: tag => new Element(tag), getElementById: id => { if (!elements.has(id)) elements.set(id, new Element()); return elements.get(id); }, querySelectorAll: () => []},
    localStorage: {getItem: key => persisted.get(key) ?? null, setItem: (key, value) => persisted.set(key, String(value))},
    setTimeout: fn => { timers.set(++timerId, fn); return timerId; }, clearTimeout: id => timers.delete(id),
    setInterval: () => 0, clearInterval: () => {},
    fetch: async path => { requests.push(path); const result = await context.respond(path); return {ok:true, json:async()=>result}; },
    respond: path => path === "/api/scenarios" ? [{id:"showcase",supported:true},{id:"linkage-dev",supported:true}] : path.startsWith("/api/runs/") ? fixture("saved", "completed", "linkage-dev") : []
  });
  vm.runInContext(source, context);
  await new Promise(setImmediate);
  return {context, elements, timers, persisted, requests, execute: code => vm.runInContext(code, context)};
}
function fixture(id = "one", status = "completed", scenario = "showcase") {
  const event = {id:"a:d1",recipient:"account-a",subject_ref:"CASE-A",event_time:"2026-10-01T00:00:00Z"};
  return {run_id:id,scenario_id:scenario,status,mode:"oracle",scenario:{supported:true},expected_packet_count:6,
    lanes:{oracle:{events:[event],results:[{packet:{recipient:"account-a",subject_ref:"CASE-A",current_message:{delivery:event}},result:{timing:{},labels:{}}}],
      decisions:[{recipient:"account-a",subject_ref:"CASE-A",status:"no_finding",candidate_ids:["person-01"],gaps:[]}],findings:[]}}};
}
function report(id, status = "completed") { return {id,status,packet:{sources:[],events:[]},report:null}; }
async function check(name, test) { try { await test(); console.log("PASS", name); } catch (error) { console.error("FAIL", name, error.message); process.exitCode = 1; } }
(async () => {
  await check("frame identity cannot borrow another scope decision", async () => {
    const h = await harness(); h.context.fixture = fixture();
    h.context.fixture.lanes.oracle.events.push({id:"b:m1",recipient:"account-b",subject_ref:"CASE-B",event_time:"2026-10-01T00:00:02Z"});
    h.execute("run=fixture; frame=2; renderReplay()");
    const text = h.elements.get("lanes").textContent;
    assert.match(text, /recipient account-b · subject CASE-B/);
    assert.match(text, /possible people unavailable/);
    assert.doesNotMatch(text, /possible people 1/);
  });
  await check("old observation does not retain a current count", async () => {
    const h = await harness(); h.context.fixture = fixture();
    h.context.fixture.lanes.oracle.events.push({id:"a:later",recipient:"account-a",subject_ref:"CASE-A",event_time:"2026-10-10T00:00:00Z"});
    h.execute("run=fixture; frame=2; renderReplay()");
    assert.match(h.elements.get("lanes").textContent, /possible people unavailable/);
  });
  await check("one completed result has progress 1 of planned 6", async () => {
    const h = await harness(); h.context.fixture = fixture(); h.execute("run=fixture; frame=1; renderReplay()");
    const progress = h.elements.get("lanes").children[0].children.find(e => e.tagName === "progress");
    assert.equal(progress.max, 6); assert.equal(progress.value, 1);
  });
  await check("stale replay timer cannot reopen a previous selection", async () => {
    const h = await harness(); h.context.respond = path => fixture(path.includes("old") ? "old" : "new", path.includes("old") ? "running" : "completed");
    await h.execute('openRun("old")'); const stale = [...h.timers.values()][0];
    await h.execute('openRun("new")'); await stale();
    assert.equal(h.execute("run.run_id"), "new");
  });
  await check("stale investigation timer cannot reopen a previous selection", async () => {
    const h = await harness(); h.context.respond = path => report(path.includes("old") ? "old" : "new", path.includes("old") ? "running" : "completed");
    await h.execute('openInvestigation("old")'); const stale = [...h.timers.values()][0];
    await h.execute('openInvestigation("new")'); await stale();
    assert.equal(h.elements.get("investigation-id").value, "new");
  });
  await check("late replay response cannot overwrite the new selection", async () => {
    const h = await harness(); let resolveOld;
    h.context.respond = path => path.includes("old") ? new Promise(resolve => { resolveOld = resolve; }) : fixture("new");
    const old = h.execute('openRun("old")'); await h.execute('openRun("new")');
    resolveOld(fixture("old")); await old;
    assert.equal(h.execute("run.run_id"), "new");
    assert.equal(h.persisted.get("monitor-run"), "new");
  });
  await check("late investigation response cannot overwrite the new selection", async () => {
    const h = await harness(); let resolveOld;
    h.context.respond = path => path.includes("old") ? new Promise(resolve => { resolveOld = resolve; }) : report("new");
    const old = h.execute('openInvestigation("old")'); await h.execute('openInvestigation("new")');
    resolveOld(report("old")); await old;
    assert.equal(h.elements.get("investigation-id").value, "new");
    assert.equal(h.persisted.get("monitor-investigation"), "new");
  });
  await check("changing a saved-run selector cancels its pending poll", async () => {
    const h = await harness(); h.context.respond = () => fixture("old", "running");
    await h.execute('openRun("old")'); const stale = [...h.timers.values()][0], count = h.requests.length;
    h.elements.get("saved").value = "new"; h.elements.get("saved").listeners.change(); await stale();
    assert.equal(h.timers.size, 0); assert.equal(h.requests.length, count);
  });
  await check("refresh restores the saved non-showcase scenario", async () => {
    const h = await harness({"monitor-run":"saved", "monitor-scenario":"linkage-dev"});
    assert(h.requests.some(path => path.includes("scenario_id=linkage-dev")), h.requests.join(", "));
    assert.equal(h.elements.get("scenario").value, "linkage-dev");
  });
  await check("legacy refresh derives scenario from the saved run response", async () => {
    const h = await harness(); h.context.respond = () => fixture("saved", "completed", "linkage-dev");
    await h.execute('openRun("saved", null)');
    assert.equal(h.requests.at(-1), "/api/runs/saved");
    assert.equal(h.elements.get("scenario").value, "linkage-dev");
    assert.equal(h.persisted.get("monitor-scenario"), "linkage-dev");
  });
})();
