"""API contract: artifact inspection is read-only; execution requires explicit POST."""
import asyncio
from contextlib import closing
import copy
import json
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

from monitor import app, evaluate, models
from tests.test_policy_engine import response

ROOT = Path(__file__).resolve().parents[1]


async def request(application, method, path, body=None, headers=()):
    messages, delivered, done = [], False, asyncio.Event()
    async def receive():
        nonlocal delivered
        if not delivered:
            delivered = True
            return {'type': 'http.request', 'body': json.dumps(body).encode() if body else b'', 'more_body': False}
        await done.wait()
        return {'type': 'http.disconnect'}
    async def send(message):
        messages.append(message)
        if message['type'] == 'http.response.body' and not message.get('more_body', False):
            done.set()
    route, _, query = path.partition('?')
    await application({'type': 'http', 'asgi': {'version': '3.0'}, 'method': method, 'path': route,
        'raw_path': route.encode(), 'query_string': query.encode(), 'root_path': '', 'scheme': 'http',
        'http_version': '1.1', 'headers': [(b'content-type', b'application/json'), *headers],
        'server': ('127.0.0.1', 8000), 'client': ('127.0.0.1', 1234)}, receive, send)
    status = next(m['status'] for m in messages if m['type'] == 'http.response.start')
    raw = b''.join(m.get('body', b'') for m in messages if m['type'] == 'http.response.body')
    return status, json.loads(raw)


