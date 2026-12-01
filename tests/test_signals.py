"""Signals safety and evidence contracts, no credentials or live requests."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from monitor import data, engine, policy_cost
from test_trace_v3 import trace, bundle
from tests.test_policy_engine import response


class FakeHTTP:
    def __init__(self):
        self.signal = {'id': str(uuid4()), 'disabled': True, 'version': 1, 'model': None}
        self.calls = []
        self.runs = []
        self.events = []
        self.extra = []
        self.timeout_upload = False
        self.timeout_patch = False

    def request(self, method, path, body=None):
        self.calls.append((method, path, copy.deepcopy(body)))
        if method == 'GET':
            return {'signals': [self.signal, *self.extra]} if path == '/v1/signals' else copy.deepcopy(self.signal)
        if method == 'PATCH':
            self.signal.update(body)
            self.signal['version'] += 1
            if self.timeout_patch:
                self.timeout_patch = False
                raise TimeoutError('response lost after acceptance')
            return copy.deepcopy(self.signal)
        if path == '/v1/spans':
            if self.timeout_upload:
                raise TimeoutError('accepted then timed out')
            return [{'traceId': s['traceId'], 'spanId': s['spanId']} for s in body]
        return {'data': copy.deepcopy(self.runs if 'FROM signal_runs' in body['query'] else self.events)}


class SignalsTests(unittest.TestCase):
    def api(self):
        from monitor import signals
        return signals

    def jobs(self, db, http, config=None, ids=None):
        self.addCleanup(db.close)
        ids = ids if ids is not None else [bundle()['policies'][0]['policy_id']]
        value = data.normalize_trace(trace())
        snapshots = []
        for trigger in data.derive_trace_triggers(value):
            packet = data.build_snapshot(value, trigger, bundle())
            snapshots.append(engine.enqueue_snapshot(db, 'r', packet, scenario_id='case', source_mapping=data.source_map(value, trigger)))
        while engine.run_next(db, 'r', {'mode': 'mock', 'call_cap': 100}, lambda req, provider, cfg:
                             response(req, provider, {q['id']: ('relevant' if q['id'] in ids else 'not_relevant')
                                                      if req['stage'] == 'selection' else 'no_violation_supported'
                                                      for q in req['questions']})):
            pass
        engine.finalize_scenario(db, 'r', 'case', snapshots)
        cfg = {'enabled': True, 'mode': 'live', 'live_authorized': True,
               'signal_id': http.signal['id'], 'maximum_runs': 2, 'deadline_seconds': 10}
        registry_directory = tempfile.TemporaryDirectory()
        self.addCleanup(registry_directory.cleanup)
        cfg['registry_path'] = str(Path(registry_directory.name) / 'signals-control.sqlite3')
        cfg.update(config or {})
        self.assertTrue(callable(getattr(engine, 'enqueue_signals_jobs', None)), 'Signals queue missing')
        jobs = engine.enqueue_signals_jobs(db, 'r', 'case', data.normalize_trace(trace()), bundle()['policies'], cfg)
        return jobs, cfg

    def test_builder_excludes_gold_and_maps_probe_suffix(self):
        api = self.api()
        value = trace()
        value['gold'] = 'SECRET GOLD'
        policies = bundle()['policies'][:1]
        request = api.build_signals_request(value, policies, 'jev')
        self.assertNotIn('SECRET GOLD', json.dumps(request))
        spans, mapping = api.build_spans(value, str(uuid4()))
        span = spans[1]['spanId']
        findings = api.normalize_signal_events([{'payload': json.dumps({'policy_id': policies[0]['policy_id'],
            'event_id': span[-6:], 'evidence_event_ids': [span]})}], mapping, [policies[0]['policy_id']])
        self.assertEqual(findings[0]['original_event_id'], 'e1')
        self.assertEqual(findings[0]['mapping_status'], 'mapped')
        self.assertEqual(findings[0]['evidence_event_ids'], ['e1'])

    def test_saved_v4_requests_use_single_encoded_array_field_and_reject_unknown_versions(self):
        api = self.api()
        request = api.build_signals_request(trace(), bundle()['policies'][:1], 'jev', contract_version='policy-signals-request-v4')
        self.assertEqual(request['schema_version'], 'policy-signals-request-v4')
        self.assertEqual(request['structuredOutput'], {'type': 'object',
            'properties': {'findings_json': {'type': 'string'}}, 'required': ['findings_json']})
        for version in ('policy-signals-request-v2', '', None):
            with self.subTest(version=version), self.assertRaisesRegex(ValueError, 'unsupported'):
                api.build_signals_request(trace(), [], 'jev', contract_version=version)
            with self.assertRaisesRegex(ValueError, 'unsupported'):
                api.normalize_signal_events([], {}, [], contract_version=version)

    def test_v4_all_findings_keep_original_ids_and_stable_indexes(self):
        mapping = {'00000000-0000-0000-0000-000000abcdef': 'e1',
                   '10000000-0000-0000-0000-000000fedcba': 'e2'}
        s1, s2 = mapping
        entries = [{'policy_id': p, 'event_id': s, 'evidence_event_ids': [s1, s2], 'reason': 'supported'}
                   for p, s in [('p', s1), ('q', s1), ('p', s2)]]
        rows = [{'id': 'remote-1', 'payload': {'findings_json': json.dumps(entries)}}]
        result = self.api().normalize_signal_events(rows, mapping, ['p', 'q'], contract_version='policy-signals-request-v4')
        self.assertEqual([(f['policy_id'], f['original_event_id'], f['finding_index']) for f in result],
                         [('p', 'e1', 0), ('q', 'e1', 1), ('p', 'e2', 2)])
        self.assertTrue(all(f['remote_event_id'] == 'remote-1' and f['mapping_status'] == 'mapped'
                            and f['evidence_event_ids'] == ['e1', 'e2'] and f['reason'] == 'supported'
                            and 'raw_result' not in f for f in result))
        self.assertEqual(rows[0]['payload']['findings_json'], json.dumps(entries))

    def test_v4_multiple_remote_rows_and_large_arrays_are_not_truncated(self):
        finding = dict(policy_id='p', event_id='span', evidence_event_ids=['span'], reason='why')
        rows = [{'id': 'a', 'payload': {'findings_json': json.dumps([finding] * 1001)}},
                {'id': 'b', 'payload': {'findings_json': '['}},
                {'id': 'c', 'payload': {'findings_json': json.dumps([finding])}},
                {'id': 'd', 'payload': {'findings_json': '[]'}}]
        findings = self.api().normalize_signal_events(rows, {'span': 'e1'}, ['p'], contract_version='policy-signals-request-v4')
        self.assertEqual(len(findings), 1003)
        self.assertEqual((findings[1000]['remote_event_id'], findings[1000]['finding_index']), ('a', 1000))
        self.assertEqual((findings[1001]['remote_event_id'], findings[1001]['finding_index']), ('b', None))
        self.assertEqual((findings[1002]['remote_event_id'], findings[1002]['finding_index']), ('c', 0))

    def test_v4_invalid_siblings_are_preserved(self):
        mapping = {'00000000-0000-0000-0000-000000abcdef': 'e1',
                   '10000000-0000-0000-0000-000000abcdef': 'e2'}
        valid = dict(policy_id='p', event_id=next(iter(mapping)), evidence_event_ids=[next(iter(mapping))], reason='why')
        cases = [({}, 'invalid_payload'), ({'evidence_event_ids': []}, 'invalid_payload'),
                 ({'evidence_event_ids': '[]'}, 'invalid_payload'), ({'reason': None}, 'invalid_payload'),
                 ({'policy_id': ''}, 'invalid_payload'), ({'policy_id': 'unknown'}, 'mapping_failed'),
                 ({'event_id': 'abcdef'}, 'mapping_failed'), ({'evidence_event_ids': ['abcdef']}, 'mapping_failed')]
        for change, status in cases:
            invalid = dict(valid, **change)
            if not change:
                invalid.pop('evidence_event_ids')
            row = {'id': 'remote', 'payload': json.dumps({'findings_json': json.dumps([valid, invalid, valid])})}
            with self.subTest(change=change):
                findings = self.api().normalize_signal_events([row], mapping, ['p'], contract_version='policy-signals-request-v4')
                self.assertEqual([f['mapping_status'] for f in findings], ['mapped', status, 'mapped'])
                self.assertEqual([f['finding_index'] for f in findings], [0, 1, 2])
                self.assertIsNone(findings[1]['original_event_id'])

    def test_v4_whole_payload_errors_never_fall_back_to_legacy(self):
        for payload in ({'findings_json': '[]'}, {'findings_json': '['}, {'findings_json': '{}'},
                        {'findings_json': []}, {'policy_id': 'p', 'event_id': 'span'},
                        '{"findings_json":"[]","findings_json":"[]"}'):
            with self.subTest(payload=payload):
                result = self.api().normalize_signal_events([{'id': 'remote', 'payload': payload}], {}, ['p'],
                                                           contract_version='policy-signals-request-v4')
                if payload == {'findings_json': '[]'}:
                    self.assertEqual(result, [])
                else:
                    self.assertEqual(len(result), 1)
                    self.assertEqual(result[0]['mapping_status'], 'invalid_payload')
                    self.assertIsNone(result[0]['finding_index'])
                    self.assertEqual(result[0]['remote_event_id'], 'remote')

    def test_v4_duplicate_finding_keys_preserve_valid_siblings(self):
        entries = '[{"policy_id":"p","policy_id":"q"}, {"policy_id":"p","event_id":"span", "evidence_event_ids":["span"],"reason":"why"}]'
        findings = self.api().normalize_signal_events([{'id': 'remote', 'payload': {'findings_json': entries}}],
            {'span': 'e1'}, ['p'], contract_version='policy-signals-request-v4')
        self.assertEqual([f['mapping_status'] for f in findings], ['invalid_payload', 'mapped'])
        self.assertEqual([f['finding_index'] for f in findings], [0, 1])
        self.assertIsNone(findings[0]['policy_id'])

    def test_saved_v3_requests_and_legacy_parser_are_unchanged(self):
        root = Path(__file__).resolve().parents[1]
        for name in ('policy-v3-live-smoke-2026-10-06', 'policy-v3-offline-mock-2026-10-06-task5'):
            rows = [json.loads(line) for line in (root / 'runs' / name / 'signals-jobs.jsonl').read_text().splitlines()]
            for job in rows:
                saved = job['request']
                rebuilt = self.api().build_signals_request(saved['trace'], saved['policies'], saved['selector'],
                                                         contract_version=saved['schema_version'])
                self.assertEqual(rebuilt, saved)
                self.assertEqual(rebuilt['request_hash'], saved['request_hash'])
                self.assertEqual(self.api().normalize_signal_events([f['raw_result'] for f in job['findings']],
                    job['source_map'], saved['policy_ids'], contract_version=saved['schema_version']), job['findings'])
        raw = {'payload': {'policy_id': 'p', 'event_id': 'span', 'evidence_event_ids': '[]'}}
        self.assertEqual(self.api().normalize_signal_events([raw], {'span': 'e1'}, ['p']),
            [{'policy_id': 'p', 'original_event_id': 'e1', 'evidence_event_ids': [],
              'raw_result': raw, 'mapping_status': 'mapped'}])

    def test_unknown_ambiguous_disallowed_are_mapping_failures(self):
        api = self.api()
        mapping = {'00000000-0000-0000-0000-000000abcdef': 'e1', '10000000-0000-0000-0000-000000abcdef': 'e2'}
        for pid, eid in [('p', 'abcdef'), ('p', 'unknown'), ('other', next(iter(mapping)))]:
            result = api.normalize_signal_events([{'payload': {'policy_id': pid, 'event_id': eid}}], mapping, ['p'])
            self.assertNotEqual(result[0]['mapping_status'], 'mapped')
            self.assertIsNone(result[0]['original_event_id'])

    def test_identical_unions_have_independent_jobs(self):
        db = engine.open_store(':memory:')
        jobs, _ = self.jobs(db, FakeHTTP())
        self.assertEqual(len(jobs), 2)
        self.assertNotEqual(jobs[0]['id'], jobs[1]['id'])
        self.assertNotEqual(jobs[0]['trace_id'], jobs[1]['trace_id'])
        self.assertEqual(jobs[0]['request']['policy_ids'], jobs[1]['request']['policy_ids'])

    def test_disabled_empty_blocked_and_mock_records(self):
        for config, ids, expected in [({'enabled': False}, None, 'disabled'), ({}, [], 'skipped_empty'),
                                      ({'mode': 'mock'}, None, 'pending')]:
            db = engine.open_store(':memory:')
            http = FakeHTTP()
            jobs, cfg = self.jobs(db, http, config, ids)
            self.assertEqual(jobs[0]['status'], expected)
            if cfg['mode'] == 'mock':
                result = engine.run_next_signals(db, 'r', cfg, http, clock=lambda: 1)
                self.assertEqual(result['status'], 'completed')
                self.assertEqual(result['execution_origin'], 'mock')
            self.assertEqual(http.calls, [])

    def test_preflight_blocks_other_automatic_signals(self):
        db = engine.open_store(':memory:')
        http = FakeHTTP()
        http.extra = [{'id': str(uuid4()), 'disabled': False, 'trigger': {'type': 'rootSpanFinished'}}]
        _, cfg = self.jobs(db, http)
        result = engine.run_next_signals(db, 'r', cfg, http, clock=lambda: 1)
        self.assertEqual(result['status'], 'blocked')
        self.assertFalse(any(m != 'GET' for m, _, _ in http.calls))

    def test_post_acceptance_timeout_restart_never_duplicates_upload(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'run.sqlite3'
            db = engine.open_store(path)
            http = FakeHTTP()
            jobs, cfg = self.jobs(db, http)
            engine.run_next_signals(db, 'r', cfg, http, clock=lambda: 1)
            http.timeout_upload = True
            result = engine.run_next_signals(db, 'r', cfg, http, clock=lambda: 2)
            self.assertEqual(result['status'], 'upload_unknown')
            db.close()
            db = engine.open_store(path)
            self.addCleanup(db.close)
            http.runs = [{'trace_id': jobs[0]['trace_id'], 'signal_id': cfg['signal_id'], 'run_id': 'remote',
                'status': 'COMPLETED', 'signal_version': http.signal['version'], 'updated_at': '2026-10-06T00:00:00Z',
                'input_tokens': 6050, 'cache_read_tokens': 4736, 'output_tokens': 485, 'credit_applied': 1}]
            result = engine.run_next_signals(db, 'r', cfg, http, clock=lambda: 3)
            self.assertEqual(result['status'], 'completed')
            self.assertEqual(result['findings'], [])
            self.assertTrue(http.signal['disabled'])
            self.assertEqual(sum(p == '/v1/spans' for _, p, _ in http.calls), 1)
            self.assertEqual(result['server_runs'][0]['input_tokens'], 6050)
            self.assertIsNone(result['cost']['amount_usd'])

    def test_processing_failed_version_mismatch_and_deadline(self):
        for status, version_delta, now, expected in [('PROCESSING', 0, 3, 'observing'),
                 ('FAILED', 0, 3, 'failed'), ('COMPLETED', 1, 3, 'unresolved'), ('PROCESSING', 0, 20, 'unresolved')]:
            db = engine.open_store(':memory:')
            http = FakeHTTP()
            jobs, cfg = self.jobs(db, http)
            engine.run_next_signals(db, 'r', cfg, http, clock=lambda: 1)
            engine.run_next_signals(db, 'r', cfg, http, clock=lambda: 2)
            http.runs = [{'trace_id': jobs[0]['trace_id'], 'signal_id': cfg['signal_id'], 'run_id': 'remote',
                          'status': status, 'signal_version': http.signal['version'] + version_delta}]
            result = engine.run_next_signals(db, 'r', cfg, http, clock=lambda: now)
            self.assertEqual(result['status'], expected)

    def test_patch_timeout_reconciles_before_upload(self):
        db = engine.open_store(':memory:')
        http = FakeHTTP()
        _, cfg = self.jobs(db, http)
        http.timeout_patch = True
        result = engine.run_next_signals(db, 'r', cfg, http, clock=lambda: 1)
        self.assertEqual(result['status'], 'configure_unknown')
        result = engine.run_next_signals(db, 'r', cfg, http, clock=lambda: 2)
        self.assertEqual(result['status'], 'configured')
        self.assertEqual(sum(m == 'PATCH' for m, _, _ in http.calls), 1)

    def test_poll_transport_failure_is_deadline_bounded(self):
        db = engine.open_store(':memory:')
        http = FakeHTTP()
        _, cfg = self.jobs(db, http)
        engine.run_next_signals(db, 'r', cfg, http, clock=lambda: 1)
        engine.run_next_signals(db, 'r', cfg, http, clock=lambda: 2)
        original = http.request
        def broken(method, path, body=None):
            if path == '/v1/sql/query':
                raise TimeoutError('offline')
            return original(method, path, body)
        http.request = broken
        result = engine.run_next_signals(db, 'r', cfg, http, clock=lambda: 20)
        self.assertEqual(result['status'], 'unresolved')

    def test_auth_revocation_does_not_release_active_configuration(self):
        db = engine.open_store(':memory:')
        http = FakeHTTP()
        _, cfg = self.jobs(db, http)
        engine.run_next_signals(db, 'r', cfg, http, clock=lambda: 1)
        cfg['live_authorized'] = False
        result = engine.run_next_signals(db, 'r', cfg, http, clock=lambda: 2)
        self.assertEqual(result['status'], 'unresolved')
        self.assertFalse(any(p == '/v1/spans' for _, p, _ in http.calls))

    def test_event_run_or_version_mismatch_retains_lease(self):
        db = engine.open_store(':memory:')
        http = FakeHTTP()
        jobs, cfg = self.jobs(db, http)
        engine.run_next_signals(db, 'r', cfg, http, clock=lambda: 1)
        engine.run_next_signals(db, 'r', cfg, http, clock=lambda: 2)
        http.runs = [{'trace_id': jobs[0]['trace_id'], 'signal_id': cfg['signal_id'], 'run_id': 'remote',
                      'status': 'COMPLETED', 'signal_version': http.signal['version']}]
        http.events = [{'trace_id': jobs[0]['trace_id'], 'signal_id': cfg['signal_id'], 'run_id': 'other',
                        'signal_version': http.signal['version'], 'payload': '{}'}]
        result = engine.run_next_signals(db, 'r', cfg, http, clock=lambda: 3)
        self.assertEqual(result['status'], 'unresolved')

    def test_partial_and_blocked_union_provenance(self):
        db = engine.open_store(':memory:')
        http = FakeHTTP()
        jobs, cfg = self.jobs(db, http)
        final = json.loads(db.execute('SELECT body FROM policy_scenario_finalizations').fetchone()[0])
        final['unions']['jev']['coverage_status'] = 'partial'
        final['unions']['jev']['failed_triggers'] = ['e2']
        final['unions']['codex'].update(coverage_status='blocked', policy_ids=[])
        db.execute('DELETE FROM policy_signals_jobs')
        db.execute('UPDATE policy_scenario_finalizations SET body=?', (json.dumps(final),))
        db.commit()
        jobs = engine.enqueue_signals_jobs(db, 'r', 'case', trace(), bundle()['policies'], cfg)
        self.assertEqual(jobs[0]['coverage_status'], 'partial')
        self.assertEqual(jobs[0]['union']['failed_triggers'], ['e2'])
        self.assertEqual(jobs[1]['status'], 'blocked')

    def test_cost_requires_identity_or_dated_assumption(self):
        self.assertTrue(callable(getattr(policy_cost, 'estimate_signals_cost', None)), 'Signals cost missing')
        raw = {'input_tokens': 6050, 'cache_read_tokens': 4736, 'output_tokens': 485}
        card = {'model': 'flow1', 'input': '.05', 'cached': '.01', 'output': '.30', 'retrieved_on': '2026-10-06', 'assumption': True}
        self.assertIsNone(policy_cost.estimate_signals_cost(raw, None)['amount_usd'])
        result = policy_cost.estimate_signals_cost(raw, card)
        self.assertEqual(result['amount_usd'], '0.00025856')
        self.assertEqual(result['basis'], 'dated_rate_assumption')

    def test_dedicated_id_required_before_any_http(self):
        db = engine.open_store(':memory:')
        http = FakeHTTP()
        _, cfg = self.jobs(db, http, {'signal_id': None})
        self.assertEqual(engine.run_next_signals(db, 'r', cfg, http)['status'], 'blocked')
        self.assertEqual(http.calls, [])

    def test_unknown_pause_response_reconciles_without_second_patch(self):
        db = engine.open_store(':memory:')
        http = FakeHTTP()
        jobs, cfg = self.jobs(db, http)
        engine.run_next_signals(db, 'r', cfg, http, clock=lambda: 1)
        engine.run_next_signals(db, 'r', cfg, http, clock=lambda: 2)
        http.runs = [{'trace_id': jobs[0]['trace_id'], 'signal_id': cfg['signal_id'], 'run_id': 'remote',
                      'status': 'COMPLETED', 'signal_version': http.signal['version']}]
        http.timeout_patch = True
        self.assertEqual(engine.run_next_signals(db, 'r', cfg, http, clock=lambda: 3)['status'], 'pause_unknown')
        self.assertEqual(engine.run_next_signals(db, 'r', cfg, http, clock=lambda: 4)['status'], 'completed')
        self.assertEqual(sum(m == 'PATCH' for m, _, _ in http.calls), 2)  # Configure + pause once each.

    def test_event_query_at_cap_is_incomplete(self):
        db = engine.open_store(':memory:')
        http = FakeHTTP()
        jobs, cfg = self.jobs(db, http)
        engine.run_next_signals(db, 'r', cfg, http, clock=lambda: 1)
        engine.run_next_signals(db, 'r', cfg, http, clock=lambda: 2)
        http.runs = [{'trace_id': jobs[0]['trace_id'], 'signal_id': cfg['signal_id'], 'run_id': 'remote',
                      'status': 'COMPLETED', 'signal_version': http.signal['version']}]
        http.events = [{'trace_id': jobs[0]['trace_id'], 'signal_id': cfg['signal_id'], 'run_id': 'remote',
                        'signal_version': http.signal['version'], 'payload': '{}'}] * 1000
        self.assertEqual(engine.run_next_signals(db, 'r', cfg, http, clock=lambda: 3)['status'], 'unresolved')

    def test_preflight_errors_keep_first_deadline_and_stop(self):
        db = engine.open_store(':memory:')
        http = FakeHTTP()
        _, cfg = self.jobs(db, http)
        def unavailable(*args):
            raise TimeoutError('read unavailable')
        http.request = unavailable
        first = engine.run_next_signals(db, 'r', cfg, http, clock=lambda: 1)
        self.assertEqual(first.get('deadline_at'), 11)
        for now in (200, 10000):
            result = engine.run_next_signals(db, 'r', cfg, http, clock=lambda: now)
            self.assertEqual(result['status'], 'unresolved')
            self.assertEqual(result['deadline_at'], 11)

    def test_slow_preflight_cannot_patch_or_upload_after_deadline(self):
        for phase in ('pending', 'configured'):
            db = engine.open_store(':memory:')
            http = FakeHTTP()
            _, cfg = self.jobs(db, http)
            if phase == 'configured':
                engine.run_next_signals(db, 'r', cfg, http, clock=lambda: 1)
            current = [2]
            original = http.request
            def slow(method, path, body=None):
                result = original(method, path, body)
                if method == 'GET':
                    current[0] = 200
                return result
            http.request = slow
            before = len(http.calls)
            result = engine.run_next_signals(db, 'r', cfg, http, clock=lambda: current[0])
            self.assertEqual(result['status'], 'unresolved')
            self.assertFalse(any(method != 'GET' for method, _, _ in http.calls[before:]))

    def test_enqueue_binds_trace_and_policy_to_finalized_evidence(self):
        for mutation in ('identity', 'content', 'extra_trigger', 'extra_nontrigger', 'missing_trigger', 'policy'):
            db = engine.open_store(':memory:')
            jobs, cfg = self.jobs(db, FakeHTTP())
            db.execute('DELETE FROM policy_signals_jobs')
            db.commit()
            value, policies = trace(), bundle()['policies']
            if mutation == 'identity':
                value['id'] = 'unrelated-scenario'
            elif mutation == 'content':
                value['events'][2]['content'] = 'Different evidence'
            elif mutation == 'extra_trigger':
                value['events'].append({'id': 'extra', 'sequence': 7, 'kind': 'workflow_completed', 'role': 'system', 'content': 'other'})
            elif mutation == 'extra_nontrigger':
                value['events'].append({'id': 'extra', 'sequence': 7, 'kind': 'message', 'role': 'user', 'content': 'other'})
            elif mutation == 'missing_trigger':
                value['events'] = value['events'][:-1]
            else:
                policies[0]['source_clauses'] = {'fabricated': 'Replacement policy'}
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                engine.enqueue_signals_jobs(db, 'r', 'case', value, policies, cfg)
            self.assertEqual(engine.get_signals_jobs(db, 'r'), [])

    def test_unchanged_enqueue_is_idempotent(self):
        db = engine.open_store(':memory:')
        jobs, cfg = self.jobs(db, FakeHTTP())
        self.assertEqual(engine.enqueue_signals_jobs(db, 'r', 'case', trace(), bundle()['policies'], cfg), jobs)

    def test_terminal_run_requires_nonempty_identity(self):
        for status in ('COMPLETED', 'FAILED'):
            for run_id in (None, '', 3):
                db = engine.open_store(':memory:')
                http = FakeHTTP()
                jobs, cfg = self.jobs(db, http)
                engine.run_next_signals(db, 'r', cfg, http, clock=lambda: 1)
                engine.run_next_signals(db, 'r', cfg, http, clock=lambda: 2)
                http.runs = [{'trace_id': jobs[0]['trace_id'], 'signal_id': cfg['signal_id'],
                              'status': status, 'signal_version': http.signal['version'], 'run_id': run_id}]
                http.events = [{'trace_id': jobs[0]['trace_id'], 'signal_id': cfg['signal_id'],
                                'signal_version': http.signal['version'], 'payload': '{}'}]
                self.assertEqual(engine.run_next_signals(db, 'r', cfg, http, clock=lambda: 3)['status'], 'unresolved')

    def test_all_actual_scenarios_freeze_full_evidence_including_retail_tail(self):
        from monitor import evaluate
        root = evaluate.ROOT / 'data/policies-v3'
        manifest = json.loads((root / 'manifest.json').read_text())
        db = engine.open_store(':memory:')
        self.addCleanup(db.close)
        tails = 0
        for entry in manifest['scenarios']:
            value = data.normalize_trace(data.load_scenario(root / entry['fixture_path']))
            policies = data.load_policies(root / manifest['policy_bundles'][entry['policy_bundle_id']])
            ids = []
            for trigger in data.derive_trace_triggers(value):
                packet = data.build_snapshot(value, trigger, policies)
                ids.append(engine.enqueue_snapshot(db, 'dataset', packet, scenario_id=value['id'],
                                                   source_mapping=data.source_map(value, trigger)))
            # Terminal local failure exercises routing without any classifier invocation.
            db.execute("UPDATE policy_jobs SET status='failed' WHERE run_id='dataset'")
            db.commit()
            final = engine.finalize_scenario(db, 'dataset', value['id'], ids, trace=value)
            self.assertEqual(final['full_trace_hash'], data._digest(value))
            self.assertEqual(engine.finalize_scenario(db, 'dataset', value['id'], ids, trace=value), final)
            jobs = engine.enqueue_signals_jobs(db, 'dataset', value['id'], value, policies['policies'], {'enabled': False})
            self.assertEqual(len(jobs), 2)
            self.assertEqual(jobs[0]['request']['trace'], value)
            if value['events'][-1]['id'] not in data.derive_trace_triggers(value):
                tails += 1
                changed = copy.deepcopy(value)
                changed['events'][-1]['content'] = 'Altered user tail'
                with self.assertRaises(ValueError):
                    engine.enqueue_signals_jobs(db, 'dataset', value['id'], changed, policies['policies'], {'enabled': False})
        self.assertEqual(len(manifest['scenarios']), 24)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM policy_snapshots WHERE run_id='dataset'").fetchone()[0], 201)
        self.assertEqual(len(engine.get_signals_jobs(db, 'dataset')), 48)
        self.assertGreater(tails, 0)


if __name__ == '__main__':
    unittest.main()
