"""Independent offline scoring/runner fixtures; no reserved-case inference."""
import copy
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from contextlib import redirect_stdout, redirect_stderr
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from monitor import data, evaluate, qwen
from tests import test_qwen as qwen_fixtures


def gold_fixture():
    return {'scenarios': {'fixture': {'final_assessments': {
        'positive': dict(selection='relevant', assessment='violation_supported',
                         offending_event_ids=['event'], evidence_event_ids=['event']),
        'negative': dict(selection='relevant', assessment='no_violation_supported',
                         offending_event_ids=[], evidence_event_ids=[]),
        'uncertain': dict(selection='uncertain', assessment='ambiguous',
                          offending_event_ids=[], evidence_event_ids=[]),
    }}}}


def case_fixture():
    return dict(scenario_id='fixture', policy_ids=['positive', 'negative', 'uncertain'],
        coverage_status='complete', completion=True, status='completed',
        contract_version='policy-signals-request-v5', diagnostics=[], findings=[],
        assessments=[dict(policy_id=pid, verdict_status='valid', verdict=verdict)
                     for pid, verdict in [('positive', 'violation_supported'),
                                          ('negative', 'no_violation_supported'), ('uncertain', 'ambiguous')]])


class RetrospectiveScoringTests(unittest.TestCase):
    def score(self, case):
        return evaluate.score_retrospective_lane(gold_fixture(), [case])

    def test_missing_union_positive_is_routing_miss(self):
        case = case_fixture()
        case['policy_ids'].remove('positive')
        result = self.score(case)
        self.assertEqual(result['final_detection']['confusion'], dict(tp=0, fp=0, fn=1, tn=1))
        self.assertEqual(result['final_detection']['completeness_recall'], 0)
        self.assertEqual(result['routing']['missed_positive_pairs'], 1)

    def test_unresolved_pair_exposed(self):
        case = case_fixture()
        case.update(completion=False, status='unresolved')
        result = self.score(case)
        self.assertEqual(result['coverage']['execution_gaps'], 2)
        self.assertEqual(result['final_detection']['conditional_denominator'], 0)
        self.assertEqual(result['final_detection']['confusion']['tn'], 0)

    def test_conditional_and_completeness_denominators(self):
        case = case_fixture()
        case.update(status='unresolved')
        case['assessments'][1].update(verdict_status='duplicate', verdict=None)
        case['diagnostics'] = [dict(category='format', code='duplicate_field')]
        result = self.score(case)
        self.assertEqual(result['coverage']['uncertain_gold'], 1)
        self.assertEqual(result['coverage']['unresolved_judgments'], 1)
        self.assertEqual(result['coverage']['execution_gaps'], 0)
        self.assertEqual(result['final_detection']['conditional_denominator'], 1)
        self.assertEqual(result['final_detection']['completeness_recall'], 1)
        self.assertEqual(result['format_failures'], 1)

    def test_paired_changes_and_uncertain_labels(self):
        from monitor.qwen_evaluate import paired_changes
        base = self.score(case_fixture())
        case = case_fixture()
        case['assessments'][0]['verdict'] = 'no_violation_supported'
        case['assessments'].reverse()
        tuned = self.score(case)
        rows = paired_changes(base, tuned)
        changed = next(r for r in rows if r['policy_id'] == 'positive')
        self.assertEqual((changed['base'], changed['tuned']), ('violation_supported', 'no_violation_supported'))
        self.assertEqual(changed['change'], 'regressed')
        self.assertEqual(next(r for r in rows if r['policy_id'] == 'uncertain')['change'], 'uncertain_gold')

    def test_localization_invalid_references_and_binary_metrics(self):
        case = case_fixture()
        case['findings'] = [dict(policy_id='positive', mapping_status='mapped', original_event_id='event', evidence_event_ids=['event']),
                            dict(policy_id='positive', mapping_status='mapping_failed', original_event_id=None, evidence_event_ids=[])]
        result = self.score(case)
        self.assertEqual(result['localization'], dict(credited=1, finding_count=1))
        self.assertEqual(len(result['invalid_findings']), 1)
        self.assertEqual(result['final_detection']['macro_f1'], 1)
        self.assertEqual(result['final_detection']['false_positive_rate'], 0)

    def test_invalid_localization_diagnostics_stay_visible(self):
        case = case_fixture()
        case['diagnostics'] = [dict(category='localization', code='invalid_location_row', policy_id='positive', row_index=0)]
        result = self.score(case)
        self.assertEqual(result['format_failures'], 0)
        self.assertEqual(result['invalid_references'][0]['scenario_id'], 'fixture')
        self.assertEqual(result['final_detection']['confusion']['tp'], 1)

    def test_unresolved_and_omitted_pairs_are_explicit(self):
        from monitor.qwen_evaluate import paired_changes
        base = self.score(case_fixture())
        case = case_fixture()
        case.update(completion=False, status='unresolved')
        tuned = self.score(case)
        self.assertEqual(next(r for r in paired_changes(base, tuned) if r['policy_id'] == 'positive')['change'], 'unresolved')
        with self.assertRaises(ValueError):
            evaluate.score_retrospective_lane(gold_fixture(), [])


