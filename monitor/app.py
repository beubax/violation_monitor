"""Local policy monitor: one active worker; GET only inspects durable artifacts."""
from contextlib import closing
import copy
import json
import math
from pathlib import Path
import sqlite3
from threading import Thread
from urllib.parse import quote
import uuid

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, StrictBool, StrictFloat, StrictInt

from . import evaluate, models
from .data import build_snapshot, derive_triggers, canonical_json, load_policies, load_scenario
from .engine import get_snapshot_results, SCHEMA_VERSION, _checked_result

ROOT = Path(__file__).resolve().parents[1]


class JobManager:
    def __init__(self, runs_dir, root=ROOT):
        self.runs, self.root = Path(runs_dir), Path(root)
        self.runs.mkdir(parents=True, exist_ok=True)
        self.store = self.runs / 'ui-jobs-v2.sqlite3'
        with closing(self._db()) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, status TEXT, body TEXT)')
            db.execute("UPDATE jobs SET status='interrupted' WHERE status='running'")

    def _db(self):
        db = sqlite3.connect(self.store)
        db.row_factory = sqlite3.Row
        return db

    def policies(self):
        return load_policies(self.root / 'data/policies-v2')

    def scenarios(self):
        return [{k: row[k] for k in ('id', 'name', 'family', 'split')}
                for row in evaluate._read(self.root / 'data/policies-v2/manifest.json')['scenarios']]

    def _scenario(self, identifier):
        row = next((s for s in self.scenarios() if s['id'] == identifier), None)
        if row is None:
            raise ValueError('unknown scenario ID')
        return row

    def _path(self, identifier):
        if not identifier or Path(identifier).name != identifier or identifier in ('.', '..'):
            raise ValueError('unknown run ID')
        path = self.runs / identifier
        if path.is_symlink() or not path.is_dir():
            raise ValueError('unknown run ID')
        return path

    def _manifest(self, identifier):
        path = self._path(identifier)
        if not (path / 'manifest.json').is_file():
            raise ValueError('run artifacts pending')
        manifest = evaluate._read(path / 'manifest.json')
        if manifest.get('schema_version') != 'policy-run-v2':
            raise ValueError('unsupported archived run format; original files preserved')
        return manifest

    def runs_list(self):
        summaries = {}
        for path in sorted(self.runs.glob('*/manifest.json')):
            try:
                manifest = evaluate._read(path)
                supported = manifest.get('schema_version') == 'policy-run-v2'
                summaries[path.parent.name] = {'id': path.parent.name, 'supported': supported,
                    'mode': manifest.get('mode'), 'split': manifest.get('split'),
                    'scenario_count': manifest.get('scenario_count'),
                    'status': 'saved' if supported else 'unsupported archived format'}
            except (ValueError, OSError):
                summaries[path.parent.name] = {'id':path.parent.name, 'supported':False, 'status':'unsupported archived format'}
        with closing(self._db()) as db:
            for row in db.execute('SELECT * FROM jobs'):
                body = json.loads(row['body'])
                summaries[row['id']] = {**summaries.get(row['id'], {}), 'id':row['id'],
                    'supported':True, 'mode':body['mode'], 'status':row['status'], 'scenario_count':1}
        return list(summaries.values())

    def _job(self, identifier):
        with closing(self._db()) as db:
            row = db.execute('SELECT * FROM jobs WHERE id=?', (identifier,)).fetchone()
        return {**json.loads(row['body']), 'status':row['status']} if row else None

    def _finish(self, identifier, status, body):
        with closing(self._db()) as db, db:
            db.execute('UPDATE jobs SET status=?,body=? WHERE id=?', (status, canonical_json(body), identifier))

    def get_run(self, identifier, scenario_id=None):
        job = self._job(identifier)
        active = job is not None and job['status'] == 'running'
        path = self.runs / identifier if job else self._path(identifier)
        def pending():
            return {'run_id':identifier, **job, 'scenario_ids':[job['scenario_id']],
                    'scenario_id':job['scenario_id'], 'scenario':self._scenario(job['scenario_id']),
                    'snapshots':[], 'metrics':None, 'manifest':None}
        if not (path / 'manifest.json').exists() and job:
            return pending()
        try:
            manifest = self._manifest(identifier)
        except (ValueError, OSError):
            if job and job['status'] == 'running':
                return pending()
            raise
        ids = list(dict.fromkeys(row['scenario_id'] for row in manifest['schedule']))
        sid = scenario_id or (job or {}).get('scenario_id') or ids[0]
        if sid not in ids:
            raise ValueError('unknown scenario in saved run')
        maps_path = path / 'source-maps.jsonl'
        try:
            mappings = {m['snapshot_id']:m for m in evaluate._read_jsonl(maps_path)} if maps_path.is_file() else {}
        except (ValueError, OSError):
            if active:
                return pending()
            raise
        snapshots = []
        db_path = path / 'run.sqlite3'
        if not db_path.exists() and (not job or job['status'] != 'running'):
            raise ValueError('saved run has no persisted snapshot database')
        if db_path.exists():
            # Never open archives via the mutating/recovery writer.
            with closing(sqlite3.connect('file:' + quote(str(db_path.resolve())) + '?mode=ro', uri=True)) as db:
                db.row_factory = sqlite3.Row
                if db.execute('PRAGMA user_version').fetchone()[0] != SCHEMA_VERSION:
                    if job and job['status'] == 'running':
                        return pending()
                    raise ValueError('unsupported archived database format; original files preserved')
                expected_ids = {row['snapshot_id'] for row in manifest['schedule']}
                saved_ids = {row[0] for row in db.execute('SELECT snapshot_id FROM policy_snapshots WHERE run_id=?', (manifest['run_id'],))}
                if not active and saved_ids != expected_ids:
                    raise ValueError('incomplete/corrupt saved run: snapshot inventory differs from frozen schedule')
                for row in manifest['schedule']:
                    if row['scenario_id'] != sid:
                        continue
                    if not db.execute('SELECT 1 FROM policy_snapshots WHERE run_id=? AND snapshot_id=?',
                                      (manifest['run_id'], row['snapshot_id'])).fetchone():
                        continue
                    result = get_snapshot_results(db, manifest['run_id'], row['snapshot_id'])
                    mapping = mappings.get(row['snapshot_id'], {})
                    if mapping and (mapping.get('source_map_ref') != result['source_map_ref']
                                    or 'source-map-' + evaluate._hash(mapping.get('source_map')) != result['source_map_ref']):
                        raise ValueError('snapshot source provenance map mismatch')
                    if not mapping and (not job or job['status'] != 'running'):
                        raise ValueError('saved snapshot source provenance map missing')
                    measurements = {}
                    for provider in ('jev', 'codex'):
                        measurements[provider] = {}
                        for stage in ('selection', 'assessment'):
                            jobs = [j for j in result['jobs'] if j['provider'] == provider and j['stage'] == stage]
                            costs = [c for j in jobs for c in evaluate._job_attempt_costs(j, manifest['rate_cards'][provider], manifest['mode'])]
                            measurements[provider][stage] = {
                                'request_count':len(jobs), 'new_calls':sum(j['new_calls'] for j in jobs),
                                'question_count':sum(len(j['request']['questions']) for j in jobs),
                                'usage':evaluate._usage_totals(costs),
                                'cost':evaluate._policy_cost_summary(costs, sum(j['status'] == 'completed' for j in jobs), provider, manifest['rate_cards'][provider]),
                                'attempts':costs}
                    snapshots.append({**result, 'original_trigger_event_id':row['trigger_event_id'],
                                      'source_map':mapping.get('source_map'), 'measurements':measurements})
        metrics_path = path / 'metrics.json'
        try:
            metrics = evaluate._read(metrics_path) if metrics_path.exists() else None
        except (ValueError, OSError):
            if not job or job['status'] != 'running':
                raise
            metrics = None
        if metrics is not None and metrics.get('schema_version') != 'policy-metrics-v2':
            raise ValueError('unsupported archived metrics format; original files preserved')
        try:
            original_metrics = evaluate._read(path / 'original-run-metrics.json') if (path / 'original-run-metrics.json').exists() else None
            original_manifest = evaluate._read(path / 'original-run-manifest.json') if (path / 'original-run-manifest.json').exists() else None
        except (ValueError, OSError):
            if active:
                return pending()
            raise
        return {'run_id':identifier, 'status':(job or {}).get('status', 'completed' if metrics else 'interrupted'),
                'mode':manifest['mode'], 'source_run_id':manifest.get('source_run_id'),
                'scenario_id':sid, 'scenario_ids':ids, 'scenario':self._scenario(sid),
                'snapshots':snapshots, 'manifest':manifest, 'metrics':metrics,
                'original_run_metrics':original_metrics, 'original_run_manifest':original_manifest,
                **({'error':job['error']} if job and 'error' in job else {})}

    def _recording(self, source, scenario_id):
        if not source:
            raise ValueError('recorded replay requires a source_run_id')
        manifest = self._manifest(source)
        if manifest['mode'] not in ('live', 'recorded'):
            raise ValueError('recorded replay requires real live invocation provenance, not mock/oracle data')
        path = self._path(source)
        try:
            evaluate.score_run(path, evaluate._read(path / 'gold.json'))
            persisted = self.get_run(source, scenario_id)
            saved = {s['snapshot_id']:s for s in evaluate._read_jsonl(path / 'snapshots.jsonl')}
            recordings = {'jev':{}, 'codex':{}}
            for view in persisted['snapshots']:
                # The database and frozen exports must agree, including historical attempts.
                if any(view[key] != saved[view['snapshot_id']][key] for key in saved[view['snapshot_id']]):
                    raise ValueError('persisted artifacts disagree')
                for job in view['jobs']:
                    ids = view['lanes'][job['provider']]['selected_policy_ids'] if job['stage'] == 'assessment' else None
                    current_request = models.build_request(job['stage'], view['snapshot'], ids)
                    if current_request['request_hash'] != job['request_hash']:
                        raise ValueError('request hashes differ from current question contract')
                    models._validate_request(job['request'])
                    result = job['result']
                    _checked_result(job['request'], job['provider'], result, True, manifest['protocol']['providers'][job['provider']])
                    recordings[job['provider']][job['request_hash']] = result
            entry = next(e for e in evaluate._read(self.root / 'data/policies-v2/manifest.json')['scenarios'] if e['id'] == scenario_id)
            scenario = load_scenario(self.root / 'data/policies-v2' / entry['path'])
            expected = {build_snapshot(scenario, trigger, self.policies())['hash'] for trigger in derive_triggers(scenario)}
            if expected != {s['snapshot_id'] for s in persisted['snapshots']}:
                raise ValueError('request hashes differ from current fixtures/policies')
            return recordings, manifest
        except (ValueError, KeyError, TypeError, OSError) as exc:
            raise ValueError('invalid recorded artifacts: ' + str(exc)) from exc

    def start_run(self, scenario_id, mode, source_run_id=None, live_authorized=False, call_cap=0, metered_cost_cap_usd=0):
        scenario = self._scenario(scenario_id)
        if mode not in ('recorded', 'live'):
            raise ValueError('mode must be live or recorded')
        if mode == 'live':
            source_run_id = None
        with closing(self._db()) as db:
            if db.execute("SELECT 1 FROM jobs WHERE status='running'").fetchone():
                raise ValueError('one active job already running')
        recordings = None
        if mode == 'recorded':
            recordings, source_manifest = self._recording(source_run_id, scenario_id)
            protocol = copy.deepcopy(source_manifest['protocol'])
            protocol['rate_cards'] = copy.deepcopy(source_manifest['rate_cards'])
            protocol['execution'] = {'mode':'recorded', 'live_authorized':False, 'call_cap':0, 'metered_cost_cap_usd':0}
        else:
            if (live_authorized is not True or type(call_cap) is not int or call_cap <= 0
                    or type(metered_cost_cap_usd) not in (int, float)
                    or not math.isfinite(metered_cost_cap_usd) or metered_cost_cap_usd <= 0):
                raise ValueError('live disabled: explicit authorization and nonzero call and metered USD caps required')
            protocol = evaluate._read(self.root / 'evals/policy-v2-protocol.json')
            protocol['execution'] = {'mode':'live', 'live_authorized':True, 'call_cap':call_cap,
                                     'metered_cost_cap_usd':metered_cost_cap_usd}
        evaluate._validate_protocol(protocol)
        identifier = uuid.uuid4().hex
        body = {'scenario_id':scenario_id, 'mode':mode, 'source_run_id':source_run_id}
        with closing(self._db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute("SELECT 1 FROM jobs WHERE status='running'").fetchone():
                raise ValueError('one active job already running')
            db.execute("INSERT INTO jobs VALUES (?,'running',?)", (identifier, canonical_json(body)))
        path = self.runs / identifier
        def execute():
            try:
                evaluate.run_evaluation(protocol, scenario['split'], path, scenario_id=scenario_id, recordings=recordings)
                if mode == 'recorded':
                    manifest = evaluate._read(path / 'manifest.json')
                    evaluate._write(path / 'manifest.json', {**manifest, 'source_run_id':source_run_id})
                    # Freeze original attribution including failures/retries; replay's
                    # request counts describe this selected scenario, not that sample.
                    evaluate._write(path / 'original-run-metrics.json', evaluate._read(self._path(source_run_id) / 'metrics.json'))
                    evaluate._write(path / 'original-run-manifest.json', source_manifest)
                self._finish(identifier, 'completed', body)
            except Exception as exc:
                self._finish(identifier, 'failed', {**body, 'error':models._redact(str(exc))})
        Thread(target=execute, daemon=True).start()
        return {'run_id':identifier, 'status':'running'}


class RunRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    scenario_id: str
    mode: str
    source_run_id: str | None = None
    live_authorized: StrictBool = False
    call_cap: StrictInt = 0
    metered_cost_cap_usd: StrictFloat = 0


def create_app(manager):
    application = FastAPI(title='Policy monitor')
    @application.middleware('http')
    async def local_writes(request: Request, call_next):
        if request.method == 'POST' and (request.headers.get('origin') not in (None, 'http://127.0.0.1:8000', 'http://localhost:8000')
                                       or request.headers.get('sec-fetch-site') == 'cross-site'):
            return JSONResponse({'detail':'local requests only'}, status_code=403)
        return await call_next(request)

    def call(function, *args, **kwargs):
        try:
            return function(*args, **kwargs)
        except (ValueError, KeyError, OSError, sqlite3.DatabaseError) as exc:
            raise HTTPException(status_code=404 if 'unknown' in str(exc) else 409 if 'active job' in str(exc) else 400,
                                detail=str(exc)) from exc

    @application.get('/api/policies')
    def policies():
        return call(manager.policies)
    @application.get('/api/scenarios')
    def scenarios():
        return call(manager.scenarios)
    @application.get('/api/runs')
    def runs():
        return call(manager.runs_list)
    @application.post('/api/runs')
    def start(body: RunRequest):
        return call(manager.start_run, **body.model_dump())
    @application.get('/api/runs/{identifier}')
    def run(identifier: str, scenario_id: str | None = None):
        return call(manager.get_run, identifier, scenario_id)
    @application.get('/')
    def index():
        return FileResponse(ROOT / 'monitor/static/index.html')
    application.mount('/static', StaticFiles(directory=ROOT / 'monitor/static'), name='static')
    return application


app = create_app(JobManager(ROOT / 'runs'))
