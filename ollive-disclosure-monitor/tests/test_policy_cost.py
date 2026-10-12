import copy
import importlib
import unittest


class CostTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('monitor.policy_cost'), 'cost accounting module missing')
        self.cost = importlib.import_module('monitor.policy_cost')
        self.card = copy.deepcopy(self.cost.RATE_CARDS['codex'])

    def usage(self, **changes):
        return dict(input_tokens=10000, cached_input_tokens=2000, cache_write_input_tokens=1000,
                    output_tokens=500, input_semantics='includes_cache', **changes)

    def test_disjoint_categories_and_reasoning_not_added_twice(self):
        value = self.cost.estimate_attempt_cost('codex', self.usage(reasoning_output_tokens=200), self.card)
        self.assertEqual(value['amount_usd'], '0.0438')
        value = self.cost.estimate_attempt_cost('codex', dict(self.usage(), cached_input_tokens=0, cache_write_input_tokens=0), self.card)
        self.assertEqual(value['amount_usd'], '0.05')
        self.assertIsNone(value['subscription_amount_usd'])

    def test_jev_input_only_pricing(self):
        value = self.cost.estimate_attempt_cost('jev', {'input_tokens': 10000, 'output_tokens': 200}, self.cost.RATE_CARDS['jev'])
        self.assertEqual(value['amount_usd'], '0.00042')
        self.assertEqual(self.cost.estimate_attempt_cost('jev', {'input_tokens': 10000}, self.cost.RATE_CARDS['jev'])['amount_usd'], '0.00042')

    def test_exact_context_boundary(self):
        for tokens, expected in [(272000, '1.098'), (272001, '2.191008')]:
            value = self.cost.estimate_attempt_cost('codex', dict(self.usage(), input_tokens=tokens, cached_input_tokens=0, cache_write_input_tokens=0), self.card)
            self.assertEqual(value['amount_usd'], expected)

    def test_unknown_cache_and_semantics_preserve_known_output_subtotal(self):
        for usage in [{'input_tokens': 10000, 'output_tokens': 500}, dict(self.usage(), input_semantics=None)]:
            value = self.cost.estimate_attempt_cost('codex', usage, self.card)
            self.assertIsNone(value['amount_usd'])
            self.assertEqual(value['known_subtotal_usd'], '0.01')
            self.assertTrue(value['missing_fields'])

    def test_invalid_categories_and_unknown_model_never_price(self):
        for usage in [dict(self.usage(), input_tokens=-1), dict(self.usage(), cached_input_tokens=10001), dict(self.usage(), output_tokens=True),
                      dict(self.usage(), reasoning_output_tokens=-1), dict(self.usage(), reasoning_output_tokens=501)]:
            self.assertIsNone(self.cost.estimate_attempt_cost('codex', usage, self.card)['amount_usd'])
        self.card['model'] = 'other-model'
        self.assertIsNone(self.cost.estimate_attempt_cost('codex', self.usage(), self.card)['amount_usd'])

    def test_failed_retried_partial_cost_and_zero_success_denominators(self):
        known = self.cost.estimate_attempt_cost('codex', self.usage(), self.card)
        missing = self.cost.estimate_attempt_cost('codex', None, self.card)
        summary = self.cost.summarize_cost([known, known, missing], 0)
        self.assertIsNone(summary['amount_usd'])
        self.assertEqual(summary['known_subtotal_usd'], '0.0876')
        self.assertEqual(summary['missing_usage_attempts'], 1)
        self.assertIsNone(summary['cost_per_successful_request_usd'])
        self.assertEqual(self.cost.summarize_cost([known, known], 1)['cost_per_successful_request_usd'], '0.0876')

    def test_recorded_replay_keeps_attribution_with_zero_new_spend(self):
        cost = dict(self.cost.estimate_attempt_cost('jev', {'input_tokens': 10000, 'output_tokens': 0}, self.cost.RATE_CARDS['jev']), replayed=True)
        result = self.cost.summarize_cost([cost], 1)
        self.assertEqual(result['amount_usd'], '0.00042')
        self.assertEqual(result['new_spend_usd'], '0')
        codex = dict(self.cost.estimate_attempt_cost('codex', self.usage(), self.card), replayed=True)
        self.assertEqual(self.cost.summarize_cost([codex], 1)['new_spend_usd'], '0')

    def test_cli_mapping_preserves_unknown_semantics_and_raw_fields(self):
        raw = {'input_tokens': 10, 'cached_input_tokens': 2, 'output_tokens': 4}
        normalized = self.cost.normalize_usage('codex', raw, 'codex-cli 0.156.1')
        self.assertEqual(normalized['raw_usage'], raw)
        self.assertIsNone(normalized['input_semantics'])
        self.assertIsNone(normalized['cache_write_input_tokens'])
        self.assertIn('mapping_status', normalized)
        self.assertEqual(normalized['mapping_status'], 'unknown')
        self.assertIn('cache-write', normalized['mapping_reason'])

    def test_disjoint_input_counts_are_usable_without_cli_mapping(self):
        usage = {'ordinary_input_tokens': 7000, 'cached_input_tokens': 2000,
                 'cache_write_input_tokens': 1000, 'output_tokens': 500}
        value = self.cost.estimate_attempt_cost('codex', usage, self.card)
        self.assertEqual(value['amount_usd'], '0.0438')

    def test_retry_spend_per_stage_request_uses_unique_request_denominator(self):
        cost = dict(self.cost.estimate_attempt_cost('codex', self.usage(), self.card), job_id='same-stage-request')
        result = self.cost.summarize_cost([cost, cost], 1)
        self.assertEqual(result['cost_per_attempted_request_usd'], '0.0876')
        self.assertEqual(result['attempt_count'], 2)

    def test_incomplete_context_rate_metadata_never_uses_short_context_price(self):
        for key in ('context_threshold', 'input_multiplier', 'output_multiplier'):
            with self.subTest(missing=key):
                card = dict(self.card)
                del card[key]
                value = self.cost.estimate_attempt_cost('codex', dict(self.usage(), input_tokens=300000), card)
                self.assertIsNone(value['amount_usd'])
                self.assertIn(key, value['missing_fields'])
        for invalid in (None, True, -1, 272000.0, '272000'):
            with self.subTest(threshold=invalid):
                value = self.cost.estimate_attempt_cost('codex', self.usage(), dict(self.card, context_threshold=invalid))
                self.assertIsNone(value['amount_usd'])
                self.assertIn('context_threshold', value['missing_fields'])

    def test_missing_output_preserves_disjoint_input_subtotal(self):
        usage = {'ordinary_input_tokens': 7000, 'cached_input_tokens': 2000, 'cache_write_input_tokens': 1000}
        value = self.cost.estimate_attempt_cost('codex', usage, self.card)
        self.assertIsNone(value['amount_usd'])
        self.assertEqual(value['known_subtotal_usd'], '0.0338')
        self.assertIn('output_tokens', value['missing_fields'])
