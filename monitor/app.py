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
from .data import _digest, build_snapshot, derive_triggers, canonical_json, load_policies, load_scenario
from .engine import get_snapshot_results, SCHEMA_VERSION, _checked_result
from .signals_reconcile import load_effective_results
from .signals_pool import DEFAULT_REGISTRY, signal_ids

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

    def policy_bundles(self, run_id=None):
        if run_id:
            manifest = self._manifest(run_id)
            if manifest['schema_version'] == 'policy-qwen-run-v1':
                return self.get_run(run_id)['policy_bundles']
            return manifest.get('bundles') or {'v2': evaluate._read(self._path(run_id) / 'policies.json')}
        manifest = evaluate._read(self.root / 'data/policies-v3/manifest.json')
        return {'v2': load_policies(self.root / 'data/policies-v2'), **{
            key: load_policies(self.root / 'data/policies-v3' / path)
            for key, path in manifest['policy_bundles'].items()}}

    def policies(self, bundle_id=None, run_id=None):
        if bundle_id or run_id:
            bundles = self.policy_bundles(run_id)
            if bundle_id and bundle_id not in bundles:
                raise ValueError('unknown policy bundle')
            return bundles[bundle_id or next(iter(bundles))]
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
        if (path / 'manifest.json').is_symlink():
            raise ValueError('unsafe saved manifest')
        manifest = evaluate._read(path / 'manifest.json')
        if manifest.get('schema_version') not in ('policy-run-v2', 'policy-run-v3', 'policy-qwen-run-v1'):
            raise ValueError('unsupported archived run format; original files preserved')
        return manifest

    def runs_list(self):
        summaries = {}
        for path in sorted(self.runs.glob('*/manifest.json')):
            try:
                manifest = self._manifest(path.parent.name)
                supported = manifest.get('schema_version') in ('policy-run-v2', 'policy-run-v3', 'policy-qwen-run-v1')
                summaries[path.parent.name] = {'id': path.parent.name, 'supported': supported,
                    'mode': 'retrospective' if manifest.get('schema_version') == 'policy-qwen-run-v1' else 'offline mock' if manifest.get('offline_fixture') is True else manifest.get('mode'), 'split': manifest.get('split'),
                    'scenario_count': len(manifest.get('frozen_hashes', [])) if manifest.get('schema_version') == 'policy-qwen-run-v1' else manifest.get('scenario_count'),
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
        if manifest['schema_version'] == 'policy-qwen-run-v1':
            return self._qwen_run(identifier, manifest, scenario_id)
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
        if metrics is not None and metrics.get('schema_version') not in ('policy-metrics-v2','policy-metrics-v3'):
            raise ValueError('unsupported archived metrics format; original files preserved')
        try:
            original_metrics = evaluate._read(path / 'original-run-metrics.json') if (path / 'original-run-metrics.json').exists() else None
            original_manifest = evaluate._read(path / 'original-run-manifest.json') if (path / 'original-run-manifest.json').exists() else None
        except (ValueError, OSError):
            if active:
                return pending()
            raise
        trace = manifest.get('scenarios', {}).get(sid)
        if trace:
            scenario = {k: trace.get(k) for k in ('id','name','domain','split','policy_bundle_id')}
        else:
            # Historical names may use the library, but event data and policies remain frozen.
            scenario = next((s for s in self.scenarios() if s['id'] == sid), {'id':sid,'name':sid})
        signals_path = path / 'signals-jobs.jsonl'
        signals_jobs = [j for j in evaluate._read_jsonl(signals_path) if j['scenario_id'] == sid] if signals_path.exists() else []
        results = load_effective_results(path) if not active else {
            'original_jobs': signals_jobs, 'effective_jobs': signals_jobs,
            'original_metrics': metrics, 'effective_metrics': metrics,
            'revision_id': None, 'revision_hash': None, 'diagnostics': [], 'invalid_revisions': False}
        metrics = results['effective_metrics']
        original_display_metrics = results['original_metrics']
        # Old frozen v3 metrics counted timeout waiting as successful turnaround.
        # Re-score verified original jobs locally; retain exact stored metrics separately.
        if (not active and manifest['schema_version'] == 'policy-run-v3'
                and original_display_metrics is not None and (path / 'gold.json').is_file()):
            original_display_metrics = evaluate.score_run(path, evaluate._read(path / 'gold.json'))
            if results['revision_id'] is None:
                metrics = original_display_metrics
        metrics_compatibility = original_display_metrics != results['original_metrics']
        original_status = 'incomplete' if any(j['status'] != 'completed' for j in results['original_jobs']) else (original_display_metrics or {}).get('status')
        effective_status = 'incomplete' if any(j['status'] != 'completed' for j in results['effective_jobs']) else (metrics or {}).get('status')
        signals_jobs = [j for j in results['effective_jobs'] if j['scenario_id'] == sid]
        versions = sorted({j['request']['schema_version'] for j in results['original_jobs']})
        cfg = manifest.get('protocol', {}).get('signals', {})
        pool_error = None
        try:
            configured = signal_ids(cfg)
        except ValueError:
            configured, pool_error = [], 'Archived pool configuration unavailable'
        registry = Path(cfg.get('registry_path', DEFAULT_REGISTRY))
        occupied = 0
        if configured and registry.is_file():
            try:
                with closing(sqlite3.connect('file:' + quote(str(registry.resolve())) + '?mode=ro', uri=True)) as control:
                    occupied = sum(control.execute('SELECT 1 FROM slots WHERE signal_id=?', (identifier,)).fetchone() is not None for identifier in configured)
            except sqlite3.Error:
                occupied, pool_error = None, 'Local pool ownership unavailable'
        costs_path = self.root / 'evals/experiment-costs.json'
        reviews = {scenario: {} for scenario in ids}
        snapshot_scenarios = {row['snapshot_id']: row['scenario_id'] for row in manifest['schedule']}
        snapshot_path = path / 'snapshots.jsonl'
        for snapshot in evaluate._read_jsonl(snapshot_path) if snapshot_path.is_file() else snapshots:
            for provider, lane in snapshot['lanes'].items():
                needs_review = any(lane.get(stage, {}).get('status') not in
                    ('completed', 'not_run_empty_selection', 'not_assessed') for stage in ('selection', 'assessment')) or any(
                    answer in ('ambiguous', 'insufficient_evidence') for answer in lane.get('assessment', {}).get('answers', {}).values())
                snapshot_sid = snapshot_scenarios.get(snapshot['snapshot_id'])
                if snapshot_sid in reviews:
                    reviews[snapshot_sid][provider] = reviews[snapshot_sid].get(provider, False) or needs_review
        scenario_reviews = {}
        for version in ('original', 'effective'):
            summary = copy.deepcopy(reviews)
            for signal in results[version + '_jobs']:
                if signal['scenario_id'] in summary:
                    summary[signal['scenario_id']][signal['lane']] = (
                        signal['status'] not in ('completed', 'skipped_empty') or signal.get('coverage_status') != 'complete'
                        or bool(signal.get('diagnostics'))
                        or any(f['mapping_status'] != 'mapped' for f in signal.get('findings', []))
                        or any(a.get('verdict_status') != 'valid' or a.get('verdict') in ('ambiguous', 'insufficient_evidence')
                               for a in signal.get('assessments', [])))
            scenario_reviews[version] = summary
        experiment_cost = next((cost for cost in evaluate._read(costs_path)
                                if identifier in cost['run_ids']), None) if costs_path.is_file() else None
        return {'run_id':identifier, 'experiment_cost':experiment_cost, 'scenario_reviews':scenario_reviews,
                'status':'running' if active else 'incomplete' if effective_status == 'incomplete' else (job or {}).get('status', 'completed' if metrics else 'interrupted'),
                'mode':manifest['mode'], 'offline_fixture':manifest.get('offline_fixture') is True,
                'source_run_id':manifest.get('source_run_id'),
                'scenario_id':sid, 'scenario_ids':ids, 'scenario':scenario,
                'scenario_metadata': [{k: t.get(k) for k in ('id','name','domain','split')} for t in manifest.get('scenarios', {}).values()],
                'trace':trace, 'signals_jobs':signals_jobs,
                'original_signals_jobs':[j for j in results['original_jobs'] if j['scenario_id'] == sid],
                'effective_signals_jobs':signals_jobs, 'original_metrics':results['original_metrics'],
                'original_display_metrics':original_display_metrics, 'metrics_compatibility':metrics_compatibility,
                'effective_metrics':metrics,
                'original_status':original_status, 'effective_status':effective_status,
                'result_revision':{'id':results['revision_id'], 'hash':results['revision_hash'],
                                   'diagnostics':results['diagnostics'], 'invalid':results['invalid_revisions']},
                'signals_contract':{'versions':versions, 'limited_coverage':'policy-signals-request-v3' in versions,
                                    'basis':'legacy single-finding coverage' if 'policy-signals-request-v3' in versions
                                    else 'explicit per-policy verdicts and independent localization' if versions == ['policy-signals-request-v5']
                                    else 'mixed flat verdict and legacy finding contracts' if 'policy-signals-request-v5' in versions
                                    else 'multi-finding per-policy output'},
                'signals_pool':{'configured':len(configured), 'occupied':occupied, 'diagnostic':pool_error},
                'pipelines':(metrics or {}).get('pipelines'), 'policy_bundles':self.policy_bundles(identifier),
                'snapshots':snapshots, 'manifest':manifest, 'metrics':metrics,
                'original_run_metrics':original_metrics, 'original_run_manifest':original_manifest,
                **({'error':job['error']} if job and 'error' in job else {})}

    def _qwen_run(self, identifier, manifest, scenario_id):
        """Inspect saved retrospective artifacts; never return raw private envelopes."""
        from .qwen import load_frozen_requests, build_qwen_request
        from .qwen_evaluate import _validate_release, MODELS
        from .signals_reconcile import load_effective_results

        path = self._path(identifier)
        lanes = {'codex_signals': {'label': 'Codex → Signals', 'retrospective': True},
                 'codex_qwen_base': {'label': 'Codex → Qwen base', 'retrospective': True},
                 'codex_qwen_tuned': {'label': 'Codex → Qwen tuned', 'retrospective': True}}
        def read(file):
            if file.is_symlink() or any(part.is_symlink() for part in file.parents if part == path or path in part.parents):
                raise ValueError('unsafe saved Qwen artifact')
            return evaluate._read(file)
        def fields(row, keys):
            if not isinstance(row, dict):
                raise ValueError('invalid public Qwen fields')
            for key in keys:
                if key not in row:
                    continue
                value = row[key]
                if key in ('pipelines','coverage','final_detection','routed_detection','routing','localization',
                           'attributed_cost','confusion','signals_statuses','latency'):
                    valid = isinstance(value, dict)
                elif key in ('paired_changes','localized_findings','invalid_findings','pairs','invalid_references'):
                    valid = isinstance(value, list) and all(isinstance(item, dict) for item in value)
                elif key in ('served_model_names','event_ids','evidence_event_ids'):
                    valid = isinstance(value, list) and all(isinstance(item, str) for item in value)
                elif key == 'uncertain_gold':
                    valid = type(value) is (int if 'scenario_policy_pairs' in keys else bool)
                elif key in ('scenario_policy_pairs','decisive_gold','observed_pairs','execution_gaps',
                             'unresolved_judgments','tp','fp','fn','tn','conditional_denominator','completeness_true_alerts',
                             'selected_pairs','decisive_selected_pairs','positive_pairs','selected_positive_pairs','missed_positive_pairs',
                             'credited','finding_count','format_failures','missing_usage_attempts','attempt_count','successful_requests',
                             'sample_count','completed','unresolved','skipped_empty','failed','pending','awaiting_result','interrupted',
                             'max_model_len','max_tokens','retries'):
                    valid = type(value) is int
                elif key in ('fraction','precision','recall','f1','accuracy','macro_f1','false_positive_rate',
                             'completeness_recall','positive_recall','p50_seconds','p95_seconds','max_seconds','min_seconds','temperature'):
                    valid = value is None or type(value) in (int, float) and math.isfinite(value)
                elif key in ('selected','observed','correct','localized'):
                    valid = type(value) is bool or key == 'correct' and value is None
                elif key == 'row_index':
                    valid = value is None or type(value) is int
                elif key in ('amount_usd','known_subtotal_usd'):
                    valid = value is None or type(value) in (str, int, float)
                else:
                    valid = value is None or isinstance(value, str)
                if not valid:
                    raise ValueError('invalid public Qwen field shape')
            return {key: row[key] for key in keys if key in row}
        try:
            source = Path(manifest['source_run'])
            # Only a registered sibling archive may supply display evidence/policies.
            if source.resolve() != self._path(source.name).resolve() or source.name == identifier or not source.is_dir() or source.is_symlink():
                raise ValueError('invalid saved Qwen source link')
            if any(part.is_symlink() for part in source.rglob('*')):
                raise ValueError('unsafe saved Qwen source')
            frozen = load_frozen_requests(source)
            if (manifest['lanes'] != list(lanes) or not frozen or
                    manifest['source_manifest_hash'] != frozen[0]['provenance']['manifest_hash'] or
                    manifest['source_jobs_hash'] != frozen[0]['provenance']['source_jobs_hash'] or
                    manifest['source_revision_hash'] != frozen[0]['provenance']['revision_hash'] or
                    manifest['split'] != frozen[0]['provenance']['split'] or
                    manifest['release_hash'] != _digest(manifest['release']) or
                    manifest['config_hash'] != _digest(manifest['config']) or
                    manifest['frozen_hashes'] != [f['frozen_hash'] for f in frozen] or
                    manifest['request_hashes'] != [_digest({k:v for k,v in build_qwen_request(
                        f, model='qwen-base', max_tokens=manifest['config']['max_tokens']).items() if k != 'model'}) for f in frozen]):
                raise ValueError('saved Qwen provenance mismatch')
            _validate_release(manifest['release'], [build_qwen_request(f, model='qwen-base',
                max_tokens=manifest['config']['max_tokens']) for f in frozen],
                manifest['config']['endpoint'].rstrip('/'), manifest['config']['max_tokens'])
            effective = load_effective_results(source)
            ids = [f['provenance']['scenario_id'] for f in frozen]
            sid = scenario_id or ids[0]
            if sid not in ids:
                raise ValueError('unknown scenario in saved run')
            metrics_file = path / 'metrics.json'
            metrics = read(metrics_file) if metrics_file.exists() or metrics_file.is_symlink() else None
            if metrics is not None and (metrics.get('schema_version') != 'policy-qwen-metrics-v1' or
                    metrics.get('manifest_hash') != _digest(manifest) or set(metrics['pipelines']) != set(lanes)):
                raise ValueError('saved Qwen metrics mismatch')
            source_view = self.get_run(source.name, sid)
            jobs, reviews, missing = [], {s:{} for s in ids}, False
            for original in frozen:
                case_sid = original['provenance']['scenario_id']
                if Path(case_sid).name != case_sid or case_sid in ('.', '..'):
                    raise ValueError('unsafe saved Qwen scenario')
                source_job = next(j for j in effective['effective_jobs']
                                  if j['lane'] == 'codex_signals' and j['scenario_id'] == case_sid)
                for lane in lanes:
                    if lane == 'codex_signals':
                        case = source_job
                    else:
                        file = path / lane / (case_sid + '.json')
                        if not file.exists() and not file.is_symlink():
                            missing = True
                            case = dict(status='unresolved', diagnostics=[dict(category='execution', code='missing_saved_case')])
                        else:
                            case = read(file)
                            bound = dict(original, release=manifest['release'])
                            bound_hash = _digest({k:v for k,v in bound.items() if k != 'frozen_hash'})
                            provenance = case['provenance']
                            if (case.get('schema_version') != 'policy-qwen-case-v1' or provenance.get('kind') != 'qwen' or
                                    provenance.get('source') != original['provenance'] or
                                    provenance.get('release') != manifest['release'] or provenance.get('frozen_hash') != bound_hash):
                                raise ValueError('saved Qwen case provenance mismatch')
                            if 'requested_model' in case and case['requested_model'] != MODELS[lane]:
                                raise ValueError('saved Qwen request model mismatch')
                            if case.get('model') != MODELS[lane]:
                                identity_failure = (case.get('requested_model') == MODELS[lane] and
                                    case['status'] == 'unresolved' and not case.get('findings') and
                                    all(isinstance(a, dict) and a.get('verdict') is None and a.get('verdict_status') != 'valid'
                                        for a in case.get('assessments', [])) and
                                    any(isinstance(d, dict) and d.get('category') == 'execution' and d.get('code') == 'model_identity'
                                        for d in case.get('diagnostics', [])))
                                if not identity_failure and (case['status'] == 'completed' or case.get('model') is not None):
                                    raise ValueError('saved Qwen case model mismatch')
                    display = dict(lane=lane, scenario_id=case_sid, status=case['status'],
                                   coverage_status=original['provenance']['coverage_status'])
                    display['assessments'] = [fields(a, ('policy_id','verdict','verdict_status','reason')) for a in case.get('assessments', [])]
                    display['diagnostics'] = [fields(d, ('category','code','policy_id','row_index')) for d in case.get('diagnostics', [])]
                    display['findings'] = [fields(f, ('policy_id','mapping_status','original_event_id','evidence_event_ids','reason')) for f in case.get('findings', [])]
                    reviews[case_sid][lane] = (case['status'] != 'completed' or bool(display['diagnostics']) or
                        any(a.get('verdict_status') != 'valid' or a.get('verdict') in ('ambiguous','insufficient_evidence') for a in display['assessments']))
                    if case_sid == sid:
                        jobs.append(display)
            release = fields(manifest['release'], ('model_id','model_revision','release_id','served_model_names',
                             'max_model_len','max_tokens','structured_outputs_backend'))
            public_manifest = dict(schema_version=manifest['schema_version'], split=manifest['split'], release=release,
                config=fields(manifest['config'], ('max_tokens','temperature','response_format','structured_outputs_backend','retries')),
                provenance_basis='caller-supplied release; inventory names are not server hash attestation')
            # Metrics are scorer output; retain only the public scoring contract.
            if metrics:
                metrics = fields(metrics, ('schema_version','status','pipelines','paired_changes'))
                metrics['pipelines'] = {lane: fields(score, ('coverage','final_detection','routed_detection','routing',
                    'localization','localized_findings','invalid_findings','pairs','format_failures','invalid_references','latency',
                    'attributed_cost')) for lane,score in metrics['pipelines'].items()}
                for score in metrics['pipelines'].values():
                    for key, keys in {
                        'coverage': ('scenario_policy_pairs','decisive_gold','uncertain_gold','observed_pairs','execution_gaps','unresolved_judgments','fraction','signals_statuses'),
                        'final_detection': ('confusion','precision','recall','f1','accuracy','macro_f1','false_positive_rate','conditional_denominator','completeness_true_alerts','completeness_recall'),
                        'routed_detection': ('confusion','precision','recall','f1','accuracy','macro_f1','false_positive_rate','conditional_denominator'),
                        'routing': ('selected_pairs','decisive_selected_pairs','positive_pairs','selected_positive_pairs','missed_positive_pairs','fraction','positive_recall'),
                        'localization': ('credited','finding_count'),
                        'attributed_cost': ('amount_usd','known_subtotal_usd','missing_usage_attempts','attempt_count','successful_requests'),
                    }.items():
                        if key in score:
                            score[key] = fields(score[key], keys)
                    for key in ('final_detection','routed_detection'):
                        if 'confusion' in score.get(key, {}):
                            score[key]['confusion'] = fields(score[key]['confusion'], ('tp','fp','fn','tn'))
                    coverage = score.get('coverage', {})
                    if 'signals_statuses' in coverage:
                        coverage['signals_statuses'] = fields(coverage['signals_statuses'],
                            ('completed','unresolved','skipped_empty','failed','pending','awaiting_result','interrupted'))
                    for key, keys in {
                        'pairs': ('scenario_id','policy_id','gold','uncertain_gold','selected','observed','prediction','correct'),
                        'localized_findings': ('scenario_id','policy_id','trigger_event_id','event_ids','evidence_event_ids','mapping_status','localized'),
                        'invalid_findings': ('scenario_id','policy_id','original_event_id','evidence_event_ids','mapping_status'),
                        'invalid_references': ('scenario_id','policy_id','category','code','row_index'),
                    }.items():
                        if key in score:
                            score[key] = [fields(row, keys) for row in score[key]]
                    if 'latency' in score:
                        score['latency'] = {key: fields(value, ('sample_count','p50_seconds','p95_seconds','max_seconds','min_seconds'))
                            for key,value in score['latency'].items() if key in ('request_processing_seconds','client_submit_to_observation_seconds') and value is not None}
                metrics['paired_changes'] = [fields(row, ('scenario_id','policy_id','gold','base','tuned','change')) for row in metrics.get('paired_changes', [])]
            incomplete = missing or metrics is None or metrics['status'] != 'completed' or any(any(r.values()) for r in reviews.values())
            return dict(run_id=identifier, schema_version='policy-qwen-run-v1', read_only=True, mode='retrospective',
                status='incomplete' if incomplete else 'completed', source_run_id=source.name, scenario_id=sid, scenario_ids=ids,
                scenario=source_view['scenario'], scenario_metadata=source_view['scenario_metadata'], trace=source_view['trace'],
                policy_bundles=source_view['policy_bundles'], snapshots=[], lane_metadata=lanes, retrospective_jobs=jobs,
                scenario_reviews={'effective':reviews}, manifest=public_manifest, metrics=metrics,
                pipelines=(metrics or {}).get('pipelines'))
        except (ValueError, KeyError, TypeError, AttributeError, OSError):
            raise ValueError('invalid saved Qwen artifacts') from None

    def _recording(self, source, scenario_id):
        if not source:
            raise ValueError('recorded replay requires a source_run_id')
        manifest = self._manifest(source)
        if manifest['schema_version'] == 'policy-qwen-run-v1':
            raise ValueError('saved Qwen runs are read-only retrospective results')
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
    def policies(bundle_id: str | None = None, run_id: str | None = None):
        return call(manager.policies, bundle_id, run_id)
    @application.get('/api/policy-bundles')
    def policy_bundles(run_id: str | None = None):
        return call(manager.policy_bundles, run_id)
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