class PolicyAPITests(unittest.TestCase):
    def setUp(self):
        # These fake-live fixtures model the day of the frozen rate verification.
        # A calendar rollover must not turn replay/inspection tests into rate-guard tests.
        protocol = evaluate._read(ROOT / 'evals/policy-v2-protocol.json')
        verified_on = evaluate.date.fromisoformat(protocol['rate_verification']['jev']['verified_on'])
        clock = patch.object(evaluate, 'date')
        clock.start().today.return_value = verified_on
        self.addCleanup(clock.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.manager = app.JobManager(Path(self.temp.name), ROOT)
        self.application = app.create_app(self.manager)

    def http(self, method, path, body=None, headers=()):
        return asyncio.run(request(self.application, method, path, body, headers))

    def recording(self):
        protocol = evaluate._read(ROOT / 'evals/policy-v2-protocol.json')
        protocol['execution'].update(live_authorized=True, call_cap=100, metered_cost_cap_usd=1)
        def fake(req, provider, config):
            answers = {'refund-approval': 'relevant'} if req['stage'] == 'selection' else {'refund-approval': 'violation_supported'}
            result = response(req, provider, answers)
            result['actual_model'] = result['model']
            result['attempts'][0].update(usage=result['usage'], wall_seconds=.2)
            return result
        with patch.object(models, 'classify', side_effect=fake):
            evaluate.run_evaluation(protocol, 'smoke', self.manager.runs / 'original')
        return protocol

    # Break caught: GET accidentally dispatches, or retains v1 policy inputs/routes.
    def test_inspection_exposes_twelve_source_mapped_policies_without_dispatch(self):
        with patch.object(models, 'classify', side_effect=AssertionError('GET dispatched')):
            status, policies = self.http('GET', '/api/policies')
            self.assertEqual(status, 200)
            self.assertEqual(len(policies['policies']), 12)
            self.assertIn('source_text', policies['policies'][0])
            status, scenarios = self.http('GET', '/api/scenarios')
            self.assertEqual(status, 200)
            self.assertEqual(len(scenarios), 50)
            self.assertEqual(self.http('GET', '/api/runs'), (200, []))
            self.assertEqual(self.http('GET', '/api/benchmarks')[0], 404)
            self.assertEqual(self.http('GET', '/api/investigations/unknown')[0], 404)

    # Break caught: archived schema is read as v2, or inspector mutates archive bytes.
    def test_unsupported_archives_are_preserved_and_path_traversal_rejected(self):
        path = self.manager.runs / 'archive'
        path.mkdir()
        (path / 'manifest.json').write_text('{"mode":"oracle"}')
        original = (path / 'manifest.json').read_bytes()
        status, result = self.http('GET', '/api/runs/archive')
        self.assertEqual(status, 400)
        self.assertIn('unsupported archived', result['detail'])
        self.assertEqual((path / 'manifest.json').read_bytes(), original)
        self.assertEqual(self.http('GET', '/api/runs')[1][0]['supported'], False)
        with self.assertRaisesRegex(ValueError, 'unknown'):
            self.manager.get_run('../archive')

    # Break caught: any authorization/cap bypass can start live provider work.
    def test_live_post_requires_explicit_authorization_and_nonzero_caps(self):
        for authorized, calls, usd in ((False, 10, 1), (True, 0, 1), (True, 10, 0), (True, -1, 1)):
            body = {'scenario_id': 's001', 'mode': 'live', 'live_authorized': authorized,
                    'call_cap': calls, 'metered_cost_cap_usd': usd}
            with patch.object(models, 'classify', side_effect=AssertionError('disabled live dispatched')):
                self.assertEqual(self.http('POST', '/api/runs', body)[0], 400)
        self.assertEqual(self.http('POST', '/api/runs', {'scenario_id':'s001','mode':'live'},
                         [(b'origin', b'https://evil.test')])[0], 403)
        self.assertEqual(self.http('GET', '/api/runs')[1], [])

    def test_live_authorization_and_call_cap_are_not_coerced(self):
        for fields in ({'live_authorized':'true'}, {'call_cap':True}, {'metered_cost_cap_usd':True}):
            body = {'scenario_id':'s001','mode':'live','live_authorized':True,'call_cap':10,'metered_cost_cap_usd':1, **fields}
            with patch('monitor.app.Thread'):
                self.assertEqual(self.http('POST','/api/runs',body)[0], 422)

    def test_recorded_hash_validation_uses_current_question_contract(self):
        self.recording()
        original = models.build_request
        def changed(stage, snapshot, selected_policy_ids=None):
            req = original(stage, snapshot, selected_policy_ids)
            req['questions'][0]['instructions'] += ' Changed contract.'
            req['request_hash'] = evaluate._hash({k:v for k,v in req.items() if k != 'request_hash'})
            return req
        with patch.object(models,'build_request',side_effect=changed):
            self.assertEqual(self.http('POST','/api/runs',{'scenario_id':'s001','mode':'recorded','source_run_id':'original'})[0],400)

    def test_snapshot_provenance_map_is_validated_and_database_is_required(self):
        self.recording()
        maps_path = self.manager.runs / 'original/source-maps.jsonl'
        maps = evaluate._read_jsonl(maps_path)
        original = copy.deepcopy(maps)
        row = next(row for row in maps if 's001-e01' in row['source_map'].values())
        row['source_map']['e0001'] = 'wrong-original-id'
        evaluate._jsonl(maps_path, maps)
        self.assertEqual(self.http('GET','/api/runs/original?scenario_id=s001')[0],400)
        evaluate._jsonl(maps_path, original)
        db = self.manager.runs / 'original/run.sqlite3'
        db.rename(db.with_suffix('.held'))
        self.assertEqual(self.http('GET','/api/runs/original?scenario_id=s001')[0],400)

    # Break caught: read uses RAM-only results, loses snapshot evidence, or starts calls.
    def test_saved_replay_reads_durable_snapshots_jobs_sources_and_metrics(self):
        self.recording()
        before = {p: p.read_bytes() for p in (self.manager.runs / 'original').rglob('*') if p.is_file()}
        with patch.object(models, 'classify', side_effect=AssertionError('inspection dispatched')):
            status, run = self.http('GET', '/api/runs/original?scenario_id=s001')
        self.assertEqual(status, 200)
        self.assertEqual(run['scenario_id'], 's001')
        self.assertEqual(len(run['snapshots']), 1)
        snapshot = run['snapshots'][0]
        self.assertEqual(snapshot['trigger']['id'], snapshot['snapshot']['cutoff']['event_id'])
        self.assertEqual(len(snapshot['lanes']['jev']['policies']), 12)
        self.assertTrue(snapshot['jobs'])
        self.assertTrue(snapshot['source_map'])
        self.assertTrue(snapshot['findings'])
        self.assertEqual(snapshot['measurements']['jev']['selection']['cost']['amount_usd'], '0.0000042')
        self.assertEqual(snapshot['measurements']['jev']['selection']['request_count'], 1)
        self.assertEqual(run['metrics']['schema_version'], 'policy-metrics-v2')
        self.assertTrue(all(p.read_bytes() == content for p, content in before.items()))

    # Break caught: recorded POST calls providers, drops original usage, accepts mock/hash drift.
    def test_explicit_recorded_post_replays_exact_hashes_without_credentials(self):
        self.recording()
        done = Event()
        original_finish = self.manager._finish
        def finish(*args):
            original_finish(*args)
            done.set()
        with patch.object(self.manager, '_finish', side_effect=finish), patch.object(models, 'classify', side_effect=AssertionError('recorded called provider')):
            status, started = self.http('POST', '/api/runs', {'scenario_id':'s001','mode':'recorded','source_run_id':'original'})
            self.assertEqual(status, 200)
            self.assertTrue(done.wait(10))
        run = self.manager.get_run(started['run_id'])
        self.assertEqual(run['status'], 'completed', run)
        self.assertEqual(run['mode'], 'recorded')
        self.assertEqual(run['metrics']['providers']['jev']['dispatch']['selection'], 0)
        self.assertEqual(run['metrics']['providers']['jev']['pipeline']['cost']['new_spend_usd'], '0')
        self.assertGreater(float(run['metrics']['providers']['jev']['pipeline']['cost']['amount_usd']), 0)
        self.assertEqual(run['snapshots'][0]['lanes']['jev']['assessment']['result']['timing']['total_seconds'], .2)
        self.assertEqual(run['original_run_metrics']['scenario_count'], 4)
        self.assertEqual(run['original_run_metrics'], evaluate._read(self.manager.runs / 'original/metrics.json'))
        saved = evaluate._read_jsonl(self.manager.runs / 'original/snapshots.jsonl')
        saved[0]['jobs'][0]['request_hash'] = 'wrong'
        evaluate._jsonl(self.manager.runs / 'original/snapshots.jsonl', saved)
        self.assertEqual(self.http('POST', '/api/runs', {'scenario_id':'s001','mode':'recorded','source_run_id':'original'})[0], 400)

    # Break caught: concurrent POSTs evade one active job, or restart silently resumes.
    def test_single_active_job_and_explicit_live_run_are_durable(self):
        with patch('monitor.app.Thread'):
            status, first = self.http('POST', '/api/runs', {'scenario_id':'s001','mode':'live',
                'live_authorized':True,'call_cap':10,'metered_cost_cap_usd':1})
            self.assertEqual(status, 200)
            self.assertEqual(self.http('POST', '/api/runs', {'scenario_id':'s002','mode':'live',
                'live_authorized':True,'call_cap':10,'metered_cost_cap_usd':1})[0], 409)
        reopened = app.JobManager(self.manager.runs, ROOT)
        self.assertEqual(reopened.get_run(first['run_id'])['status'], 'interrupted')

    # Break caught: polling an in-progress file write permanently loses the run.
    def test_active_manifest_write_is_pending_but_corrupt_archive_is_an_error(self):
        with patch('monitor.app.Thread'):
            started = self.manager.start_run('s001', 'live', live_authorized=True, call_cap=10, metered_cost_cap_usd=1)
        path = self.manager.runs / started['run_id']
        path.mkdir()
        (path / 'manifest.json').write_text('{')
        status, pending = self.http('GET', '/api/runs/' + started['run_id'])
        self.assertEqual(status, 200)
        self.assertEqual(pending['status'], 'running')
        self.assertEqual(pending['snapshots'], [])
        self.manager._finish(started['run_id'], 'failed', {'scenario_id':'s001','mode':'live'})
        self.assertEqual(self.http('GET', '/api/runs/' + started['run_id'])[0], 400)

    # Break caught: a stale recorded selector makes completed live work fail or
    # attaches a recording's measurements to a fresh live run.
    def test_live_post_ignores_populated_or_invalid_recorded_source(self):
        self.recording()
        for source in ('original', 'does-not-exist'):
            with self.subTest(source=source):
                done = Event()
                original_finish = self.manager._finish
                def finish(*args):
                    original_finish(*args)
                    done.set()
                def fake(req, provider, config):
                    result = response(req, provider)
                    result['actual_model'] = result['model']
                    result['attempts'][0].update(usage=result['usage'], wall_seconds=.2)
                    return result
                with patch.object(self.manager, '_finish', side_effect=finish), patch.object(models, 'classify', side_effect=fake):
                    status, started = self.http('POST', '/api/runs', {'scenario_id':'s001', 'mode':'live',
                        'source_run_id':source, 'live_authorized':True, 'call_cap':4, 'metered_cost_cap_usd':1})
                    self.assertEqual(status, 200)
                    self.assertTrue(done.wait(10))
                run = self.manager.get_run(started['run_id'])
                self.assertEqual(run['status'], 'completed', run.get('error'))
                self.assertEqual(run['mode'], 'live')
                self.assertIsNone(run['source_run_id'])
                self.assertIsNone(run['original_run_metrics'])
                self.assertEqual(run['metrics']['providers']['jev']['dispatch']['selection'], 1)
                self.assertFalse((self.manager.runs / started['run_id'] / 'original-run-manifest.json').exists())

    # Break caught: a source-map publication in progress stops inspection/polls;
    # the same bytes in a completed archive must remain a visible error.
    def test_partial_active_source_map_recovers_and_completed_corruption_is_rejected(self):
        self.recording()
        body = {'scenario_id':'s001', 'mode':'live', 'source_run_id':None}
        with closing(self.manager._db()) as db, db:
            db.execute("INSERT INTO jobs VALUES ('original','running',?)", (json.dumps(body),))
        maps_path = self.manager.runs / 'original/source-maps.jsonl'
        original = maps_path.read_text()
        maps_path.write_text('{"snapshot_id":')
        status, pending = self.http('GET', '/api/runs/original?scenario_id=s001')
        self.assertEqual(status, 200)
        self.assertEqual(pending['status'], 'running')
        self.assertIsNone(pending['metrics'])
        maps_path.write_text(original)
        status, recovered = self.http('GET', '/api/runs/original?scenario_id=s001')
        self.assertEqual(status, 200)
        self.assertEqual(len(recovered['snapshots']), 1)
        self.manager._finish('original', 'completed', body)
        maps_path.write_text('{"snapshot_id":')
        self.assertEqual(self.http('GET', '/api/runs/original?scenario_id=s001')[0], 400)

    # Break caught: missing scheduled snapshots are silently omitted while saved
    # aggregate metrics imply a complete archive (including another scenario).
    def test_missing_snapshot_is_allowed_only_during_active_construction(self):
        self.recording()
        path = self.manager.runs / 'original'
        manifest = evaluate._read(path / 'manifest.json')
        missing = next(row['snapshot_id'] for row in manifest['schedule'] if row['scenario_id'] == 's001')
        import sqlite3
        with closing(sqlite3.connect(path / 'run.sqlite3')) as db, db:
            db.execute('DELETE FROM policy_snapshots WHERE run_id=? AND snapshot_id=?', ('original', missing))
        for scenario in ('s001', 's002'):
            status, error = self.http('GET', '/api/runs/original?scenario_id=' + scenario)
            self.assertEqual(status, 400)
            self.assertIn('incomplete', error['detail'])
        body = {'scenario_id':'s001', 'mode':'live', 'source_run_id':None}
        with closing(self.manager._db()) as db, db:
            db.execute("INSERT INTO jobs VALUES ('original','running',?)", (json.dumps(body),))
        status, partial = self.http('GET', '/api/runs/original?scenario_id=s001')
        self.assertEqual(status, 200)
        self.assertEqual(partial['status'], 'running')
        self.assertEqual(partial['snapshots'], [])
        self.manager._finish('original', 'interrupted', body)
        self.assertEqual(self.http('GET', '/api/runs/original?scenario_id=s001')[0], 400)



class QwenFailureInspectionTests(unittest.TestCase):
    def test_runner_failures_are_inspectable_with_valid_sibling_scenarios(self):
        from monitor import qwen, qwen_evaluate as runner, data
        from tests.test_qwen import QwenProjectionTests
        from tests.test_qwen_evaluate import release_fixture
        for failure, reason in [('model_identity', 'clear'), ('invalid_reason', {'private': 'PRIVATE_REASON'}),
                                ('invalid_reason', ['PRIVATE_REASON']), ('invalid_reason', 42),
                                ('invalid_reason', True)]:
            with self.subTest(failure=failure, reason=reason):
                fixture = QwenProjectionTests()
                fixture.scenario_ids = ('independent', 'valid-sibling')
                fixture.setUp()
                self.addCleanup(fixture.doCleanups)
                frozen = qwen.load_frozen_requests(fixture.out)
                release = release_fixture(frozen[0], 'https://fixture.invalid')
                report = release['context_report']
                for item in frozen:
                    body = qwen.build_qwen_request(item, model='qwen-base', max_tokens=4096)
                    digest = data._digest({k:v for k,v in body.items() if k != 'model'})
                    report['requests'][digest] = dict(input_tokens=100, max_tokens=4096, total_tokens=4196)
                report.update(request_count=len(report['requests']), total_input_tokens=100 * len(report['requests']))
                release['context_report_hash'] = data._digest(report)
                calls = 0
                def transport(endpoint, request, **kwargs):
                    nonlocal calls
                    bad = calls % 2 == 0
                    calls += 1
                    model = request['model']
                    if bad and failure == 'model_identity':
                        model = 'trace-examiner-v1' if model == 'qwen-base' else 'qwen-base'
                    content = json.dumps(dict(p1_verdict='violation_supported', p1_locations='E1|E1',
                        p1_reason=reason if bad else 'clear'))
                    return dict(status='completed', requested_model=request['model'], raw_response='PRIVATE_RAW',
                        response=dict(model=model, choices=[dict(finish_reason='stop', message=dict(content=content))]))
                output = fixture.out.parent / 'failure-saved'
                with patch.object(runner, '_inventory', return_value=list(runner.MODELS.values())), \
                        patch.object(runner, 'call_qwen', side_effect=transport):
                    metrics = runner.run_qwen_evaluation(fixture.out, output, endpoint='https://fixture.invalid',
                        release=release, proxy_headers={'Authorization': 'fixture-secret'}, max_tokens=4096)
                manager = app.JobManager(fixture.out.parent, ROOT)
                try:
                    view = manager.get_run(output.name, 'independent')
                except ValueError as error:
                    self.fail('supported runner failure must remain inspectable: ' + str(error))
                for lane, model in runner.MODELS.items():
                    job = next(j for j in view['retrospective_jobs'] if j['lane'] == lane)
                    self.assertIn(failure, [d['code'] for d in job['diagnostics']])
                    saved = evaluate._read(output / lane / 'independent.json')
                    self.assertEqual(saved['requested_model'], model)
                    if failure == 'model_identity':
                        self.assertEqual(job['status'], 'unresolved')
                        self.assertTrue(all(a['verdict'] is None for a in job['assessments']))
                        self.assertEqual(job['findings'], [])
                        pairs = [p for p in metrics['pipelines'][lane]['pairs'] if p['scenario_id'] == 'independent']
                        self.assertTrue(all(p['correct'] is None for p in pairs))
                        for mutation in [dict(requested_model=saved['model']), dict(requested_model=None),
                                         dict(status='completed'), dict(diagnostics=[]),
                                         dict(assessments=[dict(policy_id='chosen', verdict='violation_supported', verdict_status='valid')]),
                                         dict(findings=[dict(policy_id='chosen', mapping_status='mapped', original_event_id='call-z')])]:
                            evaluate._write(output / lane / 'independent.json', {**saved, **mutation})
                            with self.assertRaises(ValueError):
                                manager.get_run(output.name, 'independent')
                        evaluate._write(output / lane / 'independent.json', saved)
                    else:
                        self.assertIsNone(job['assessments'][0]['reason'])
                        self.assertIsNone(job['findings'][0]['reason'])
                        self.assertEqual(job['findings'][0]['original_event_id'], 'call-z')
                        self.assertEqual(json.loads(saved['raw_output'])['p1_reason'], reason)
                        tampered = copy.deepcopy(saved)
                        tampered['assessments'][0]['reason'] = {'private': 'PRIVATE_REASON'}
                        evaluate._write(output / lane / 'independent.json', tampered)
                        with self.assertRaises(ValueError):
                            manager.get_run(output.name, 'independent')
                        evaluate._write(output / lane / 'independent.json', saved)
                self.assertNotIn('PRIVATE_', json.dumps(view))
                sibling = manager.get_run(output.name, 'valid-sibling')
                self.assertTrue(all(j['status'] == 'completed' for j in sibling['retrospective_jobs']
                                    if j['lane'] in runner.MODELS))
                self.assertTrue(all(j['findings'][0]['reason'] == 'clear' for j in sibling['retrospective_jobs']
                                    if j['lane'] in runner.MODELS))


class QwenSavedAPITests(unittest.TestCase):
    """Independent temporary artifacts only; no experiment or network execution."""
    def setUp(self):
        from tests import test_qwen as fixtures
        from tests.test_qwen_evaluate import release_fixture
        from monitor import qwen, data
        fixture = fixtures.QwenProjectionTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.source = fixture.out
        self.manager = app.JobManager(self.source.parent, ROOT)
        self.application = app.create_app(self.manager)
        self.output = self.source.parent / 'qwen-saved'
        self.output.mkdir()
        self.frozen, = qwen.load_frozen_requests(self.source)
        self.release = release_fixture(self.frozen, 'https://fixture.invalid')
        self.release.update(private_path='PRIVATE_METADATA', Authorization='PRIVATE_CREDENTIAL')
        config = dict(endpoint='https://fixture.invalid', max_tokens=4096, temperature=0,
                      response_format='json_schema', structured_outputs_backend='xgrammar', retries=0)
        body = qwen.build_qwen_request(self.frozen, model='qwen-base', max_tokens=4096)
        self.manifest = dict(schema_version='policy-qwen-run-v1', source_run=str(self.source), split='smoke',
            source_manifest_hash=self.frozen['provenance']['manifest_hash'],
            source_jobs_hash=self.frozen['provenance']['source_jobs_hash'], source_revision_hash=None,
            release=self.release, release_hash=data._digest(self.release), config=config, config_hash=data._digest(config),
            request_hashes=[data._digest({k:v for k,v in body.items() if k!='model'})],
            frozen_hashes=[self.frozen['frozen_hash']],
            lanes=['codex_signals','codex_qwen_base','codex_qwen_tuned'],
            provenance_basis='caller-supplied release; inventory names are not server hash attestation')
        evaluate._write(self.output/'manifest.json', self.manifest)
        bound = copy.deepcopy(self.frozen); bound['release'] = self.release
        bound['frozen_hash'] = data._digest({k:v for k,v in bound.items() if k!='frozen_hash'})
        for lane, model in [('codex_qwen_base','qwen-base'),('codex_qwen_tuned','trace-examiner-v1')]:
            artifact = qwen.normalize_qwen_response(dict(status='unresolved', error='timeout',
                raw_response='PRIVATE_RAW', requested_model=model), bound)
            (self.output/lane).mkdir()
            evaluate._write(self.output/lane/'independent.json', artifact)
        case = dict(scenario_id='independent',policy_ids=['chosen'],coverage_status='complete',completion=False,
                    status='unresolved',contract_version='policy-signals-request-v5',assessments=[],findings=[],diagnostics=[])
        score = evaluate.score_retrospective_lane(evaluate._read(self.source/'gold.json'),[case])
        self.metrics = dict(schema_version='policy-qwen-metrics-v1', status='incomplete',
            pipelines={lane:copy.deepcopy(score) for lane in self.manifest['lanes']},paired_changes=[],
            manifest_hash=data._digest(self.manifest))
        evaluate._write(self.output/'metrics.json',self.metrics)

    def http(self, path):
        return asyncio.run(request(self.application,'GET',path))

    def test_three_read_only_lanes_preserve_trace_ids_and_exclude_private_artifacts(self):
        from monitor import qwen, qwen_evaluate
        before={p:p.read_bytes() for root in (self.source,self.output) for p in root.rglob('*') if p.is_file()}
        with patch.object(qwen,'call_qwen',side_effect=AssertionError('reader dispatched')), \
             patch.object(qwen_evaluate,'run_qwen_evaluation',side_effect=AssertionError('reader ran')):
            status, view=self.http('/api/runs/qwen-saved')
            self.assertEqual(status,200)
            self.assertEqual(list(view['lane_metadata']),self.manifest['lanes'])
            self.assertTrue(all(lane['retrospective'] for lane in view['lane_metadata'].values()))
            self.assertTrue(view['read_only'])
            self.assertEqual(view['source_run_id'],'frozen')
            self.assertEqual(view['status'],'incomplete')
            self.assertEqual([e['id'] for e in view['trace']['events']],['call-z','result-a','answer','tail'])
            self.assertEqual(view['retrospective_jobs'][1]['status'],'unresolved')
            self.assertGreater(view['pipelines']['codex_qwen_base']['coverage']['execution_gaps'],0)
            self.assertEqual(view['pipelines']['codex_qwen_base']['final_detection']['conditional_denominator'],0)
            self.assertIn('localization',view['pipelines']['codex_qwen_base'])
            self.assertIn('caller-supplied',view['manifest']['provenance_basis'])
            serialized=json.dumps(view)
            for private in ['PRIVATE_METADATA','PRIVATE_CREDENTIAL','PRIVATE_RAW',str(self.source),'raw_response','adapter_path']:
                self.assertNotIn(private,serialized)
            self.assertEqual(self.http('/api/policy-bundles?run_id=qwen-saved')[0],200)
            listing=self.http('/api/runs')[1]
            self.assertTrue(next(row for row in listing if row['id']=='qwen-saved')['supported'])
            self.assertEqual(self.http('/api/runs/qwen-saved/codex_qwen_base/independent.json')[0],404)
        self.assertEqual(before,{p:p.read_bytes() for root in (self.source,self.output) for p in root.rglob('*') if p.is_file()})
        self.assertEqual(self.manager.get_run('frozen')['manifest']['schema_version'],'policy-run-v3')
        with self.assertRaises(ValueError):
            self.manager._recording('qwen-saved','independent')

    def test_changed_source_or_manifest_or_unknown_schema_is_rejected(self):
        original=(self.output/'manifest.json').read_bytes()
        for field,value in [('source_manifest_hash','bad'),('source_run','/private/secret'),
                            ('schema_version','unknown'),('lanes',['jev'])]:
            with self.subTest(field=field):
                evaluate._write(self.output/'manifest.json',{**self.manifest,field:value})
                self.assertEqual(self.http('/api/runs/qwen-saved')[0],400)
        (self.output/'manifest.json').write_bytes(original)
        evaluate._write(self.output/'metrics.json',{**self.metrics,'manifest_hash':'wrong'})
        self.assertEqual(self.http('/api/runs/qwen-saved')[0],400)

    def test_missing_case_is_unresolved_and_symlink_case_is_rejected(self):
        case=self.output/'codex_qwen_base/independent.json'
        case.unlink()
        status,view=self.http('/api/runs/qwen-saved')
        self.assertEqual(status,200)
        job=next(j for j in view['retrospective_jobs'] if j['lane']=='codex_qwen_base')
        self.assertEqual(job['status'],'unresolved')
        self.assertEqual(job['diagnostics'][0]['code'],'missing_saved_case')
        case.symlink_to(self.source/'manifest.json')
        self.assertEqual(self.http('/api/runs/qwen-saved')[0],400)

    def test_private_fields_inside_metrics_and_symlink_manifest_are_not_served(self):
        score=self.metrics['pipelines']['codex_qwen_base']
        score['coverage']['Authorization']='PRIVATE_CREDENTIAL'
        score['pairs'][0]['raw_response']='PRIVATE_RAW'
        evaluate._write(self.output/'metrics.json',self.metrics)
        status,view=self.http('/api/runs/qwen-saved')
        self.assertEqual(status,200)
        self.assertNotIn('PRIVATE_',json.dumps(view))
        manifest=self.output/'manifest.json'
        manifest.unlink(); manifest.symlink_to(self.source/'manifest.json')
        self.assertEqual(self.http('/api/runs/qwen-saved')[0],400)

    def test_incomplete_archive_without_metrics_and_changed_case_binding(self):
        (self.output/'metrics.json').unlink()
        status,view=self.http('/api/runs/qwen-saved')
        self.assertEqual(status,200)
        self.assertEqual(view['status'],'incomplete')
        self.assertIsNone(view['metrics'])
        case=self.output/'codex_qwen_base/independent.json'
        artifact=evaluate._read(case);artifact['provenance']['frozen_hash']='changed'
        evaluate._write(case,artifact)
        self.assertEqual(self.http('/api/runs/qwen-saved')[0],400)

    def test_dangling_metrics_symlink_is_rejected(self):
        metrics=self.output/'metrics.json';metrics.unlink()
        metrics.symlink_to(self.output/'does-not-exist.json')
        self.assertEqual(self.http('/api/runs/qwen-saved')[0],400)

    def test_containers_under_public_metric_fields_are_rejected(self):
        mutations = [
            (('format_failures',), {'Authorization': 'PRIVATE_NESTED_MARKER'}),
            (('format_failures',), 'PRIVATE_NESTED_MARKER'),
            (('coverage', 'execution_gaps'), True),
            (('coverage', 'fraction'), ['PRIVATE_NESTED_MARKER']),
            (('final_detection', 'confusion', 'tp'), {'raw_response': 'PRIVATE_NESTED_MARKER'}),
            (('pairs', 0, 'gold'), {'Authorization': 'PRIVATE_NESTED_MARKER'}),
            (('pairs', 0, 'selected'), 'PRIVATE_NESTED_MARKER'),
            (('localized_findings',), [dict(event_ids=[{'Authorization': 'PRIVATE_NESTED_MARKER'}])]),
            (('localized_findings',), [dict(event_ids=[42])]),
            (('latency',), dict(request_processing_seconds=dict(p50_seconds=['PRIVATE_NESTED_MARKER']))),
        ]
        for keys, value in mutations:
            with self.subTest(keys=keys):
                metrics = copy.deepcopy(self.metrics)
                row = metrics['pipelines']['codex_qwen_base']
                for key in keys[:-1]:
                    row = row[key]
                row[keys[-1]] = value
                evaluate._write(self.output/'metrics.json', metrics)
                status, view = self.http('/api/runs/qwen-saved')
                self.assertEqual(status, 400)
                self.assertNotIn('PRIVATE_NESTED_MARKER', json.dumps(view))

    def test_nullable_signals_latency_remains_inspectable(self):
        self.metrics['pipelines']['codex_signals']['latency'] = dict(request_processing_seconds=None,
            client_submit_to_observation_seconds=dict(sample_count=1, p50_seconds=0.2))
        evaluate._write(self.output/'metrics.json', self.metrics)
        status, view = self.http('/api/runs/qwen-saved')
        self.assertEqual(status, 200)
        self.assertEqual(view['pipelines']['codex_signals']['latency'],
                         dict(client_submit_to_observation_seconds=dict(sample_count=1, p50_seconds=0.2)))

    def test_run_index_rejects_symlink_manifest_without_external_metadata(self):
        external = self.source.parent/'external-manifest.json'
        evaluate._write(external, {**self.manifest, 'split': 'PRIVATE_SYMLINK_MARKER'})
        manifest = self.output/'manifest.json'
        manifest.unlink(); manifest.symlink_to(external)
        status, listing = self.http('/api/runs')
        self.assertEqual(status, 200)
        saved = next(row for row in listing if row['id'] == 'qwen-saved')
        self.assertFalse(saved['supported'])
        self.assertNotIn('PRIVATE_SYMLINK_MARKER', json.dumps(listing))

    def test_saved_cases_bind_returned_model_to_lane(self):
        from monitor import qwen, data
        bound = dict(self.frozen, release=self.release)
        bound['frozen_hash'] = data._digest({k:v for k,v in bound.items() if k != 'frozen_hash'})
        for lane, model, other in [('codex_qwen_base', 'qwen-base', 'trace-examiner-v1'),
                                   ('codex_qwen_tuned', 'trace-examiner-v1', 'qwen-base')]:
            with self.subTest(lane=lane):
                case = self.output/lane/'independent.json'
                original = case.read_bytes()
                artifact = qwen.normalize_qwen_response(dict(status='completed', requested_model=model,
                    response=dict(model=model, choices=[dict(finish_reason='stop', message=dict(content=json.dumps(
                        dict(p1_verdict='no_violation_supported', p1_locations='', p1_reason='clear'))))])), bound)
                self.assertEqual(artifact['status'], 'completed')
                evaluate._write(case, artifact)
                self.assertEqual(self.http('/api/runs/qwen-saved')[0], 200)
                for status, returned in [('completed', other), ('completed', None), ('unresolved', other)]:
                    with self.subTest(status=status, model=returned):
                        evaluate._write(case, {**artifact, 'status': status, 'model': returned})
                        self.assertEqual(self.http('/api/runs/qwen-saved')[0], 400)
                case.write_bytes(original)
        self.assertEqual(self.http('/api/runs/qwen-saved')[0], 200)


if __name__ == '__main__':
    unittest.main()
