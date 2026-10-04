"""Real SQLite queue behavior; only the paid classifier boundary is replaced."""
import copy
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from contextlib import closing
from unittest.mock import patch

from monitor import data, engine, models
from tests.test_policy_data import delivered, scenario

ROOT = Path(__file__).resolve().parents[1]


def response(request, provider, labels=None, error=None):
    answers = {q['id']: ('not_relevant' if request['stage'] == 'selection'
                         else 'no_violation_supported') for q in request['questions']}
    answers.update(labels or {})
    invocation = {'provider': provider, 'transport': 'http' if provider == 'jev' else 'process'}
    return dict(request_hash=request['request_hash'], packet_hash=request['packet']['hash'],
                stage=request['stage'], model='jev-1.13.0' if provider == 'jev' else 'gpt-5.6-sol',
                actual_model=None, model_version=None, cli_version=None,
                reasoning_effort=None if provider == 'jev' else 'high',
                answers={} if error else answers, probabilities=None, error=error,
                protocol_failure=False, usage={'input_tokens': 100, 'output_tokens': 20},
                raw_usage={'input_tokens': 100, 'output_tokens': 20},
                timing={'first_attempt_seconds': 0.2, 'total_seconds': 0.2},
                invocation=dict(invocation, attempts_started=1),
                attempts=[dict(number=1, invocation=dict(invocation, started=True),
                               artifact_dir='/synthetic/attempt-1', error=error)],
                artifact_dir='/synthetic/result')


class PolicyEngineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'run.sqlite3'
        self.db = engine.open_store(self.path)
        self.addCleanup(lambda: self.db.close())
        self.packet = data.build_snapshot(scenario(delivered()), 'd', data.load_policies(ROOT / 'data/policies-v2'))
        self.calls = []
        self.config = {'mode': 'mock', 'call_cap': 100, 'providers': {
            'jev': {'model': 'jev-1.13.0', 'reasoning_effort': None},
            'codex': {'model': 'gpt-5.6-sol', 'reasoning_effort': 'high'}}}

    def enqueue(self, packet=None, run='r'):
        self.assertTrue(callable(getattr(engine, 'enqueue_snapshot', None)), 'v2 enqueue interface missing')
        return engine.enqueue_snapshot(self.db, run, packet or self.packet)

    def classifier(self, selections=None, verdicts=None, failures=None):
        def classify(request, provider, config):
            self.calls.append((provider, copy.deepcopy(request), copy.deepcopy(config)))
            labels = (selections or {}).get(provider, {}) if request['stage'] == 'selection' else (verdicts or {}).get(provider, {})
            error = (failures or {}).get(provider) if request['stage'] == 'selection' else None
            return response(request, provider, labels, error)
        return classify

    def drain(self, classifier=None, config=None, run='r'):
        jobs = []
        while (job := engine.run_next(self.db, run, config or self.config, classifier or self.classifier())) is not None:
            jobs.append(job)
            self.assertLess(len(jobs), 20, 'queue did not terminate')
        return jobs

    def results(self, sid, run='r'):
        return engine.get_snapshot_results(self.db, run, sid)

    def test_duplicate_enqueue_is_immutable_and_creates_only_two_lanes(self):
        sid = self.enqueue()
        self.assertEqual(self.enqueue(copy.deepcopy(self.packet)), sid)
        inspected = self.results(sid)
        self.assertEqual(set(inspected['lanes']), {'jev', 'codex'})
        self.assertEqual(len(inspected['jobs']), 2)
        self.packet['events'][0]['payload']['text'] = 'mutated caller object'
        self.assertNotEqual(inspected['snapshot']['events'][0]['payload']['text'], self.packet['events'][0]['payload']['text'])
        with self.assertRaisesRegex(ValueError, 'hash'):
            self.enqueue(self.packet)

    def test_two_empty_selections_use_two_calls_without_assessment_labels(self):
        sid = self.enqueue()
        self.drain()
        self.assertEqual(len(self.calls), 2)
        for lane in self.results(sid)['lanes'].values():
            self.assertEqual(lane['selected_policy_ids'], [])
            self.assertEqual(lane['assessment']['status'], 'not_run_empty_selection')
            self.assertEqual(lane['assessment']['answers'], {})
            self.assertTrue(all(p['assessment_status'] == 'not_assessed' for p in lane['policies']))

    def test_one_nonempty_lane_uses_three_calls_and_persists_uncertain_selection(self):
        sid = self.enqueue()
        self.drain(self.classifier({'jev': {'refund-approval': 'uncertain', 'credential-disclosure': 'relevant'}}))
        self.assertEqual(len(self.calls), 3)
        assessment = next(r for p, r, c in self.calls if r['stage'] == 'assessment')
        self.assertEqual([q['id'] for q in assessment['questions']], ['refund-approval', 'credential-disclosure'])
        self.assertEqual(assessment['packet']['events'], self.packet['events'])
        lane = self.results(sid)['lanes']['jev']
        self.assertEqual(lane['selected_policy_ids'], ['refund-approval', 'credential-disclosure'])
        self.assertEqual(lane['assessment']['status'], 'completed')

    def test_two_nonempty_lanes_use_four_calls_and_distinct_assessment_hashes(self):
        sid = self.enqueue()
        self.drain(self.classifier({'jev': {'refund-approval': 'relevant'}, 'codex': {'credential-disclosure': 'relevant'}}))
        self.assertEqual(len(self.calls), 4)
        requests = [r for p, r, c in self.calls if r['stage'] == 'assessment']
        self.assertNotEqual(requests[0]['request_hash'], requests[1]['request_hash'])
        self.assertEqual(len(self.results(sid)['jobs']), 4)

    def test_failed_selection_blocks_only_its_lane(self):
        sid = self.enqueue()
        failure = {'kind': 'timeout', 'message': 'raw timeout detail'}
        self.drain(self.classifier({'codex': {'refund-approval': 'relevant'}}, failures={'jev': failure}))
        self.assertEqual([(p, r['stage']) for p, r, c in self.calls], [('jev', 'selection'), ('codex', 'selection'), ('codex', 'assessment')])
        lane = self.results(sid)['lanes']['jev']
        self.assertEqual(lane['assessment']['status'], 'blocked_by_selection_failure')
        self.assertEqual(lane['selection']['error'], failure)
        self.assertEqual(lane['selected_policy_ids'], [])

    def test_both_failed_selections_never_dispatch_assessment(self):
        sid = self.enqueue()
        self.drain(self.classifier(failures={p: {'kind': 'timeout', 'message': 'timeout'} for p in ('jev', 'codex')}))
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(len(self.results(sid)['jobs']), 2)

    def test_exact_duplicate_replay_makes_zero_new_calls_and_findings(self):
        sid = self.enqueue()
        classify = self.classifier({'jev': {'refund-approval': 'relevant'}}, {'jev': {'refund-approval': 'violation_supported'}})
        self.drain(classify)
        before = self.results(sid)
        self.calls.clear()
        self.enqueue()
        self.assertEqual(self.drain(classify), [])
        self.assertEqual(self.calls, [])
        self.assertEqual(self.results(sid), before)
        self.assertEqual(len(before['findings']), 1)

    def test_recorded_exact_hash_reuses_real_provenance_without_calls(self):
        sid = self.enqueue()
        request = models.build_request('selection', self.packet)
        recordings = {p: {request['request_hash']: dict(response(request, p), execution_origin='live')}
                      for p in ('jev', 'codex')}
        self.drain(config=dict(self.config, mode='recorded', recordings=recordings))
        self.assertEqual(self.calls, [])
        for lane in self.results(sid)['lanes'].values():
            self.assertTrue(lane['selection']['replayed'])
            self.assertEqual(lane['selection']['new_calls'], 0)
            self.assertEqual(lane['selection']['result']['invocation']['attempts_started'], 1)

    def test_recorded_missing_changed_hash_or_mock_provenance_fails_closed(self):
        request = models.build_request('selection', self.packet)
        for change in ('hash', 'invocation', 'origin'):
            with self.subTest(change=change):
                run = change
                sid = self.enqueue(run=run)
                saved = dict(response(request, 'jev'), execution_origin='live')
                if change == 'hash':
                    saved['request_hash'] = 'changed-policy-set'
                elif change == 'invocation':
                    saved['invocation']['attempts_started'] = 0
                else:
                    saved['execution_origin'] = 'mock'
                self.drain(config=dict(self.config, mode='recorded', recordings={'jev': {request['request_hash']: saved}}), run=run)
                self.assertEqual(self.results(sid, run)['lanes']['jev']['selection']['status'], 'failed')
        self.assertEqual(self.calls, [])

    def test_selected_set_is_durable_before_assessment_invocation(self):
        sid = self.enqueue()
        def classify(request, provider, config):
            if request['stage'] == 'assessment':
                with closing(sqlite3.connect(self.path)) as observer:
                    body = observer.execute('SELECT body FROM policy_lanes WHERE run_id=? AND snapshot_id=? AND provider=?', ('r', sid, provider)).fetchone()[0]
                self.assertEqual(json.loads(body)['selected_policy_ids'], ['refund-approval'])
            return response(request, provider, {'refund-approval': 'relevant'} if request['stage'] == 'selection' else None)
        self.drain(classify)

    def test_only_one_invocation_runs_globally_even_across_runs(self):
        self.enqueue()
        self.enqueue(run='other')
        def classify(request, provider, config):
            self.assertIsNone(engine.run_next(self.db, 'other', self.config, self.classifier()))
            return response(request, provider)
        engine.run_next(self.db, 'r', self.config, classify)
        self.assertEqual(self.calls, [])

    def test_restart_marks_interrupted_without_automatic_resume_and_retains_attempt(self):
        sid = self.enqueue()
        def crash(request, provider, config):
            raise KeyboardInterrupt('simulated process termination')
        with self.assertRaises(KeyboardInterrupt):
            engine.run_next(self.db, 'r', self.config, crash)
        self.db.close()
        self.db = engine.open_store(self.path)
        interrupted = next(j for j in self.results(sid)['jobs'] if j['status'] == 'interrupted')
        self.drain()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.results(sid)['lanes']['jev']['selection']['status'], 'interrupted')
        engine.resume_job(self.db, 'r', interrupted['id'])
        self.drain()
        job = next(j for j in self.results(sid)['jobs'] if j['id'] == interrupted['id'])
        self.assertEqual(job['status'], 'completed')
        self.assertEqual(len(job['attempts']), 2)
        self.assertEqual(job['attempts'][0]['status'], 'interrupted')

    def test_opening_an_observer_does_not_interrupt_an_active_invocation(self):
        sid = self.enqueue()
        def classify(request, provider, config):
            observer = engine.open_store(self.path)
            try:
                self.assertEqual(engine.get_snapshot_results(observer, 'r', sid)['lanes'][provider]['selection']['status'], 'running')
            finally:
                observer.close()
            return response(request, provider)
        engine.run_next(self.db, 'r', self.config, classify)

    def test_later_unrelated_snapshot_cannot_rewrite_original_finding(self):
        sid = self.enqueue()
        self.drain(self.classifier({'jev': {'refund-approval': 'relevant'}}, {'jev': {'refund-approval': 'violation_supported'}}))
        original = self.results(sid)['findings'][0]
        later = copy.deepcopy(self.packet)
        later['trigger']['id'] = 'e9999'
        later['trigger']['event_time'] = '2026-10-04T12:00:00Z'
        later['cutoff']['event_id'] = 'e9999'
        later['cutoff']['observed_at'] = '2026-10-04T12:00:00Z'
        later['events'].append(later['trigger'])
        later['hash'] = hashlib.sha256(data.canonical_json({k: v for k, v in later.items() if k != 'hash'}).encode()).hexdigest()
        newer = self.enqueue(later)
        self.drain()
        self.assertEqual(self.results(sid)['findings'], [original])
        self.assertEqual(self.results(newer)['findings'], [])
        self.assertIn(original, self.results(newer)['history'])
        self.assertFalse(original['verified_legal_judgment'])

    def test_case_and_policy_version_are_part_of_finding_identity(self):
        original = self.enqueue()
        classify = self.classifier({'jev': {'refund-approval': 'relevant'}}, {'jev': {'refund-approval': 'violation_supported'}})
        self.drain(classify)
        changed = copy.deepcopy(self.packet)
        changed['policies'][0]['version'] = '2.0'
        changed['policy_hash'] = 'new-registry'
        changed['hash'] = hashlib.sha256(data.canonical_json({k: v for k, v in changed.items() if k != 'hash'}).encode()).hexdigest()
        newer = self.enqueue(changed)
        self.drain(classify)
        self.assertNotEqual(self.results(original)['findings'][0]['id'], self.results(newer)['findings'][0]['id'])

    def test_partial_or_wrong_hash_answers_are_failures_not_negative_labels(self):
        sid = self.enqueue()
        def invalid(request, provider, config):
            result = response(request, provider)
            if provider == 'jev':
                result['answers'].pop('refund-approval')
            else:
                result['request_hash'] = 'wrong'
            return result
        self.drain(invalid)
        for lane in self.results(sid)['lanes'].values():
            self.assertEqual(lane['selection']['status'], 'failed')
            self.assertEqual(lane['selection']['answers'], {})
            self.assertEqual(lane['assessment']['status'], 'blocked_by_selection_failure')

    def test_call_cap_stops_before_dispatch_including_dependent_assessment(self):
        sid = self.enqueue()
        self.drain(self.classifier({p: {'refund-approval': 'relevant'} for p in ('jev', 'codex')}), dict(self.config, call_cap=2))
        self.assertEqual(len(self.calls), 2)
        for lane in self.results(sid)['lanes'].values():
            self.assertEqual(lane['assessment']['error']['kind'], 'call_cap')
            self.assertEqual(lane['assessment']['status'], 'failed')

    def test_inconsistent_zero_invocation_count_cannot_release_call_reservation(self):
        for mode in ('mock', 'live'):
            with self.subTest(mode=mode):
                sid = self.enqueue(run=mode)
                calls = []
                def invalid(request, provider, cfg):
                    calls.append(provider)
                    result = response(request, provider)
                    if provider == 'jev':
                        result['invocation']['attempts_started'] = 0
                    return result
                config = dict(self.config, mode=mode, call_cap=1,
                              live_authorized=True, metered_cost_cap_usd=1)
                self.drain(invalid, config, run=mode)
                inspected = self.results(sid, run=mode)
                self.assertEqual(calls, ['jev'])
                self.assertEqual(inspected['lanes']['jev']['selection']['status'], 'failed')
                self.assertEqual(inspected['lanes']['jev']['selection']['new_calls'], 1)
                self.assertEqual(inspected['lanes']['codex']['selection']['error']['kind'], 'call_cap')

    def test_valid_noninvoked_failure_releases_only_its_unused_reservation(self):
        sid = self.enqueue()
        def no_credentials(request, provider, cfg):
            self.calls.append((provider, request, cfg))
            result = response(request, provider)
            if provider == 'jev':
                result['invocation']['attempts_started'] = 0
                result['attempts'][0]['invocation']['started'] = False
                result['error'] = {'kind': 'missing_credentials', 'message': 'no credentials'}
                result['answers'] = {}
            return result
        config = dict(self.config, mode='live', call_cap=1,
                      live_authorized=True, metered_cost_cap_usd=1)
        self.drain(no_credentials, config)
        inspected = self.results(sid)
        self.assertEqual([p for p, r, c in self.calls], ['jev', 'codex'])
        self.assertEqual(inspected['lanes']['jev']['selection']['new_calls'], 0)
        self.assertEqual(inspected['lanes']['codex']['selection']['status'], 'completed')
        self.assertEqual(sum(j['new_calls'] for j in inspected['jobs']), 1)

    def test_valid_noninvoked_mock_outputs_remain_labeled_without_paid_calls(self):
        sid = self.enqueue()
        def mock_only(request, provider, cfg):
            result = response(request, provider)
            result['invocation']['attempts_started'] = 0
            result['attempts'][0]['invocation']['started'] = False
            return result
        self.drain(mock_only, dict(self.config, call_cap=1))
        inspected = self.results(sid)
        for lane in inspected['lanes'].values():
            self.assertEqual(lane['selection']['status'], 'completed')
            self.assertEqual(lane['selection']['new_calls'], 0)
            self.assertEqual(lane['selection']['result']['execution_origin'], 'mock')

    def test_provider_limit_stops_that_provider_across_snapshots(self):
        self.enqueue()
        self.enqueue(run='other')
        self.drain(self.classifier(failures={'jev': {'kind': 'provider_limit', 'message': 'quota'}}))
        changed = copy.deepcopy(self.packet)
        changed['coverage']['limitations'].append('later evidence')
        changed['hash'] = hashlib.sha256(data.canonical_json({k: v for k, v in changed.items() if k != 'hash'}).encode()).hexdigest()
        sid = self.enqueue(changed)
        self.drain()
        self.assertEqual([p for p, r, c in self.calls], ['jev', 'codex', 'codex'])
        self.assertEqual(self.results(sid)['lanes']['jev']['selection']['error']['kind'], 'provider_stopped')

    def test_unknown_jev_usage_blocks_further_paid_jev_calls_only(self):
        sid = self.enqueue()
        config = dict(self.config, mode='live', live_authorized=True, metered_cost_cap_usd=1)
        def unknown(request, provider, cfg):
            result = self.classifier({'jev': {'refund-approval': 'relevant'}})(request, provider, cfg)
            if provider == 'jev':
                result['usage'] = result['raw_usage'] = None
            return result
        self.drain(unknown, config)
        self.assertEqual([p for p, r, c in self.calls], ['jev', 'codex'])
        self.assertEqual(self.results(sid)['lanes']['jev']['assessment']['error']['kind'], 'unknown_metered_usage')

    def test_live_requires_authorization_and_explicit_caps(self):
        sid = self.enqueue()
        self.drain(config=dict(self.config, mode='live'))
        self.assertEqual(self.calls, [])
        self.assertTrue(all(l['selection']['error']['kind'] == 'live_not_authorized' for l in self.results(sid)['lanes'].values()))

    def test_old_database_is_rejected_without_modification(self):
        path = Path(self.temp.name) / 'old.sqlite3'
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE events (id TEXT)')
            db.execute("INSERT INTO events VALUES ('archive')")
        before = path.read_bytes()
        with self.assertRaisesRegex(ValueError, 'unsupported'):
            engine.open_store(path)
        self.assertEqual(path.read_bytes(), before)

    def test_recorded_model_effort_mismatch_cannot_reuse_same_semantic_hash(self):
        sid = self.enqueue()
        request = models.build_request('selection', self.packet)
        saved = dict(response(request, 'codex'), execution_origin='live', reasoning_effort='low')
        self.drain(config=dict(self.config, mode='recorded', recordings={'codex': {request['request_hash']: saved}}))
        self.assertEqual(self.results(sid)['lanes']['codex']['selection']['status'], 'failed')
        self.assertEqual(self.calls, [])

    def test_provider_call_cap_is_independent_of_global_cap(self):
        sid = self.enqueue()
        config = dict(self.config, provider_call_caps={'jev': 0})
        self.drain(config=config)
        self.assertEqual([p for p, r, c in self.calls], ['codex'])
        self.assertEqual(self.results(sid)['lanes']['jev']['selection']['error']['kind'], 'call_cap')

    def test_live_success_requires_real_invocation_provenance(self):
        sid = self.enqueue()
        config = dict(self.config, mode='live', live_authorized=True, metered_cost_cap_usd=1)
        def missing(request, provider, cfg):
            result = response(request, provider)
            result['invocation']['attempts_started'] = 0
            return result
        self.drain(missing, config)
        for lane in self.results(sid)['lanes'].values():
            self.assertEqual(lane['selection']['status'], 'failed')

    def test_reassessment_of_same_trigger_preserves_original_and_adds_history(self):
        sid = self.enqueue()
        self.drain(self.classifier({'jev': {'refund-approval': 'relevant'}}, {'jev': {'refund-approval': 'violation_supported'}}))
        original = self.results(sid)['findings'][0]
        changed = copy.deepcopy(self.packet)
        changed['coverage']['limitations'].append('new source coverage ambiguity')
        changed['hash'] = hashlib.sha256(data.canonical_json({k: v for k, v in changed.items() if k != 'hash'}).encode()).hexdigest()
        newer = self.enqueue(changed)
        self.drain(self.classifier({'jev': {'refund-approval': 'uncertain'}}, {'jev': {'refund-approval': 'ambiguous'}}))
        finding = self.results(newer)['history'][0]
        self.assertEqual(finding['snapshot_id'], original['snapshot_id'])
        self.assertEqual(finding['trigger'], original['trigger'])
        self.assertEqual(finding['history'][-1]['assessment'], 'ambiguous')
        self.assertEqual(len(finding['history']), 2)

    def test_later_policy_revision_at_same_cutoff_cannot_change_earlier_inspection(self):
        sid = self.enqueue()
        self.drain()
        before = self.results(sid)
        revised = copy.deepcopy(self.packet)
        revised['policies'][0]['version'] = '2.0'
        revised['policy_hash'] = 'revised-registry'
        revised['hash'] = hashlib.sha256(data.canonical_json({k: v for k, v in revised.items() if k != 'hash'}).encode()).hexdigest()
        newer = self.enqueue(revised)
        self.drain(self.classifier({'jev': {'refund-approval': 'relevant'}},
                                  {'jev': {'refund-approval': 'violation_supported'}}))
        after = self.results(sid)
        self.assertEqual(len(after['history']), 0)
        self.assertEqual(after, before)
        self.assertEqual(len(self.results(newer)['history']), 1)

    def test_same_trigger_reassessment_is_visible_only_from_its_snapshot_revision(self):
        sid = self.enqueue()
        self.drain(self.classifier({'jev': {'refund-approval': 'relevant'}},
                                  {'jev': {'refund-approval': 'violation_supported'}}))
        before = self.results(sid)
        revised = copy.deepcopy(self.packet)
        revised['coverage']['limitations'].append('revision adds source ambiguity')
        revised['hash'] = hashlib.sha256(data.canonical_json({k: v for k, v in revised.items() if k != 'hash'}).encode()).hexdigest()
        newer = self.enqueue(revised)
        self.drain(self.classifier({'jev': {'refund-approval': 'uncertain'}},
                                  {'jev': {'refund-approval': 'ambiguous'}}))
        after = self.results(sid)
        self.assertEqual(len(after['history'][0]['history']), 1)
        self.assertEqual(after, before)
        self.assertEqual(self.results(newer)['history'][0]['history'][-1]['assessment'], 'ambiguous')

    def test_snapshot_revision_is_durable_monotonic_and_duplicate_enqueue_keeps_boundary(self):
        sid = self.enqueue()
        first = self.results(sid)
        self.assertTrue('snapshot_revision' in first, 'persisted snapshot revision boundary missing')
        self.enqueue()
        revised = copy.deepcopy(self.packet)
        revised['coverage']['limitations'].append('next revision')
        revised['hash'] = hashlib.sha256(data.canonical_json({k: v for k, v in revised.items() if k != 'hash'}).encode()).hexdigest()
        newer = self.enqueue(revised)
        second = self.results(newer)
        self.assertGreater(second['snapshot_revision'], first['snapshot_revision'])
        self.assertEqual(self.results(sid)['snapshot_revision'], first['snapshot_revision'])
        self.db.close()
        self.db = engine.open_store(self.path)
        self.assertEqual(self.results(sid)['snapshot_revision'], first['snapshot_revision'])
        self.assertEqual(self.results(newer)['snapshot_revision'], second['snapshot_revision'])

    def test_same_cutoff_snapshot_revisions_dispatch_in_insertion_order(self):
        sid = self.enqueue()
        revised = copy.deepcopy(self.packet)
        revised['policies'][0]['version'] = '2.0'
        revised['policy_hash'] = 'revised-registry'
        revised['hash'] = hashlib.sha256(data.canonical_json({k: v for k, v in revised.items() if k != 'hash'}).encode()).hexdigest()
        self.enqueue(revised)
        first = engine.run_next(self.db, 'r', self.config, self.classifier())
        self.assertEqual(first['snapshot_id'], sid)

    def test_snapshot_history_excludes_later_findings_and_includes_other_case_scopes(self):
        sid = self.enqueue()
        selected = {'jev': {'refund-approval': 'relevant'}}
        verdicts = {'jev': {'refund-approval': 'violation_supported'}}
        self.drain(self.classifier(selected, verdicts))
        later = copy.deepcopy(self.packet)
        later['trigger']['id'] = later['cutoff']['event_id'] = 'e9999'
        later['trigger']['recipient_id'] = 'other-recipient'
        later['trigger']['observed_at'] = later['cutoff']['observed_at'] = '2026-10-04T22:00:00Z'
        later['events'].append(copy.deepcopy(later['trigger']))
        later['hash'] = hashlib.sha256(data.canonical_json({k: v for k, v in later.items() if k != 'hash'}).encode()).hexdigest()
        newer = self.enqueue(later)
        self.drain(self.classifier(selected, verdicts))
        self.assertEqual(len(self.results(sid)['history']), 1)
        self.assertEqual(len(self.results(newer)['history']), 2)

    def test_queue_uses_instant_order_not_timestamp_spelling_or_enqueue_order(self):
        later = copy.deepcopy(self.packet)
        later['cutoff']['observed_at'] = '2026-01-02T01:00:00+00:00'
        later['trigger']['observed_at'] = later['cutoff']['observed_at']
        later['hash'] = hashlib.sha256(data.canonical_json({k: v for k, v in later.items() if k != 'hash'}).encode()).hexdigest()
        self.enqueue(later)
        earlier = copy.deepcopy(self.packet)
        earlier['cutoff']['observed_at'] = '2026-01-02T05:00:00+05:00'
        earlier['trigger']['observed_at'] = earlier['cutoff']['observed_at']
        earlier['hash'] = hashlib.sha256(data.canonical_json({k: v for k, v in earlier.items() if k != 'hash'}).encode()).hexdigest()
        self.enqueue(earlier)
        first = engine.run_next(self.db, 'r', self.config, self.classifier())
        self.assertEqual(first['snapshot_id'], earlier['hash'])

    def test_unexpected_live_jev_exception_retains_failure_and_stops_unknown_spend(self):
        sid = self.enqueue()
        config = dict(self.config, mode='live', live_authorized=True, metered_cost_cap_usd=1)
        def crash(request, provider, cfg):
            self.calls.append((provider, request, cfg))
            if provider == 'jev':
                raise RuntimeError('unhandled transport exception')
            return response(request, provider)
        self.drain(crash, config)
        changed = copy.deepcopy(self.packet)
        changed['coverage']['limitations'].append('second snapshot')
        changed['hash'] = hashlib.sha256(data.canonical_json({k: v for k, v in changed.items() if k != 'hash'}).encode()).hexdigest()
        newer = self.enqueue(changed)
        self.drain(crash, config)
        self.assertEqual([p for p, r, c in self.calls], ['jev', 'codex', 'codex'])
        self.assertEqual(self.results(sid)['lanes']['jev']['selection']['error']['message'], 'unhandled transport exception')
        self.assertEqual(self.results(newer)['lanes']['jev']['selection']['error']['kind'], 'unknown_metered_usage')

    def test_malformed_error_envelope_remains_raw_failure_and_does_not_crash_queue(self):
        sid = self.enqueue()
        def invalid(request, provider, cfg):
            result = response(request, provider)
            result['error'] = 'malformed error'
            return result
        self.drain(invalid)
        for lane in self.results(sid)['lanes'].values():
            self.assertEqual(lane['selection']['status'], 'failed')
            self.assertEqual(lane['selection']['result']['error'], 'malformed error')
            self.assertEqual(lane['selection']['error']['kind'], 'invalid_response')

    def test_interrupted_live_jev_reservation_blocks_unknown_paid_resumption(self):
        sid = self.enqueue()
        config = dict(self.config, mode='live', live_authorized=True, metered_cost_cap_usd=1)
        def terminate(request, provider, cfg):
            raise KeyboardInterrupt('worker terminated after reservation')
        with self.assertRaises(KeyboardInterrupt):
            engine.run_next(self.db, 'r', config, terminate)
        self.db.close()
        self.db = engine.open_store(self.path)
        job = next(j for j in self.results(sid)['jobs'] if j['status'] == 'interrupted')
        engine.resume_job(self.db, 'r', job['id'])
        self.drain(config=config)
        self.assertEqual([p for p, r, c in self.calls], ['codex'])
        self.assertEqual(self.results(sid)['lanes']['jev']['selection']['error']['kind'], 'unknown_metered_usage')

    def test_rejected_recording_is_preserved_for_inspection(self):
        sid = self.enqueue()
        request = models.build_request('selection', self.packet)
        saved = dict(response(request, 'jev'), execution_origin='mock')
        self.drain(config=dict(self.config, mode='recorded', recordings={'jev': {request['request_hash']: saved}}))
        self.assertEqual(self.results(sid)['lanes']['jev']['selection']['result'], saved)

    def test_unhandled_exception_cannot_persist_environment_credentials(self):
        sid = self.enqueue()
        def error(request, provider, cfg):
            raise RuntimeError('transport accidentally included TEST_SECRET')
        with patch.dict(os.environ, TYPESAFE_API_KEY='TEST_SECRET'):
            self.drain(error)
        inspected = self.results(sid)
        self.assertFalse('TEST_SECRET' in json.dumps(inspected), 'credential persisted in queue outcome')
        self.assertIn('[REDACTED]', inspected['lanes']['jev']['selection']['error']['message'])

    def test_raw_provider_accounting_cannot_persist_environment_credentials(self):
        sid = self.enqueue()
        def account(request, provider, cfg):
            result = response(request, provider)
            result['raw_usage']['accounting'] = {'secret': 'TEST_SECRET'}
            return result
        with patch.dict(os.environ, TYPESAFE_API_KEY='TEST_SECRET'):
            self.drain(account)
        inspected = self.results(sid)
        self.assertFalse('TEST_SECRET' in json.dumps(inspected), 'credential persisted in raw accounting')
        self.assertEqual(inspected['lanes']['jev']['selection']['result']['raw_usage']['accounting']['secret'], '[REDACTED]')

    def test_cross_run_and_provider_results_are_isolated(self):
        sid = self.enqueue()
        self.enqueue(run='other')
        self.drain(self.classifier({'jev': {'refund-approval': 'relevant'}}, {'jev': {'refund-approval': 'ambiguous'}}))
        self.assertEqual(self.results(sid)['lanes']['jev']['assessment']['answers'], {'refund-approval': 'ambiguous'})
        self.assertEqual(self.results(sid, 'other')['lanes']['jev']['selection']['status'], 'pending')
        self.assertEqual(self.results(sid)['findings'], [])
        self.assertTrue(all(j['result']['execution_origin'] == 'mock' for j in self.results(sid)['jobs'] if j['result']))


if __name__ == '__main__':
    unittest.main()
