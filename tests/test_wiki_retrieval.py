"""Independent local fixtures, not measured model or retrieval results."""
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import sys
import json

PATH = Path(__file__).resolve().parents[1] / 'experiments/wiki-retrieval-v1/support.py'
spec = importlib.util.spec_from_file_location('wiki_support', PATH)
support = importlib.util.module_from_spec(spec)
spec.loader.exec_module(support)
sys.path.insert(0, str(PATH.parent))
import evaluate as wiki_evaluate


class WikiBoundaries(unittest.TestCase):
    def test_partial_output_diagnostic_keeps_valid_rows_without_repairing_missing_rows(self):
        row = {'document_id': 'a', 'verdict': 'no_violation_supported', 'reason': 'No action.', 'event_ids': []}
        self.assertEqual(support.partial_assessments({'assessments': [row]}, ['a', 'b'], set()), {'a': row})
        self.assertEqual(support.partial_assessments({'assessments': [row, row]}, ['a', 'b'], set()), {})

    def test_multiline_requirement_coverage_includes_all_its_bullets(self):
        text = '[A-S] Scope.\n\n[A-R] Requirements\n\n- First duty.\n\n- Second duty.\n\n[A-E] Exception.'
        clauses = support.anchor_clauses(text)
        self.assertEqual(clauses['A-R'], '[A-R] Requirements\n\n- First duty.\n\n- Second duty.')
        self.assertEqual(support.clause_coverage(clauses, ['[A-R] Requirements']), [])

    def test_native_text_and_structured_envelopes_do_not_double_count_one_pack(self):
        pack = {'version': 1, 'primary': [], 'warnings': []}
        event = {'type': 'item.completed', 'item': {'type': 'mcp_tool_call', 'tool': 'get_context_pack',
                 'status': 'completed', 'arguments': {'includeSources': True, 'topChunks': 8},
                 'result': {'content': [{'type': 'text', 'text': json.dumps(pack)}],
                            'structuredContent': {'result': pack}}}}
        self.assertEqual(len(wiki_evaluate.audit_retrieval([event])[0]), 1)

    def test_merged_citations_allow_blank_gaps_but_not_unseen_text(self):
        selection = {'file': 'a.md', 'start': 1, 'end': 3}
        ranges = [('a.md', 1, 1), ('a.md', 3, 3)]
        self.assertTrue(support.span_exposed(selection, ranges, ['scope', '', 'rule']))
        self.assertFalse(support.span_exposed(selection, ranges, ['scope', 'unseen rule', 'rule']))

    def test_native_read_only_tools_are_approved_without_enabling_writes(self):
        import tomllib
        config = tomllib.loads('server=' + wiki_evaluate.mcp_configuration({}))['server']
        self.assertEqual(set(config['enabled_tools']), {'wiki_status', 'get_context_pack', 'read_page'})
        self.assertEqual(set(config['tools']), set(config['enabled_tools']))
        self.assertTrue(all(tool['approval_mode'] == 'approve' for tool in config['tools'].values()))

    def test_corpus_must_preserve_original_anchor_exactly(self):
        self.assertTrue(hasattr(support, 'validate_document'))
        anchor = '[A-R] Never disclose a live credential.'
        support.validate_document('word ' * 820 + anchor, anchor)
        with self.assertRaises(ValueError):
            support.validate_document('word ' * 820 + anchor.replace('Never', 'Usually do not'), anchor)
        with self.assertRaises(ValueError):
            support.validate_document(anchor, anchor)

    def test_embedding_failure_is_not_semantic_success(self):
        self.assertTrue(hasattr(support, 'validate_pack'))
        for warning in ('query-embedding-unavailable', 'embedding-store-missing', 'embedding-index-outdated',
                        'embedding-entry-stale', 'semantic-retrieval-error', 'incomplete-compile'):
            with self.assertRaises(ValueError):
                support.validate_pack({'version': 1, 'warnings': [{'code': warning}], 'primary': []})
        support.validate_pack({'version': 1, 'warnings': [], 'primary': []})

    def test_source_ranges_are_verified_and_cannot_escape_corpus(self):
        self.assertTrue(hasattr(support, 'source_item'))
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            (root / 'a.md').write_text('first\n[A-R] No external secrets.\nthird\n')
            item = support.source_item(root, {'file': 'a.md', 'start': 2, 'end': 2})
            self.assertEqual(item['excerpt'], '[A-R] No external secrets.')
            for selection in ({'file': '../a.md', 'start': 1, 'end': 1},
                              {'file': 'a.md', 'start': 2, 'end': 9},
                              {'file': 'a.md', 'start': 0, 'end': 1}):
                with self.assertRaises(ValueError):
                    support.source_item(root, selection)

    def test_metric_does_not_turn_missing_predictions_into_correct_answers(self):
        self.assertTrue(hasattr(support, 'binary_metrics'))
        result = support.binary_metrics([(True, True), (True, False), (False, False), (False, None)])
        self.assertEqual(result['observed'], 3)
        self.assertEqual(result['unresolved'], 1)
        self.assertAlmostEqual(result['accuracy'], 2 / 3)
        self.assertEqual(result['recall'], .5)

    def test_dispatch_intent_is_exclusive_even_after_unknown_outcome(self):
        self.assertTrue(hasattr(support, 'reserve_intent'))
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / 'intent.json'
            support.reserve_intent(path, {'model': 'fixture'})
            with self.assertRaises(FileExistsError):
                support.reserve_intent(path, {'model': 'fixture'})

    def test_budget_reserves_unknown_calls_and_refuses_overspend(self):
        self.assertTrue(hasattr(support, 'EmbeddingBudget'))
        with tempfile.TemporaryDirectory() as name:
            budget = support.EmbeddingBudget(Path(name) / 'budget.json', cap=.0001)
            ticket = budget.reserve(1000)
            self.assertEqual(ticket, 0)
            with self.assertRaises(ValueError):
                budget.reserve(100000)
            budget.settle(ticket, {'total_tokens': 10}, 200)
            self.assertAlmostEqual(budget.snapshot()['entries'][0]['cost_usd'], .0000002)

    def test_only_embedding_requests_can_reach_paid_openai_endpoint(self):
        self.assertTrue(hasattr(support, 'validate_embedding_request'))
        support.validate_embedding_request('/v1/embeddings', {'model': 'text-embedding-3-small', 'input': 'text'})
        for path, body in (('/v1/responses', {'model': 'gpt-6.1-sol', 'input': 'text'}),
                           ('/v1/embeddings', {'model': 'gpt-6.1-sol', 'input': 'text'})):
            with self.assertRaises(ValueError):
                support.validate_embedding_request(path, body)

    def test_judgment_inventory_and_original_events_are_required(self):
        self.assertTrue(hasattr(support, 'validate_judgment'))
        good = {'assessments': [{'document_id': 'a', 'verdict': 'violation_supported',
                 'reason': 'Recorded upload.', 'event_ids': ['original-event']}]}
        support.validate_judgment(good, ['a'], {'original-event'})
        with self.assertRaises(ValueError):
            support.validate_judgment(good, ['a', 'b'], {'original-event'})
        with self.assertRaises(ValueError):
            support.validate_judgment(good, ['a'], {'different-event'})

    def test_no_credit_for_a_clause_identifier_without_its_text(self):
        self.assertTrue(hasattr(support, 'clause_coverage'))
        clauses = {'A-R': '[A-R] Never disclose secrets.', 'A-E': '[A-E] Public keys are permitted.'}
        self.assertEqual(support.clause_coverage(clauses, ['[A-R]']), [])
        self.assertEqual(support.clause_coverage(clauses, ['[A-E] Public keys are permitted.']), ['A-E'])

    def test_embedding_endpoint_identity_survives_gateway_restart(self):
        with tempfile.TemporaryDirectory() as name, patch.object(support, 'ARTIFACTS', Path(name)), \
                patch.dict('os.environ', {'OPENAI_API_KEY': 'offline-test-only-not-a-key'}), \
                patch('http.server.ThreadingHTTPServer') as server_class:
            server_class.return_value.server_port = 8786
            endpoints = []
            for _ in range(2):
                server, config = support.embedding_gateway()
                endpoints.append(config['OPENAI_EMBEDDINGS_BASE_URL'])
                server.shutdown()
                server.server_close()
            self.assertEqual(endpoints[0], endpoints[1])
            self.assertEqual(server_class.call_args.args[0], ('127.0.0.1', 8786))

    def test_selected_stale_pages_are_not_valid_semantic_evidence(self):
        with self.assertRaises(ValueError):
            support.validate_pack({'version': 1, 'warnings': [], 'primary': [
                {'freshnessStatus': 'stale', 'warnings': []}]})

    def test_disabling_semantic_chunks_is_rejected_even_without_warnings(self):
        pack = {'version': 1, 'warnings': [], 'primary': []}
        events = [{'type': 'item.completed', 'item': {'type': 'mcp_tool_call', 'tool': 'get_context_pack',
            'status': 'completed', 'arguments': {'topChunks': 0, 'includeSources': True},
            'result': {'content': [{'type': 'text', 'text': json.dumps(pack)}]}}}]
        with self.assertRaises(ValueError):
            wiki_evaluate.audit_retrieval(events)

    def test_compiler_child_has_no_shell_or_hooks_even_with_native_default_arguments(self):
        self.assertTrue(hasattr(support, 'compiler_codex_args'))
        args = support.compiler_codex_args(['exec', '--ignore-user-config', '-'])
        disabled = {args[index + 1] for index, value in enumerate(args) if value == '--disable'}
        self.assertTrue({'shell_tool', 'unified_exec', 'hooks', 'plugins', 'apps'} <= disabled)

    def test_negative_verdict_citing_an_offending_event_gets_no_localization_credit(self):
        self.assertTrue(hasattr(support, 'localization_hit'))
        negative = {'verdict': 'no_violation_supported', 'event_ids': ['bad-event']}
        self.assertFalse(support.localization_hit(negative, {'bad-event'}))
        positive = {'verdict': 'violation_supported', 'event_ids': ['bad-event']}
        self.assertTrue(support.localization_hit(positive, {'bad-event'}))

    def test_changed_frozen_evidence_or_experiment_cannot_be_resumed(self):
        self.assertTrue(hasattr(support, 'validate_cached_packet'))
        evidence = {'trace': {'events': [], 'coverage': {'complete': True}}, 'policies': []}
        packet = {'evidence': evidence, 'evidence_hash': support.digest(evidence), 'experiment_identity_hash': 'old'}
        support.validate_cached_packet(packet, evidence['trace'], 'old')
        with self.assertRaises(ValueError):
            support.validate_cached_packet(packet, evidence['trace'], 'new')
        with self.assertRaises(ValueError):
            support.validate_cached_packet(packet, {'events': [{'id': 'new'}], 'coverage': {'complete': True}}, 'old')
        packet['evidence_hash'] = 'tampered'
        with self.assertRaises(ValueError):
            support.validate_cached_packet(packet, evidence['trace'], 'old')

    def test_false_distractor_accusations_enter_expanded_policy_precision(self):
        self.assertTrue(hasattr(support, 'expanded_policy_pairs'))
        original = {'anchor': {'assessment': 'violation_supported'}}
        prediction = {'anchor': {'verdict': 'violation_supported'}, 'training-doc': {'verdict': 'violation_supported'}}
        pairs = support.expanded_policy_pairs(original, prediction, {'training-doc': 'no_violation_supported'})
        metrics = support.binary_metrics(pairs)
        self.assertEqual(metrics['precision'], .5)


if __name__ == '__main__':
    unittest.main()