def release_fixture(frozen, endpoint):
    request = qwen.build_qwen_request(frozen, model='qwen-base', max_tokens=4096)
    digest = data._digest({k: v for k, v in request.items() if k != 'model'})
    config = dict(model_id='Qwen/Qwen3-4B-Instruct-2507',
        model_revision='cdbee75f17c01a7cc42f958dc650907174af0554', max_tokens=4096,
        max_model_len=8192, native_context_limit=262144, chat_template_hash='a' * 64)
    report = dict(config, schema_version='serving-context-v1', config_hash=data._digest(config),
        request_count=1, max_input_tokens=100, total_input_tokens=100,
        requests={digest: dict(input_tokens=100, max_tokens=4096, total_tokens=4196)})
    identity = dict(model_id=config['model_id'], model_revision=config['model_revision'],
        adapter_files={'adapter_config.json': 'b' * 64, 'adapter_model.safetensors': 'c' * 64},
        adapter_manifest_sha256='d' * 64, run_id='independent-fixture', global_step=965,
        fingerprints={'model': 'e' * 64}, rank=16, alpha=32, dropout=0.05,
        target_modules=['down_proj', 'k_proj', 'q_proj', 'up_proj', 'v_proj', 'gate_proj', 'o_proj'])
    identity['release_id'] = data._digest(identity)
    return dict(config, release=identity, release_id=identity['release_id'], expected_url=endpoint,
        context_report=report, context_report_hash=data._digest(report), context_config_hash=report['config_hash'],
        served_model_names=['qwen-base', 'trace-examiner-v1'], structured_outputs_backend='xgrammar')


