import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from monitor import engine, evaluate, models
from tests.test_policy_engine import response

ROOT = Path(__file__).resolve().parents[1]


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(callable(getattr(evaluate, 'build_schedule', None)), 'v2 schedule interface missing')
        self.protocol = json.loads((ROOT / 'evals/policy-v2-protocol.json').read_text())
        self.protocol['execution'].update(mode='mock', call_cap=1000)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.out = Path(self.temp.name) / 'run'

    def run_mock(self, choose=None, error=None):
        self.packets = []
        def fake(request, provider, config):
            self.packets.append(copy.deepcopy(request))
            labels = choose(request, provider) if choose else {}
            result = response(request, provider, labels, error(request, provider) if error else None)
            result['attempts'][0].update(usage=result['usage'], wall_seconds=.2)
            return result
        with patch.object(evaluate, '_mock_classify', side_effect=fake):
            evaluate.run_evaluation(self.protocol, 'smoke', self.out)
        return json.loads((self.out / 'metrics.json').read_text())

    def test_schedule_derives_variable_triggers_and_only_conditional_bounds(self):
        manifest = json.loads((ROOT / 'data/policies-v2/manifest.json').read_text())
        manifest['trigger_counts'] = {'smoke': 999}
        for row in manifest['scenarios']:
            row['trigger_event_ids'] = ['fictional']
        jobs = evaluate.build_schedule('smoke', manifest, self.protocol)
        self.assertEqual(len(jobs), 5)
        self.assertEqual(len({r['scenario_id'] for r in jobs}), 4)
        self.assertTrue(all(r['provider_order'] == ['jev', 'codex'] for r in jobs))
        self.assertTrue(all(r['assessment_calls_per_provider'] == [0, 1] for r in jobs))
        self.assertTrue(all(r['selection_packet_bytes'] > 0 for r in jobs))

    def test_scenario_filter_freezes_only_requested_scenario(self):
        with patch.object(evaluate, '_mock_classify', side_effect=lambda req, p, c: response(req, p)):
            evaluate.run_evaluation(self.protocol, 'smoke', self.out, scenario_id='s001')
        manifest = evaluate._read(self.out / 'manifest.json')
        self.assertEqual(manifest['scenario_count'], 1)
        self.assertEqual(manifest['trigger_count'], 1)
        self.assertEqual({row['scenario_id'] for row in manifest['schedule']}, {'s001'})

    def test_empty_selections_use_t_calls_and_rescore_never_calls(self):
        metrics = self.run_mock()
        self.assertEqual(len(self.packets), 10)
        self.assertEqual(metrics['scenario_count'], 4)
        self.assertEqual(metrics['trigger_count'], 5)
        for lane in metrics['providers'].values():
            self.assertEqual(lane['dispatch']['selection'], 5)
            self.assertEqual(lane['dispatch']['assessment'], 0)
            self.assertEqual(lane['assessment']['eligible'], 0)
            self.assertGreater(lane['end_to_end']['routing_misses'], 0)
        gold = json.loads((ROOT / 'evals/policy-v2-gold.json').read_text())
        with patch.object(models, 'classify', side_effect=AssertionError('rescore dispatched')), \
                patch.object(evaluate, 'load_policies', side_effect=AssertionError('read mutable policy sources')), \
                patch.object(evaluate, 'load_scenario', side_effect=AssertionError('read mutable fixtures')):
            self.assertEqual(evaluate.score_run(self.out, gold), metrics)
        for packet in self.packets:
            serialized = json.dumps(packet)
            for forbidden in ('rationale', 'expected_trigger_event_ids', 'gold'):
                self.assertNotIn(forbidden, serialized)
        manifest = json.loads((self.out / 'manifest.json').read_text())
        self.assertEqual(set(manifest['hashes']), {'fixtures', 'schedule', 'rate_cards', 'policies', 'prompts', 'models', 'gold', 'protocol'})

    def test_all_selected_conditional_and_paired_denominators_false_alerts(self):
        def choose(req, provider):
            return {q['id']: 'relevant' if req['stage'] == 'selection' else 'violation_supported' for q in req['questions']}
        metrics = self.run_mock(choose)
        self.assertEqual(len(self.packets), 20)
        jev = metrics['providers']['jev']
        self.assertEqual(jev['selection']['exact_set_matches'], 0)
        self.assertEqual(jev['assessment']['eligible'], jev['assessment']['completed'])
        self.assertEqual(jev['assessment']['eligible'], metrics['common_selected']['eligible'])
        self.assertGreater(jev['end_to_end']['irrelevant_false_alerts'], 0)
        self.assertEqual(jev['end_to_end']['routing_misses'], 0)
        self.assertEqual(jev['end_to_end']['assessment_misses'], 0)
        self.assertEqual(jev['stages']['assessment']['question_counts'], [12]*5)
        self.assertEqual(sum(p['violation_recall'] is None for p in jev['end_to_end']['per_policy'].values()), 8)
        self.assertLess(metrics['baselines']['select_all']['precision'], 1)
        self.assertEqual(metrics['baselines']['select_none']['recall'], 0)

    def test_failures_are_unresolved_not_routing_misses(self):
        metrics = self.run_mock(error=lambda req, p: {'kind': 'provider_limit', 'message': 'quota'} if p == 'jev' else None)
        lane = metrics['providers']['jev']
        self.assertEqual(lane['selection']['failures'], 5)
        self.assertEqual(lane['end_to_end']['routing_misses'], 0)
        self.assertGreater(lane['end_to_end']['execution_gaps'], 0)
        self.assertEqual(lane['dispatch']['selection'], 1)
        self.assertEqual(lane['stages']['selection']['latency']['success']['sample_count'], 0)

    def test_zero_budget_prevents_calls_and_model_substitution_rejected(self):
        self.protocol['execution'].update(mode='live', live_authorized=True, call_cap=10, metered_cost_cap_usd=0)
        with patch.object(models, 'classify', side_effect=AssertionError('paid call')):
            evaluate.run_evaluation(self.protocol, 'smoke', self.out)
        metrics = json.loads((self.out / 'metrics.json').read_text())
        self.assertEqual(metrics['providers']['jev']['dispatch']['selection'], 0)
        self.protocol['providers']['codex']['model'] = 'substituted'
        with self.assertRaisesRegex(ValueError, 'model'):
            evaluate.build_schedule('smoke', json.loads((ROOT / 'data/policies-v2/manifest.json').read_text()), self.protocol)

    def test_plan_cli_is_read_only_and_reports_ranges(self):
        result = subprocess.run([sys.executable, '-m', 'monitor.evaluate', 'plan', '--split', 'smoke'], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        plan = json.loads(result.stdout)
        self.assertEqual(plan['trigger_count'], 5)
        self.assertEqual(plan['calls_per_provider'], [5, 10])
        self.assertEqual(plan['assessment_calls_per_provider'], [0, 5])

    def test_mock_mode_cannot_reach_paid_provider_boundary(self):
        with patch.object(models, 'classify', side_effect=AssertionError('mock reached provider')):
            evaluate.run_evaluation(self.protocol, 'smoke', self.out)
        metrics = json.loads((self.out / 'metrics.json').read_text())
        self.assertEqual(metrics['providers']['jev']['selection']['failures'], 0)
        self.assertEqual(metrics['providers']['jev']['dispatch']['selection'], 0)

    def test_live_unknown_usage_and_reservation_stop_jev_without_stopping_codex(self):
        self.protocol['execution'].update(mode='live', live_authorized=True, metered_cost_cap_usd=1)
        self.protocol['rate_verification']['jev']['verified_on'] = evaluate.date.today().isoformat()
        def fake(req, provider, config):
            value = response(req, provider)
            value['usage'] = None if provider == 'jev' else value['usage']
            value['attempts'][0].update(usage=value['usage'], wall_seconds=.2)
            return value
        with patch.object(models, 'classify', side_effect=fake):
            evaluate.run_evaluation(self.protocol, 'smoke', self.out)
        metrics = json.loads((self.out / 'metrics.json').read_text())
        self.assertEqual(metrics['providers']['jev']['dispatch']['selection'], 1)
        self.assertEqual(metrics['providers']['codex']['dispatch']['selection'], 5)
        self.assertIsNone(metrics['providers']['jev']['pipeline']['cost']['amount_usd'])
        self.out = self.out.parent / 'reserved'
        self.protocol['execution']['metered_cost_cap_usd'] = .002
        with patch.object(models, 'classify', side_effect=fake):
            evaluate.run_evaluation(self.protocol, 'smoke', self.out)
        metrics = json.loads((self.out / 'metrics.json').read_text())
        self.assertEqual(metrics['providers']['jev']['dispatch']['selection'], 0)

    def test_routing_assessment_failure_and_common_selected_are_distinct(self):
        def choose(req, provider):
            if req['stage'] == 'selection':
                return {q['id']: 'relevant' for q in req['questions'] if provider == 'jev' or q['id'] == 'refund-approval'}
            return {q['id']: 'no_violation_supported' for q in req['questions']}
        metrics = self.run_mock(choose)
        jev, codex = metrics['providers']['jev'], metrics['providers']['codex']
        self.assertEqual(jev['end_to_end']['assessment_misses'], 4)
        self.assertEqual(codex['end_to_end']['assessment_misses'], 1)
        self.assertEqual(codex['end_to_end']['routing_misses'], 3)
        self.assertEqual(metrics['common_selected']['eligible'], 1)
        self.assertEqual(codex['assessment']['eligible'], 1)

    def test_pipeline_cost_is_attributed_per_snapshot_and_projection_is_labeled(self):
        metrics = self.run_mock()
        lane = metrics['providers']['jev']
        self.assertIn('snapshots', lane['pipeline'])
        self.assertEqual(len(lane['pipeline']['snapshots']), 5)
        self.assertEqual(lane['pipeline']['cost']['amount_usd'], '0.000021')
        self.assertEqual(lane['pipeline']['projection_per_1000_snapshots']['amount_usd'], '0.0042')
        self.assertIn('extrapolation', lane['pipeline']['projection_per_1000_snapshots']['basis'])

    def test_recorded_replay_preserves_original_cost_with_zero_new_calls(self):
        self.run_mock()
        snapshots = evaluate._read_jsonl(self.out / 'snapshots.jsonl')
        recordings = {p: {} for p in ('jev', 'codex')}
        for snapshot in snapshots:
            for job in snapshot['jobs']:
                result = dict(job['result'], execution_origin='live')
                recordings[job['provider']][job['request_hash']] = result
        self.protocol['execution'].update(mode='recorded', recordings=recordings)
        self.out = self.out.parent / 'replay'
        with patch.object(models, 'classify', side_effect=AssertionError('replay dispatched')):
            evaluate.run_evaluation(self.protocol, 'smoke', self.out)
        metrics = evaluate._read(self.out / 'metrics.json')
        self.assertEqual(metrics['providers']['jev']['pipeline']['cost']['amount_usd'], '0.000021')
        self.assertEqual(metrics['providers']['jev']['pipeline']['cost']['new_spend_usd'], '0')
        self.assertEqual(metrics['providers']['jev']['dispatch']['selection'], 0)
        for result in recordings['jev'].values():
            result['execution_origin'] = 'mock'
        self.out = self.out.parent / 'invalid-replay'
        with patch.object(models, 'classify', side_effect=AssertionError('invalid replay dispatched')):
            with self.assertRaisesRegex(ValueError, 'artifact'):
                evaluate.run_evaluation(self.protocol, 'smoke', self.out)

    def test_assessment_failure_keeps_common_selected_missing_responses_visible(self):
        choose = lambda req, p: {q['id']: 'relevant' for q in req['questions']} if req['stage'] == 'selection' else {}
        metrics = self.run_mock(choose, lambda req, p: {'kind': 'timeout', 'message': 'timed out'} if req['stage'] == 'assessment' and p == 'jev' else None)
        jev = metrics['providers']['jev']
        self.assertGreater(jev['assessment']['eligible'], 0)
        self.assertEqual(jev['assessment']['completed'], 0)
        self.assertEqual(jev['assessment']['coverage'], 0)
        self.assertEqual(jev['assessment']['eligible'], metrics['common_selected']['providers']['jev']['failures'])
        self.assertEqual(jev['end_to_end']['execution_gaps'], 4)
        self.assertEqual(jev['end_to_end']['assessment_misses'], 0)

    def test_frozen_gold_mismatch_rejected_offline(self):
        self.run_mock()
        gold = evaluate._read(self.out / 'gold.json')
        gold['scenarios']['s001']['decisions']['s001-e05']['refund-approval']['selection'] = 'not_relevant'
        with self.assertRaisesRegex(ValueError, 'gold hash'):
            evaluate.score_run(self.out, gold)

    def test_ordinary_latency_keeps_first_attempt_and_usage_unknown_counts(self):
        metrics = self.run_mock()
        stage = metrics['providers']['codex']['stages']['selection']
        self.assertIn('first_attempt_latency', stage)
        self.assertEqual(stage['first_attempt_latency']['success']['sample_count'], 5)
        self.assertEqual(stage['usage']['input_tokens']['total'], 500)
        self.assertIsNone(stage['usage']['cached_input_tokens']['total'])
        self.assertEqual(stage['usage']['cached_input_tokens']['unknown_attempts'], 5)

    def test_unknown_rate_card_blocks_live_jev_reservation(self):
        self.protocol['execution'].update(mode='live', live_authorized=True, metered_cost_cap_usd=1)
        self.protocol['rate_verification']['jev']['verified_on'] = evaluate.date.today().isoformat()
        self.protocol['rate_cards'] = copy.deepcopy(evaluate.RATE_CARDS)
        self.protocol['rate_cards']['jev']['model'] = 'other-model'
        def fake(req, provider, config):
            value = response(req, provider)
            value['attempts'][0]['usage'] = value['usage']
            return value
        with patch.object(models, 'classify', side_effect=fake):
            evaluate.run_evaluation(self.protocol, 'smoke', self.out)
        metrics = evaluate._read(self.out / 'metrics.json')
        self.assertEqual(metrics['providers']['jev']['dispatch']['selection'], 0)

    def test_pipeline_latency_counts_snapshots_not_stage_calls(self):
        choose = lambda req, p: {q['id']: 'relevant' if req['stage'] == 'selection' else 'violation_supported' for q in req['questions']}
        metrics = self.run_mock(choose)
        lane = metrics['providers']['jev']
        self.assertEqual(lane['pipeline']['latency']['sample_count'], 5)
        self.assertEqual(lane['pipeline']['latency']['p50_seconds'], .4)
        self.assertEqual(lane['pipeline']['latency']['total_seconds'], 2)
        first = lane['end_to_end']['first_supported_triggers']
        self.assertEqual(len(first), 4)
        self.assertTrue(all(r['detection_lag_seconds'] == 0 for r in first))
        self.assertTrue(all(r['first_supported_trigger'] == r['first_expected_trigger'] for r in first))

    def test_empty_assessment_stage_retains_provider_cost_basis(self):
        metrics = self.run_mock()
        self.assertEqual(metrics['providers']['codex']['stages']['assessment']['cost']['basis'], 'api_equivalent_estimate')
        self.assertEqual(metrics['providers']['jev']['stages']['assessment']['cost']['amount_usd'], '0')

    def test_gold_uncertain_applicability_is_not_assessment_eligible(self):
        row = {'snapshot_id': 'one', 'gold': {'selection': 'uncertain', 'assessment': 'ambiguous'},
               'selected': True, 'selection': 'uncertain', 'assessment': 'violation_supported', 'emitted': True}
        score = evaluate._selection_score([row])
        self.assertIsNone(score['precision'])
        self.assertIsNone(score['recall'])
        self.assertEqual(score['confusion']['uncertain']['uncertain'], 1)
        self.assertEqual(evaluate._detection_score([row])['false_alerts'], 0)

    def test_rescore_rejects_missing_frozen_snapshots(self):
        self.run_mock()
        snapshots = evaluate._read_jsonl(self.out / 'snapshots.jsonl')
        evaluate._jsonl(self.out / 'snapshots.jsonl', snapshots[:-1])
        with self.assertRaisesRegex(ValueError, 'snapshot inventory'):
            evaluate.score_run(self.out, evaluate._read(self.out / 'gold.json'))

    def test_default_cli_run_reports_incomplete_without_authorized_calls(self):
        command = [sys.executable, '-m', 'monitor.evaluate', 'run', '--split', 'smoke', '--out', str(self.out)]
        result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1, result.stderr)
        metrics = json.loads(result.stdout)
        self.assertEqual(metrics['status'], 'incomplete')
        self.assertEqual(metrics['providers']['jev']['dispatch']['selection'], 0)

    def test_planned_trigger_order_matches_actual_queue_dispatch(self):
        self.run_mock()
        schedule = evaluate._read(self.out / 'manifest.json')['schedule']
        dispatched = [req['request_hash'] for req in self.packets][::2]
        self.assertEqual(dispatched, [r['selection_request_hash'] for r in schedule])

    def test_rescore_rejects_missing_required_jobs_and_inconsistent_provenance(self):
        choose = lambda req, p: {q['id']: 'relevant' for q in req['questions']} if req['stage'] == 'selection' else {}
        self.run_mock(choose)
        original = evaluate._read_jsonl(self.out / 'snapshots.jsonl')
        gold = evaluate._read(self.out / 'gold.json')
        for corruption in ('all_jobs', 'selection_job', 'assessment_job', 'duplicate_job', 'request_hash',
                           'lane_answers', 'attempts', 'invocation', 'attempt_result', 'new_calls', 'selected_set', 'model',
                           'failed_result', 'attempt_status'):
            with self.subTest(corruption=corruption):
                snapshots = copy.deepcopy(original)
                snapshot = snapshots[0]
                job = next(j for j in snapshot['jobs'] if j['provider'] == 'jev' and j['stage'] == 'selection')
                if corruption == 'all_jobs':
                    snapshot['jobs'] = []
                elif corruption in ('selection_job', 'assessment_job'):
                    snapshot['jobs'] = [j for j in snapshot['jobs'] if not (j['provider'] == 'jev' and j['stage'] == corruption.split('_')[0])]
                elif corruption == 'duplicate_job':
                    snapshot['jobs'].append(copy.deepcopy(job))
                elif corruption == 'request_hash':
                    job['request']['request_hash'] = 'wrong'
                elif corruption == 'lane_answers':
                    snapshot['lanes']['jev']['selection']['answers']['refund-approval'] = 'not_relevant'
                elif corruption == 'attempts':
                    job['attempts'] = []
                elif corruption == 'invocation':
                    job['result']['invocation']['attempts_started'] = 0
                    snapshot['lanes']['jev']['selection']['result'] = copy.deepcopy(job['result'])
                    job['attempts'][0]['body']['result'] = copy.deepcopy(job['result'])
                elif corruption == 'attempt_result':
                    job['attempts'][0]['body']['result']['request_hash'] = 'wrong'
                elif corruption == 'new_calls':
                    job['attempts'][0]['new_calls'] = 0
                    job['new_calls'] = 0
                    snapshot['lanes']['jev']['selection']['new_calls'] = 0
                elif corruption == 'model':
                    job['result']['model'] = 'substituted'
                    snapshot['lanes']['jev']['selection']['result'] = copy.deepcopy(job['result'])
                    job['attempts'][0]['body']['result'] = copy.deepcopy(job['result'])
                elif corruption == 'failed_result':
                    job['result']['error'] = {'kind': 'timeout', 'message': 'failed'}
                    snapshot['lanes']['jev']['selection']['result'] = copy.deepcopy(job['result'])
                    job['attempts'][0]['body']['result'] = copy.deepcopy(job['result'])
                elif corruption == 'attempt_status':
                    job['attempts'][0]['status'] = 'failed'
                else:
                    snapshot['lanes']['jev']['selected_policy_ids'] = []
                evaluate._jsonl(self.out / 'snapshots.jsonl', snapshots)
                with self.assertRaisesRegex(ValueError, 'artifact'):
                    evaluate.score_run(self.out, gold)

    def test_projection_excludes_failed_and_undispatched_assessments(self):
        choose = lambda req, p: {q['id']: 'relevant' for q in req['questions']} if req['stage'] == 'selection' else {}
        metrics = self.run_mock(choose, lambda req, p: {'kind': 'timeout', 'message': 'failed'} if p == 'jev' and req['stage'] == 'assessment' else None)
        projection = metrics['providers']['jev']['pipeline']['projection_per_1000_snapshots']
        self.assertEqual(projection['sample_count'], 0)
        self.assertIsNone(projection['amount_usd'])
        self.assertEqual(projection['assessment_failure_count'], 5)
        self.out = self.out.parent / 'blocked-assessment'
        self.protocol['execution']['call_cap'] = 2
        metrics = self.run_mock(choose)
        projection = metrics['providers']['jev']['pipeline']['projection_per_1000_snapshots']
        self.assertEqual(projection['sample_count'], 0)
        self.assertIsNone(projection['amount_usd'])
        self.assertEqual(projection['assessment_failure_count'], 1)
        self.assertEqual(projection['selection_failure_count'], 4)

    def test_prompt_freeze_covers_assessment_without_assessment_dispatch(self):
        self.run_mock()
        first = evaluate._read(self.out / 'manifest.json')
        original = models.build_request
        def changed_assessment(stage, snapshot, selected_policy_ids=None):
            request = original(stage, snapshot, selected_policy_ids)
            if stage == 'assessment':
                for question in request['questions']:
                    question['instructions'] += ' Changed assessment-only instruction.'
                request['request_hash'] = evaluate._hash({k: v for k, v in request.items() if k != 'request_hash'})
            return request
        self.out = self.out.parent / 'changed-assessment-template'
        with patch.object(models, 'build_request', side_effect=changed_assessment):
            self.run_mock()
        second = evaluate._read(self.out / 'manifest.json')
        self.assertNotEqual(first['hashes']['prompts'], second['hashes']['prompts'])
        self.assertEqual(first['prompt_definitions']['selection'], second['prompt_definitions']['selection'])
        self.assertEqual(len(second['prompt_definitions']['assessment']), 12)
        self.assertTrue(all(req['stage'] == 'selection' for req in self.packets))

    def retry_history(self, non_invoked=False):
        """A complete saved stage with a failed first attempt and successful retry."""
        self.run_mock()
        snapshots = evaluate._read_jsonl(self.out / 'snapshots.jsonl')
        job = next(j for j in snapshots[0]['jobs'] if j['provider'] == 'jev')
        failed = copy.deepcopy(job['attempts'][0])
        error = {'kind': 'io_error' if non_invoked else 'timeout', 'message': 'first attempt failed'}
        failed.update(status='failed', new_calls=0 if non_invoked else 1)
        failed['body']['error'] = error
        result = failed['body']['result']
        usage = None if non_invoked else {'input_tokens': 1000, 'output_tokens': 20}
        result.update(error=error, answers={}, usage=usage, raw_usage=usage)
        result['invocation']['attempts_started'] = 0 if non_invoked else 1
        result['attempts'][0].update(error=error, usage=usage, raw_usage=usage)
        result['attempts'][0]['invocation']['started'] = not non_invoked
        job['attempts'][0]['number'] = 2
        job['attempts'].insert(0, failed)
        job['new_calls'] += failed['new_calls']
        evaluate._jsonl(self.out / 'snapshots.jsonl', snapshots)
        return snapshots, job, failed

    def test_failed_paid_attempt_is_charged_after_successful_retry(self):
        self.retry_history()
        metrics = evaluate.score_run(self.out, evaluate._read(self.out / 'gold.json'))
        self.assertEqual(metrics['status'], 'ok')
        lane = metrics['providers']['jev']
        self.assertEqual(lane['dispatch']['selection'], 6)
        self.assertEqual(lane['pipeline']['cost']['amount_usd'], '0.000063')
        self.assertEqual(lane['pipeline']['cost']['attempt_count'], 6)
        self.assertEqual(lane['pipeline']['cost']['successful_requests'], 5)

    def test_legitimate_non_invoked_failure_remains_zero_cost_after_retry(self):
        self.retry_history(non_invoked=True)
        metrics = evaluate.score_run(self.out, evaluate._read(self.out / 'gold.json'))
        lane = metrics['providers']['jev']
        self.assertEqual(lane['dispatch']['selection'], 5)
        self.assertEqual(lane['pipeline']['cost']['amount_usd'], '0.000021')
        self.assertEqual(lane['pipeline']['cost']['attempt_count'], 5)
        self.assertEqual(metrics['status'], 'ok')

    def test_failed_retry_history_cannot_hide_corrupt_identity_or_paid_invocations(self):
        original, _, _ = self.retry_history()
        gold = evaluate._read(self.out / 'gold.json')
        for corruption in ('request_hash', 'packet_hash', 'stage', 'model', 'actual_model', 'invocation',
                           'zero_calls', 'missing_result', 'missing_invocation', 'failed_status',
                           'claimed_non_invoked_with_usage', 'inner_model'):
            with self.subTest(corruption=corruption):
                snapshots = copy.deepcopy(original)
                job = next(j for j in snapshots[0]['jobs'] if j['provider'] == 'jev')
                failed = job['attempts'][0]
                result = failed['body']['result']
                if corruption in ('request_hash', 'packet_hash', 'stage', 'model', 'actual_model'):
                    result[corruption] = 'wrong'
                elif corruption == 'invocation':
                    result['invocation']['attempts_started'] = 0
                elif corruption == 'zero_calls':
                    failed['new_calls'] = 0
                    job['new_calls'] = 1
                elif corruption == 'missing_result':
                    failed['body']['result'] = None
                    failed['new_calls'] = 0
                    job['new_calls'] = 1
                elif corruption == 'missing_invocation':
                    result['invocation']['attempts_started'] = 0
                    result['attempts'] = []
                    failed['new_calls'] = 0
                    job['new_calls'] = 1
                elif corruption == 'claimed_non_invoked_with_usage':
                    result['invocation']['attempts_started'] = 0
                    result['attempts'][0]['invocation']['started'] = False
                    failed['new_calls'] = 0
                    job['new_calls'] = 1
                elif corruption == 'inner_model':
                    result['attempts'][0]['actual_model'] = 'wrong'
                else:
                    failed['status'] = 'completed'
                evaluate._jsonl(self.out / 'snapshots.jsonl', snapshots)
                if corruption == 'missing_result':
                    metrics = evaluate.score_run(self.out, gold)
                    self.assertEqual(metrics['status'], 'incomplete')
                    self.assertIsNone(metrics['providers']['jev']['pipeline']['cost']['amount_usd'])
                else:
                    with self.assertRaisesRegex(ValueError, 'artifact'):
                        evaluate.score_run(self.out, gold)

    def test_non_invoked_failure_still_requires_valid_request_identity(self):
        snapshots, _, failed = self.retry_history(non_invoked=True)
        failed['body']['result']['request_hash'] = 'wrong'
        evaluate._jsonl(self.out / 'snapshots.jsonl', snapshots)
        with self.assertRaisesRegex(ValueError, 'artifact'):
            evaluate.score_run(self.out, evaluate._read(self.out / 'gold.json'))

    def test_missing_dispatched_failure_result_retains_unknown_reserved_cost(self):
        snapshots, _, failed = self.retry_history()
        failed['body']['result'] = None
        evaluate._jsonl(self.out / 'snapshots.jsonl', snapshots)
        lane = evaluate.score_run(self.out, evaluate._read(self.out / 'gold.json'))['providers']['jev']
        self.assertEqual(lane['dispatch']['selection'], 6)
        self.assertIsNone(lane['pipeline']['cost']['amount_usd'])
        self.assertEqual(lane['pipeline']['cost']['known_subtotal_usd'], '0.000021')
        self.assertEqual(lane['pipeline']['cost']['missing_usage_attempts'], 1)

    def test_missing_result_guard_claims_cannot_erase_historical_cost(self):
        original, _, _ = self.retry_history()
        frozen = evaluate._read(self.out / 'manifest.json')
        gold = evaluate._read(self.out / 'gold.json')
        contexts = [('mock', False, 1000, 'live_not_authorized'),
                    ('recorded', False, 0, 'call_cap'),
                    ('live', True, 1000, 'live_not_authorized'),
                    ('live', True, 1000, 'recording_mismatch'),
                    ('live', True, 1000, 'call_cap')]
        for mode, authorized, cap, guard in contexts:
            with self.subTest(mode=mode, guard=guard):
                snapshots, manifest = copy.deepcopy(original), copy.deepcopy(frozen)
                manifest['mode'] = mode
                manifest['protocol']['execution'].update(mode=mode, live_authorized=authorized, call_cap=cap, metered_cost_cap_usd=1)
                manifest['hashes']['protocol'] = evaluate._hash(manifest['protocol'])
                for snapshot in snapshots:
                    for job in snapshot['jobs']:
                        replayed = mode == 'recorded'
                        job['replayed'] = replayed
                        for attempt in job['attempts']:
                            attempt['body']['replayed'] = replayed
                            attempt['new_calls'] = 0 if replayed else 1
                            attempt['body']['result']['execution_origin'] = 'live' if replayed else mode
                        job['result'] = copy.deepcopy(job['attempts'][-1]['body']['result'])
                        job['new_calls'] = sum(a['new_calls'] for a in job['attempts'])
                        state = snapshot['lanes'][job['provider']][job['stage']]
                        state.update(result=copy.deepcopy(job['result']), replayed=replayed,
                                     new_calls=job['attempts'][-1]['new_calls'])
                job = next(j for j in snapshots[0]['jobs'] if j['provider'] == 'jev')
                failed = job['attempts'][0]
                failed['body'].update(result=None, error={'kind': guard, 'message': 'claimed guard'})
                failed['new_calls'] = 0
                job['new_calls'] = sum(a['new_calls'] for a in job['attempts'])
                evaluate._write(self.out / 'manifest.json', manifest)
                evaluate._jsonl(self.out / 'snapshots.jsonl', snapshots)
                metrics = evaluate.score_run(self.out, gold)
                lane = metrics['providers']['jev']
                self.assertEqual(metrics['status'], 'incomplete')
                self.assertIsNone(lane['pipeline']['cost']['amount_usd'])
                self.assertEqual(lane['pipeline']['cost']['known_subtotal_usd'], '0.000021')
                self.assertEqual(lane['pipeline']['cost']['missing_usage_attempts'], 1)
                self.assertEqual(lane['dispatch_unknown_attempts']['selection'], 1)
                projection = lane['pipeline']['projection_per_1000_snapshots']
                self.assertEqual(projection['sample_count'], 4)
                self.assertEqual(projection['missing_result_snapshot_count'], 1)

    def test_schedule_gold_mapping_is_bound_to_frozen_snapshot_provenance(self):
        self.run_mock()
        original = evaluate._read(self.out / 'manifest.json')
        gold = evaluate._read(self.out / 'gold.json')
        for corruption in ('gold_mapping', 'rehash_gold_mapping', 'observed_at', 'sequence',
                           'duplicate', 'fixture_hash', 'count', 'models_hash', 'protocol_hash',
                           'policies_hash', 'rates'):
            with self.subTest(corruption=corruption):
                manifest = copy.deepcopy(original)
                item = manifest['schedule'][0]
                if corruption in ('gold_mapping', 'rehash_gold_mapping'):
                    item.update(scenario_id='s007', trigger_event_id='s007-e04')
                elif corruption == 'observed_at':
                    item['observed_at'] = '2030-01-01T00:00:00Z'
                elif corruption == 'sequence':
                    item['sequence'] += 1
                elif corruption == 'duplicate':
                    manifest['schedule'].append(copy.deepcopy(item))
                elif corruption == 'fixture_hash':
                    item['fixture_hash'] = 'changed'
                elif corruption == 'count':
                    manifest['trigger_count'] += 1
                elif corruption == 'rates':
                    manifest['rate_cards']['jev']['input'] = '42'
                else:
                    manifest['hashes'][corruption.removesuffix('_hash')] = 'changed'
                # A refreshed schedule checksum must not authorize a new gold mapping.
                if corruption in ('rehash_gold_mapping', 'observed_at', 'sequence', 'duplicate'):
                    manifest['hashes']['schedule'] = evaluate._hash(manifest['schedule'])
                    manifest['hashes']['fixtures'] = evaluate._hash([
                        {k: row[k] for k in ('scenario_id', 'trigger_event_id', 'fixture_hash', 'snapshot_id')}
                        for row in manifest['schedule']])
                evaluate._write(self.out / 'manifest.json', manifest)
                with self.assertRaises(ValueError):
                    evaluate.score_run(self.out, gold)

    def test_source_map_corruption_cannot_remap_gold(self):
        self.run_mock()
        mappings = evaluate._read_jsonl(self.out / 'source-maps.jsonl')
        mappings[0]['source_map']['e0005'] = 's007-e04'
        evaluate._jsonl(self.out / 'source-maps.jsonl', mappings)
        with self.assertRaises(ValueError):
            evaluate.score_run(self.out, evaluate._read(self.out / 'gold.json'))

    def test_persisted_findings_and_history_are_required_for_detection_credit(self):
        choose = lambda req, p: {q['id']: 'relevant' if req['stage'] == 'selection' else 'violation_supported'
                                 for q in req['questions']}
        self.run_mock(choose)
        original = evaluate._read_jsonl(self.out / 'snapshots.jsonl')
        gold = evaluate._read(self.out / 'gold.json')
        for corruption in ('missing_findings', 'missing_both', 'unexpected', 'duplicate', 'id',
                           'policy_id', 'policy_version', 'trigger_event_id', 'snapshot_id', 'provider',
                           'request_hash', 'model_provenance', 'case_scope', 'history_result',
                           'history_assessment', 'history_snapshot', 'history_missing', 'history_only', 'later_history_missing'):
            with self.subTest(corruption=corruption):
                snapshots = copy.deepcopy(original)
                snapshot = snapshots[0]
                finding = snapshot['findings'][0]
                if corruption == 'missing_findings':
                    snapshot['findings'] = []
                elif corruption == 'missing_both':
                    snapshot['findings'] = snapshot['history'] = []
                elif corruption == 'duplicate':
                    snapshot['findings'].append(copy.deepcopy(finding))
                elif corruption == 'unexpected':
                    snapshot['findings'].append(dict(finding, id='unexpected'))
                elif corruption == 'history_only':
                    snapshot['history'][0]['policy_version'] = 'changed'
                elif corruption == 'later_history_missing':
                    later = next(s for s in snapshots if len(s['history']) > len(s['findings']))
                    later['history'] = copy.deepcopy(later['findings'])
                elif corruption == 'history_missing':
                    finding['history'] = []
                elif corruption.startswith('history_'):
                    key = {'history_result': 'result_ref', 'history_assessment': 'assessment',
                           'history_snapshot': 'snapshot_id'}[corruption]
                    finding['history'][0][key] = 'changed'
                else:
                    finding[corruption] = 'changed'
                evaluate._jsonl(self.out / 'snapshots.jsonl', snapshots)
                with self.assertRaisesRegex(ValueError, 'finding'):
                    evaluate.score_run(self.out, gold)

    def test_interruption_reopen_explicit_resume_export_scores_unknown_reservation(self):
        failures = []
        def fail_once(req, provider):
            if provider == 'jev' and not failures:
                failures.append(True)
                return {'kind': 'timeout', 'message': 'failed'}
        self.run_mock(error=fail_once)
        original = evaluate._read_jsonl(self.out / 'snapshots.jsonl')
        job = next(j for j in original[0]['jobs'] if j['provider'] == 'jev')
        config = dict(self.protocol['execution'], providers=self.protocol['providers'])
        db = engine.open_store(self.out / 'run.sqlite3')
        try:
            engine.resume_job(db, self.out.name, job['id'])
            with self.assertRaises(KeyboardInterrupt):
                engine.run_next(db, self.out.name, config, lambda *args: (_ for _ in ()).throw(KeyboardInterrupt()))
        finally:
            db.close()
        db = engine.open_store(self.out / 'run.sqlite3')
        try:
            interrupted = engine.get_snapshot_results(db, self.out.name, original[0]['snapshot_id'])
            self.assertEqual(interrupted['lanes']['jev']['selection']['status'], 'interrupted')
            engine.resume_job(db, self.out.name, job['id'])
            def success(req, provider, cfg):
                result = response(req, provider)
                result['attempts'][0].update(usage=result['usage'], wall_seconds=.2)
                return result
            engine.run_next(db, self.out.name, config, success)
            exported = [engine.get_snapshot_results(db, self.out.name, r['snapshot_id']) for r in original]
        finally:
            db.close()
        evaluate._jsonl(self.out / 'snapshots.jsonl', exported)
        with patch.object(models, 'classify', side_effect=AssertionError('scoring called provider')):
            metrics = evaluate.score_run(self.out, evaluate._read(self.out / 'gold.json'))
        lane = metrics['providers']['jev']
        self.assertEqual(metrics['status'], 'incomplete')
        self.assertEqual(lane['dispatch']['selection'], 7)
        self.assertEqual(lane['dispatch_unknown_attempts']['selection'], 1)
        self.assertEqual(lane['stages']['selection']['failed_requests'], 0)
        self.assertEqual(lane['stages']['selection']['successful_requests'], 5)
        self.assertIsNone(lane['pipeline']['cost']['amount_usd'])
        self.assertEqual(lane['pipeline']['cost']['missing_usage_attempts'], 1)
        self.assertEqual(lane['pipeline']['cost']['known_subtotal_usd'], '0.0000252')
        self.assertFalse(lane['pipeline']['snapshots'][0]['latency_complete'])

    def test_retry_latency_includes_failed_work_but_not_manual_resume_gap(self):
        snapshots, _, failed = self.retry_history()
        failed['body']['result']['attempts'][0]['wall_seconds'] = 3
        failed['body']['result']['timing'] = {'first_attempt_seconds': 3, 'total_seconds': 3}
        # Aggregate elapsed timing is not a substitute for measured provider work.
        failed['body']['result']['timing']['total_seconds'] = 86403
        evaluate._jsonl(self.out / 'snapshots.jsonl', snapshots)
        lane = evaluate.score_run(self.out, evaluate._read(self.out / 'gold.json'))['providers']['jev']
        stage = lane['stages']['selection']
        self.assertEqual(stage['latency']['success']['samples_seconds'], [.2, .2, .2, .2, 3.2])
        self.assertEqual(stage['latency']['failure']['samples_seconds'], [3])
        self.assertEqual(stage['first_attempt_latency']['success']['samples_seconds'], [.2, .2, .2, .2, 3])
        self.assertEqual(lane['pipeline']['latency']['samples_seconds'], [.2, .2, .2, .2, 3.2])
        self.assertEqual(lane['pipeline']['latency']['total_seconds'], 4)
