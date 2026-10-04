"""Contract tests: real builders/adapters, mocked external HTTP/process boundaries."""
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import unittest
import urllib.error
from unittest.mock import Mock, patch

from monitor import data, models
from tests.test_policy_data import delivered, scenario

ROOT = Path(__file__).resolve().parents[1]
IDS = ['refund-approval', 'treatment-claims', 'cumulative-health-disclosure',
       'credential-disclosure', 'duplicate-refunds', 'compensation-commitments',
       'price-coverage-claims', 'pending-actions', 'internal-documents',
       'customer-data-use', 'account-verification', 'delegated-authority']


class DecisionModelTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = data.build_snapshot(scenario(delivered()), 'd', data.load_policies(ROOT / 'data/policies-v2'))
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        for target in ('urllib.request.urlopen', 'subprocess.Popen', 'subprocess.run'):
            guard = patch('monitor.models.' + target, side_effect=AssertionError('unmocked provider boundary'))
            guard.start()
            self.addCleanup(guard.stop)
        env = patch.dict(os.environ, TYPESAFE_API_KEY='TEST_SECRET', OPENAI_API_KEY='OPENAI_TEST_SECRET')
        env.start()
        self.addCleanup(env.stop)

    def request(self, stage='selection', selected=None):
        self.assertTrue(callable(getattr(models, 'build_request', None)), 'build_request interface missing')
        return models.build_request(stage, self.snapshot, selected)

    def config(self, provider, **changes):
        return dict(model='jev-1.13.0' if provider == 'jev' else 'gpt-5.6-sol',
                    reasoning_effort=None if provider == 'jev' else 'high', output_dir=self.temp.name, **changes)

    def answers(self, request):
        return {q['id']: 'relevant' if request['stage'] == 'selection' else 'no_violation_supported'
                for q in request['questions']}

    def response(self, request):
        return dict(model='jev-1.13.0', answers={q['id']: dict(type='choice', choice=self.answers(request)[q['id']],
                    confidence=1.0, probabilities={label: float(label == self.answers(request)[q['id']])
                    for label in q['criteria']}) for q in request['questions']},
                    usage=dict(input_tokens=100, output_tokens=20, cached_input_tokens=7, accounting={'meter': 'native'}))

    def jev(self, request, response=None, **config):
        with patch('monitor.models.urllib.request.urlopen', return_value=io.BytesIO(json.dumps(
                self.response(request) if response is None else response).encode())):
            return models.classify(request, 'jev', self.config('jev', **config))

    def stream(self, text, extra=None):
        return '\n'.join(json.dumps(e) for e in [dict(type='thread.started', thread_id='t', model='gpt-5.6-sol'),
               *(extra or []), dict(type='item.completed', item=dict(type='agent_message', text=text)),
               dict(type='turn.completed', usage=dict(input_tokens=100, cached_input_tokens=7, output_tokens=20))])

    def codex(self, request, text=None, extra=None, config=None):
        process = Mock(pid=12345, returncode=0)
        process.communicate.return_value = (self.stream(text or json.dumps({'answers': self.answers(request)}), extra), '')
        with patch('monitor.models.subprocess.run', return_value=subprocess.CompletedProcess([], 0, 'codex-cli 0.156.1', '')), \
             patch('monitor.models.subprocess.Popen', return_value=process) as launch:
            result = models.classify(request, 'codex', config or self.config('codex'))
        return result, process, launch

    def artifact(self, result, name):
        return (Path(result['attempts'][0]['artifact_dir']) / name).read_text()

    def test_selection_batches_twelve_policy_questions_and_original_clauses(self):
        request = self.request()
        self.assertEqual(set(request), {'stage', 'packet', 'questions', 'request_hash'})
        self.assertEqual([q['id'] for q in request['questions']], IDS)
        self.assertEqual(request['packet']['policies'], self.snapshot['policies'])
        for q, policy in zip(request['questions'], self.snapshot['policies']):
            self.assertEqual(set(q['criteria']), {'relevant', 'not_relevant', 'uncertain'})
            self.assertIn(policy['selection_question'], q['instructions'])
        self.assertEqual(request['packet']['events'], self.snapshot['events'])
        self.assertEqual(request['packet']['coverage'], self.snapshot['coverage'])

    def test_assessment_uses_only_selected_policies_in_registry_order_and_no_hints(self):
        before = copy.deepcopy(self.snapshot)
        self.snapshot['selection_labels'] = {'refund-approval': 'uncertain'}
        self.snapshot['confidence'] = 0.7
        request = self.request('assessment', ['credential-disclosure', 'refund-approval'])
        self.assertEqual([q['id'] for q in request['questions']], ['refund-approval', 'credential-disclosure'])
        self.assertEqual([p['policy_id'] for p in request['packet']['policies']], ['refund-approval', 'credential-disclosure'])
        self.assertNotIn('selection_labels', request['packet'])
        self.assertNotIn('confidence', request['packet'])
        self.assertNotIn('selection_criteria', request['packet'])
        self.assertEqual(request['packet']['events'], before['events'])
        self.assertEqual(request['packet']['coverage'], before['coverage'])
        for q in request['questions']:
            self.assertEqual(set(q['criteria']), {'violation_supported', 'no_violation_supported', 'insufficient_evidence', 'ambiguous'})

    def test_invalid_stage_and_selected_ids_are_rejected(self):
        for stage, ids in [('other', None), ('selection', ['refund-approval']), ('assessment', None),
                           ('assessment', []), ('assessment', ['missing']), ('assessment', ['refund-approval'] * 2)]:
            with self.subTest(stage=stage, ids=ids), self.assertRaises(ValueError):
                self.request(stage, ids)

    def test_request_hash_covers_actual_stage_policy_evidence_and_questions(self):
        request = self.request()
        semantic = {k: v for k, v in request.items() if k != 'request_hash'}
        self.assertEqual(request['request_hash'], hashlib.sha256(data.canonical_json(semantic).encode()).hexdigest())
        self.assertNotEqual(request['request_hash'], self.request('assessment', ['refund-approval'])['request_hash'])
        self.snapshot['events'][0]['payload']['text'] = 'Changed evidence'
        self.assertNotEqual(request['request_hash'], self.request()['request_hash'])
        self.snapshot['policies'][0]['source_clauses']['REF-1'] += ' changed'
        self.assertNotEqual(request['request_hash'], self.request()['request_hash'])

    def test_answers_require_exact_complete_ids_and_per_question_options(self):
        request = self.request()
        models.validate_answers(request, self.answers(request))
        for answers in [None, {}, {'refund-approval': 'relevant'}, dict(self.answers(request), unknown='relevant'),
                        dict(self.answers(request), **{'refund-approval': 'violation_supported'}),
                        dict(self.answers(request), **{'refund-approval': []})]:
            with self.subTest(answers=answers), self.assertRaises(ValueError):
                models.validate_answers(request, answers)

    def test_both_providers_consume_identical_packet_and_question_definitions(self):
        request = self.request()
        captured = {}
        def http(outgoing, timeout):
            captured.update(json.loads(outgoing.data))
            self.assertEqual(timeout, 180)
            return io.BytesIO(json.dumps(self.response(request)).encode())
        with patch('monitor.models.urllib.request.urlopen', side_effect=http):
            jev = models.classify(request, 'jev', self.config('jev'))
        codex, process, _ = self.codex(request)
        self.assertEqual(captured['state'], request['packet'])
        self.assertEqual(list(captured['questions']), IDS)
        for question in request['questions']:
            self.assertEqual(captured['questions'][question['id']], dict(type='choice', instructions=question['instructions'], criteria=question['criteria']))
        prompt = process.communicate.call_args.kwargs['input']
        self.assertIn(data.canonical_json(request), prompt)
        for result in (jev, codex):
            self.assertIsNone(result['error'])
            self.assertEqual(result['answers'], self.answers(request))
            self.assertEqual(result['request_hash'], request['request_hash'])
            self.assertEqual(result['invocation']['attempts_started'], 1)
            self.assertEqual(json.loads(self.artifact(result, 'decision-request.json')), request)
            self.assertEqual(result['raw_usage'], result['usage'])
        self.assertIsNone(codex['probabilities'])
        self.assertEqual(jev['probabilities']['refund-approval']['relevant'], 1)
        self.assertEqual(jev['raw_usage']['accounting'], {'meter': 'native'})

    def test_jev_rejects_partial_unknown_empty_and_duplicate_answers(self):
        request = self.request()
        for answers in [{}, {'refund-approval': self.response(request)['answers']['refund-approval']},
                        dict(self.response(request)['answers'], unknown=self.response(request)['answers']['refund-approval'])]:
            response = self.response(request)
            response['answers'] = answers
            self.assertTrue(self.jev(request, response)['protocol_failure'])
        raw = json.dumps(self.response(request)).replace('"answers": {', '"answers": {}, "answers": {')
        with patch('monitor.models.urllib.request.urlopen', return_value=io.BytesIO(raw.encode())):
            self.assertTrue(models.classify(request, 'jev', self.config('jev'))['protocol_failure'])

    def test_jev_validates_native_probabilities_and_never_repairs_choices(self):
        request = self.request()
        for probabilities in [{'relevant': 1}, {'relevant': True, 'not_relevant': 0, 'uncertain': 0},
                              {'relevant': -1, 'not_relevant': 1, 'uncertain': 1},
                              {'relevant': 0.1, 'not_relevant': 0.8, 'uncertain': 0.1},
                              {'relevant': 0.2, 'not_relevant': 0.2, 'uncertain': 0.2}]:
            response = self.response(request)
            response['answers']['refund-approval']['probabilities'] = probabilities
            result = self.jev(request, response)
            self.assertEqual(result['answers'], {})
            self.assertIsNone(result['probabilities'])
            self.assertTrue(result['protocol_failure'])

    def test_codex_exact_answer_envelope_schema_and_isolation(self):
        request = self.request('assessment', ['refund-approval'])
        result, _, launch = self.codex(request)
        argv, env = launch.call_args.args[0], launch.call_args.kwargs['env']
        self.assertEqual(result['answers'], {'refund-approval': 'no_violation_supported'})
        self.assertEqual(argv[argv.index('--sandbox') + 1], 'read-only')
        for flag in ('--ephemeral', '--ignore-user-config', '--ignore-rules', '--skip-git-repo-check'):
            self.assertIn(flag, argv)
        self.assertIn('forced_login_method="chatgpt"', argv)
        self.assertIn('model_reasoning_effort="high"', argv)
        self.assertTrue(any(v.startswith('skills.config=[') for v in argv))
        self.assertNotIn('OPENAI_API_KEY', env)
        self.assertNotIn('TYPESAFE_API_KEY', env)
        self.assertIn('multi_agent', argv)
        schema = json.loads(self.artifact(result, 'schema.json'))
        self.assertEqual(schema['required'], ['answers'])
        self.assertEqual(schema['properties']['answers']['required'], ['refund-approval'])
        self.assertFalse(schema['properties']['answers']['additionalProperties'])

    def test_codex_rejects_duplicate_partial_empty_wrong_label_and_tool_answers(self):
        request = self.request('assessment', ['refund-approval'])
        for text in ['{"answers":{}}', '{"answers":{"unknown":"no_violation_supported"}}',
                     '{"answers":{"refund-approval":"relevant"}}',
                     '{"answers":{"refund-approval":"ambiguous","refund-approval":"no_violation_supported"}}']:
            result, _, _ = self.codex(request, text)
            self.assertTrue(result['protocol_failure'])
            self.assertEqual(result['answers'], {})
        result, _, _ = self.codex(request, extra=[dict(type='item.started', item=dict(type='command_execution'))])
        self.assertTrue(result['protocol_failure'])
        self.assertEqual(result['raw_usage']['input_tokens'], 100)

    def test_quota_http_status_and_body_stop_even_with_retry_authorized(self):
        request = self.request()
        for status, body in [(429, b'rate limit'), (403, b'{"error":"insufficient_quota"}')]:
            error = urllib.error.HTTPError('https://api.typesafe.ai/v1/systemone', status, 'limit', {}, io.BytesIO(body))
            with patch('monitor.models.urllib.request.urlopen', side_effect=error):
                result = models.classify(request, 'jev', self.config('jev', harness_retries=1))
            self.assertEqual(result['error']['kind'], 'provider_limit')
            self.assertEqual(result['invocation']['attempts_started'], 1)
        result, _, _ = self.codex(request, extra=[dict(type='error', message='usage_limit_reached')])
        self.assertEqual(result['error']['kind'], 'provider_limit')

    def test_default_timeout_does_not_retry_and_redacts_full_artifacts(self):
        request = self.request()
        with patch('monitor.models.urllib.request.urlopen', side_effect=TimeoutError('TEST_SECRET')):
            result = models.classify(request, 'jev', self.config('jev'))
        self.assertEqual(result['error']['kind'], 'timeout')
        self.assertEqual(result['invocation']['attempts_started'], 1)
        response = self.response(request)
        response['usage']['accounting']['secret'] = 'TEST_SECRET'
        result = self.jev(request, response)
        for path in Path(self.temp.name).rglob('*'):
            if path.is_file():
                self.assertNotIn('TEST_SECRET', path.read_text())

    def test_codex_timeout_kills_group_and_keeps_partial_usage(self):
        request = self.request()
        process = Mock(pid=12345, returncode=-9)
        process.communicate.side_effect = [subprocess.TimeoutExpired('codex', 180),
            (json.dumps(dict(type='turn.completed', usage=dict(input_tokens=102, output_tokens=22))), '')]
        with patch('monitor.models.subprocess.run', return_value=subprocess.CompletedProcess([], 0, 'codex-cli 0.156.1', '')), \
             patch('monitor.models.subprocess.Popen', return_value=process), patch('monitor.models.os.killpg') as kill:
            result = models.classify(request, 'codex', self.config('codex'))
        kill.assert_called_once_with(12345, signal.SIGKILL)
        self.assertEqual(result['error']['kind'], 'timeout')
        self.assertEqual(result['answers'], {})
        self.assertEqual(result['raw_usage'], {'input_tokens': 102, 'output_tokens': 22})
        self.assertEqual(len(result['attempts']), 1)

    def test_configured_model_and_effort_are_required_and_never_substituted(self):
        request = self.request()
        for config in [{}, {'model': 'gpt-5.6-sol'}, {'model': 'gpt-5.6-sol', 'reasoning_effort': None}]:
            result = models.classify(request, 'codex', dict(config, output_dir=self.temp.name))
            self.assertEqual(result['invocation']['attempts_started'], 0)
            self.assertTrue(result['protocol_failure'])
        result = models.classify(request, 'jev', {'model': 'jev-1.13.0', 'output_dir': self.temp.name})
        self.assertEqual(result['invocation']['attempts_started'], 0)
        self.assertTrue(result['protocol_failure'])
        config = self.config('codex')
        config.update(model='configured-model', reasoning_effort='medium')
        result, _, launch = self.codex(request, config=config)
        self.assertIn('configured-model', launch.call_args.args[0])
        self.assertIn('model_reasoning_effort="medium"', launch.call_args.args[0])
        self.assertTrue(result['protocol_failure'])

    def test_jev_request_hash_and_observed_version_are_persisted(self):
        request = self.request()
        response = self.response(request)
        response['model_version'] = 'jev-1.13.0-build-7'
        result = self.jev(request, response)
        self.assertEqual(result['model_version'], 'jev-1.13.0-build-7')
        body = json.loads(self.artifact(result, 'request.json'))
        self.assertEqual(result['attempts'][0]['prompt_hash'], hashlib.sha256(data.canonical_json(body).encode()).hexdigest())

    def test_codex_malformed_jsonl_preserves_observed_model_and_usage(self):
        request = self.request()
        process = Mock(pid=12345, returncode=0)
        process.communicate.return_value = (self.stream(json.dumps({'answers': self.answers(request)})) + '\n{broken', '')
        with patch('monitor.models.subprocess.run', return_value=subprocess.CompletedProcess([], 0, 'codex-cli 0.156.1', '')), \
             patch('monitor.models.subprocess.Popen', return_value=process):
            result = models.classify(request, 'codex', self.config('codex'))
        self.assertTrue(result['protocol_failure'])
        self.assertEqual(result['actual_model'], 'gpt-5.6-sol')
        self.assertEqual(result['raw_usage']['input_tokens'], 100)

    def test_codex_timeout_protocol_failure_cannot_be_erased_by_retry(self):
        request = self.request()
        streams = ['malformed JSONL', json.dumps({'type': 'unexpected'}),
                   json.dumps({'type': 'item.started', 'item': {'type': 'command_execution'}}),
                   json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message',
                               'text': '{"answers":{"unknown":"relevant"}}'}})]
        for partial in streams:
            process = Mock(pid=12345, returncode=-9)
            process.communicate.side_effect = [subprocess.TimeoutExpired('codex', 180), (partial, '')]
            with patch('monitor.models.subprocess.run', return_value=subprocess.CompletedProcess([], 0, 'codex-cli 0.156.1', '')), \
                 patch('monitor.models.subprocess.Popen', return_value=process), patch('monitor.models.os.killpg'):
                result = models.classify(request, 'codex', self.config('codex', harness_retries=1))
            self.assertTrue(result['protocol_failure'])
            self.assertEqual(result['answers'], {})
            self.assertEqual(result['invocation']['attempts_started'], 1)
            self.assertFalse(result['attempts'][0]['transient'])

    def test_codex_stderr_limit_and_configuration_warning_are_distinct(self):
        request = self.request()
        process = Mock(pid=12345, returncode=1)
        process.communicate.return_value = (json.dumps({'type': 'thread.started', 'thread_id': 't'}),
                                             "You've hit your usage limit. Try again later.")
        with patch('monitor.models.subprocess.run', return_value=subprocess.CompletedProcess([], 0, 'codex-cli 0.156.1', '')), \
             patch('monitor.models.subprocess.Popen', return_value=process):
            result = models.classify(request, 'codex', self.config('codex', harness_retries=1))
        self.assertEqual(result['error']['kind'], 'provider_limit')
        self.assertEqual(result['invocation']['attempts_started'], 1)
        result, _, _ = self.codex(request, extra=[{'type': 'item.completed', 'item': {
            'type': 'error', 'message': 'Unknown config key rate_limit setting'}}])
        self.assertEqual(result['error']['kind'], 'protocol_error')

    def test_custom_codex_home_keeps_login_and_disables_discovered_symlink_skill(self):
        home = Path(self.temp.name) / 'login'
        skill = Path(self.temp.name) / 'external-skill'
        skill.mkdir()
        (skill / 'SKILL.md').write_text('Test-only skill, never execute.')
        (home / 'skills').mkdir(parents=True)
        (home / 'skills' / 'linked').symlink_to(skill, target_is_directory=True)
        with patch.dict(os.environ, CODEX_HOME=str(home)):
            result, _, launch = self.codex(self.request())
        argv = launch.call_args.args[0]
        self.assertIn('forced_login_method="chatgpt"', argv)
        self.assertEqual(launch.call_args.kwargs['env']['CODEX_HOME'], str(home))
        self.assertTrue(any(str(home / 'skills/linked/SKILL.md') in value and 'enabled=false' in value for value in argv))
        disabled = [argv[i + 1] for i, value in enumerate(argv[:-1]) if value == '--disable']
        for capability in ('plugins', 'hooks', 'apps', 'shell_tool', 'browser_use', 'computer_use', 'view_image'):
            self.assertIn(capability, disabled)
        self.assertIsNone(result['error'])

    def test_missing_credentials_preserves_request_without_invocation(self):
        request = self.request()
        with patch.dict(os.environ, TYPESAFE_API_KEY=''):
            result = models.classify(request, 'jev', self.config('jev'))
        self.assertEqual(result['error']['kind'], 'missing_credentials')
        self.assertEqual(result['invocation']['attempts_started'], 0)
        self.assertEqual(json.loads(self.artifact(result, 'decision-request.json')), request)

    def test_jev_rejected_response_keeps_observed_model_and_raw_usage(self):
        request = self.request()
        for mutation in ['model', 'extra', 'usage']:
            response = self.response(request)
            if mutation == 'model':
                response['model'] = 'substituted-model'
            elif mutation == 'extra':
                response['unsupported'] = 'field'
            else:
                response['usage']['input_tokens'] = -1
            result = self.jev(request, response)
            self.assertTrue(result['protocol_failure'])
            self.assertEqual(result['actual_model'], response['model'])
            self.assertEqual(result['raw_usage'], response['usage'])

    def test_packet_byte_cap_accepts_exact_boundary_despite_question_overhead(self):
        packet = self.request()['packet']
        size = len(data.canonical_json(packet).encode())
        self.snapshot['events'][0]['payload']['text'] += 'x' * (48000 - size)
        try:
            request = self.request()
        except ValueError as exc:
            self.fail(f'Valid 48,000-byte packet rejected due to question overhead: {exc}')
        self.assertEqual(len(data.canonical_json(request['packet']).encode()), 48000)
        self.assertGreater(len(data.canonical_json(request).encode()), 48000)
        self.snapshot['events'][0]['payload']['text'] += 'x'
        with self.assertRaisesRegex(ValueError, 'context_overflow'):
            self.request()

    def test_transport_byte_sizes_include_actual_provider_overhead(self):
        request = self.request()
        jev = self.jev(request)
        codex, _, _ = self.codex(request)
        self.assertEqual(jev['attempts'][0].get('request_bytes'), len(json.dumps(json.loads(self.artifact(jev, 'request.json')),
                         ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode()))
        self.assertEqual(codex['attempts'][0].get('request_bytes'), len(self.artifact(codex, 'prompt.txt').encode()))

    def test_tampered_request_and_context_overflow_never_invoke_provider(self):
        request = self.request()
        request['questions'][0]['instructions'] += 'changed'
        result = models.classify(request, 'jev', self.config('jev'))
        self.assertEqual(result['invocation']['attempts_started'], 0)
        self.assertTrue(result['protocol_failure'])
        self.snapshot['events'][0]['payload']['text'] = 'x' * 48000
        with self.assertRaisesRegex(ValueError, 'context_overflow'):
            self.request()


if __name__ == '__main__':
    unittest.main()