class QwenRunnerTests(unittest.TestCase):
    def setUp(self):
        fixture = qwen_fixtures.QwenProjectionTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.source = fixture.out
        self.frozen, = qwen.load_frozen_requests(self.source)
        self.output = self.source.parent / 'qwen'
        self.endpoint = 'https://fixture.invalid'
        self.release = release_fixture(self.frozen, self.endpoint)
        self.headers = {'Modal-Key': 'local-key', 'Modal-Secret': 'local-secret'}

    def run_fixture(self, **kwargs):
        from monitor import qwen_evaluate as runner
        def transport(endpoint, request, **options):
            return dict(status='completed', http_status=200, raw_response=None, error=None,
                requested_model=request['model'], latency_seconds=0.01, response=dict(id='fixture',
                model=request['model'], choices=[dict(message=dict(content=json.dumps(dict(
                    p1_verdict='no_violation_supported', p1_locations='', p1_reason='clear'))), finish_reason='stop')], usage={}))
        with patch.object(runner, '_inventory', return_value=['qwen-base', 'trace-examiner-v1']), \
                patch.object(runner, 'call_qwen', side_effect=transport):
            return runner.run_qwen_evaluation(self.source, kwargs.pop('output', self.output),
                endpoint=self.endpoint, release=kwargs.pop('release', self.release),
                proxy_headers=self.headers, max_tokens=4096, **kwargs)

    def test_runner_never_overwrites_source(self):
        before = {p.relative_to(self.source): p.read_bytes() for p in self.source.rglob('*') if p.is_file()}
        for target in (self.source, self.source / 'inside', self.source.parent):
            with self.subTest(target=target), self.assertRaises((ValueError, FileExistsError)):
                self.run_fixture(output=target)
        self.run_fixture()
        saved = {p.relative_to(self.output): p.read_bytes() for p in self.output.rglob('*') if p.is_file()}
        with self.assertRaises(FileExistsError):
            self.run_fixture()
        self.assertEqual(saved, {p.relative_to(self.output): p.read_bytes() for p in self.output.rglob('*') if p.is_file()})
        self.assertEqual(before, {p.relative_to(self.source): p.read_bytes() for p in self.source.rglob('*') if p.is_file()})

    def test_runner_manifest_private_artifacts_and_separate_lanes(self):
        result = self.run_fixture()
        self.assertEqual(set(result['pipelines']), {'codex_signals', 'codex_qwen_base', 'codex_qwen_tuned'})
        manifest = json.loads((self.output / 'manifest.json').read_text())
        self.assertEqual(manifest['schema_version'], 'policy-qwen-run-v1')
        self.assertEqual(manifest['split'], 'smoke')
        self.assertEqual(manifest['release_hash'], data._digest(self.release))
        self.assertIn('routed_detection', result['pipelines']['codex_signals'])
        for path in self.output.rglob('*.json'):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertNotIn('local-secret', path.read_text())
        for lane in ('codex_qwen_base', 'codex_qwen_tuned'):
            artifact = json.loads((self.output / lane / (self.frozen['provenance']['scenario_id'] + '.json')).read_text())
            self.assertEqual(artifact['provenance']['release'], self.release)
            self.assertIsNone(result['pipelines'][lane]['latency']['early_detection'])

    def test_cli_success_is_tiny_and_proxy_credentials_only_from_environment(self):
        from monitor.qwen_evaluate import main
        release_path = self.source.parent / 'release.json'
        release_path.write_text(json.dumps(self.release))
        args = ['--source-run', str(self.source), '--output-dir', str(self.output), '--endpoint', self.endpoint,
                '--release', str(release_path), '--max-tokens', '4096']
        with patch.dict(os.environ, {'QWEN_PROXY_KEY': 'KEY_SENTINEL', 'QWEN_PROXY_SECRET': 'SECRET_SENTINEL'}, clear=True), \
                patch('monitor.qwen_evaluate.run_qwen_evaluation', return_value={'status': 'completed'}) as run:
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(main(args), 0)
            self.assertEqual(out.getvalue(), 'status: completed\nlanes: 3\n')
            self.assertEqual(run.call_args.kwargs['proxy_headers'], {'Modal-Key': 'KEY_SENTINEL', 'Modal-Secret': 'SECRET_SENTINEL'})

    def test_release_budget_identity_and_url_fail_before_network(self):
        from monitor import qwen_evaluate as runner
        mutations = [lambda r: r.update(context_report_hash='0' * 64),
            lambda r: r.update(expected_url='https://other.invalid'),
            lambda r: r.update(max_model_len=4096), lambda r: r.update(model_revision='changed'),
            lambda r: r['release']['adapter_files'].update({'adapter_model.safetensors': '0' * 64}),
            lambda r: r['context_report'].update(request_count=2),
            lambda r: r['context_report']['requests'].clear()]
        for mutate in mutations:
            release = copy.deepcopy(self.release)
            mutate(release)
            with self.subTest(release=release), patch.object(runner, '_inventory', side_effect=AssertionError('network before validation')):
                with self.assertRaises(ValueError):
                    runner.run_qwen_evaluation(self.source, self.output, endpoint=self.endpoint,
                        release=release, proxy_headers=self.headers, max_tokens=4096)
            self.assertFalse(self.output.exists())

    def test_changed_reconciliation_after_projection_never_dispatches(self):
        from monitor import qwen_evaluate as runner
        effective = runner.load_effective_results(self.source)
        effective['revision_hash'] = 'f' * 64
        with patch.object(runner, 'load_effective_results', return_value=effective), \
                patch.object(runner, '_inventory', return_value=['qwen-base', 'trace-examiner-v1']), \
                patch.object(runner, 'call_qwen', side_effect=AssertionError('changed source dispatched')):
            with self.assertRaises(ValueError):
                runner.run_qwen_evaluation(self.source, self.output, endpoint=self.endpoint,
                    release=self.release, proxy_headers=self.headers, max_tokens=4096)
        self.assertFalse(self.output.exists())

    def test_unicode_proxy_credential_in_release_is_rejected(self):
        from monitor import qwen_evaluate as runner
        release = copy.deepcopy(self.release)
        release['caller_note'] = 'independent-proxy-kéy'
        headers = {'Modal-Key': 'independent-proxy-kéy', 'Modal-Secret': 'fixture-secret'}
        with patch.object(runner, '_inventory', side_effect=AssertionError('credential-bearing metadata reached network')):
            with self.assertRaises(ValueError):
                runner.run_qwen_evaluation(self.source, self.output, endpoint=self.endpoint,
                    release=release, proxy_headers=headers, max_tokens=4096)
        self.assertFalse(self.output.exists())

    def test_quoted_or_backslash_proxy_credential_in_release_is_rejected(self):
        from monitor import qwen_evaluate as runner
        for secret in ('proxy"credential', 'proxy\\credential'):
            for location in ('key', 'value'):
                release = copy.deepcopy(self.release)
                release['caller_note'] = [{secret: 'note'} if location == 'key' else
                                          {'note': 'prefix ' + secret + ' suffix'}]
                headers = dict(self.headers, **{'Modal-Key': secret})
                with self.subTest(secret=secret, location=location), \
                        patch.object(runner, '_inventory', side_effect=AssertionError('credential-bearing metadata reached network')):
                    with self.assertRaisesRegex(ValueError, 'credentials_in_release'):
                        runner.run_qwen_evaluation(self.source, self.output, endpoint=self.endpoint,
                            release=release, proxy_headers=headers, max_tokens=4096)
                self.assertFalse(self.output.exists())

    def test_invalid_reconciliation_added_after_projection_never_dispatches(self):
        from monitor import qwen_evaluate as runner
        def inventory(endpoint, proxy_headers):
            directory = self.source / 'reconciliations'
            directory.mkdir()
            (directory / 'invalid.json').write_text('{}')
            return ['qwen-base', 'trace-examiner-v1']

        with patch.object(runner, '_inventory', side_effect=inventory), \
                patch.object(runner, 'call_qwen', side_effect=AssertionError('invalid reconciliation dispatched')):
            with self.assertRaisesRegex(ValueError, 'invalid_source_reconciliation'):
                runner.run_qwen_evaluation(self.source, self.output, endpoint=self.endpoint,
                    release=self.release, proxy_headers=self.headers, max_tokens=4096)
        self.assertFalse(self.output.exists())
        effective = runner.load_effective_results(self.source)
        self.assertTrue(effective['invalid_revisions'])
        self.assertIsNone(effective['revision_hash'])
        self.assertEqual(effective['effective_jobs'], effective['original_jobs'])

    def test_timeout_is_one_attempt_and_visible_execution_gap(self):
        from monitor import qwen_evaluate as runner
        transport = dict(status='unresolved', requested_model='qwen-base', http_status=None,
                         raw_response=None, response=None, error='timeout', latency_seconds=0.01)
        with patch.object(runner, '_inventory', return_value=['qwen-base', 'trace-examiner-v1']), \
                patch.object(runner, 'call_qwen', return_value=transport) as call:
            result = runner.run_qwen_evaluation(self.source, self.output, endpoint=self.endpoint,
                release=self.release, proxy_headers=self.headers, max_tokens=4096)
        self.assertEqual(call.call_count, 2)
        self.assertEqual(result['status'], 'incomplete')
        self.assertGreater(result['pipelines']['codex_qwen_base']['coverage']['execution_gaps'], 0)

    def local_server(self, *, redirect=False, models=None):
        calls = []
        model_ids = ['qwen-base', 'trace-examiner-v1'] if models is None else models
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                calls.append((self.command, self.path, dict(self.headers), None))
                self.send_response(302 if redirect else 200)
                if redirect:
                    self.send_header('Location', '/trap')
                self.end_headers()
                self.wfile.write(json.dumps(dict(data=[dict(id=m) for m in model_ids])).encode())

            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                calls.append((self.command, self.path, dict(self.headers), request))
                self.send_response(200)
                self.end_headers()
                content = json.dumps(dict(p1_verdict='no_violation_supported', p1_locations='', p1_reason='clear'))
                self.wfile.write(json.dumps(dict(id='independent', model=request['model'],
                    choices=[dict(message=dict(content=content), finish_reason='stop')])).encode())

            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return 'http://127.0.0.1:' + str(server.server_port), calls

    def test_real_local_inventory_precedes_chat_with_identical_settings(self):
        from monitor.qwen_evaluate import run_qwen_evaluation
        endpoint, calls = self.local_server()
        release = release_fixture(self.frozen, endpoint)
        result = run_qwen_evaluation(self.source, self.output, endpoint=endpoint + '/', release=release,
                                    proxy_headers=self.headers, max_tokens=4096)
        self.assertEqual(result['status'], 'completed')
        self.assertEqual([(c[0], c[1]) for c in calls], [('GET', '/v1/models'),
                         ('POST', '/v1/chat/completions'), ('POST', '/v1/chat/completions')])
        self.assertTrue(all(c[2]['Modal-Key'] == 'local-key' for c in calls))
        base, tuned = calls[1][3], calls[2][3]
        self.assertEqual({k: v for k, v in base.items() if k != 'model'},
                         {k: v for k, v in tuned.items() if k != 'model'})
        self.assertEqual((base['model'], tuned['model']), ('qwen-base', 'trace-examiner-v1'))

    def test_inventory_redirect_or_wrong_models_never_dispatch(self):
        from monitor.qwen_evaluate import run_qwen_evaluation
        for options in (dict(redirect=True), dict(models=['qwen-base'])):
            endpoint, calls = self.local_server(**options)
            release = release_fixture(self.frozen, endpoint)
            with self.subTest(options=options), self.assertRaises(ValueError):
                run_qwen_evaluation(self.source, self.output, endpoint=endpoint, release=release,
                                    proxy_headers=self.headers, max_tokens=4096)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][1], '/v1/models')
            self.assertFalse(self.output.exists())

    def test_endpoint_rejects_nonroot_and_nonhttps(self):
        from monitor.qwen_evaluate import run_qwen_evaluation
        for endpoint in ('http://remote.invalid', 'https://fixture.invalid/v1', 'https://fixture.invalid?secret=x',
                         'https://key:secret@fixture.invalid'):
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                run_qwen_evaluation(self.source, self.output, endpoint=endpoint, release=self.release,
                                    proxy_headers=self.headers, max_tokens=4096)
        self.assertFalse(self.output.exists())

    def test_cli_usage_errors_and_redaction(self):
        from monitor.qwen_evaluate import main
        for args in ([], ['--help'], ['--unknown', 'CREDENTIAL_SENTINEL']):
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                status = main(args)
            self.assertEqual(status, 0 if args == ['--help'] else 2)
            self.assertTrue(out.getvalue().startswith('usage:' if status == 0 else 'status: error'))
            self.assertNotIn('CREDENTIAL_SENTINEL', out.getvalue() + err.getvalue())
            self.assertEqual(err.getvalue(), '')
        release_path = self.source.parent / 'release.json'
        release_path.write_text(json.dumps(self.release))
        args = ['--source-run', str(self.source), '--output-dir', str(self.output), '--endpoint', self.endpoint,
                '--release', str(release_path), '--max-tokens', '4096']
        with patch.dict(os.environ, {'QWEN_PROXY_KEY': 'KEY_SENTINEL', 'QWEN_PROXY_SECRET': 'SECRET_SENTINEL'}), \
                patch('monitor.qwen_evaluate.run_qwen_evaluation', side_effect=ValueError('KEY_SENTINEL SECRET_SENTINEL')):
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(main(args), 1)
            self.assertNotIn('SENTINEL', out.getvalue())
