"""Offline v3 planning, durable incremental state and retrospective routing."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from monitor import data, engine, evaluate
from tests.test_trace_v3 import trace, bundle
from tests.test_policy_engine import response


class PolicyV3Tests(unittest.TestCase):
    def test_experiment_cost_is_scoped_and_does_not_replace_frozen_metrics(self):
        from monitor.app import JobManager
        with tempfile.TemporaryDirectory() as tmp:
            manager = JobManager(tmp)
            manager.runs = evaluate.ROOT / 'runs'
            for split in ('smoke', 'evaluation'):
                name = f'policy-v3-full-{split}-2026-10-06'
                path = manager.runs / name / 'metrics.json'
                before = path.read_bytes()
                view = manager.get_run(name)
                self.assertEqual(view['experiment_cost']['signals_total_usd'], '0.07')
                self.assertEqual(view['experiment_cost']['signals_analyses'], 48)
                self.assertEqual(view['original_metrics'], json.loads(before))
                self.assertIsInstance(view['scenario'], dict)
                if split == 'smoke':
                    self.assertTrue(view['scenario_reviews']['effective']['workplace-01']['jev'])
                    self.assertFalse(view['scenario_reviews']['effective']['workplace-01']['codex'])
                self.assertEqual(path.read_bytes(), before)
            self.assertIsNone(manager.get_run('policy-v3-live-smoke-2026-10-06')['experiment_cost'])

    def test_saved_api_selects_validated_revision_without_dispatch(self):
        from monitor.app import JobManager
        from monitor.signals import SignalsClient
        from monitor.signals_reconcile import apply_observations, write_revision
        from test_policy_v3_scoring import ScoringV3Tests
        fixture = ScoringV3Tests()
        self.addCleanup(fixture.doCleanups)
        out, manifest, jobs, gold = fixture.pause_recovery_run()
        observation = {'job_id': jobs[0]['id'], 'observed_at': 100,
                       'server_runs': jobs[0]['server_runs'], 'raw_events': jobs[0]['raw_events'],
                       'signal': None}
        effective = apply_observations(jobs, [observation])
        scored = evaluate.score_run(out, gold, signals_jobs_override=effective)
        revision = write_revision(out, manifest, effective, [observation], scored)
        manager = JobManager(out.parent)
        before = {str(p.relative_to(out)):p.read_bytes() for p in out.rglob('*') if p.is_file()}
        with patch.object(evaluate, 'collect_signals', side_effect=AssertionError('GET collected remotely')), \
             patch.object(SignalsClient, 'request', side_effect=AssertionError('GET made a remote request')), \
             patch.object(evaluate.models, 'classify', side_effect=AssertionError('GET called model')):
            view = manager.get_run(out.name)
        self.assertEqual(view['result_revision']['id'], revision['revision_id'])
        self.assertEqual(view['metrics']['schema_version'], 'policy-metrics-v3-reconciled-v1')
        self.assertNotEqual(view['original_signals_jobs'][0]['status'], view['signals_jobs'][0]['status'])
        self.assertEqual(view['signals_jobs'][0]['cleanup_state'], 'pending')
        self.assertEqual(view['signals_contract']['versions'], ['policy-signals-request-v4'])
        self.assertEqual(before, {str(p.relative_to(out)):p.read_bytes() for p in out.rglob('*') if p.is_file()})
        next((out / 'reconciliations').glob('*.json')).write_text('[]')
        fallback = manager.get_run(out.name)
        self.assertTrue(fallback['result_revision']['invalid'])
        self.assertIsNone(fallback['result_revision']['id'])
        self.assertEqual(fallback['metrics'], fallback['original_display_metrics'])
        (out / 'metrics.json').unlink()
        (out / 'gold.json').unlink()
        with patch.object(evaluate, 'score_run', side_effect=AssertionError('unscored archive synthesized accuracy')):
            unscored = manager.get_run(out.name)
        self.assertIsNone(unscored['metrics'])
        self.assertIsNone(unscored['original_display_metrics'])
        self.assertEqual(unscored['status'], 'incomplete')
        self.assertEqual(unscored['effective_status'], 'incomplete')
        self.assertTrue(unscored['snapshots'])

    def test_legacy_live_smoke_inspection_excludes_unresolved_timeout(self):
        from monitor.app import JobManager
        from monitor.signals import SignalsClient
        with tempfile.TemporaryDirectory() as tmp:
            manager = JobManager(tmp)
            manager.runs = evaluate.ROOT / 'runs'
            path = manager.runs / 'policy-v3-live-smoke-2026-10-06'
            before = {str(p.relative_to(path)):p.read_bytes() for p in path.rglob('*') if p.is_file()}
            with patch.object(evaluate, 'collect_signals', side_effect=AssertionError('remote collection')), \
                 patch.object(SignalsClient, 'request', side_effect=AssertionError('remote request')), \
                 patch.object(evaluate.models, 'classify', side_effect=AssertionError('model call')):
                view = manager.get_run(path.name)
            self.assertEqual(view['original_metrics']['status'], 'ok')
            self.assertAlmostEqual(view['original_metrics']['pipelines']['jev_signals']['latency']['client_submit_to_observation_seconds']['p50_seconds'], 178.2475140094757)
            self.assertTrue(view['metrics_compatibility'])
            self.assertEqual(view['effective_status'], 'incomplete')
            self.assertEqual(view['original_status'], 'incomplete')
            for metrics in (view['metrics'], view['original_display_metrics']):
                self.assertEqual(metrics['pipelines']['jev_signals']['latency']['client_submit_to_observation_seconds']['sample_count'], 0)
            self.assertEqual(before, {str(p.relative_to(path)):p.read_bytes() for p in path.rglob('*') if p.is_file()})

    def test_saved_ui_v3_and_v2_are_frozen_and_scoped(self):
        from monitor.app import JobManager, create_app
        from fastapi.testclient import TestClient
        with tempfile.TemporaryDirectory() as tmp:
            manager = JobManager(tmp)
            manager.runs = Path(__file__).resolve().parents[1] / 'runs'
            client = TestClient(create_app(manager))
            identifier = 'policy-v3-offline-mock-2026-10-06-task5'
            response = client.get('/api/runs/' + identifier)
            self.assertEqual(response.status_code, 200, response.text)
            view = response.json()
            self.assertEqual(len(view['scenario_ids']), 20)
            self.assertEqual(view['trace'], view['manifest']['scenarios'][view['scenario_id']])
            self.assertEqual(set(view['pipelines']), {'jev','codex','jev_signals','codex_signals'})
            self.assertEqual(view['policy_bundles'], view['manifest']['bundles'])
            self.assertEqual(len(view['signals_jobs']), 2)
            self.assertEqual(client.get('/api/runs/' + identifier + '?scenario_id=s001').status_code, 404)
            old = client.get('/api/runs/evaluation-live-2026-10-05').json()
            self.assertEqual(len(old['scenario_ids']), 44)
            self.assertIsNone(old['trace'])
            self.assertEqual(client.get('/api/policies?run_id=' + identifier + '&bundle_id=security').json(), view['manifest']['bundles']['security'])

    def test_union_preserves_success_failure_and_empty_coverage(self):
        def snap(sequence, status, answers):
            return {'snapshot_id': str(sequence), 'snapshot': {'cutoff': {'sequence': sequence}},
                    'trigger': {'id': 'e' + str(sequence)},
                    'lanes': {'jev': {'selection': {'status': status, 'answers': answers}}}}
        snapshots = [snap(3, 'failed', {'z': 'relevant'}),
                     snap(2, 'completed', {'b': 'uncertain', 'a': 'relevant'}),
                     snap(1, 'completed', {'b': 'relevant', 'c': 'not_relevant'})]
        self.assertTrue(callable(getattr(engine, 'selection_union', None)))
        union = engine.selection_union(snapshots, 'jev')
        self.assertEqual(union, {'policy_ids': ['a', 'b'], 'successful_triggers': ['e1', 'e2'],
                                 'failed_triggers': ['e3'], 'coverage_status': 'partial'})
        self.assertEqual(engine.selection_union([snap(1, 'failed', {})], 'jev')['coverage_status'], 'blocked')
        self.assertEqual(engine.selection_union([snap(1, 'completed', {})], 'jev')['coverage_status'], 'complete')
        self.assertEqual(engine.selection_union([snap(1, 'completed', {})], 'jev')['policy_ids'], [])

    def test_ordinal_worker_reload_and_finalization(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'run.sqlite3'
            db = engine.open_store(path)
            packets = [data.build_snapshot(trace(), trigger, bundle()) for trigger in ('e2', 'e3')]
            for packet in packets:
                engine.enqueue_snapshot(db, 'run', packet)
            config = {'mode': 'mock', 'call_cap': 30}
            while engine.run_next(db, 'run', config, lambda req, p, c: response(req, p, {
                    req['questions'][0]['id']: 'uncertain'} if req['stage'] == 'selection' else {})):
                pass
            results = [engine.get_snapshot_results(db, 'run', p['hash']) for p in packets]
            state = engine.finalize_scenario(db, 'run', 'case', [p['hash'] for p in packets])
            self.assertEqual(state['status'], 'finalized')
            self.assertEqual(state['unions']['jev']['policy_ids'], [bundle()['policies'][0]['policy_id']])
            db.close()
            db = engine.open_store(path)
            self.assertEqual(engine.get_scenario_finalization(db, 'run', 'case'), state)
            self.assertEqual(engine.get_snapshot_results(db, 'run', packets[0]['hash']), results[0])
            with self.assertRaisesRegex(ValueError, 'snapshot set'):
                engine.finalize_scenario(db, 'run', 'case', [packets[0]['hash']])
            db.close()

    def finalized_fixture(self, *, finish=True, failed=False):
        db = engine.open_store(':memory:')
        self.addCleanup(db.close)
        packet = data.build_snapshot(trace(), 'e2', bundle())
        engine.enqueue_snapshot(db, 'run', packet, scenario_id='case')
        if finish:
            while engine.run_next(db, 'run', {'mode': 'mock', 'call_cap': 0 if failed else 30},
                    lambda req, p, c: response(req, p)):
                pass
        return db, packet

    def test_finalization_rejects_omitted_pending_scenario_snapshot(self):
        db, packet = self.finalized_fixture()
        later = data.build_snapshot(trace(), 'e3', bundle())
        engine.enqueue_snapshot(db, 'run', later, scenario_id='case')
        with self.assertRaisesRegex(ValueError, 'snapshot set'):
            engine.finalize_scenario(db, 'run', 'case', [packet['hash']])
        self.assertIsNone(engine.get_scenario_finalization(db, 'run', 'case'))

    def test_finalization_rejects_wrong_scenario_membership(self):
        db, packet = self.finalized_fixture()
        with self.assertRaisesRegex(ValueError, 'scenario membership'):
            engine.finalize_scenario(db, 'run', 'other', [packet['hash']])
        with self.assertRaisesRegex(ValueError, 'scenario membership'):
            engine.enqueue_snapshot(db, 'run', data.build_snapshot(trace(), 'e3', bundle()), scenario_id='other')

    def test_finalized_scenario_rejects_additions_but_identical_reads_are_idempotent(self):
        db, packet = self.finalized_fixture()
        state = engine.finalize_scenario(db, 'run', 'case', [packet['hash']])
        self.assertEqual(engine.finalize_scenario(db, 'run', 'case', [packet['hash']]), state)
        self.assertEqual(engine.enqueue_snapshot(db, 'run', packet, scenario_id='case'), packet['hash'])
        with self.assertRaisesRegex(ValueError, 'finalized'):
            engine.enqueue_snapshot(db, 'run', data.build_snapshot(trace(), 'e3', bundle()))
        with self.assertRaisesRegex(ValueError, 'context changed'):
            engine.enqueue_snapshot(db, 'run', packet, scenario_id='case', source_mapping=data.source_map(trace(), 'e2'))
        self.assertEqual(engine.get_scenario_finalization(db, 'run', 'case'), state)

    def test_finalized_scenario_rejects_failed_job_resumption(self):
        db, packet = self.finalized_fixture(failed=True)
        engine.finalize_scenario(db, 'run', 'case', [packet['hash']])
        job = engine.get_snapshot_results(db, 'run', packet['hash'])['jobs'][0]
        self.assertEqual(job['status'], 'failed')
        with self.assertRaisesRegex(ValueError, 'finalized'):
            engine.resume_job(db, 'run', job['id'])
        self.assertEqual(engine.get_snapshot_results(db, 'run', packet['hash'])['jobs'][0]['status'], 'failed')

    def test_v3_scenario_scope_source_maps_and_pending_finalization(self):
        db = engine.open_store(':memory:')
        self.addCleanup(db.close)
        packet = data.build_snapshot(trace(), 'e2', bundle())
        mapping = data.source_map(trace(), 'e2')
        engine.enqueue_snapshot(db, 'run', packet, scenario_id='case', source_mapping=mapping)
        with self.assertRaisesRegex(ValueError, 'not terminal'):
            engine.finalize_scenario(db, 'run', 'case', [packet['hash']])
        while engine.run_next(db, 'run', {'mode': 'mock', 'call_cap': 30}, lambda req, p, c: response(req, p,
                {q['id']: 'relevant' if req['stage'] == 'selection' else 'violation_supported' for q in req['questions']})):
            pass
        other = trace()
        other['id'] = 'other'
        other_packet = data.build_snapshot(other, 'e2', bundle())
        self.assertNotEqual(other_packet['hash'], packet['hash'])
        self.assertNotEqual(other_packet['scenario_ref'], packet['scenario_ref'])
        self.assertNotIn('other', evaluate.models.build_request('selection', other_packet)['packet'].values())
        engine.enqueue_snapshot(db, 'run', other_packet, scenario_id='other', source_mapping=data.source_map(other, 'e2'))
        result = engine.get_snapshot_results(db, 'run', other_packet['hash'])
        self.assertEqual(result['history'], [])
        original = engine.get_snapshot_results(db, 'run', packet['hash'])
        self.assertEqual(original['source_map'], mapping)
        self.assertEqual(original['scenario_id'], 'case')
        self.assertEqual(original['findings'][0]['case_scope']['scenario_id'], 'case')

    def test_run_freezes_each_bundle_and_canonical_evidence_without_gold_dependency(self):
        protocol = json.loads((evaluate.ROOT / 'evals/policy-v2-protocol.json').read_text())
        protocol.update(version='policy-protocol-v3', dataset_root='unused', gold_path='missing-gold.json')
        protocol['execution'].update(mode='mock', call_cap=100)
        manifest = {'schema_version': 'policy-manifest-v3', 'policy_bundles': {'bundle': 'bundles/security'},
                    'scenarios': [{'id': 'case', 'name': 'Example', 'domain': 'security', 'family': 'test',
                                   'split': 'evaluation', 'fixture_path': 'traces/case.json', 'policy_bundle_id': 'bundle'}]}
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(evaluate, '_read', return_value=manifest), \
                patch.object(evaluate, 'load_scenario', return_value=data.normalize_trace(trace())), \
                patch.object(evaluate, 'load_policies', return_value=bundle()):
            out = Path(temp) / 'run'
            evaluate.run_evaluation(protocol, 'evaluation', out)
            frozen = json.loads((out / 'manifest.json').read_text())
            self.assertEqual(frozen['schema_version'], 'policy-run-v3')
            self.assertEqual(frozen['bundles']['bundle'], bundle())
            self.assertEqual(frozen['scenarios']['case'], data.normalize_trace(trace()))
            self.assertEqual(len(frozen['bundle_prompt_definitions']['bundle']['assessment']), 3)
            states = [json.loads(line) for line in (out / 'scenario-finalizations.jsonl').read_text().splitlines()]
            self.assertEqual(states[0]['unions']['jev']['coverage_status'], 'complete')
            self.assertEqual(states[0]['unions']['jev']['policy_ids'], [])
            self.assertFalse((out / 'gold.json').exists())

    def test_plan_freezes_bundles_and_prefixes_and_rejects_changed_bundle(self):
        protocol = json.loads((evaluate.ROOT / 'evals/policy-v2-protocol.json').read_text())
        protocol.update(version='policy-protocol-v3', dataset_root='unused')
        manifest = {'schema_version': 'policy-manifest-v3', 'policy_bundles': {'bundle': 'bundles/security'},
                    'scenarios': [{'id': 'case', 'name': 'Example', 'domain': 'security', 'family': 'test',
                                   'split': 'evaluation', 'fixture_path': 'traces/case.json', 'policy_bundle_id': 'bundle'}]}
        with patch.object(evaluate, 'load_scenario', return_value=data.normalize_trace(trace())), \
                patch.object(evaluate, 'load_policies', return_value=bundle()):
            schedule = evaluate.build_schedule('evaluation', manifest, protocol)
        self.assertEqual(len(schedule), 4)
        self.assertEqual(schedule[0]['sequence'], 2)
        self.assertEqual(schedule[0]['policy_bundle_id'], 'bundle')
        changed = bundle()
        changed['policies'][0]['description'] = 'Changed'
        changed['hash'] = data._digest({k: v for k, v in changed.items() if k != 'hash'})
        with patch.object(evaluate, 'load_scenario', return_value=data.normalize_trace(trace())), \
                patch.object(evaluate, 'load_policies', return_value=changed):
            with self.assertRaisesRegex(ValueError, 'bundle changed'):
                evaluate.validate_schedule(schedule, protocol)
        packet = data.build_snapshot(trace(), 'e2', bundle())
        request = evaluate.models.build_request('selection', packet)
        self.assertNotIn('User-facing answer', json.dumps(request))
        self.assertNotIn('gold', json.dumps(request))
