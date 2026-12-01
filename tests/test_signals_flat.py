"""Flat verdicts and localization are independent, entirely offline."""
import unittest
import copy
import json
from unittest.mock import patch
from monitor import signals, evaluate, engine, data
import test_signals
from test_trace_v3 import trace, bundle
import test_policy_v3_scoring


class FlatTests(unittest.TestCase):
    def parse(self, payload, rows=None):
        return signals.normalize_signal_output(rows if rows is not None else [{'id': 'remote', 'payload': payload}],
            {'span1': 'original1', 'span2': 'original2'}, ['p', 'q'], contract_version='policy-signals-request-v5',
            event_aliases={'E1': 'original1', 'E2': 'original2'})

    def test_default_request_flat_fields_and_original_order_aliases(self):
        request = signals.build_signals_request(trace(), bundle()['policies'][:1], 'jev')
        self.assertEqual(request['schema_version'], 'policy-signals-request-v5')
        self.assertEqual(set(request['structuredOutput']['properties']), {'p1_verdict', 'p1_locations', 'p1_reason'})
        self.assertEqual(request['event_aliases']['E1'], 'e1')

    def test_positive_without_locations_or_reason_still_has_valid_verdict(self):
        result = self.parse({'p1_verdict': 'violation_supported'})
        self.assertEqual(result['assessments'][0]['verdict'], 'violation_supported')
        self.assertEqual(result['assessments'][0]['verdict_status'], 'valid')
        self.assertEqual(result['findings'], [])
        self.assertTrue(result['diagnostics'])

    def test_valid_sibling_location_survives_bad_alias(self):
        result = self.parse({'p1_verdict': 'violation_supported', 'p1_locations': 'E1|E2\nE99|E1', 'p1_reason': ''})
        self.assertEqual([f['original_event_id'] for f in result['findings']], ['original1'])
        self.assertEqual(result['assessments'][0]['localization_status'], 'partial')

    def test_negative_inconsistent_locations_never_flag(self):
        result = self.parse({'p1_verdict': 'no_violation_supported', 'p1_locations': 'E1|E2', 'p1_reason': 'negative'})
        self.assertEqual(result['findings'], [])
        self.assertEqual(result['assessments'][0]['verdict_status'], 'valid')

    def test_duplicate_verdict_does_not_hide_valid_sibling_policy(self):
        result = self.parse('{"p1_verdict":"violation_supported","p1_verdict":"no_violation_supported","p2_verdict":"no_violation_supported","p2_locations":"","p2_reason":"clear"}')
        self.assertIsNone(result['assessments'][0]['verdict'])
        self.assertEqual(result['assessments'][1]['verdict'], 'no_violation_supported')

    def test_empty_invalid_and_multiple_outputs_are_unresolved(self):
        for rows in ([], [{'payload': '{}'}], [{'payload': {'p1_verdict': 'invalid'}}],
                     [{'payload': {'p1_verdict': 'no_violation_supported'}}] * 2):
            with self.subTest(rows=rows):
                result = self.parse(None, rows)
                self.assertNotEqual(result['assessments'][0]['verdict_status'], 'valid')
                self.assertEqual(result['findings'], [])

    def test_v5_parsers_reject_sorted_source_map_without_explicit_aliases(self):
        mapping = json.loads(json.dumps({'z-span': 'original-first', 'a-span': 'original-second'}, sort_keys=True))
        rows = [{'payload': {'p1_verdict': 'violation_supported', 'p1_locations': 'E1|E2', 'p1_reason': 'supported'}}]
        for parser in (signals.normalize_signal_output, signals.normalize_signal_events):
            with self.subTest(parser=parser.__name__), self.assertRaisesRegex(ValueError, 'event_aliases'):
                parser(rows, mapping, ['p'], contract_version='policy-signals-request-v5')

    def test_v5_parsers_use_explicit_original_order_aliases_with_sorted_source_map(self):
        mapping = json.loads(json.dumps({'z-span': 'original-first', 'a-span': 'original-second'}, sort_keys=True))
        aliases = {'E1': 'original-first', 'E2': 'original-second'}
        rows = [{'payload': {'p1_verdict': 'violation_supported', 'p1_locations': 'E1|E2', 'p1_reason': 'supported'}}]
        for parser in (signals.normalize_signal_output, signals.normalize_signal_events):
            with self.subTest(parser=parser.__name__):
                result = parser(rows, mapping, ['p'], contract_version='policy-signals-request-v5', event_aliases=aliases)
                findings = result['findings'] if isinstance(result, dict) else result
                self.assertEqual(findings[0]['original_event_id'], 'original-first')
                self.assertEqual(findings[0]['evidence_event_ids'], ['original-second'])


