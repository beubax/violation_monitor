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


if __name__ == '__main__':
    unittest.main()
