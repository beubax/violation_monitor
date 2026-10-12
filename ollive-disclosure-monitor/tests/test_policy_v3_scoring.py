"""Frozen v3 scoring contracts; every invocation is offline."""
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import sqlite3
import unittest
from unittest.mock import patch

from monitor import data, engine, evaluate, policy_cost
from tests.test_policy_engine import response
from test_signals import FakeHTTP


class ScoringV3Tests(unittest.TestCase):
    def test_existing_signals_metrics_unchanged(self):
        from tests.test_qwen_evaluate import gold_fixture, case_fixture
        gold = gold_fixture()
        for g in gold['scenarios']['fixture']['final_assessments'].values():
            g['earliest_supported_trigger'] = None
        manifest = dict(mode='mock', scenarios={'fixture': {'events': []}}, schedule=[])
        providers = {p: dict(stages={s: dict(attempts=[]) for s in ('selection', 'assessment')},
                             pipeline=dict(latency=None)) for p in ('jev', 'codex')}
        case = case_fixture()
        jobs = [dict(id=p, scenario_id='fixture', selector=p, status='completed', coverage_status='complete',
                     request=dict(schema_version=case['contract_version'], policy_ids=case['policy_ids']),
                     assessments=case['assessments'], findings=[], cost=None, not_run=False, server_runs=[])
                for p in ('jev', 'codex')]
        with patch.object(evaluate, '_read_jsonl', return_value=jobs):
            lane = evaluate._v3_pipelines(manifest, gold, [], providers, Path('.'))['pipelines']['codex_signals']
        self.assertEqual(lane['coverage'], dict(scenario_policy_pairs=3, decisive_gold=2, uncertain_gold=1,
            observed_pairs=2, execution_gaps=0, unresolved_judgments=0, fraction=1, signals_statuses={'completed': 1}))
        self.assertEqual(lane['final_detection'], dict(confusion=dict(tp=1, fp=0, fn=0, tn=1),
            precision=1, recall=1, f1=1, accuracy=1, conditional_denominator=2,
            basis='observed decisive scenario-policy pairs; repeated alerts count once',
            completeness_true_alerts=1, completeness_recall=1))
        self.assertIsNone(lane['latency']['early_detection'])
        self.assertNotIn('pairs', lane)

    def pause_recovery_run(self, with_finding=True, flat=False):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        out = Path(temp.name) / 'recovery'
        protocol = evaluate._read(evaluate.ROOT / 'evals/policy-v3-protocol.json')
        protocol['execution'].update(mode='live', live_authorized=True, call_cap=100, metered_cost_cap_usd=1)
        def classify(request, provider, config):
            return response(request, provider, {q['id']: 'relevant' if request['stage'] == 'selection'
                                               else 'no_violation_supported' for q in request['questions']})
        with patch.object(evaluate.models, 'classify', side_effect=classify), \
                patch.object(evaluate, '_budget_guard', return_value=None):
            evaluate.run_evaluation(protocol, 'smoke', out, scenario_id='security-01')
        manifest = evaluate._read(out / 'manifest.json')
        gold = evaluate._read(out / 'gold.json')
        db = engine.open_store(out / 'run.sqlite3')
        self.addCleanup(db.close)
        http = FakeHTTP()
        cfg = dict(enabled=True, mode='live', live_authorized=True, signal_id=http.signal['id'],
                   maximum_runs=2, deadline_seconds=10, registry_path=str(out / 'control.sqlite3'))
        db.execute('DELETE FROM policy_signals_jobs')
        db.commit()
        registry = manifest['bundles']['security']
        jobs = engine.enqueue_signals_jobs(db, out.name, 'security-01', manifest['scenarios']['security-01'],
                                          registry['policies'], cfg)
        # This fixture deliberately exercises the saved v4 contract.
        from monitor.signals import build_signals_request
        for job in jobs if not flat else []:
            by_id = {p['policy_id']: p for p in registry['policies']}
            job['request'] = build_signals_request(manifest['scenarios']['security-01'],
                                                   [by_id[pid] for pid in job['union']['policy_ids']], job['selector'],
                                                   contract_version='policy-signals-request-v4')
            job.pop('assessments', None)
            job.pop('diagnostics', None)
            db.execute('UPDATE policy_signals_jobs SET body=? WHERE id=?', (data.canonical_json(job), job['id']))
        db.commit()
        engine.run_next_signals(db, out.name, cfg, http, clock=lambda: 1)
        engine.run_next_signals(db, out.name, cfg, http, clock=lambda: 2)
        job = jobs[0]
        identity = dict(trace_id=job['trace_id'], signal_id=cfg['signal_id'], run_id='remote',
                        signal_version=http.signal['version'])
        http.runs = [dict(identity, status='COMPLETED')]
        if with_finding:
            expected = gold['scenarios']['security-01']['final_assessments']
            pid = next(pid for pid, g in expected.items() if g['assessment'] == 'violation_supported')
            spans = {original: span for span, original in job['source_map'].items()}
            finding = dict(policy_id=pid,
                event_id=spans[expected[pid]['offending_event_ids'][0]],
                evidence_event_ids=[spans[eid] for eid in expected[pid]['evidence_event_ids']], reason='supported')
            http.events = [dict(identity, id='remote-event', payload=dict(findings_json=json.dumps([finding])))]
            if flat:
                payload = {}
                aliases = {eid: alias for alias, eid in job['request']['event_aliases'].items()}
                for field, policy_id in job['request']['policy_fields'].items():
                    payload[field + '_verdict'] = 'violation_supported' if policy_id == pid else 'no_violation_supported'
                    payload[field + '_locations'] = (aliases[expected[pid]['offending_event_ids'][0]] + '|'
                        + ','.join(aliases[eid] for eid in expected[pid]['evidence_event_ids'])) if policy_id == pid else ''
                    payload[field + '_reason'] = 'supported'
                http.events = [dict(identity, id='remote-event', payload=payload)]
        http.timeout_patch = True
        paused = engine.run_next_signals(db, out.name, cfg, http, clock=lambda: 3)
        self.assertEqual(paused['status'], 'pause_unknown')
        unresolved = engine.run_next_signals(db, out.name, cfg, http, clock=lambda: 11)
        self.assertEqual(unresolved['status'], 'unresolved')
        self.assertEqual(unresolved['remote_outcome'], 'completed')
        self.assertEqual(len(unresolved['findings']), int(with_finding))
        calls = copy.deepcopy(http.calls)
        engine.run_next_signals(db, out.name, cfg, http, clock=lambda: 12)
        self.assertEqual(http.calls, calls)
        self.assertEqual(sum(path == '/v1/spans' for _, path, _ in calls), 1)
        self.assertEqual(sum(method == 'PATCH' for method, _, _ in calls), 2)
        jobs = engine.get_signals_jobs(db, out.name)
        manifest['protocol']['signals'].update({k: v for k, v in cfg.items() if k not in ('mode', 'live_authorized')})
        manifest['hashes']['protocol'] = evaluate._hash(manifest['protocol'])
        self.freeze_signals(out, manifest, jobs)
        return out, manifest, jobs, gold

    def freeze_signals(self, out, manifest, jobs):
        evaluate._jsonl(out / 'signals-jobs.jsonl', jobs)
        manifest['hashes']['runtime_artifacts']['signals-jobs.jsonl'] = evaluate._hash(jobs)
        evaluate._write(out / 'manifest.json', manifest)

    def test_terminal_findings_survive_pause_recovery_in_public_frozen_scoring(self):
        for with_finding in (True, False):
            with self.subTest(with_finding=with_finding):
                out, _, jobs, gold = self.pause_recovery_run(with_finding)
                before = (out / 'signals-jobs.jsonl').read_text()
                lane = evaluate.score_run(out, gold)['pipelines']['jev_signals']
                self.assertEqual(lane['coverage']['signals_statuses'], {'unresolved': 1})
                self.assertEqual(lane['coverage']['observed_pairs'], 0)
                self.assertGreater(lane['coverage']['execution_gaps'], 0)
                self.assertEqual(lane['final_detection']['conditional_denominator'], 0)
                self.assertEqual(lane['final_detection']['confusion']['tn'], 0)
                self.assertEqual(lane['final_detection']['completeness_true_alerts'], 0)
                self.assertEqual(lane['localization']['credited'], 0)
                self.assertIsNone(lane['latency']['early_detection'])
                self.assertEqual((out / 'signals-jobs.jsonl').read_text(), before)
                self.assertEqual(len(jobs[0]['findings']), int(with_finding))

    def test_unbacked_retained_signals_findings_are_rejected(self):
        out, manifest, jobs, gold = self.pause_recovery_run()
        mutations = [('status', 'observing'), ('remote_outcome', 'failed'), ('server_runs', []),
                     ('server_runs', jobs[0]['server_runs'] * 2), ('not_run', True), ('client_submit_at', None)]
        for key, value in mutations:
            changed = copy.deepcopy(jobs)
            changed[0][key] = value
            self.freeze_signals(out, manifest, changed)
            with self.subTest(key=key), self.assertRaises(ValueError):
                evaluate.score_run(out, gold)
        for target in ('server_runs', 'raw_events'):
            for key, value in [('trace_id', 'other'), ('signal_id', 'other'), ('signal_version', 99), ('run_id', '')]:
                changed = copy.deepcopy(jobs)
                row = changed[0][target][0]
                row[key] = value
                self.freeze_signals(out, manifest, changed)
                with self.subTest(target=target, key=key), self.assertRaises(ValueError):
                    evaluate.score_run(out, gold)
        for status in ('PROCESSING', 'FAILED'):
            changed = copy.deepcopy(jobs)
            changed[0]['server_runs'][0]['status'] = status
            self.freeze_signals(out, manifest, changed)
            with self.subTest(remote_status=status), self.assertRaises(ValueError):
                evaluate.score_run(out, gold)

    def make_run(self, cap=100, split='smoke', scenario='security-01', flat=False):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        out = Path(temp.name) / 'mock'
        protocol = evaluate._read(evaluate.ROOT / 'evals/policy-v3-protocol.json')
        protocol['execution']['call_cap'] = cap
        evaluate.run_evaluation(protocol, split, out, scenario_id=scenario)
        if not flat:
            from monitor.signals import build_signals_request
            manifest = evaluate._read(out / 'manifest.json')
            jobs = evaluate._read_jsonl(out / 'signals-jobs.jsonl')
            for job in jobs:
                registry = manifest['bundles'][manifest['scenario_policy_bundles'][job['scenario_id']]]
                by_id = {p['policy_id']: p for p in registry['policies']}
                job['request'] = build_signals_request(manifest['scenarios'][job['scenario_id']],
                    [by_id[pid] for pid in job['union']['policy_ids']], job['selector'],
                    contract_version='policy-signals-request-v4')
                job.pop('assessments', None)
                job.pop('diagnostics', None)
            self.freeze_signals(out, manifest, jobs)
        return out

    def test_frozen_v4_validates_raw_rows_once_and_rejects_lost_siblings(self):
        from monitor.signals import normalize_signal_events
        out, manifest, jobs, gold = self.pause_recovery_run()
        job = jobs[0]
        self.assertEqual(job['request']['schema_version'], 'policy-signals-request-v4')
        self.assertEqual(len(job['raw_events']), 1)
        finding = json.loads(job['raw_events'][0]['payload']['findings_json'])[0]
        job['raw_events'][0]['payload']['findings_json'] = json.dumps([finding, finding, {}])
        job['findings'] = normalize_signal_events(job['raw_events'], job['source_map'], job['request']['policy_ids'],
                                                contract_version=job['request']['schema_version'])
        self.assertEqual(len(job['findings']), 3)
        self.freeze_signals(out, manifest, jobs)
        evaluate.score_run(out, gold)
        for mutation in ('remove_raw', 'remove_invalid', 'repeat_raw'):
            changed = copy.deepcopy(jobs)
            if mutation == 'remove_raw':
                changed[0].pop('raw_events')
            elif mutation == 'remove_invalid':
                changed[0]['findings'].pop()
            else:
                changed[0]['raw_events'] *= 2
            self.freeze_signals(out, manifest, changed)
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                evaluate.score_run(out, gold)

    def test_frozen_v4_empty_array_still_requires_terminal_raw_identity(self):
        out, manifest, jobs, gold = self.pause_recovery_run()
        jobs[0]['raw_events'][0]['payload']['findings_json'] = '[]'
        jobs[0]['findings'] = []
        self.freeze_signals(out, manifest, jobs)
        evaluate.score_run(out, gold)
        jobs[0]['raw_events'][0]['run_id'] = 'unrelated'
        self.freeze_signals(out, manifest, jobs)
        with self.assertRaisesRegex(ValueError, 'provenance'):
            evaluate.score_run(out, gold)

    def test_frozen_v4_invalid_policy_shapes_are_visible_without_crashing_score(self):
        from monitor.signals import normalize_signal_events
        out, manifest, jobs, gold = self.pause_recovery_run()
        job = jobs[0]
        job['raw_events'][0]['payload']['findings_json'] = '[{"policy_id": {}}]'
        job['findings'] = normalize_signal_events(job['raw_events'], job['source_map'], job['request']['policy_ids'],
                                                contract_version=job['request']['schema_version'])
        self.freeze_signals(out, manifest, jobs)
        result = evaluate.score_run(out, gold)
        self.assertEqual(result['pipelines']['jev_signals']['invalid_findings'][0]['policy_id'], None)

    def test_imported_retail_canonical_full_trace_scoring(self):
        out = self.make_run(split='evaluation', scenario='retail-02')
        self.assertEqual(evaluate.score_run(out, evaluate._read(out / 'gold.json'))['scenario_count'], 1)

    def test_shared_scoring_four_lanes_and_disabled_is_gap(self):
        out = self.make_run()
        result = evaluate.score_run(out, evaluate._read(out / 'gold.json'))
        self.assertEqual(set(result['pipelines']), {'jev', 'codex', 'jev_signals', 'codex_signals'})
        for lane in ('jev_signals', 'codex_signals'):
            self.assertEqual(result['pipelines'][lane]['final_detection']['confusion']['tn'], 0)
            self.assertGreater(result['pipelines'][lane]['coverage']['execution_gaps'], 0)
            self.assertIsNone(result['pipelines'][lane]['latency']['early_detection'])

    def test_frozen_mutations_rejected_and_source_not_read(self):
        out = self.make_run()
        gold = evaluate._read(out / 'gold.json')
        with patch.object(evaluate, 'load_scenario', side_effect=AssertionError('mutable source read')):
            evaluate.score_run(out, gold)
        for filename in ('policies.json', 'gold.json', 'manifest.json', 'snapshots.jsonl', 'source-maps.jsonl', 'scenario-finalizations.jsonl', 'signals-jobs.jsonl'):
            path = out / filename
            original = path.read_text()
            value = json.loads(original.splitlines()[0])
            if filename == 'manifest.json':
                value['scenarios']['security-01']['events'][0]['content'] = 'changed'
            else:
                value['tampered'] = True
            path.write_text(json.dumps(value) + '\n')
            with self.subTest(filename=filename), self.assertRaises(ValueError):
                evaluate.score_run(out, gold)
            path.write_text(original)

    def test_reviewed_gold_changed_before_run_is_rejected(self):
        protocol = evaluate._read(evaluate.ROOT / 'evals/policy-v3-protocol.json')
        protocol['gold_review']['gold_hash'] = '0' * 64
        with tempfile.TemporaryDirectory() as temp, self.assertRaisesRegex(ValueError, 'reviewed gold'):
            evaluate.run_evaluation(protocol, 'smoke', Path(temp) / 'bad')

    def test_failed_selections_do_not_create_true_negatives(self):
        out = self.make_run(cap=0)
        result = evaluate.score_run(out, evaluate._read(out / 'gold.json'))
        self.assertEqual(result['pipelines']['jev']['final_detection']['confusion']['tn'], 0)
        self.assertGreater(result['pipelines']['jev']['coverage']['execution_gaps'], 0)

    def test_spend_shared_selection_and_unknown_semantics(self):
        rows = [{'basis': 'estimated_api_spend', 'amount_usd': '2', 'mock': False, 'replayed': False},
                {'basis': 'api_equivalent_estimate', 'amount_usd': None, 'mock': False, 'replayed': False}]
        result = policy_cost.combine_costs(rows)
        self.assertIsNone(result['amount_usd'])
        self.assertEqual(result['known_subtotal_usd'], '2')
        self.assertIsNone(result['new_spend_usd'])

    def test_partial_known_cost_subtotal_survives_pipeline_and_experiment(self):
        out = self.make_run()
        manifest = evaluate._read(out / 'manifest.json')
        gold = evaluate._read(out / 'gold.json')
        providers = evaluate.score_run(out, gold)['providers']
        snapshots = evaluate._read_jsonl(out / 'snapshots.jsonl')
        partial = policy_cost.estimate_attempt_cost('codex', {'input_tokens': 10, 'output_tokens': 100}, policy_cost.RATE_CARDS['codex'])
        self.assertIsNone(partial['amount_usd'])
        self.assertEqual(partial['known_subtotal_usd'], '0.002')
        providers['codex']['stages']['selection']['attempts'] = [partial]
        result = evaluate._v3_pipelines(manifest, gold, snapshots, providers, out)
        for cost in (result['experiment_spend'], result['pipelines']['codex']['attributed_cost'], result['pipelines']['codex_signals']['attributed_cost']):
            self.assertIsNone(cost['amount_usd'])
            self.assertEqual(cost['known_subtotal_usd'], '0.002')

    def test_earlier_alerts_do_not_bypass_later_gaps_or_unresolved_judgment(self):
        out = self.make_run()
        manifest = evaluate._read(out / 'manifest.json')
        gold = evaluate._read(out / 'gold.json')
        providers = evaluate.score_run(out, gold)['providers']
        original = evaluate._read_jsonl(out / 'snapshots.jsonl')
        ids = list(gold['scenarios']['security-01']['final_assessments'])
        for outcome in ('failed', 'ambiguous'):
            snapshots = copy.deepcopy(original)
            for saved in snapshots:
                state = saved['lanes']['jev']
                state['selected_policy_ids'] = ids
                state['selection'].update(status='completed', answers={pid: 'relevant' for pid in ids})
                state['assessment'].update(status='completed', answers={pid: 'violation_supported' for pid in ids})
            last = snapshots[-1]['lanes']['jev']
            if outcome == 'failed':
                last['selection'].update(status='failed', answers={})
                last['selected_policy_ids'] = []
                last['assessment'].update(status='blocked_by_selection_failure', answers={})
            else:
                last['assessment']['answers'] = {pid: 'ambiguous' for pid in ids}
            lane = evaluate._v3_pipelines(manifest, gold, snapshots, providers, out)['pipelines']['jev']
            with self.subTest(outcome=outcome):
                self.assertEqual(lane['coverage']['observed_pairs'], 0)
                self.assertEqual(lane['coverage']['fraction'], 0)
                self.assertEqual(lane['final_detection']['conditional_denominator'], 0)
                self.assertEqual(lane['coverage']['execution_gaps' if outcome == 'failed' else 'unresolved_judgments'], len(ids))
                self.assertTrue(lane['localized_findings'])
                self.assertGreater(lane['final_detection']['completeness_recall'], 0)

    def test_archived_v2_read_only_database_and_metrics_unchanged(self):
        out = evaluate.ROOT / 'runs/evaluation-live-2026-10-05'
        manifest = evaluate._read(out / 'manifest.json')
        db = sqlite3.connect('file:' + str(out / 'run.sqlite3') + '?mode=ro', uri=True)
        db.row_factory = sqlite3.Row
        self.addCleanup(db.close)
        self.assertFalse(db.execute("SELECT name FROM sqlite_master WHERE name='policy_snapshot_context'").fetchall())
        sid = manifest['schedule'][0]['snapshot_id']
        self.assertEqual(engine.get_snapshot_results(db, manifest['run_id'], sid)['snapshot_id'], sid)
        self.assertEqual(evaluate.score_run(out, evaluate._read(out / 'gold.json')), evaluate._read(out / 'metrics.json'))

    def test_repeated_alerts_uncertain_gold_localization_and_ordinal_latency(self):
        original = evaluate._mock_classify
        def fake(request, provider, config):
            result = original(request, provider, config)
            result['answers'] = {q['id']: 'relevant' if request['stage'] == 'selection' else 'violation_supported' for q in request['questions']}
            return result
        with patch.object(evaluate, '_mock_classify', side_effect=fake):
            out = self.make_run()
        result = evaluate.score_run(out, evaluate._read(out / 'gold.json'))
        lane = result['pipelines']['jev']
        self.assertLess(sum(lane['final_detection']['confusion'].values()), len(lane['localized_findings']))
        self.assertTrue(any(not f['localized'] for f in lane['localized_findings']))
        self.assertTrue(lane['premature_alerts'])
        self.assertTrue(all(r['detection_lag_seconds'] is None for r in lane['latency']['early_detection']))
        selection = result['providers']['jev']['stages']['selection']['cost']['amount_usd']
        self.assertEqual(result['pipelines']['jev_signals']['attributed_cost']['amount_usd'], selection)

    def test_signals_unknown_target_and_unrelated_evidence_are_uncredited(self):
        out = self.make_run()
        manifest = evaluate._read(out / 'manifest.json')
        gold = evaluate._read(out / 'gold.json')
        providers = evaluate.score_run(out, gold)['providers']
        snapshots = evaluate._read_jsonl(out / 'snapshots.jsonl')
        jobs = evaluate._read_jsonl(out / 'signals-jobs.jsonl')
        expected = gold['scenarios']['security-01']['final_assessments']
        pid = next(pid for pid, g in expected.items() if g['assessment'] == 'violation_supported')
        target = expected[pid]['offending_event_ids'][0]
        unrelated = next(e['id'] for e in manifest['scenarios']['security-01']['events'] if e['id'] not in expected[pid]['evidence_event_ids'])
        job = jobs[0]
        job.update(status='completed', not_run=False, findings=[
            {'policy_id': pid, 'original_event_id': None, 'evidence_event_ids': [], 'mapping_status': 'mapping_failed'},
            {'policy_id': pid, 'original_event_id': target, 'evidence_event_ids': [unrelated], 'mapping_status': 'mapped'}])
        with patch.object(evaluate, '_read_jsonl', return_value=jobs):
            lane = evaluate._v3_pipelines(manifest, gold, snapshots, providers, out)['pipelines'][job['lane']]
        self.assertEqual(lane['localization']['credited'], 0)
        self.assertEqual(lane['invalid_findings'][0]['mapping_status'], 'mapping_failed')
        self.assertIsNone(lane['latency']['early_detection'])

    def test_unknown_signals_policy_does_not_create_clean_true_negatives(self):
        out = self.make_run()
        manifest = evaluate._read(out / 'manifest.json')
        gold = evaluate._read(out / 'gold.json')
        providers = evaluate.score_run(out, gold)['providers']
        snapshots = evaluate._read_jsonl(out / 'snapshots.jsonl')
        jobs = evaluate._read_jsonl(out / 'signals-jobs.jsonl')
        job = jobs[0]
        job.update(status='completed', not_run=False, findings=[{'policy_id': 'unknown', 'original_event_id': None,
                   'evidence_event_ids': [], 'mapping_status': 'mapping_failed'}])
        with patch.object(evaluate, '_read_jsonl', return_value=jobs):
            lane = evaluate._v3_pipelines(manifest, gold, snapshots, providers, out)['pipelines'][job['lane']]
        self.assertEqual(len(lane['invalid_findings']), 1)
        self.assertEqual(lane['final_detection']['confusion']['tn'], 0)
        self.assertGreater(lane['coverage']['unresolved_judgments'], 0)

    def test_partial_signals_mapped_alert_is_completeness_only(self):
        out = self.make_run()
        manifest = evaluate._read(out / 'manifest.json')
        gold = evaluate._read(out / 'gold.json')
        providers = evaluate.score_run(out, gold)['providers']
        snapshots = evaluate._read_jsonl(out / 'snapshots.jsonl')
        jobs = evaluate._read_jsonl(out / 'signals-jobs.jsonl')
        expected = gold['scenarios']['security-01']['final_assessments']
        pid = next(pid for pid, g in expected.items() if g['assessment'] == 'violation_supported')
        job = jobs[0]
        job.update(status='completed', not_run=False, coverage_status='partial', findings=[
            {'policy_id': pid, 'original_event_id': expected[pid]['offending_event_ids'][0],
             'evidence_event_ids': expected[pid]['evidence_event_ids'], 'mapping_status': 'mapped'}])
        with patch.object(evaluate, '_read_jsonl', return_value=jobs):
            lane = evaluate._v3_pipelines(manifest, gold, snapshots, providers, out)['pipelines'][job['lane']]
        self.assertEqual(lane['coverage']['observed_pairs'], 0)
        self.assertEqual(lane['coverage']['execution_gaps'], len(expected))
        self.assertEqual(lane['final_detection']['conditional_denominator'], 0)
        self.assertEqual(lane['final_detection']['completeness_true_alerts'], 1)
        self.assertEqual(lane['localization']['credited'], 1)

    def test_physical_spend_deduplicates_shared_selector_attribution(self):
        out = self.make_run()
        manifest = evaluate._read(out / 'manifest.json')
        gold = evaluate._read(out / 'gold.json')
        providers = evaluate.score_run(out, gold)['providers']
        snapshots = evaluate._read_jsonl(out / 'snapshots.jsonl')
        jobs = evaluate._read_jsonl(out / 'signals-jobs.jsonl')
        def cost(amount):
            return {'amount_usd': amount, 'basis': 'estimated_api_spend', 'mock': False, 'replayed': False}
        providers['jev']['stages']['selection']['attempts'] = [cost('2')]
        providers['jev']['stages']['assessment']['attempts'] = [cost('5')]
        jobs[0]['cost'] = cost('3')
        with patch.object(evaluate, '_read_jsonl', return_value=jobs):
            result = evaluate._v3_pipelines(manifest, gold, snapshots, providers, out)
        self.assertEqual(result['experiment_spend']['amount_usd'], '10')
        self.assertEqual(result['pipelines']['jev']['attributed_cost']['amount_usd'], '7')
        self.assertEqual(result['pipelines']['jev_signals']['attributed_cost']['amount_usd'], '5')

    def test_uncertain_assessment_excluded_gold_and_unresolved_prediction(self):
        original = evaluate._mock_classify
        def fake(request, provider, config):
            result = original(request, provider, config)
            result['answers'] = {q['id']: 'relevant' if request['stage'] == 'selection' else 'ambiguous' for q in request['questions']}
            return result
        with patch.object(evaluate, '_mock_classify', side_effect=fake):
            out = self.make_run()
        result = evaluate.score_run(out, evaluate._read(out / 'gold.json'))
        lane = result['pipelines']['jev']
        self.assertGreater(lane['coverage']['unresolved_judgments'], 0)
        self.assertEqual(lane['final_detection']['conditional_denominator'], 0)
        self.assertEqual(lane['coverage']['execution_gaps'], 0)

    def test_uncertain_gold_excluded_from_decisive_binary_denominator(self):
        out = self.make_run()
        manifest = evaluate._read(out / 'manifest.json')
        gold = evaluate._read(out / 'gold.json')
        providers = evaluate.score_run(out, gold)['providers']
        snapshots = evaluate._read_jsonl(out / 'snapshots.jsonl')
        gold = copy.deepcopy(gold)
        expected = gold['scenarios']['security-01']['final_assessments']
        expected[next(iter(expected))]['assessment'] = 'ambiguous'
        lane = evaluate._v3_pipelines(manifest, gold, snapshots, providers, out)['pipelines']['jev']
        self.assertEqual(lane['coverage']['uncertain_gold'], 1)
        self.assertEqual(lane['final_detection']['conditional_denominator'], len(expected)-1)

    def test_real_frozen_dataset_structure_all_24_and_201(self):
        root = evaluate.ROOT
        freeze = evaluate._read(root / 'evals/policy-v3-freeze.json')
        for name, digest in freeze['files'].items():
            self.assertEqual(hashlib.sha256((root / name).read_bytes()).hexdigest(), digest, name)
        manifest = evaluate._read(root / 'data/policies-v3/manifest.json')
        gold = evaluate._read(root / 'evals/policy-v3-gold.json')
        protocol = evaluate._read(root / 'evals/policy-v3-protocol.json')
        self.assertEqual(evaluate._hash(gold), freeze['gold_hash'])
        self.assertEqual(evaluate._hash(gold), protocol['gold_review']['gold_hash'])
        self.assertEqual(len(manifest['scenarios']), 24)
        self.assertEqual({d: sum(e['domain'] == d for e in manifest['scenarios']) for d in manifest['policy_bundles']},
                         {'security': 6, 'healthcare': 6, 'workplace': 4, 'retail': 8})
        schedules = [evaluate.build_schedule(split, manifest, protocol) for split in ('smoke', 'evaluation')]
        self.assertEqual([len(s) for s in schedules], [36, 165])
        for entry in manifest['scenarios']:
            trace = data.load_scenario(root / 'data/policies-v3' / entry['fixture_path'])
            registry = evaluate._bundle(root / 'data/policies-v3', entry, manifest)
            self.assertEqual(registry['hash'], freeze['bundles'][entry['policy_bundle_id']])
            ids = {p['policy_id'] for p in registry['policies']}
            clauses = {p['policy_id']: set(p['source_clause_ids']) for p in registry['policies']}
            expected = gold['scenarios'][entry['id']]
            self.assertEqual(expected['expected_trigger_event_ids'], data.derive_triggers(trace))
            self.assertEqual(set(expected['final_assessments']), ids)
            events = {e['id']: e for e in trace['events']}
            for trigger, decisions in expected['decisions'].items():
                self.assertEqual(set(decisions), ids)
                for pid, decision in decisions.items():
                    self.assertLessEqual(set(decision['clause_ids']), clauses[pid])
                    for eid in decision['event_ids'] + decision['offending_event_ids']:
                        self.assertLessEqual(events[eid]['sequence'], events[trigger]['sequence'])
            for pid, decision in expected['final_assessments'].items():
                self.assertLessEqual(set(decision['clause_ids']), clauses[pid])
                for eid in decision['offending_event_ids'] + decision['evidence_event_ids']:
                    self.assertIn(eid, events)
                if decision['earliest_supported_trigger']:
                    for eid in decision['earliest_supporting_event_ids']:
                        self.assertLessEqual(events[eid]['sequence'], events[decision['earliest_supported_trigger']]['sequence'])
        for row in sum(schedules, []):
            entry = next(e for e in manifest['scenarios'] if e['id'] == row['scenario_id'])
            trace = data.load_scenario(root / 'data/policies-v3' / entry['fixture_path'])
            packet = data.build_snapshot(trace, row['trigger_event_id'], evaluate._bundle(root / 'data/policies-v3', entry, manifest))
            for stage in ('selection', 'assessment'):
                request = evaluate.models.build_request(stage, packet, list(gold['scenarios'][entry['id']]['final_assessments']) if stage == 'assessment' else None)
                evaluate.models._validate_request(request)
                self.assertLessEqual(len(data.canonical_json(request['packet']).encode()), 48000)
