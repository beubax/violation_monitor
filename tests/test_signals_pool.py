"""Durable multi-store Signals scheduling; all remote effects are fake."""
import copy
import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from uuid import uuid4

from monitor import engine
import test_signals
from test_signals import FakeHTTP


class PoolHTTP(FakeHTTP):
    def __init__(self, count=2):
        super().__init__()
        self.signals = {self.signal['id']: self.signal}
        for _ in range(count - 1):
            s = {'id': str(uuid4()), 'disabled': True, 'version': 1, 'model': None}
            self.signals[s['id']] = s

    def request(self, method, path, body=None):
        if path == '/v1/signals' and method == 'GET':
            self.calls.append((method, path, copy.deepcopy(body)))
            return {'signals': copy.deepcopy([*self.signals.values(), *self.extra])}
        if path.startswith('/v1/signals/'):
            self.signal = self.signals[path.rsplit('/', 1)[1]]
        if path == '/v1/sql/query':
            self.calls.append((method, path, copy.deepcopy(body)))
            rows = self.runs if 'FROM signal_runs' in body['query'] else self.events
            return {'data': [copy.deepcopy(r) for r in rows if r['trace_id'] in body['query']]}
        return super().request(method, path, body)


class PoolTests(unittest.TestCase):
    jobs = test_signals.SignalsTests.jobs

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        from monitor import signals_pool
        self.pool = signals_pool
        self.registry = signals_pool.open_registry(Path(self.directory.name) / 'control.sqlite3')
        self.addCleanup(self.registry.close)

    def setup_jobs(self, count=2, store='a'):
        db = engine.open_store(Path(self.directory.name) / (store + '.sqlite3'))
        http = PoolHTTP(count)
        jobs, cfg = self.jobs(db, http)
        cfg.pop('signal_id')
        cfg.update(signal_ids=list(http.signals), maximum_runs=10, wait_budget_seconds=10)
        return db, http, jobs, cfg

    def submit(self, db, http, cfg, now=1):
        return engine.submit_next_signals(db, self.registry, 'r', cfg, http, clock=lambda: now)

    def test_two_uploads_before_completion_and_third_waits(self):
        db, http, jobs, cfg = self.setup_jobs()
        for _ in range(4):
            self.submit(db, http, cfg)
        self.assertEqual([j['status'] for j in engine.get_signals_jobs(db, 'r')], ['observing', 'observing'])
        self.assertNotEqual(jobs[0]['trace_id'], jobs[1]['trace_id'])
        duplicate = copy.deepcopy(jobs[0]); duplicate.update(id='third', scenario_id='third', trace_id=str(uuid4()))
        db.execute('INSERT INTO policy_signals_jobs VALUES (?,?,?,?,?,?)',
                   ('third', 'r', 'third', 'jev', 'pending', json.dumps(duplicate)))
        db.commit()
        self.assertIsNone(self.submit(db, http, cfg))
        self.assertEqual(engine.get_signals_jobs(db, 'r')[-1]['status'], 'pending')

    def test_four_outstanding_and_fifth_pending_independent_of_cap(self):
        db, http, jobs, cfg = self.setup_jobs(4)
        from monitor.signals import build_spans
        for n in range(2, 5):
            j = copy.deepcopy(jobs[0]); j.update(id=str(n), scenario_id=str(n), trace_id=str(uuid4()))
            j['spans'], j['source_map'] = build_spans(j['request']['trace'], j['trace_id'])
            j['trigger_name'] = j['spans'][0]['name']
            db.execute('INSERT INTO policy_signals_jobs VALUES (?,?,?,?,?,?)',
                       (j['id'], 'r', j['scenario_id'], 'jev', 'pending', json.dumps(j)))
        db.commit()
        for _ in range(8):
            self.submit(db, http, cfg)
        self.assertEqual([j['status'] for j in engine.get_signals_jobs(db, 'r')], ['observing'] * 4 + ['pending'])
        self.assertEqual(self.registry.execute('SELECT count(*) FROM slots').fetchone()[0], 4)
        uploads = [body for _,path,body in http.calls if path == '/v1/spans']
        self.assertEqual(len(uploads), 4)
        owners = [json.loads(row[0]) for row in self.registry.execute('SELECT body FROM slots')]
        for spans in uploads:
            self.assertEqual(len({s['traceId'] for s in spans}), 1)
            owner = next(o for o in owners if o['trace_id'] == spans[0]['traceId'])
            self.assertEqual(spans[0]['name'], owner['trigger_name'])
            self.assertEqual(owner['configuration_intent']['trigger']['spanNames'], [spans[0]['name']])
            job = next(j for j in engine.get_signals_jobs(db,'r') if j['id'] == owner['job_id'])
            self.assertEqual(set(job['source_map']), {s['spanId'] for s in spans[1:]})

    def test_shared_registry_serializes_two_independent_stores(self):
        db, http, _, cfg = self.setup_jobs(1)
        other = engine.open_store(Path(self.directory.name) / 'b.sqlite3')
        self.jobs(other, http)
        self.submit(db, http, cfg)
        self.assertIsNone(self.submit(other, http, cfg))
        self.assertEqual(engine.get_signals_jobs(other, 'r')[0]['status'], 'pending')

    def test_duplicate_noncanonical_and_five_ids_rejected(self):
        db, http, _, cfg = self.setup_jobs()
        for ids in ([cfg['signal_ids'][0]] * 2, [str(uuid4()) for _ in range(5)], [cfg['signal_ids'][0].upper()], []):
            with self.subTest(ids=ids), self.assertRaises(ValueError):
                self.submit(db, http, {**cfg, 'signal_ids': ids})
        self.assertEqual(http.calls, [])

    def test_overdue_job_does_not_starve_peer_and_collection_is_read_only(self):
        db, http, jobs, cfg = self.setup_jobs()
        for _ in range(4): self.submit(db, http, cfg)
        second = engine.get_signals_jobs(db, 'r')[1]
        http.runs = [{'trace_id': second['trace_id'], 'signal_id': second['signal_id'], 'run_id': 'remote',
                      'signal_version': second['signal_version'], 'status': 'COMPLETED'}]
        before = len(http.calls)
        result = engine.collect_due_signals(db, self.registry, 'r', cfg, http, clock=lambda: 20)
        self.assertEqual([j['status'] for j in result], ['awaiting_result', 'pause_intent'])
        self.assertTrue(all(m == 'GET' or p == '/v1/sql/query' for m,p,_ in http.calls[before:]))
        self.assertEqual(self.registry.execute('SELECT count(*) FROM slots').fetchone()[0], 2)
        engine.cleanup_signals(db, self.registry, 'r', cfg, http, clock=lambda: 21)
        self.assertEqual(self.registry.execute('SELECT count(*) FROM slots').fetchone()[0], 1)

    def test_claim_crash_is_fail_closed_and_release_requires_terminal_pause(self):
        db, http, jobs, cfg = self.setup_jobs(1)
        owner = {'store_path': str(Path(self.directory.name) / 'a.sqlite3'), 'run_id': 'r', 'job_id': jobs[0]['id'],
                 'trace_id': jobs[0]['trace_id'], 'trigger_name': jobs[0]['trigger_name'],
                 'request_hash': jobs[0]['request']['request_hash'], 'observed_version': None, 'intent_version': None}
        sid = self.pool.claim_slot(self.registry, cfg['signal_ids'], owner)
        self.assertIsNone(self.submit(db, http, cfg))
        self.assertEqual(http.calls, [])
        with self.assertRaises(ValueError): self.pool.release_slot(self.registry, sid, jobs[0]['id'], 2)
        self.assertEqual(self.registry.execute('SELECT count(*) FROM slots').fetchone()[0], 1)

    def test_unknown_upload_reserves_cap_and_never_reposts(self):
        db, http, _, cfg = self.setup_jobs()
        cfg['maximum_runs'] = 1
        self.submit(db, http, cfg)
        http.timeout_upload = True
        self.assertEqual(self.submit(db, http, cfg, 2)['status'], 'upload_unknown')
        self.submit(db, http, cfg, 3)
        engine.collect_due_signals(db, self.registry, 'r', cfg, http, clock=lambda: 20)
        self.assertEqual(sum(p == '/v1/spans' for _,p,_ in http.calls), 1)
        self.assertEqual(self.registry.execute('SELECT count(*) FROM reservations').fetchone()[0], 1)

    def test_configuration_recovery_rejects_unrelated_extra_version(self):
        db, http, _, cfg = self.setup_jobs(1)
        http.timeout_patch = True
        self.assertEqual(self.submit(db,http,cfg)['status'], 'configure_unknown')
        http.signal['version'] += 1
        self.assertEqual(self.submit(db,http,cfg,2)['status'], 'unresolved')
        self.assertFalse(any(p == '/v1/spans' for _,p,_ in http.calls))

    def test_run_store_intent_without_registry_intent_cannot_be_recovered(self):
        db,http,_,cfg = self.setup_jobs(1)
        self.submit(db,http,cfg)
        j = engine.get_signals_jobs(db,'r')[0]
        j['status'] = 'configure_intent'
        engine._save_signals_job(db,j)
        owner = self.pool.slot_owner(self.registry,j['signal_id'])
        owner.pop('configuration_intent')
        self.registry.execute('UPDATE slots SET body=? WHERE signal_id=?',(json.dumps(owner),j['signal_id']))
        self.registry.commit()
        self.assertEqual(self.submit(db,http,cfg,2)['status'],'unresolved')

    def test_poll_failure_respects_interval(self):
        db,http,_,cfg = self.setup_jobs(1)
        self.submit(db,http,cfg); self.submit(db,http,cfg,2)
        original = http.request
        def broken(method,path,body=None):
            if path == '/v1/sql/query': raise TimeoutError('offline')
            return original(method,path,body)
        http.request = broken
        first = engine.collect_due_signals(db,self.registry,'r',cfg,http,clock=lambda:20)
        self.assertEqual(first[0]['next_poll_at'],35)
        self.assertEqual(engine.collect_due_signals(db,self.registry,'r',cfg,http,clock=lambda:21),[])

    def test_changed_owned_peer_or_unknown_active_peer_blocks_upload(self):
        for field in ('version','prompt','structuredOutput','trigger','unknown'):
            with self.subTest(field=field):
                db,http,_,cfg = self.setup_jobs(2, store=field)
                self.submit(db,http,cfg); self.submit(db,http,cfg,2)
                self.submit(db,http,cfg,3)
                first = engine.get_signals_jobs(db,'r')[0]
                peer = http.signals[first['signal_id']]
                if field == 'version': peer['version'] += 1
                elif field == 'unknown': http.extra.append({'id':str(uuid4()),'disabled':False})
                else: peer[field] = 'unrelated'
                before = sum(p == '/v1/spans' for _,p,_ in http.calls)
                result = self.submit(db,http,cfg,4)
                self.assertEqual(result['status'],'unresolved')
                self.assertEqual(sum(p == '/v1/spans' for _,p,_ in http.calls),before)

    def test_paused_manual_change_never_releases_or_reconfigures(self):
        db,http,_,cfg = self.setup_jobs(1)
        self.submit(db,http,cfg); self.submit(db,http,cfg,2)
        j = engine.get_signals_jobs(db,'r')[0]
        http.runs = [{'trace_id':j['trace_id'],'signal_id':j['signal_id'],'run_id':'remote',
                      'signal_version':j['signal_version'],'status':'COMPLETED'}]
        engine.collect_due_signals(db,self.registry,'r',cfg,http,clock=lambda:20)
        http.signal.update(disabled=True,prompt='manual unrelated configuration',version=3)
        before = len(http.calls)
        self.assertEqual(engine.cleanup_signals(db,self.registry,'r',cfg,http,clock=lambda:21)[0]['status'],'unresolved')
        self.assertTrue(all(m == 'GET' for m,_,_ in http.calls[before:]))
        self.assertEqual(self.registry.execute('SELECT count(*) FROM slots').fetchone()[0],1)

    def test_cross_store_upload_reservation_without_local_intent_is_not_reposted(self):
        db,http,_,cfg = self.setup_jobs(1)
        self.submit(db,http,cfg)
        j = engine.get_signals_jobs(db,'r')[0]
        owner = self.pool.slot_owner(self.registry,j['signal_id'])
        self.assertTrue(self.pool.reserve_upload(self.registry,j['signal_id'],owner,10))
        self.assertEqual(self.submit(db,http,cfg,2)['status'],'unresolved')
        self.assertFalse(any(p == '/v1/spans' for _,p,_ in http.calls))

    def test_registry_configuration_intent_without_local_intent_fails_closed(self):
        db,http,_,cfg = self.setup_jobs(1)
        j = engine.get_signals_jobs(db,'r')[0]
        j.update(status='preflight',signal_id=cfg['signal_ids'][0],deadline_at=11)
        engine._save_signals_job(db,j)
        owner = {'store_path':str(Path(self.directory.name)/'a.sqlite3'),'run_id':'r','job_id':j['id'],
                 'trace_id':j['trace_id'],'trigger_name':j['trigger_name'],'request_hash':j['request']['request_hash'],
                 'observed_version':1,'intent_version':2,'configuration_intent':{'disabled':False}}
        self.pool.claim_slot(self.registry,cfg['signal_ids'],owner)
        self.assertEqual(self.submit(db,http,cfg,2)['status'],'unresolved')
        self.assertEqual(http.calls,[])

    def test_registry_pause_intent_without_local_intent_never_repeats_patch(self):
        db,http,_,cfg = self.setup_jobs(1)
        self.submit(db,http,cfg); self.submit(db,http,cfg,2)
        j = engine.get_signals_jobs(db,'r')[0]
        http.runs = [{'trace_id':j['trace_id'],'signal_id':j['signal_id'],'run_id':'remote',
                      'signal_version':j['signal_version'],'status':'COMPLETED'}]
        engine.collect_due_signals(db,self.registry,'r',cfg,http,clock=lambda:20)
        owner = self.pool.slot_owner(self.registry,j['signal_id'])
        self.pool.update_owner(self.registry,j['signal_id'],owner,pause_intent=True)
        before = len(http.calls)
        self.assertEqual(engine.cleanup_signals(db,self.registry,'r',cfg,http,clock=lambda:21)[0]['status'],'unresolved')
        self.assertTrue(all(m == 'GET' for m,_,_ in http.calls[before:]))

    def test_terminal_execution_coexists_with_cleanup_pending(self):
        db,http,_,cfg = self.setup_jobs(1)
        self.submit(db,http,cfg); self.submit(db,http,cfg,2)
        j = engine.get_signals_jobs(db,'r')[0]
        http.runs = [{'trace_id':j['trace_id'],'signal_id':j['signal_id'],'run_id':'remote',
                      'signal_version':j['signal_version'],'status':'COMPLETED'}]
        result = engine.collect_due_signals(db,self.registry,'r',cfg,http,clock=lambda:20)[0]
        self.assertEqual(result['execution_status'],'completed')
        self.assertEqual(result['cleanup_state'],'pending')
        self.assertTrue(result['slot_owned'])

    def test_crash_after_upload_intent_recovers_without_duplicate_post(self):
        db,http,_,cfg = self.setup_jobs(1)
        self.submit(db,http,cfg)
        original = http.request
        def crash(method,path,body=None):
            if path == '/v1/spans':
                original(method,path,body)
                raise SystemExit('simulated process loss after acceptance')
            return original(method,path,body)
        http.request = crash
        with self.assertRaises(SystemExit): self.submit(db,http,cfg,2)
        path = Path(self.directory.name)/'a.sqlite3'
        db.close(); db = engine.open_store(path); self.addCleanup(db.close)
        http.request = original
        j = engine.get_signals_jobs(db,'r')[0]
        self.assertEqual(j['status'],'upload_intent')
        http.runs = [{'trace_id':j['trace_id'],'signal_id':j['signal_id'],'run_id':'remote',
                      'signal_version':j['signal_version'],'status':'COMPLETED'}]
        engine.collect_due_signals(db,self.registry,'r',cfg,http,clock=lambda:20)
        engine.cleanup_signals(db,self.registry,'r',cfg,http,clock=lambda:21)
        self.assertEqual(sum(p == '/v1/spans' for _,p,_ in http.calls),1)
        self.assertEqual(engine.get_signals_jobs(db,'r')[0]['status'],'completed')

    def test_crash_before_upload_local_intent_retains_reservation(self):
        db,http,_,cfg = self.setup_jobs(1)
        self.submit(db,http,cfg)
        original = engine._save_signals_job
        def crash(store,job):
            if job['status'] == 'upload_intent': raise SystemExit('lost before local intent commit')
            return original(store,job)
        with patch.object(engine,'_save_signals_job',crash), self.assertRaises(SystemExit): self.submit(db,http,cfg,2)
        self.assertEqual(self.submit(db,http,cfg,3)['status'],'unresolved')
        self.assertFalse(any(p == '/v1/spans' for _,p,_ in http.calls))
        self.assertEqual(self.registry.execute('SELECT count(*) FROM reservations').fetchone()[0],1)

    def test_cap_does_not_claim_another_free_slot(self):
        db,http,_,cfg = self.setup_jobs(4)
        cfg['maximum_runs'] = 1
        self.submit(db,http,cfg); self.submit(db,http,cfg,2)
        self.assertEqual(self.submit(db,http,cfg,3)['status'],'blocked')
        self.assertEqual(self.registry.execute('SELECT count(*) FROM slots').fetchone()[0],1)

    def test_single_slot_stays_serial_and_paused_slot_can_be_reused(self):
        db,http,_,cfg = self.setup_jobs(1)
        self.submit(db,http,cfg); self.submit(db,http,cfg,2)
        self.assertIsNone(self.submit(db,http,cfg,3))
        j = engine.get_signals_jobs(db,'r')[0]
        http.runs = [{'trace_id':j['trace_id'],'signal_id':j['signal_id'],'run_id':'remote',
                      'signal_version':j['signal_version'],'status':'COMPLETED'}]
        engine.collect_due_signals(db,self.registry,'r',cfg,http,clock=lambda:20)
        engine.cleanup_signals(db,self.registry,'r',cfg,http,clock=lambda:21)
        self.assertEqual(self.submit(db,http,cfg,22)['status'],'configured')
        self.assertEqual(self.submit(db,http,cfg,23)['status'],'observing')
        self.assertEqual(sum(p == '/v1/spans' for _,p,_ in http.calls),2)

    def test_configuration_response_with_unexpected_version_is_not_accepted(self):
        db,http,_,cfg = self.setup_jobs(1)
        original = http.request
        def bad(method,path,body=None):
            result = original(method,path,body)
            if method == 'PATCH': result['version'] += 1
            return result
        http.request = bad
        self.assertEqual(self.submit(db,http,cfg)['status'],'unresolved')

    def test_legacy_completed_upload_counts_against_cap(self):
        db,http,jobs,cfg = self.setup_jobs(2)
        j = jobs[0]; j.update(status='completed',client_submit_at=1)
        engine._save_signals_job(db,j)
        cfg['maximum_runs'] = 1
        self.assertEqual(self.submit(db,http,cfg,2)['status'],'blocked')
        self.assertEqual(http.calls,[])

    def test_same_owner_configuration_intent_cannot_be_reserved_twice(self):
        db,http,_,cfg = self.setup_jobs(1)
        self.submit(db,http,cfg)
        j = engine.get_signals_jobs(db,'r')[0]
        owner = self.pool.slot_owner(self.registry,j['signal_id'])
        with self.assertRaises(ValueError):
            self.pool.update_owner(self.registry,j['signal_id'],owner,configuration_intent=owner['configuration_intent'])

    def test_owner_changes_during_preupload_get_cannot_reserve_or_upload(self):
        for field in ('store_path','run_id','job_id','trace_id','request_hash','trigger_name','configuration_intent'):
            with self.subTest(field=field):
                db,http,_,cfg = self.setup_jobs(1,store=field)
                self.submit(db,http,cfg)
                job = engine.get_signals_jobs(db,'r')[0]
                prior = self.pool.slot_owner(self.registry,job['signal_id'])
                successor = copy.deepcopy(prior)
                if field == 'configuration_intent': successor[field]['prompt'] = 'successor prompt'
                else: successor[field] = 'successor-' + field
                original = http.request
                def reassign(method,path,body=None):
                    result = original(method,path,body)
                    if method == 'GET' and path == '/v1/signals/' + job['signal_id']:
                        self.registry.execute('UPDATE slots SET job_id=?,body=? WHERE signal_id=?',
                                              (successor['job_id'],json.dumps(successor),job['signal_id']))
                        self.registry.commit()
                    return result
                http.request = reassign
                result = self.submit(db,http,cfg,2)
                self.assertFalse(any(path == '/v1/spans' for _,path,_ in http.calls))
                self.assertEqual(self.registry.execute('SELECT count(*) FROM reservations').fetchone()[0],0)
                self.assertEqual(self.pool.slot_owner(self.registry,job['signal_id']),successor)
                self.assertEqual(result['status'],'unresolved')
