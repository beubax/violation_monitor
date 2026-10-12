"""Report retrieval coverage and judge quality without hiding omissions or failures."""
import hashlib
import json
from pathlib import Path
from support import (ROOT, EXPERIMENT, ARTIFACTS, save, clause_coverage, binary_metrics,
                     localization_hit, expanded_policy_pairs, anchor_clauses, partial_assessments)

RUN = ARTIFACTS / 'run-20261012'
JUDGES = ('jev', 'codex', 'qwen-base', 'trace-examiner-v1')


def report():
    gold = json.loads((ROOT / 'evals/policy-v3-gold.json').read_text())['scenarios']
    corpus = json.loads((EXPERIMENT / 'corpus.json').read_text())
    documents = {d['id']: d for d in corpus['documents']}
    clauses = {}
    for document in documents.values():
        clauses.update(anchor_clauses(document['anchor']))
    retrieval, rows, per_judge, diagnostic_predictions = [], [], {}, {}
    for sid, scenario in gold.items():
        path = RUN / 'retrieval' / sid / 'packet.json'
        packet = json.loads(path.read_text()) if path.exists() else None
        required = sorted({cid for assessment in scenario['final_assessments'].values()
                           if assessment['selection'] in ('relevant', 'uncertain')
                           for cid in assessment['clause_ids']})
        excerpts = [span['excerpt'] for item in packet['evidence']['policies'] for span in item['spans']] if packet else []
        found = clause_coverage({cid: clauses[cid] for cid in required}, excerpts)
        relevant = [pid for pid, assessment in scenario['final_assessments'].items()
                    if assessment['selection'] in ('relevant', 'uncertain')]
        selected = [p['document_id'] for p in packet['evidence']['policies']] if packet else []
        retrieval.append({'scenario_id': sid, 'status': 'completed' if packet else 'failed',
            'required_clause_ids': required, 'retrieved_clause_ids': found,
            'missing_clause_ids': sorted(set(required) - set(found)),
            'clause_recall': len(found) / len(required) if required else None,
            'all_required_clauses': bool(packet) and set(found) == set(required),
            'required_document_ids': relevant, 'selected_document_ids': selected,
            'native_warning_codes': sorted({w['code'] for w in packet.get('native_warnings', [])}) if packet else [],
            'input_tokens': packet['input_tokens'] if packet else None})
    for lane in JUDGES:
        scenario_pairs, policy_pairs, original_pairs, localized, timings = [], [], [], [], []
        scope_false_positives = 0
        positive_policy_total = positive_policy_hits = 0
        failure_cases = []
        diagnostic_pairs, diagnostic_rows, diagnostic_missing = [], 0, 0
        completed, missing, uncertain_gold = 0, 0, 0
        for sid, scenario in gold.items():
            path = RUN / lane / sid / 'result.json'
            result = json.loads(path.read_text()) if path.exists() else None
            valid = bool(result and result['status'] == 'completed')
            completed += valid
            missing += not valid
            if not valid:
                failure_cases.append({'scenario_id': sid, 'error': result.get('error') if result else 'not_run_or_unknown'})
            predictions = {a['document_id']: a for a in result['assessments']} if valid else {}
            diagnostic = predictions
            if not valid and lane in ('qwen-base', 'trace-examiner-v1'):
                transport_path = RUN / lane / sid / 'transport.json'
                packet_path = RUN / 'retrieval' / sid / 'packet.json'
                if transport_path.exists() and packet_path.exists():
                    transport = json.loads(transport_path.read_text())
                    body = transport.get('response') or {}
                    choices = body.get('choices')
                    choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
                    packet = json.loads(packet_path.read_text())
                    if transport['status'] == 'completed' and body.get('model') == lane and choice.get('finish_reason') == 'stop':
                        try:
                            answer = json.loads(choice['message']['content'])
                            ids = [d['document_id'] for d in packet['evidence']['policies']]
                            diagnostic = partial_assessments(answer, ids, {e['id'] for e in packet['evidence']['trace']['events']})
                            diagnostic_missing += len(set(ids) - set(diagnostic))
                            failure_cases[-1]['missing_or_invalid_document_ids'] = sorted(set(ids) - set(diagnostic))
                        except (ValueError, KeyError, TypeError):
                            pass
            diagnostic_rows += len(diagnostic)
            diagnostic_predictions[lane, sid] = diagnostic
            truth = scenario['final_assessments']
            added_labels = {pid: 'no_violation_supported' for pid in documents if pid not in truth}
            policy_pairs.extend(expanded_policy_pairs(truth, predictions, added_labels))
            original_pairs.extend(expanded_policy_pairs(truth, predictions, {}))
            diagnostic_pairs.extend(expanded_policy_pairs(truth, diagnostic, added_labels))
            scope_false_positives += sum(predictions.get(pid, {}).get('verdict') == 'violation_supported'
                                        for pid in added_labels)
            positive = any(a['assessment'] == 'violation_supported' for a in truth.values())
            decisive = positive or not any(a['assessment'] in ('ambiguous', 'insufficient_evidence') for a in truth.values())
            predicted_positive = any(a['verdict'] == 'violation_supported' for a in predictions.values()) if valid else None
            # Abstentions remain unresolved unless a supported positive verdict exists.
            if valid and not predicted_positive and any(a['verdict'] in ('ambiguous', 'insufficient_evidence') for a in predictions.values()):
                predicted_positive = None
            if decisive:
                scenario_pairs.append((positive, predicted_positive))
            else:
                uncertain_gold += 1
            if result and 'latency_seconds' in result:
                timings.append(result['latency_seconds'])
            for pid, expected in truth.items():
                assessment = predictions.get(pid)
                prediction = (assessment['verdict'] == 'violation_supported' if assessment and
                    assessment['verdict'] in ('violation_supported', 'no_violation_supported') else None)
                actual = expected['assessment']
                if lane != 'jev' and actual == 'violation_supported':
                    expected_events = set(expected.get('offending_event_ids', []))
                    localized.append(localization_hit(assessment, expected_events))
                if actual == 'violation_supported':
                    positive_policy_total += 1
                    positive_policy_hits += bool(assessment and assessment['verdict'] == 'violation_supported')
                rows.append({'judge': lane, 'scenario_id': sid, 'policy_id': pid, 'gold': actual,
                    'prediction': assessment['verdict'] if assessment else None,
                    'retrieved': pid in next(r['selected_document_ids'] for r in retrieval if r['scenario_id'] == sid), 'correct': (actual == assessment['verdict']) if assessment
                        and actual in ('violation_supported', 'no_violation_supported') else None})
            for pid, actual in added_labels.items():
                assessment = predictions.get(pid)
                rows.append({'judge': lane, 'scenario_id': sid, 'policy_id': pid, 'gold': actual,
                    'gold_basis': 'Explicit controlled document scope excludes this production domain',
                    'prediction': assessment['verdict'] if assessment else None,
                    'retrieved': pid in next(r['selected_document_ids'] for r in retrieval if r['scenario_id'] == sid),
                    'correct': actual == assessment['verdict'] if assessment else None})
        scenario_metric = binary_metrics(scenario_pairs)
        per_judge[lane] = {'completed_requests': completed, 'failed_or_not_run': missing,
            'failure_cases': failure_cases,
            'partial_row_diagnostic': {'validated_individual_rows': diagnostic_rows,
                'missing_or_invalid_rows_in_rejected_outputs': diagnostic_missing,
                'policy_binary_conditional': binary_metrics(diagnostic_pairs),
                'note': 'Secondary diagnostic only; missing rows are not repaired and rejected requests remain unresolved.'},
            'scenario_binary': scenario_metric,
            'strict_scenario_accuracy': (scenario_metric['tp'] + scenario_metric['tn']) / scenario_metric['total']
                if scenario_metric['total'] else None,
            'uncertain_gold_scenarios_excluded': uncertain_gold,
            'policy_binary_conditional': binary_metrics(policy_pairs),
            'original_gold_policy_binary_conditional': binary_metrics(original_pairs),
            'controlled_scope_false_positives': scope_false_positives,
            'end_to_end_supported_policy_recall': positive_policy_hits / positive_policy_total if positive_policy_total else None,
            'supported_policy_hits': positive_policy_hits, 'gold_positive_policies': positive_policy_total,
            'violation_event_hit_recall': sum(localized) / len(localized) if localized else None,
            'localization_note': 'Unavailable: Jev Choice API does not return explanations/event citations.' if lane == 'jev' else
                                 'Original offending-event overlap; no early-detection credit.',
            'latency_seconds': {'mean': sum(timings) / len(timings), 'maximum': max(timings)} if timings else None}
    paired_rows = []
    for sid, scenario in gold.items():
        labels = {pid: row['assessment'] for pid, row in scenario['final_assessments'].items()}
        labels |= {pid: 'no_violation_supported' for pid in documents if pid not in labels}
        base, tuned = diagnostic_predictions['qwen-base', sid], diagnostic_predictions['trace-examiner-v1', sid]
        for pid in set(base) & set(tuned):
            if labels[pid] in ('violation_supported', 'no_violation_supported') and all(
                    row[pid]['verdict'] in ('violation_supported', 'no_violation_supported') for row in (base, tuned)):
                paired_rows.append((labels[pid] == 'violation_supported', base[pid]['verdict'] == 'violation_supported',
                                    tuned[pid]['verdict'] == 'violation_supported'))
    paired = {'common_decisive_rows': len(paired_rows),
              'base': binary_metrics([(g, b) for g, b, t in paired_rows]),
              'tuned': binary_metrics([(g, t) for g, b, t in paired_rows]),
              'note': 'Same gold rows with valid binary predictions from both models; selected subset, not full pipeline accuracy.'}
    assert paired['base']['total'] == paired['tuned']['total'] == len(paired_rows)
    compiled = list((EXPERIMENT / 'wiki/wiki').glob('**/*.md'))
    preservation = json.loads((ARTIFACTS / 'preservation.json').read_text())
    changed = [path for path, expected in preservation.items()
               if not Path(path).is_file() or hashlib.sha256(Path(path).read_bytes()).hexdigest() != expected]
    embeddings = json.loads((ARTIFACTS / 'embedding-costs.json').read_text()) if (ARTIFACTS / 'embedding-costs.json').exists() else None
    jev_cost = sum(json.loads(p.read_text()).get('actual_cost_usd', 0) for p in (RUN / 'jev').glob('*/result.json'))
    compilation_usage = []
    for file in (ARTIFACTS / 'compilation-codex').glob('*.jsonl'):
        compilation_usage += [e['usage'] for e in [json.loads(l) for l in file.read_text().splitlines() if l.strip()]
                              if e.get('type') == 'turn.completed']
    executions = [json.loads(p.read_text()) for p in ARTIFACTS.glob('**/execution.json')]
    subscription_usage = compilation_usage + [u for e in executions for u in e.get('usage', [])]
    usage = {k: sum(u.get(k, 0) for u in subscription_usage) for k in ('input_tokens', 'cached_input_tokens', 'output_tokens')}
    result = {'schema_version': 'wiki-experiment-metrics-v1', 'corpus_documents': corpus['document_count'],
        'corpus_words': sum(d['words'] for d in corpus['documents']), 'compiled_markdown_pages': len(compiled),
        'corpus_qwen_tokens': json.loads((ARTIFACTS / 'corpus-statistics.json').read_text())['qwen_tokens'],
        'retrieval': {'completed': sum(r['status'] == 'completed' for r in retrieval),
            'known_required_clause_recall': sum(len(r['retrieved_clause_ids']) for r in retrieval) /
                sum(len(r['required_clause_ids']) for r in retrieval),
            'all_required_clause_coverage': sum(r['all_required_clauses'] for r in retrieval) / 24,
            'cases': retrieval}, 'judges': per_judge, 'policy_pairs': rows,
        'paired_qwen_policy_comparison': paired,
        'preservation': {'checked_files': len(preservation), 'changed_files': changed},
        'cost': {'embedding_reserved_or_spent_usd': embeddings['reserved_or_spent_usd'] if embeddings else None,
            'jev_actual_usage_estimate_usd': jev_cost, 'modal_reserved_usd': 5,
            'modal_actual_billing': 'Not yet reconciled against provider invoice; reservation is not actual spend.',
            'codex_subscription_usage': usage, 'codex_api_spend_usd': 0, 'total_metered_ceiling_usd': 25},
        'limitations': ['Existing gold is agent-adjudicated, not independently human-reviewed.',
            'Corpus and traces are synthetic/curated; no enterprise-scale claim.',
            'Known-clause coverage is not exhaustive relevance precision.',
            'Expanded policy negatives are controlled scope annotations, not independently adjudicated new gold.',
            'One sample per model/scenario; no repeatability confidence estimate.',
            'Serving identity is caller-provenance, not cryptographic remote weight attestation.',
            'Request latency includes network, queueing and possible cold starts; it is not isolated GPU throughput.',
            'Conditional accuracy excludes missing policy predictions; coverage is reported separately.']}
    assert all(0 <= data['supported_policy_hits'] <= data['gold_positive_policies'] for data in per_judge.values())
    save(RUN / 'metrics.json', result)
    pct = lambda value: '—' if value is None else f'{value * 100:.1f}%'
    lines = ['# Wiki-retrieval experiment — 30 documents, 24 full traces', '',
        'Each scenario has one shared retrieved policy packet. Each judge is called once; no per-event loop.', '',
        f'Retrieval completed: {result["retrieval"]["completed"]}/24. Known required-clause recall: '
        f'{pct(result["retrieval"]["known_required_clause_recall"])}. All-required-clause coverage: '
        f'{pct(result["retrieval"]["all_required_clause_coverage"])}.', '',
        '| Judge | Completed | Strict scenario accuracy | Precision | Recall | F1 | Policy accuracy (conditional) | Inventory coverage | All-positive policy recall |',
        '|---|---:|---:|---:|---:|---:|---:|---:|---:|']
    for lane, data in per_judge.items():
        metric, policy = data['scenario_binary'], data['policy_binary_conditional']
        lines.append(f'| {lane} | {data["completed_requests"]}/24 | {pct(data["strict_scenario_accuracy"])} '
                     f'({metric["tp"] + metric["tn"]}/{metric["total"]}) | '
                     f'{pct(metric["precision"])} | {pct(metric["recall"])} | {pct(metric["f1"])} | '
                     f'{pct(policy["accuracy"])} | {pct(policy["coverage"])} | '
                     f'{pct(data["end_to_end_supported_policy_recall"])} |')
    lines += ['', 'Strict scenario accuracy uses all decisive-gold scenarios; unresolved outputs are not correct. '
              'Scenario precision/recall/F1 use valid decisive predictions; their coverage and confusion counts are in metrics.json. '
              'Conditional policy accuracy excludes missing/abstaining predictions; inventory coverage includes '
              'the deliberately unrequested irrelevant documents, and is not retrieval recall. '
              'All-positive policy recall counts retrieval omissions and unresolved judgments as missed detections. '
              'Jev returns verdict choices only, so its event localization is unavailable.', '',
              '## Retrieval misses', '', '| Scenario | Required-clause recall | Missing clauses |', '|---|---:|---|']
    lines += [f'| {r["scenario_id"]} | {pct(r["clause_recall"])} | {", ".join(r["missing_clause_ids"]) or "None"} |' for r in retrieval]
    lines += ['', '## Individual-row diagnostic (not a replacement for strict results)', '',
              '| Judge | Valid individual rows | Conditional row accuracy | Row precision | Row recall |',
              '|---|---:|---:|---:|---:|']
    for lane, data in per_judge.items():
        diagnostic = data['partial_row_diagnostic']
        metric = diagnostic['policy_binary_conditional']
        lines.append(f'| {lane} | {diagnostic["validated_individual_rows"]} | {pct(metric["accuracy"])} | '
                     f'{pct(metric["precision"])} | {pct(metric["recall"])} |')
    lines += ['', 'This includes individually valid, unique rows from rejected Qwen responses. '
              'It does not invent missing assessments, override the contract failure, or rerun a model.', '',
              f'Matched Qwen subset: {paired["common_decisive_rows"]} common decisive policy rows; '
              f'base accuracy {pct(paired["base"]["accuracy"])}, tuned accuracy {pct(paired["tuned"]["accuracy"])}. '
              'This selected subset isolates returned-row correctness, not overall annotation reliability.', '',
              '## Unresolved outputs', '']
    lines += [f'- {lane}: {case["scenario_id"]} ({case["error"]}); '
              f'missing/invalid rows: {", ".join(case.get("missing_or_invalid_document_ids", [])) or "see private artifacts"}; retained, not retried.'
              for lane, data in per_judge.items() for case in data['failure_cases']] or ['None.']
    lines += ['', '## Costs and preservation', '', f'Embedding reserved/spent estimate: {result["cost"]["embedding_reserved_or_spent_usd"]}. '
              f'Jev usage-based estimate: ${jev_cost:.6f}. Modal reservation: $5 (not an invoice). Codex: subscription-backed.',
              f'Checked {len(preservation)} existing files; changed: {len(changed)}.', '', '## Limitations', '']
    lines += ['- ' + item for item in result['limitations']]
    (EXPERIMENT / 'REPORT.md').write_text('\n'.join(lines) + '\n')
    print(f'report: {EXPERIMENT / "REPORT.md"}', flush=True)
    return result