class FlatScoringTests(unittest.TestCase):
    make_run = test_policy_v3_scoring.ScoringV3Tests.make_run
    freeze_signals = test_policy_v3_scoring.ScoringV3Tests.freeze_signals
    pause_recovery_run = test_policy_v3_scoring.ScoringV3Tests.pause_recovery_run

    def test_frozen_raw_verdicts_diagnostics_and_maps_cannot_be_forged(self):
        out, manifest, jobs, gold = self.pause_recovery_run(flat=True)
        evaluate.score_run(out, gold)
        for key in ('assessments', 'diagnostics', 'findings'):
            altered = copy.deepcopy(jobs)
            altered[0][key] = [] if altered[0][key] else [{'forged': True}]
            self.freeze_signals(out, manifest, altered)
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, 'normalization'):
                evaluate.score_run(out, gold)
        altered = copy.deepcopy(jobs)
        altered[0]['request']['event_aliases']['E1'] = 'forged'
        self.freeze_signals(out, manifest, altered)
        with self.assertRaisesRegex(ValueError, 'provenance'):
            evaluate.score_run(out, gold)

    def test_late_flat_completion_and_empty_output_reconstruct_assessments(self):
        from monitor.signals_reconcile import apply_observations
        for positive in (False, True):
            out, manifest, jobs, gold = self.pause_recovery_run(positive, flat=True)
            job = jobs[0]
            observed = dict(job_id=job['id'], observed_at=100, server_runs=job['server_runs'], raw_events=job['raw_events'])
            effective = apply_observations(jobs, [observed])
            result = evaluate.score_run(out, gold, signals_jobs_override=effective)['pipelines'][job['lane']]
            self.assertEqual(result['final_detection']['completeness_true_alerts'], int(positive))
            if not positive:
                self.assertEqual(result['coverage']['unresolved_judgments'], len(job['request']['policy_ids']))
            changed = copy.deepcopy(effective)
            changed[0]['assessments'][0]['verdict'] = 'ambiguous'
            with self.assertRaises(ValueError):
                evaluate.score_run(out, gold, signals_jobs_override=changed)

    def test_runtime_persists_raw_flat_rows_and_original_aliases(self):
        db = engine.open_store(':memory:')
        http = test_signals.FakeHTTP()
        jobs, cfg = test_signals.SignalsTests.jobs(self, db, http)
        engine.run_next_signals(db, 'r', cfg, http, clock=lambda: 1)
        engine.run_next_signals(db, 'r', cfg, http, clock=lambda: 2)
        identity = dict(trace_id=jobs[0]['trace_id'], signal_id=http.signal['id'], signal_version=http.signal['version'], run_id='remote')
        http.runs = [dict(identity, status='COMPLETED')]
        http.events = [dict(identity, payload=dict(p1_verdict='violation_supported', p1_locations='E1|E2', p1_reason='supported'))]
        result = engine.run_next_signals(db, 'r', cfg, http, clock=lambda: 3)
        self.assertEqual(result['raw_events'], http.events)
        self.assertEqual(result['assessments'][0]['verdict_status'], 'valid')
        self.assertEqual(result['findings'][0]['original_event_id'], 'e1')
        self.assertEqual(result['spans'][1]['attributes']['policy.event_alias'], 'E1')
    def test_explicit_positive_without_location_scores_policy_only(self):
        out, manifest, jobs, gold = self.pause_recovery_run(flat=True)
        providers = evaluate.score_run(out, gold)['providers']
        job = jobs[0]
        expected = gold['scenarios']['security-01']['final_assessments']
        pid = next(p for p, g in expected.items() if g['assessment'] == 'violation_supported' and p in job['request']['policy_ids'])
        payload = {field + '_verdict': 'violation_supported' if p == pid else 'no_violation_supported'
                   for field, p in job['request']['policy_fields'].items()}
        job.update(status='completed', not_run=False, **signals.normalize_signal_output(
            [{'payload': payload}], job['source_map'], job['request']['policy_ids'],
            contract_version='policy-signals-request-v5', event_aliases=job['request']['event_aliases']))
        snapshots = evaluate._read_jsonl(out / 'snapshots.jsonl')
        lane = evaluate._v3_pipelines(manifest, gold, snapshots, providers, out, signals_jobs_override=jobs)['pipelines'][job['lane']]
        self.assertEqual(lane['final_detection']['completeness_true_alerts'], 1)
        self.assertEqual(lane['final_detection']['confusion']['tp'], 1)
        self.assertEqual(lane['localization']['credited'], 0)

    def test_pending_flat_execution_is_gap_without_unresolved_judgment(self):
        out, manifest, jobs, gold = self.pause_recovery_run(flat=True)
        providers = evaluate.score_run(out, gold)['providers']
        job = jobs[0]
        job.update(status='observing', findings=[], assessments=[], diagnostics=[])
        result = evaluate._v3_pipelines(manifest, gold, evaluate._read_jsonl(out / 'snapshots.jsonl'), providers, out,
                                        signals_jobs_override=jobs)['pipelines'][job['lane']]
        self.assertGreater(result['coverage']['execution_gaps'], 0)
        self.assertEqual(result['coverage']['unresolved_judgments'], 0)
