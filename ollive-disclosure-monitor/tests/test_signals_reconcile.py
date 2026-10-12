"""Late collection uses only temporary frozen runs and read-only fake transport."""
import copy
import hashlib
import json
import unittest
import io
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from monitor import evaluate
import test_policy_v3_scoring
from test_signals import FakeHTTP
import test_signals


class ReconcileTests(unittest.TestCase):
    pause_recovery_run = test_policy_v3_scoring.ScoringV3Tests.pause_recovery_run
    freeze_signals = test_policy_v3_scoring.ScoringV3Tests.freeze_signals
    def fixture(self, findings=False):
        out, manifest, jobs, gold = self.pause_recovery_run(findings)
        job = jobs[0]
        http = FakeHTTP()
        http.signal = dict(job['configuration_intent'], id=job['signal_id'], version=job['signal_version'] + 1)
        http.signal['disabled'] = True
        http.runs = copy.deepcopy(job['server_runs'])
        http.events = copy.deepcopy(job['raw_events'])
        return out, manifest, jobs, gold, http

    def test_late_completed_analysis_scores_without_cleanup_and_preserves_originals(self):
        out, _, jobs, _, http = self.fixture()
        before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in out.iterdir() if p.is_file()}
        collector = getattr(evaluate, 'collect_signals', None)
        self.assertTrue(callable(collector), 'read-only late collector missing')
        with patch.object(evaluate.models, 'classify', side_effect=AssertionError('model called')):
            result = collector(out, client=http, clock=lambda: 100)
        lane = result['effective_metrics']['pipelines']['jev_signals']
        self.assertGreater(lane['coverage']['observed_pairs'], 0)
        self.assertEqual(result['effective_jobs'][0]['cleanup_state'], 'observed_paused')
        self.assertEqual(result['effective_jobs'][0]['slot_owned'], jobs[0]['slot_owned'])
        self.assertEqual(before, {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                                 for p in out.iterdir() if p.is_file()})
        self.assertTrue(all(method == 'GET' or method == 'POST' and
                            path == '/v1/sql/query' and body['query'].startswith('SELECT ')
                            for method, path, body in http.calls))
        again = collector(out, client=http, clock=lambda: 200)
        self.assertEqual(result['revision_id'], again['revision_id'])

    def test_revision_tampering_and_override_identity_rejected(self):
        out, _, jobs, gold, http = self.fixture(True)
        collector = getattr(evaluate, 'collect_signals', None)
        self.assertTrue(callable(collector), 'read-only late collector missing')
        result = collector(out, client=http, clock=lambda: 100)
        for key in ('trace_id', 'signal_version', 'request'):
            changed = copy.deepcopy(result['effective_jobs'])
            changed[0][key] = 'changed'
            with self.subTest(key=key), self.assertRaises(ValueError):
                evaluate.score_run(out, gold, signals_jobs_override=changed)
        path = next((out / 'reconciliations').glob('*.json'))
        revision = evaluate._read(path)
        revision['metrics']['status'] = 'tampered'
        evaluate._write(path, revision)
        from monitor.signals_reconcile import load_effective_results
        loaded = load_effective_results(out)
        self.assertIsNone(loaded['revision_id'])
        self.assertTrue(loaded['diagnostics'])

    def test_pending_failed_invalid_and_unrelated_pause(self):
        for remote_status in ('PROCESSING', 'FAILED', 'COMPLETED'):
            out, manifest, jobs, _, http = self.fixture()
            jobs[0].update(status='awaiting_result', server_runs=[], raw_events=[], findings=[], remote_outcome=None)
            self.freeze_signals(out, manifest, jobs)
            http.runs[0]['status'] = remote_status
            if remote_status == 'COMPLETED':
                http.events = [dict(http.runs[0], id='bad', payload={'findings_json': '[{}]'})]
                http.signal['prompt'] = 'unrelated'
            collector = getattr(evaluate, 'collect_signals', None)
            self.assertTrue(callable(collector), 'read-only late collector missing')
            result = collector(out, client=http, clock=lambda: 100)
            lane = result['effective_metrics']['pipelines']['jev_signals']
            self.assertEqual(lane['coverage']['observed_pairs'], 0)
            self.assertEqual(lane['final_detection']['confusion']['tn'], 0)
            if remote_status == 'COMPLETED':
                self.assertEqual(result['effective_jobs'][0]['cleanup_state'], 'conflict')

    def test_wait_rejects_nonfinite_negative_and_over_cap_before_transport(self):
        collector = getattr(evaluate, 'collect_signals', None)
        self.assertTrue(callable(collector), 'read-only late collector missing')
        for value in (-1, float('inf'), float('nan'), 901):
            with self.subTest(value=value), self.assertRaises(ValueError):
                collector(None, wait_seconds=value, client=object())

    def test_timeout_then_multifinding_and_invalid_sibling(self):
        out, manifest, jobs, gold, http = self.fixture()
        job = jobs[0]
        job.update(status='awaiting_result', execution_status='awaiting_result', remote_outcome=None,
                   signal_version=4, server_runs=[], raw_events=[], findings=[])
        self.freeze_signals(out, manifest, jobs)
        http.runs[0].update(signal_version=4, status='PROCESSING')
        first = evaluate.collect_signals(out, client=http, clock=lambda: 100)
        self.assertEqual(first['effective_jobs'][0]['status'], 'awaiting_result')
        http.runs[0]['status'] = 'COMPLETED'
        http.signal.update(version=5, disabled=True)
        spans = {original: span for span, original in job['source_map'].items()}
        expected = gold['scenarios'][job['scenario_id']]['final_assessments']
        entries = [dict(policy_id=pid, event_id=spans[g['offending_event_ids'][0]],
                        evidence_event_ids=[spans[e] for e in g['evidence_event_ids']], reason='supported')
                   for pid, g in expected.items() if g['offending_event_ids']]
        entries.append(dict(entries[0], policy_id=next(pid for pid in job['request']['policy_ids'] if pid != entries[0]['policy_id'])))
        http.events = [dict(http.runs[0], id='all', payload={'findings_json': json.dumps(entries + [{}])})]
        second = evaluate.collect_signals(out, client=http, clock=lambda: 200)
        self.assertNotEqual(first['revision_id'], second['revision_id'])
        self.assertEqual(len(second['effective_jobs'][0]['findings']), len(entries) + 1)
        lane = second['effective_metrics']['pipelines']['jev_signals']
        self.assertGreaterEqual(lane['localization']['credited'], 1)
        self.assertGreaterEqual(lane['localization']['finding_count'], 2)
        self.assertEqual(lane['final_detection']['confusion']['tn'], 0)
        self.assertEqual(second['effective_jobs'][0]['cleanup_state'], 'observed_paused')

    def test_scheduler_fills_slots_and_yields_without_remote_failure(self):
        import tempfile
        from pathlib import Path
        from monitor import engine
        from test_signals_pool import PoolHTTP
        http = PoolHTTP(2)
        db = engine.open_store(':memory:')
        jobs, cfg = test_signals.SignalsTests.jobs(self, db, http)
        cfg.pop('signal_id')
        cfg.update(signal_ids=list(http.signals), wait_budget_seconds=1, maximum_runs=2)
        scheduler = getattr(evaluate, '_schedule_signals', None)
        self.assertTrue(callable(scheduler), 'split lifecycle scheduler missing')
        now = [1]
        scheduler(db, 'r', cfg, http, clock=lambda: now[0], sleep=lambda seconds: now.__setitem__(0, now[0] + seconds))
        self.assertEqual(sum(path == '/v1/spans' for _, path, _ in http.calls), 2)
        self.assertEqual([j['status'] for j in engine.get_signals_jobs(db, 'r')], ['awaiting_result'] * 2)
        self.assertTrue(all(j.get('remote_outcome') is None for j in engine.get_signals_jobs(db, 'r')))

    def test_rehashed_finding_metric_identity_and_branch_tampering_rejected(self):
        from monitor import signals_reconcile as reconcile
        for mutation in ('finding', 'metric', 'identity', 'predecessor'):
            out, _, _, _, http = self.fixture(True)
            evaluate.collect_signals(out, client=http, clock=lambda: 100)
            path = next((out / 'reconciliations').glob('*.json'))
            revision = evaluate._read(path)
            if mutation == 'finding':
                revision['effective_jobs'][0]['findings'][0]['policy_id'] = 'other'
            elif mutation == 'metric':
                revision['metrics']['pipelines']['jev_signals']['final_detection']['confusion']['tn'] = 99
            elif mutation == 'identity':
                revision['observations'][0]['server_runs'][0]['signal_version'] += 1
            else:
                revision['observations'][0]['observed_at'] += 1
                revision['effective_jobs'][0]['client_observed_at'] += 1
            revision.pop('revision_hash')
            revision['revision_hash'] = reconcile._hash(revision)
            if mutation != 'predecessor':
                path.unlink()
            evaluate._write(path.parent / (revision['revision_hash'] + '.json'), revision)
            loaded = reconcile.load_effective_results(out)
            self.assertIsNone(loaded['revision_id'], mutation)
            self.assertTrue(loaded['diagnostics'], mutation)

    def test_interrupted_publication_leaves_original_and_ignores_temporary_file(self):
        from monitor import signals_reconcile as reconcile
        out, _, _, _, http = self.fixture()
        with patch.object(reconcile.os, 'link', side_effect=OSError('interrupted')):
            with self.assertRaises(OSError):
                evaluate.collect_signals(out, client=http, clock=lambda: 100)
        directory = out / 'reconciliations'
        self.assertEqual(list(directory.glob('*.json')), [])
        (directory / '.revision-crashed.tmp').write_text('{incomplete')
        self.assertIn('interrupted', reconcile.load_effective_results(out)['diagnostics'][0])
        self.assertIsNotNone(evaluate.collect_signals(out, client=http, clock=lambda: 100)['revision_id'])

    def test_cli_help_and_bad_wait_never_read_credentials_or_call_transport(self):
        with redirect_stdout(io.StringIO()) as stdout:
            with self.assertRaises(SystemExit) as exit:
                evaluate.main(['collect-signals', '--help'])
        self.assertEqual(exit.exception.code, 0)
        self.assertIn('no new analysis or cleanup', stdout.getvalue())
        with patch('monitor.signals.SignalsClient', side_effect=AssertionError('transport constructed')):
            for number in ('-1', 'nan', 'inf', '901'):
                with redirect_stderr(io.StringIO()):
                    self.assertEqual(evaluate.main(['collect-signals', '--run', '/nonexistent', '--wait-seconds', number]), 2)

    def test_contradictory_terminal_result_cannot_replace_an_accepted_revision(self):
        out, _, _, _, http = self.fixture()
        first = evaluate.collect_signals(out, client=http, clock=lambda: 100)
        http.runs[0]['status'] = 'FAILED'
        with self.assertRaisesRegex(ValueError, 'terminal'):
            evaluate.collect_signals(out, client=http, clock=lambda: 200)
        from monitor.signals_reconcile import load_effective_results
        self.assertEqual(load_effective_results(out)['revision_id'], first['revision_id'])

    def test_original_observed_run_identity_and_terminal_state_are_frozen(self):
        for mutation in ('run_id', 'status'):
            out, _, _, _, http = self.fixture()
            http.runs[0][mutation] = 'other-run' if mutation == 'run_id' else 'PROCESSING'
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                evaluate.collect_signals(out, client=http, clock=lambda: 100)

    def test_revision_observed_processing_identity_is_frozen(self):
        out, manifest, jobs, _, http = self.fixture()
        jobs[0].update(status='awaiting_result', server_runs=[], raw_events=[], findings=[], remote_outcome=None)
        self.freeze_signals(out, manifest, jobs)
        http.runs[0]['status'] = 'PROCESSING'
        evaluate.collect_signals(out, client=http, clock=lambda: 100)
        http.runs[0]['run_id'] = 'other-run'
        with self.assertRaisesRegex(ValueError, 'identity'):
            evaluate.collect_signals(out, client=http, clock=lambda: 200)

    def test_stale_writer_cannot_drop_predecessor_observations(self):
        from monitor.signals_reconcile import write_revision
        out, manifest, jobs, gold, http = self.fixture()
        evaluate.collect_signals(out, client=http, clock=lambda: 100)
        stale_metrics = evaluate.score_run(out, gold, signals_jobs_override=jobs)
        with self.assertRaisesRegex(ValueError, 'observation'):
            write_revision(out, manifest, jobs, [], stale_metrics)

    def test_unchanged_processing_response_retains_later_waiting_observation(self):
        out, manifest, jobs, _, http = self.fixture()
        jobs[0].update(status='awaiting_result', server_runs=[], raw_events=[], findings=[], remote_outcome=None)
        self.freeze_signals(out, manifest, jobs)
        http.runs[0]['status'] = 'PROCESSING'
        first = evaluate.collect_signals(out, client=http, clock=lambda: 100)
        second = evaluate.collect_signals(out, client=http, clock=lambda: 200)
        self.assertNotEqual(first['revision_id'], second['revision_id'])
        self.assertEqual(second['effective_jobs'][0]['client_observed_at'], 200)
        first_wait = first['effective_metrics']['pipelines']['jev_signals']['latency']['elapsed_waiting_seconds']
        second_wait = second['effective_metrics']['pipelines']['jev_signals']['latency']['elapsed_waiting_seconds']
        self.assertEqual(second_wait['samples_seconds'][0] - first_wait['samples_seconds'][0], 100)
        self.assertEqual(second['effective_metrics']['pipelines']['jev_signals']['latency']['client_submit_to_observation_seconds']['sample_count'], 0)

    def test_nonobject_revision_json_falls_back_with_diagnostics(self):
        from monitor.signals_reconcile import load_effective_results
        for value in ([], None, 'invalid', 1):
            out, _, jobs, _, _ = self.fixture()
            directory = out / 'reconciliations'
            directory.mkdir()
            evaluate._write(directory / 'invalid.json', value)
            result = load_effective_results(out)
            self.assertIsNone(result['revision_id'])
            self.assertTrue(result['invalid_revisions'])
            self.assertTrue(result['diagnostics'])
            self.assertEqual(result['effective_jobs'], jobs)

    def test_stale_writer_cannot_regress_per_job_observation_time(self):
        from monitor.signals_reconcile import apply_observations, write_revision, load_effective_results
        for state in ('PROCESSING', 'COMPLETED', 'cleanup_changed'):
            out, manifest, jobs, gold, http = self.fixture()
            if state == 'PROCESSING':
                jobs[0].update(status='awaiting_result', server_runs=[], raw_events=[], findings=[], remote_outcome=None)
                self.freeze_signals(out, manifest, jobs)
                http.runs[0]['status'] = 'PROCESSING'
            accepted = evaluate.collect_signals(out, client=http, clock=lambda: 200)
            accepted_wait = accepted['effective_metrics']['pipelines']['jev_signals']['latency']['elapsed_waiting_seconds']
            self.assertEqual(accepted_wait['samples_seconds'], [198])
            # Simulate an earlier collector publishing after a later collector.
            stale = copy.deepcopy(accepted['effective_jobs'][0]['_collection_observation'])
            stale['observed_at'] = 100
            if state == 'cleanup_changed':
                stale['signal'].update(disabled=False, version=jobs[0]['signal_version'])
            effective = apply_observations(jobs, [stale])
            metrics = evaluate.score_run(out, gold, signals_jobs_override=effective)
            self.assertEqual(metrics['pipelines']['jev_signals']['latency']['elapsed_waiting_seconds']['samples_seconds'], [98])
            with self.subTest(state=state), self.assertRaisesRegex(ValueError, 'timestamp'):
                write_revision(out, manifest, effective, [stale], metrics)
            latest = load_effective_results(out)
            self.assertEqual(latest['revision_id'], accepted['revision_id'])
            self.assertEqual(latest['effective_jobs'][0]['client_observed_at'], 200)

    def test_scheduler_transport_failure_yields_at_budget(self):
        from monitor import engine
        http = FakeHTTP()
        db = engine.open_store(':memory:')
        _, cfg = test_signals.SignalsTests.jobs(self, db, http)
        cfg.update(wait_budget_seconds=1)
        now = [1]
        count = [0]
        def failing(method, path, body=None):
            count[0] += 1
            now[0] += .1
            raise TimeoutError('offline')
        http.request = failing
        evaluate._schedule_signals(db, 'r', cfg, http, clock=lambda: now[0],
                                   sleep=lambda seconds: now.__setitem__(0, now[0] + seconds))
        self.assertLessEqual(count[0], 4)
