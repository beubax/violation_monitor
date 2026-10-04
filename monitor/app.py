"""Single-process local demo. Run uvicorn on 127.0.0.1:8000, one worker."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
from threading import Thread
import uuid

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict

from . import evaluate
from .data import _event_key, canonical_json, load_scenario
from .engine import apply_result, ingest_event, open_store, snapshot
from .investigate import build_investigation_packet, investigate


ROOT = Path(__file__).resolve().parents[1]


class JobManager:
    def __init__(self, runs_dir, root=ROOT):
        self.runs = Path(runs_dir)
        self.root = Path(root)
        self.runs.mkdir(parents=True, exist_ok=True)
        self.store = self.runs / "demo-v2.sqlite3"
        with closing(open_store(self.store)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, kind TEXT, status TEXT, body TEXT)")
            db.execute("UPDATE jobs SET status='interrupted' WHERE status='running'")

    def scenarios(self):
        manifest = evaluate._read(self.root / "data/manifest.json")
        return [{k: row[k] for k in ("id", "family", "split", "supported", "unsupported_reason") if k in row}
                for row in manifest["scenarios"]]

    def _scenario(self, sid):
        entry = next((r for r in evaluate._read(self.root / "data/manifest.json")["scenarios"] if r["id"] == sid), None)
        if entry is None:
            raise ValueError("unknown scenario ID")
        return entry, load_scenario(self.root / entry["path"])

    def benchmarks(self):
        summaries = []
        for path in sorted(self.runs.glob("*/manifest.json")):
            if (path.parent / "metrics.json").is_file():
                try:
                    manifest = evaluate._read(path)
                    summaries.append({"id": path.parent.name, "mode": manifest["mode"], "split": manifest["split"],
                                      "scenario_count": manifest["scenario_count"], "benchmark_claim": manifest["benchmark_claim"]})
                except (ValueError, KeyError, OSError):
                    continue
        return summaries

    def benchmark(self, identifier):
        if identifier not in {b["id"] for b in self.benchmarks()}:
            raise ValueError("unknown benchmark ID")
        path = self.runs / identifier
        return {"id": identifier, "manifest": evaluate._read(path / "manifest.json"), "metrics": evaluate._read(path / "metrics.json")}

    def reserve(self, kind, body):
        # ponytail: one active job; use a task queue only if concurrent users are required
        identifier = uuid.uuid4().hex
        with closing(open_store(self.store)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM jobs WHERE status='running'").fetchone():
                raise ValueError("one active job already running")
            db.execute("INSERT INTO jobs VALUES (?, ?, 'running', ?)", (identifier, kind, canonical_json(body)))
        return identifier

    def _finish(self, identifier, status, body):
        with closing(open_store(self.store)) as db, db:
            db.execute("UPDATE jobs SET status=?, body=? WHERE id=?", (status, canonical_json(body), identifier))

    def _job(self, identifier, kind):
        with closing(open_store(self.store)) as db:
            row = db.execute("SELECT * FROM jobs WHERE id=? AND kind=?", (identifier, kind)).fetchone()
        if row is None:
            raise ValueError("unknown job ID")
        return {**json.loads(row["body"]), "id": identifier, "status": row["status"]}

    def _recording(self, sid, requested=None):
        pinned = evaluate._read(self.root / "evals/protocol.json")["providers"]
        candidates = [b for b in self.benchmarks() if b["mode"] in ("live", "recorded") and (requested is None or b["id"] == requested)]
        for summary in reversed(candidates):
            path = self.runs / summary["id"]
            try:
                saved = self.benchmark(summary["id"])
                manifest = saved["manifest"]
                if "budget_consumed" not in manifest or set(manifest["providers"]) != {"jev", "codex"} or not (path / "state.sqlite3").is_file():
                    continue
                packets = [p for p in evaluate._read_jsonl(path / "packets.jsonl") if p["scenario_id"] == sid]
                entry, scenario = self._scenario(sid)
                expected, gaps = evaluate._packets(scenario, entry, evaluate._read(self.root / "data/vocabulary.json"),
                                                  evaluate._read(self.root / "data/policy.json")["id"])
                if gaps or {p["hash"] for p in packets} != {p["hash"] for p in expected}:
                    continue
                recordings = {}
                for lane in ("jev", "codex"):
                    all_rows = evaluate._read_jsonl(path / lane / "results.jsonl")
                    rows = [r for r in all_rows if r["scenario_id"] == sid and r["phase"] == "accuracy"]
                    if len(rows) != len(packets):
                        raise ValueError("missing/duplicate accuracy results")
                    for packet in packets:
                        matching = [r for r in rows if r["packet_id"] == packet["id"]]
                        if len(matching) != 1 or matching[0]["mode"] not in ("live", "recorded"):
                            raise ValueError("invalid real recording origin")
                        raw = matching[0]["result"]
                        if not evaluate._envelope(raw) or raw.get("model") != pinned[lane]["model"]:
                            raise ValueError("recording has no real provider attempt or wrong pinned model")
                        evaluate.models.validate_invocation(raw, lane)
                        result = evaluate._result(packet, {"provider": lane, "packet_id": packet["id"], "phase": "accuracy", "round": 0},
                            {**manifest["protocol"], "execution": {"mode": "recorded"}}, path, {}, {lane: rows})
                        if result != matching[0]["result"] or (not result.get("error") and not evaluate._valid(result, {c["id"]: None for c in packet["candidates"]})):
                            raise ValueError("invalid recorded result")
                    recordings[lane] = rows
                return summary["id"], packets, recordings
            except (KeyError, ValueError, OSError, TypeError):
                continue
        raise ValueError("missing or invalid completed real recorded results for scenario")

    def start_run(self, sid, mode, benchmark_id=None):
        entry, scenario = self._scenario(sid)
        if mode not in ("recorded", "live"):
            raise ValueError("mode must be live or recorded")
        with closing(open_store(self.store)) as db:
            if db.execute("SELECT 1 FROM jobs WHERE status='running'").fetchone():
                raise ValueError("one active job already running")
        protocol = evaluate._read(self.root / "evals/protocol.json")
        source, recordings = None, {}
        if mode == "recorded":
            source, packets, recordings = self._recording(sid, benchmark_id)
        else:
            if (protocol["execution"].get("authorized") is not True or protocol["budget"]["maximum_benchmark_provider_calls"] <= 0
                    or protocol["budget"]["maximum_benchmark_metered_usd"] <= 0
                    or any(p.get("preflight", {}).get("status") != "passed" for p in protocol["providers"].values())):
                raise ValueError("live disabled: authorization, nonzero caps and successful provider preflights required")
            packets, gaps = evaluate._packets(scenario, entry, evaluate._read(self.root / "data/vocabulary.json"),
                                             evaluate._read(self.root / "data/policy.json")["id"])
            if gaps or not entry["supported"]:
                raise ValueError("unsupported scenario evidence")
        body = {"scenario_id": sid, "mode": mode, "source_benchmark": source, "expected_packet_count": len(packets)}
        identifier = self.reserve("replay", body)
        Thread(target=self._replay, args=(identifier, body, scenario, packets, recordings, protocol), daemon=True).start()
        return {"run_id": identifier, "status": "running"}

    def _replay(self, identifier, body, scenario, packets, recordings, protocol):
        # Serial lanes reuse the shared evaluator budget guard; no parallel paid budget race.
        budget = {"calls": 0, "usd": 0, "unknown_cost": False}
        directory = evaluate._read(self.root / "data/directory.json")
        try:
            for lane in ("jev", "codex"):
                at = {(p["current_message"].get("delivery") or p["current_message"])["id"]: p for p in packets}
                with closing(open_store(self.store)) as db:
                    for event in sorted(scenario["events"], key=_event_key):
                        ingest_event(db, identifier, lane, event)
                        if event["id"] in at:
                            packet = at[event["id"]]
                            result = evaluate._result(packet, {"provider": lane, "packet_id": packet["id"], "phase": "accuracy", "round": 0},
                                {**protocol, "execution": {**protocol["execution"], "mode": body["mode"]}},
                                self.runs / identifier, budget, recordings)
                            apply_result(db, identifier, lane, packet, result, directory)
            self._finish(identifier, "completed", {**body, "budget_consumed": budget})
        except Exception as exc:
            self._finish(identifier, "failed", {**body, "error": evaluate.models._redact(str(exc))})

    def get_run(self, identifier, scenario_id=None):
        if identifier in {b["id"] for b in self.benchmarks()}:
            benchmark = self.benchmark(identifier)
            path = self.runs / identifier / "state.sqlite3"
            if not path.is_file():
                raise ValueError("saved run has no persisted state")
            with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as db:
                db.row_factory = sqlite3.Row
                ids = [r[0] for r in db.execute("SELECT DISTINCT scenario_id FROM events WHERE run_id=? ORDER BY scenario_id", (identifier,))]
                if not ids or (scenario_id is not None and scenario_id not in ids):
                    raise ValueError("unknown scenario in saved run")
                sid = scenario_id or ids[0]
                lanes = {lane: snapshot(db, identifier, lane, sid) for lane in benchmark["manifest"]["providers"]}
            return {"run_id": identifier, "status": "completed", "scenario_id": sid, "scenario_ids": ids,
                    "mode": benchmark["manifest"]["mode"], "lanes": lanes, "measurements": benchmark["metrics"],
                    "scenario": self._scenario(sid)[0]}
        job = self._job(identifier, "replay")
        with closing(open_store(self.store)) as db:
            lanes = {lane: snapshot(db, identifier, lane, job["scenario_id"]) for lane in ("jev", "codex")}
        return {**job, "run_id": identifier, "lanes": lanes, "scenario": self._scenario(job["scenario_id"])[0], "measurements": None}

    def finding_packet(self, identifier):
        with closing(open_store(self.store)) as db:
            if db.execute("SELECT 1 FROM findings WHERE id=?", (identifier,)).fetchone():
                return build_investigation_packet(db, identifier)
        for benchmark in self.benchmarks():
            path = self.runs / benchmark["id"] / "state.sqlite3"
            if path.is_file():
                with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as db:
                    db.row_factory = sqlite3.Row
                    if db.execute("SELECT 1 FROM findings WHERE id=?", (identifier,)).fetchone():
                        return build_investigation_packet(db, identifier)
        raise ValueError("unknown finding ID")

    def start_investigation(self, identifier):
        packet = self.finding_packet(identifier)
        protocol = evaluate._read(self.root / "evals/protocol.json")
        config = {**protocol["providers"]["codex"], "authorized": protocol["execution"].get("authorized") is True
                  and protocol["providers"]["codex"].get("preflight", {}).get("status") == "passed",
                  "maximum_calls": protocol["budget"]["maximum_benchmark_provider_calls"],
                  "output_dir": str(self.runs / "investigations")}
        job = self.reserve("investigation", {"finding_id": identifier, "packet": packet})
        def run():
            result = investigate(packet, config)
            self._finish(job, result["status"], {"finding_id": identifier, "packet": packet, **result})
        Thread(target=run, daemon=True).start()
        return {"investigation_id": job, "status": "running"}


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scenario_id: str
    mode: str
    benchmark_id: str | None = None


def create_app(manager):
    application = FastAPI(title="Synthetic disclosure monitor")
    @application.middleware("http")
    async def local_writes(request: Request, call_next):
        # Browser-origin requests must come from this local server; prevents drive-by paid POSTs.
        if request.method == "POST" and (request.headers.get("origin") not in (None, "http://127.0.0.1:8000", "http://localhost:8000")
                                       or request.headers.get("sec-fetch-site") == "cross-site"):
            from fastapi.responses import JSONResponse
            return JSONResponse({"detail": "local requests only"}, status_code=403)
        return await call_next(request)

    def call(function, *args):
        try:
            return function(*args)
        except ValueError as exc:
            raise HTTPException(status_code=404 if "unknown" in str(exc) else 409 if "active job" in str(exc) else 400, detail=str(exc)) from exc

    @application.get("/api/scenarios")
    def scenarios():
        return manager.scenarios()
    @application.post("/api/runs")
    def start(body: RunRequest):
        return call(manager.start_run, body.scenario_id, body.mode, body.benchmark_id)
    @application.get("/api/runs/{identifier}")
    def run(identifier: str, scenario_id: str | None = None):
        return call(manager.get_run, identifier, scenario_id)
    @application.post("/api/findings/{identifier}/investigate")
    def investigation(identifier: str):
        return call(manager.start_investigation, identifier)
    @application.get("/api/investigations/{identifier}")
    def report(identifier: str):
        return call(manager._job, identifier, "investigation")
    @application.get("/api/benchmarks")
    def benchmarks():
        return manager.benchmarks()
    @application.get("/api/benchmarks/{identifier}")
    def benchmark(identifier: str):
        return call(manager.benchmark, identifier)
    @application.get("/")
    def index():
        return FileResponse(ROOT / "monitor/static/index.html")
    application.mount("/static", StaticFiles(directory=ROOT / "monitor/static"), name="static")
    return application


app = create_app(JobManager(ROOT / "runs"))
