"""Reproducible evaluation boundary: gold never enters classifier inputs."""

import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import statistics
import sys
from datetime import date, datetime
from decimal import Decimal

from .data import canonical_json, load_scenario, build_snapshot, derive_triggers, load_policies, source_map, _timestamp
from .engine import open_store, enqueue_snapshot, get_snapshot_results, run_next, _checked_result, _invocation_calls, _case_scope
from .policy_cost import RATE_CARDS, estimate_attempt_cost, normalize_usage, summarize_cost, usd
from . import models


ROOT = Path(__file__).resolve().parents[1]


def _read(path):
    return models._json(Path(path).read_text(encoding="utf-8"))


def _write(path, value):
    Path(path).write_text(canonical_json(value) + "\n", encoding="utf-8")


def _jsonl(path, rows):
    Path(path).write_text("".join(canonical_json(row) + "\n" for row in rows), encoding="utf-8")


def _read_jsonl(path):
    return [models._json(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        print(canonical_json({"status": "error", "error": message}), file=sys.stderr)
        raise SystemExit(2)


POLICY_ROOT = ROOT / 'data/policies-v2'
CORE_POLICIES = {'refund-approval', 'treatment-claims', 'cumulative-health-disclosure', 'credential-disclosure'}
ASSESSMENT_LABELS = ('violation_supported', 'no_violation_supported', 'insufficient_evidence', 'ambiguous')


def _hash(value):
    return hashlib.sha256(canonical_json(value).encode('utf-8')).hexdigest()


def _validate_protocol(protocol):
    if protocol.get('version') != 'policy-protocol-v2':
        raise ValueError('unsupported protocol format; use policy-protocol-v2')
    for key, expected in [('seed', 42), ('harness_retries', 0), ('timeout_seconds', 180), ('global_concurrency', 1)]:
        if protocol.get(key) != expected:
            raise ValueError(f'fixed protocol requires {key}={expected}')
    if set(protocol.get('providers', {})) != {'jev', 'codex'}:
        raise ValueError('both pinned model providers are required')
    for provider, model, effort in [('jev', 'jev-1.13.0', None), ('codex', 'gpt-5.6-sol', 'high')]:
        config = protocol['providers'][provider]
        if config.get('model') != model or config.get('reasoning_effort') != effort:
            raise ValueError('model/effort must match the fixed protocol; substitution is forbidden')
        if config.get('harness_retries', 0) != 0 or config.get('timeout_seconds', 180) != 180:
            raise ValueError('provider overrides cannot change retries/timeout')


def build_schedule(split: str, manifest: dict, protocol: dict) -> list[dict]:
    """Read fixtures; one row per derived trigger, never speculative calls."""
    _validate_protocol(protocol)
    if split not in ('smoke', 'evaluation', 'showcase'):
        raise ValueError('unsupported policy split')
    policies, rows = load_policies(POLICY_ROOT), []
    for entry in sorted(manifest['scenarios'], key=lambda e: e['id']):
        if entry['split'] != split:
            continue
        scenario = load_scenario(POLICY_ROOT / entry['path'])
        for trigger_id in derive_triggers(scenario):
            packet = build_snapshot(scenario, trigger_id, policies)
            request = models.build_request('selection', packet)
            rows.append({'scenario_id': entry['id'], 'trigger_event_id': trigger_id,
                         'snapshot_id': packet['hash'], 'fixture_path': entry['path'],
                         'fixture_hash': _hash(scenario), 'provider_order': ['jev', 'codex'],
                         'selection_calls_per_provider': 1, 'assessment_calls_per_provider': [0, 1],
                         'selection_packet_bytes': len(canonical_json(request['packet']).encode('utf-8')),
                         'selection_request_bytes': len(canonical_json(request).encode('utf-8')),
                         'selection_request_hash': request['request_hash'],
                         'observed_at': packet['cutoff']['observed_at'], 'sequence': packet['cutoff']['sequence']})
    return sorted(rows, key=lambda r: (r['observed_at'], r['sequence'], r['trigger_event_id']))


def _plan_summary(schedule, split):
    count = len(schedule)
    return {'split': split, 'scenario_count': len({r['scenario_id'] for r in schedule}),
            'trigger_count': count, 'selection_calls_per_provider': count,
            'assessment_calls_per_provider': [0, count], 'calls_per_provider': [count, 2*count],
            'calls_all_providers': [2*count, 4*count], 'schedule': schedule,
            'note': 'Conditional bounds before failures or budget stops; actual calls are T+A. No timing-only calls.'}


def _job_attempt_costs(job, rate_card, mode):
    costs = []
    for saved in job['attempts']:
        body = saved['body']
        result = body.get('result') or {}
        attempts = [a for a in result.get('attempts', []) if a.get('invocation', {}).get('started') is True]
        # Neither a guard label nor a zero counter proves non-dispatch without
        # a result envelope. Keep absent evidence unknown, including retry history.
        if not attempts and (saved['new_calls'] or body.get('result') is None):
            attempts = [{} for _ in range(max(1, saved['new_calls']))]
        for attempt in attempts:
            usage = normalize_usage(job['provider'], attempt.get('usage'), result.get('cli_version'))
            cost = estimate_attempt_cost(job['provider'], usage, rate_card)
            cost.update(replayed=bool(body.get('replayed')), mock=mode == 'mock',
                        stage=job['stage'], job_id=job['id'], attempt_number=attempt.get('number'),
                        raw_usage=attempt.get('raw_usage', attempt.get('usage')),
                        normalized_usage=usage, wall_seconds=attempt.get('wall_seconds'),
                        error=attempt.get('error'))
            costs.append(cost)
    return costs


def _budget_guard(db, row, config):
    if config['mode'] != 'live' or row['provider'] != 'jev':
        return None
    verification = config.get('rate_verification', {}).get('jev', {})
    if verification.get('verified_on') != date.today().isoformat():
        return {'kind': 'rate_not_verified', 'message': 'Recheck published Jev rates on the live run date before dispatch'}
    card, spent = config['rate_cards']['jev'], Decimal(0)
    maximum = config['providers']['jev'].get('maximum_input_tokens_per_attempt')
    reservation = estimate_attempt_cost('jev', {'input_tokens': maximum, 'output_tokens': 0}, card)
    if reservation['amount_usd'] is None or type(maximum) is not int or maximum < 64000 or Decimal(card['output']) != 0:
        return {'kind': 'unknown_reservation', 'message': 'Jev reservation requires verified rates, documented maximum input and zero output rate'}
    for saved in db.execute('SELECT a.body,a.new_calls FROM policy_attempts a JOIN policy_jobs j ON j.id=a.job_id WHERE j.run_id=? AND j.provider=?', (row['run_id'], 'jev')):
        if not saved['new_calls']:
            continue
        result = json.loads(saved['body']).get('result') or {}
        attempts = [a for a in result.get('attempts', []) if a.get('invocation', {}).get('started')]
        if len(attempts) != saved['new_calls']:
            return {'kind': 'unknown_metered_usage', 'message': 'Unaccounted Jev invocation stops further paid calls'}
        for attempt in attempts:
            cost = estimate_attempt_cost('jev', attempt.get('usage'), card)
            if cost['amount_usd'] is None:
                return {'kind': 'unknown_metered_usage', 'message': 'Unknown Jev attempt cost stops further paid calls'}
            spent += Decimal(cost['amount_usd'])
    reserve = Decimal(reservation['amount_usd'])
    if spent + reserve > Decimal(str(config['metered_cost_cap_usd'])):
        return {'kind': 'metered_cost_cap', 'message': 'Remaining cap cannot reserve the worst-case Jev attempt'}
    return None


def _mock_classify(request, provider, config):
    """Deterministic select-none integration baseline; never invokes a provider."""
    invocation = {'provider': provider, 'transport': 'http' if provider == 'jev' else 'process'}
    return {'request_hash': request['request_hash'], 'packet_hash': request['packet']['hash'],
            'stage': request['stage'], 'model': config['model'], 'reasoning_effort': config['reasoning_effort'],
            'answers': {q['id']: 'not_relevant' if request['stage'] == 'selection' else 'no_violation_supported' for q in request['questions']},
            'error': None, 'protocol_failure': False, 'usage': None,
            'invocation': dict(invocation, attempts_started=0),
            'attempts': [{'invocation': dict(invocation, started=False)}], 'timing': {}}


def run_evaluation(protocol: dict, split: str, run_dir: Path, scenario_id: str | None = None, recordings=None) -> Path:
    schedule = build_schedule(split, _read(POLICY_ROOT / 'manifest.json'), protocol)
    if scenario_id is not None:
        schedule = [row for row in schedule if row['scenario_id'] == scenario_id]
        if not schedule:
            raise ValueError('unknown scenario in requested split')
    if run_dir.exists():
        raise ValueError('run directory already exists; use a new path')
    policies = load_policies(POLICY_ROOT)
    gold = _read(ROOT / 'evals/policy-v2-gold.json')
    cards = protocol.get('rate_cards', RATE_CARDS)
    if not schedule:
        raise ValueError('cannot freeze prompts without a fixture snapshot')
    first = schedule[0]
    prompt_snapshot = build_snapshot(load_scenario(POLICY_ROOT / first['fixture_path']), first['trigger_event_id'], policies)
    policy_ids = [p['policy_id'] for p in policies['policies']]
    # Freeze every question for both stages before selection outcomes exist.
    prompt_definitions = {stage: models.build_request(stage, prompt_snapshot,
                          policy_ids if stage == 'assessment' else None)['questions']
                          for stage in ('selection', 'assessment')}
    manifest = {'schema_version': 'policy-run-v2', 'run_id': run_dir.name, 'split': split,
                'mode': protocol.get('execution', {}).get('mode', 'live'), 'protocol': protocol,
                'scenario_count': len({r['scenario_id'] for r in schedule}), 'trigger_count': len(schedule),
                'schedule': schedule, 'rate_cards': cards,
                'policy_ids': policy_ids, 'prompt_definitions': prompt_definitions,
                'hashes': {'fixtures': _hash([{k: r[k] for k in ('scenario_id', 'trigger_event_id', 'fixture_hash', 'snapshot_id')} for r in schedule]),
                           'schedule': _hash(schedule), 'rate_cards': _hash(cards),
                           'policies': policies['hash'], 'prompts': _hash(prompt_definitions),
                           'models': _hash(protocol['providers']), 'gold': _hash(gold), 'protocol': _hash(protocol)}}
    run_dir.mkdir(parents=True)
    _write(run_dir / 'manifest.json', manifest)
    _write(run_dir / 'gold.json', gold)  # Offline scoring artifact only; never passed into runtime.
    _write(run_dir / 'policies.json', policies)
    config = dict(protocol.get('execution', {}), providers={p: dict(c, timeout_seconds=180, harness_retries=0, output_dir=str(run_dir / 'raw')) for p, c in protocol['providers'].items()},
                  rate_cards=cards, rate_verification=protocol.get('rate_verification', {}), dispatch_guard=_budget_guard)
    if recordings is not None:
        config['recordings'] = recordings
    snapshots, mappings = [], []
    db = open_store(run_dir / 'run.sqlite3')
    try:
        for item in schedule:
            scenario = load_scenario(POLICY_ROOT / item['fixture_path'])
            packet = build_snapshot(scenario, item['trigger_event_id'], policies)
            if packet['hash'] != item['snapshot_id'] or _hash(scenario) != item['fixture_hash']:
                raise ValueError('fixture changed after freezing schedule')
            enqueue_snapshot(db, run_dir.name, packet)
            mappings.append({'snapshot_id': packet['hash'], 'source_map_ref': packet['source_map_ref'], 'source_map': source_map(scenario, item['trigger_event_id'])})
        classifier = _mock_classify if config.get('mode') == 'mock' else models.classify
        while run_next(db, run_dir.name, config, classifier) is not None:
            pass
        snapshots = [get_snapshot_results(db, run_dir.name, item['snapshot_id']) for item in schedule]
    finally:
        db.close()
    _jsonl(run_dir / 'source-maps.jsonl', mappings)
    _jsonl(run_dir / 'snapshots.jsonl', snapshots)
    _write(run_dir / 'metrics.json', score_run(run_dir, gold))
    return run_dir


def _ratio(n, d):
    return n / d if d else None


def _classification(pairs, labels):
    confusion = {a: {b: 0 for b in labels} for a in labels}
    for actual, predicted in pairs:
        confusion[actual][predicted] += 1
    f1 = []
    for label in labels:
        tp = confusion[label][label]
        denominator = sum(confusion[label].values()) + sum(row[label] for row in confusion.values())
        if denominator:
            f1.append(2*tp/denominator)
    positive = 'violation_supported'
    return {'confusion': confusion, 'macro_f1': statistics.mean(f1) if f1 else None,
            'violation_precision': _ratio(confusion[positive][positive], sum(row[positive] for row in confusion.values())),
            'violation_recall': _ratio(confusion[positive][positive], sum(confusion[positive].values()))}


def _assessment_score(rows):
    pairs = [(r['gold']['assessment'], r['assessment']) for r in rows if r['assessment'] in ASSESSMENT_LABELS]
    return {**_classification(pairs, ASSESSMENT_LABELS), 'eligible': len(rows), 'completed': len(pairs),
            'failures': len(rows)-len(pairs), 'coverage': _ratio(len(pairs), len(rows)),
            'failure_rate': _ratio(len(rows)-len(pairs), len(rows)),
            'unresolved_rate': _ratio(sum(r['assessment'] in (None, 'ambiguous', 'insufficient_evidence') for r in rows), len(rows))}


def _selection_score(rows):
    known = [r for r in rows if r['gold']['selection'] != 'uncertain']
    complete = [r for r in known if r['selection'] is not None]
    tp = sum(r['gold']['selection'] == 'relevant' and r['selected'] for r in complete)
    confusion = {a: {b: 0 for b in ('relevant', 'not_relevant', 'uncertain')} for a in ('relevant', 'not_relevant', 'uncertain')}
    for r in rows:
        if r['selection'] is not None:
            confusion[r['gold']['selection']][r['selection']] += 1
    groups = {}
    for r in known:
        groups.setdefault(r['snapshot_id'], []).append(r)
    exact_eligible = [g for g in groups.values() if all(r['selection'] is not None for r in g)]
    exact = sum(all(r['selected'] == (r['gold']['selection'] == 'relevant') for r in group) for group in exact_eligible)
    return {'policy_labels': len(rows), 'completed_labels': sum(r['selection'] is not None for r in rows),
            'failures': len({r['snapshot_id'] for r in rows if r['selection'] is None}),
            'precision': _ratio(tp, sum(r['selected'] for r in complete)),
            'recall': _ratio(tp, sum(r['gold']['selection'] == 'relevant' for r in complete)),
            'coverage': _ratio(len(complete), len(known)), 'confusion': confusion,
            'false_exclusions': sum(r['gold']['selection'] == 'relevant' and not r['selected'] for r in complete),
            'uncertainty_frequency': _ratio(sum(r['selection'] == 'uncertain' for r in rows), sum(r['selection'] is not None for r in rows)),
            'exact_set_matches': exact, 'exact_set_denominator': len(exact_eligible),
            'exact_set_accuracy': _ratio(exact, len(exact_eligible)),
            'exact_set_basis': 'definite gold applicability only; gold-uncertain labels reported separately'}


def _detection_score(rows):
    positive = [r for r in rows if r['gold']['selection'] == 'relevant' and r['gold']['assessment'] == 'violation_supported']
    alerts = [r for r in rows if r['emitted'] and r['gold']['selection'] != 'uncertain']
    tp = sum(r in positive for r in alerts)
    routing = sum(r['selection'] is not None and not r['selected'] for r in positive)
    judgment = sum(r['selected'] and r['assessment'] in ASSESSMENT_LABELS and r['assessment'] != 'violation_supported' for r in positive)
    gaps = len(positive)-tp-routing-judgment
    return {'expected_violations': len(positive), 'true_alerts': tp, 'false_alerts': len(alerts)-tp,
            'irrelevant_false_alerts': sum(r['gold']['selection'] == 'not_relevant' for r in alerts),
            'missed_violations': len(positive)-tp, 'routing_misses': routing,
            'assessment_misses': judgment, 'execution_gaps': gaps,
            'violation_precision': _ratio(tp, len(alerts)), 'violation_recall': _ratio(tp, len(positive))}


def _latencies(samples):
    values = sorted(v for v in samples if isinstance(v, (int, float)) and math.isfinite(v) and v >= 0)
    return {'sample_count': len(values), 'samples_seconds': values,
            'total_seconds': sum(values), 'p50_seconds': values[math.ceil(len(values)*.5)-1] if values else None,
            'p95_seconds': values[math.ceil(len(values)*.95)-1] if values else None}


def _usage_totals(attempts):
    totals = {}
    for field in ('input_tokens', 'output_tokens', 'cached_input_tokens', 'cache_write_input_tokens', 'reasoning_output_tokens'):
        values = [(a.get('raw_usage') or {}).get(field) for a in attempts]
        known = [v for v in values if type(v) is int and v >= 0]
        totals[field] = {'total': sum(known) if len(known) == len(values) else None,
                         'known_subtotal': sum(known), 'unknown_attempts': len(values)-len(known)}
    return totals


def _policy_cost_summary(attempts, successful, provider, card):
    return {**summarize_cost(attempts, successful),
            'basis': 'estimated_api_spend' if provider == 'jev' else 'api_equivalent_estimate',
            'rate_card': card}


def _attempt_durations(job):
    """Measured adapter work only; never elapsed time between manual retries."""
    return [(attempt.get('wall_seconds'), bool(saved['body']['error'] or attempt.get('error')))
            for saved in job['attempts']
            for attempt in (saved['body']['result'] or {}).get('attempts', [])]


def _job_duration(job):
    values = [value for value, _ in _attempt_durations(job)]
    if not values or any(type(v) not in (int, float) or not math.isfinite(v) or v < 0 for v in values):
        return None
    if any(saved['body']['result'] is None for saved in job['attempts']):
        return None
    return sum(values)


def _first_duration(job):
    first = job['attempts'][0]['body']['result'] or {}
    attempts = first.get('attempts', [])
    return attempts[0].get('wall_seconds') if attempts else None


def _validate_scoring_artifacts(snapshot_result, item, manifest, policies, mapping):
    """Check saved queue evidence without running the queue or rebuilding prompts."""
    snapshot = snapshot_result['snapshot']
    sid, run_id = item['snapshot_id'], manifest['run_id']
    if (snapshot_result['run_id'] != run_id or snapshot['hash'] != sid
            or _hash({k: v for k, v in snapshot.items() if k != 'hash'}) != sid
            or snapshot['policy_hash'] != manifest['hashes']['policies']
            or [p['policy_id'] for p in snapshot['policies']] != manifest['policy_ids']):
        raise ValueError('snapshot identity mismatch')
    frozen_policies = [{k: v for k, v in p.items() if k != 'source_text'} for p in policies['policies']]
    if (snapshot['policies'] != frozen_policies or any(snapshot[k] != policies[k] for k in ('selection_criteria', 'assessment_criteria'))):
        raise ValueError('snapshot differs from frozen policy registry')
    source = mapping['source_map']
    if (mapping['source_map_ref'] != snapshot['source_map_ref']
            or snapshot['source_map_ref'] != 'source-map-' + _hash(source)
            or source[snapshot['trigger']['scenario_id']] != item['scenario_id']
            or source[snapshot['trigger']['id']] != item['trigger_event_id']
            or snapshot['cutoff'] != {'observed_at': item['observed_at'], 'sequence': item['sequence'], 'event_id': snapshot['trigger']['id']}
            or any(snapshot['trigger'][k] != item[k] for k in ('observed_at', 'sequence'))
            or snapshot_result['trigger'] != snapshot['trigger']
            or snapshot_result['source_map_ref'] != snapshot['source_map_ref']):
        raise ValueError('schedule/source map differs from snapshot provenance')
    if set(snapshot_result['lanes']) != {'jev', 'codex'}:
        raise ValueError('both provider lanes are required')
    jobs = snapshot_result['jobs']
    by_stage = {(j['provider'], j['stage']): j for j in jobs}
    if len(by_stage) != len(jobs):
        raise ValueError('duplicate stage job')
    expected_keys = set()
    for provider, lane in snapshot_result['lanes'].items():
        selection, assessment = lane['selection'], lane['assessment']
        selected = [pid for pid in manifest['policy_ids'] if selection['answers'].get(pid) in ('relevant', 'uncertain')]
        if lane['provider'] != provider or lane['selected_policy_ids'] != selected:
            raise ValueError('selected policy provenance mismatch')
        stages = ['selection'] + (['assessment'] if selected else [])
        if not selected:
            skipped = 'not_run_empty_selection' if selection['status'] == 'completed' else 'blocked_by_selection_failure'
            if assessment['status'] != skipped or assessment['answers'] or assessment['result'] or assessment['job_id']:
                raise ValueError('invalid dependent assessment skip')
        for stage in stages:
            expected_keys.add((provider, stage))
            job, state = by_stage[(provider, stage)], lane[stage]
            if (job['id'] != _hash([run_id, sid, provider, stage]) or job['run_id'] != run_id
                    or job['snapshot_id'] != sid or state['job_id'] != job['id']
                    or job['status'] not in ('completed', 'failed', 'interrupted')
                    or any(state[key] != job[key] for key in ('status', 'result', 'error', 'request_hash', 'replayed'))):
                raise ValueError('job/lane correspondence mismatch')
            request = job['request']
            models._validate_request(request)
            ids = manifest['policy_ids'] if stage == 'selection' else selected
            packet = {key: snapshot[key] for key in ('schema_version', 'cutoff', 'trigger', 'policy_hash', 'events', 'coverage', 'source_map_ref')}
            packet['policies'] = [p for p in snapshot['policies'] if p['policy_id'] in ids]
            packet['hash'] = _hash(packet)
            questions = [q for q in manifest['prompt_definitions'][stage] if q['id'] in ids]
            if (request['stage'] != stage or request['packet'] != packet or request['questions'] != questions
                    or request['request_hash'] != job['request_hash']
                    or stage == 'selection' and job['request_hash'] != item['selection_request_hash']):
                raise ValueError('request does not match frozen evidence and prompts')
            attempts = job['attempts']
            if not attempts or [a['number'] for a in attempts] != list(range(1, len(attempts)+1)):
                raise ValueError('missing or inconsistent attempts')
            if (job['new_calls'] != sum(a['new_calls'] for a in attempts)
                    or state['new_calls'] != attempts[-1]['new_calls']
                    or attempts[-1]['status'] != job['status']
                    or any(attempts[-1]['body'][key] != job[key] for key in ('result', 'error', 'replayed'))):
                raise ValueError('attempt/job accounting mismatch')
            for attempt in attempts:
                if attempt['job_id'] != job['id'] or type(attempt['new_calls']) is not int or attempt['new_calls'] < 0:
                    raise ValueError('invalid attempt provenance')
                body = attempt['body']
                if body['replayed'] != (manifest['mode'] == 'recorded'):
                    raise ValueError('replay provenance mismatch')
                error = body['error']
                interrupted = attempt['status'] == 'interrupted'
                if (attempt['status'] != ('interrupted' if interrupted else 'failed' if error else 'completed') or error is not None and
                        (not isinstance(error, dict) or not isinstance(error.get('kind'), str)
                         or not isinstance(error.get('message'), str))):
                    raise ValueError('attempt error/status mismatch')
                if interrupted and (error != {'kind': 'interrupted', 'message': 'worker stopped; explicit resumption required'}
                                    or body['result'] is not None or body.get('request_hash') != request['request_hash']
                                    or body.get('execution_origin') != manifest['mode']
                                    or attempt['new_calls'] != body.get('reserved_calls')
                                    or attempt['new_calls'] not in (0, 1)
                                    or body['replayed'] and attempt['new_calls'] != 0):
                    raise ValueError('invalid interrupted reservation envelope')
                if body['result'] is None:
                    # Current guard artifacts cannot independently prove non-dispatch.
                    # Retain an unknown cost and incomplete status regardless of kind.
                    if not error:
                        raise ValueError('completed attempt is missing invocation evidence')
                    continue
                configured = manifest['protocol']['providers'][provider]
                result = _checked_result(request, provider, body['result'], body['replayed'], configured)
                if not error and (result.get('error') or result.get('protocol_failure')):
                    raise ValueError('completed attempt contains a failed result')
                calls = _invocation_calls(result, provider)
                if (any(result.get(key) != configured.get(key) for key in ('model', 'reasoning_effort'))
                        or result.get('actual_model') not in (None, configured['model'])
                        or any(a.get('actual_model') not in (None, configured['model']) for a in result['attempts'])):
                    raise ValueError('model provenance differs from frozen configuration')
                if (result.get('execution_origin') != ('live' if body['replayed'] else manifest['mode'])
                        or attempt['new_calls'] != (0 if body['replayed'] else calls)):
                    raise ValueError('invocation accounting mismatch')
                for observed in [result, *result['attempts']]:
                    if observed is not result and observed['invocation']['started']:
                        continue
                    if observed is result and calls:
                        continue
                    for usage_key in ('usage', 'raw_usage'):
                        usage = observed.get(usage_key) or {}
                        if any(type(value) in (int, float) and value > 0 for key, value in usage.items() if key.endswith('_tokens')):
                            raise ValueError('non-invoked attempt reports consumed tokens')
            if job['status'] == 'completed':
                if job['error'] or state['answers'] != job['result']['answers']:
                    raise ValueError('completed answers do not match saved result')
            elif not job['error'] or state['answers']:
                raise ValueError('failed stage contains successful answers')
    if set(by_stage) != expected_keys:
        raise ValueError('unexpected stage job inventory')


def _validate_findings(snapshots):
    """Require persisted emissions and their visible history to match saved outcomes."""
    originals = []
    for saved in snapshots:
        snapshot = saved['snapshot']
        scope = _case_scope(snapshot)
        expected = []
        for provider, lane in saved['lanes'].items():
            state = lane['assessment']
            if state['status'] != 'completed':
                continue
            for policy in snapshot['policies']:
                pid = policy['policy_id']
                if state['answers'].get(pid) != 'violation_supported':
                    continue
                expected.append({'id': _hash([scope, pid, policy['version'], snapshot['trigger']['id']]),
                    'run_id': saved['run_id'], 'provider': provider, 'policy_id': pid,
                    'policy_version': policy['version'], 'case_scope': scope,
                    'snapshot_id': saved['snapshot_id'], 'trigger_event_id': snapshot['trigger']['id'],
                    'trigger': snapshot['trigger'], 'packet_ref': saved['snapshot_id'],
                    'source_map_ref': snapshot['source_map_ref'], 'request_hash': state['request_hash'],
                    'status': 'violation_supported', 'verified_legal_judgment': False,
                    'model_provenance': {k: state['result'].get(k) for k in ('model', 'actual_model', 'model_version', 'cli_version', 'execution_origin', 'invocation', 'artifact_dir')},
                    'history': [{'snapshot_id': saved['snapshot_id'], 'request_hash': state['request_hash'],
                                 'selection': lane['selection']['answers'][pid], 'assessment': state['answers'][pid],
                                 'result_ref': state['job_id']}]})
        if sorted(map(canonical_json, saved['findings'])) != sorted(map(canonical_json, expected)):
            raise ValueError('persisted findings differ from saved assessment results')
        originals.extend((saved, finding) for finding in saved['findings'])
    def cutoff(saved):
        value = saved['snapshot']['cutoff']
        return _timestamp(value['observed_at']), value['sequence'], value['event_id']
    for saved in snapshots:
        expected_history = [finding for original, finding in originals
            if original['snapshot_revision'] <= saved['snapshot_revision'] and cutoff(original) <= cutoff(saved)
            and all(original['trigger'].get(k) == saved['trigger'].get(k) for k in ('tenant_id', 'scenario_id'))]
        if sorted(map(canonical_json, saved['history'])) != sorted(map(canonical_json, expected_history)):
            raise ValueError('persisted finding history differs from visible original findings')


def score_run(run_dir: Path, gold: dict) -> dict:
    """Offline scoring of frozen artifacts. No provider/queue entry points."""
    manifest = _read(run_dir / 'manifest.json')
    if manifest.get('schema_version') != 'policy-run-v2':
        raise ValueError('unsupported run format')
    if _hash(gold) != manifest['hashes']['gold']:
        raise ValueError('gold hash mismatch; do not silently rescore against changed gold')
    if _hash(manifest.get('prompt_definitions')) != manifest['hashes']['prompts']:
        raise ValueError('invalid artifact: missing or changed frozen prompt definitions')
    policies = _read(run_dir / 'policies.json')
    schedule = manifest['schedule']
    projections = {'fixtures': [{k: r[k] for k in ('scenario_id', 'trigger_event_id', 'fixture_hash', 'snapshot_id')} for r in schedule],
                   'schedule': schedule, 'models': manifest['protocol']['providers'], 'protocol': manifest['protocol'],
                   'policies': {k: v for k, v in policies.items() if k != 'hash'}, 'rate_cards': manifest['rate_cards']}
    if any(_hash(value) != manifest['hashes'].get(key) for key, value in projections.items()):
        raise ValueError('invalid artifact: frozen manifest hash mismatch')
    _validate_protocol(manifest['protocol'])
    if (manifest['mode'] != manifest['protocol']['execution']['mode']
            or manifest['trigger_count'] != len(schedule)
            or manifest['scenario_count'] != len({r['scenario_id'] for r in schedule})
            or len({r['snapshot_id'] for r in schedule}) != len(schedule)
            or len({(r['scenario_id'], r['trigger_event_id']) for r in schedule}) != len(schedule)):
        raise ValueError('invalid artifact: duplicate or inconsistent frozen schedule')
    snapshots = _read_jsonl(run_dir / 'snapshots.jsonl')
    inventory = {r['snapshot_id']: r for r in schedule}
    if len(snapshots) != len(inventory) or {r['snapshot_id'] for r in snapshots} != set(inventory):
        raise ValueError('saved snapshot inventory differs from frozen schedule')
    mappings = _read_jsonl(run_dir / 'source-maps.jsonl')
    if len(mappings) != len(inventory) or {r['snapshot_id'] for r in mappings} != set(inventory):
        raise ValueError('saved source map inventory differs from frozen schedule')
    mappings = {r['snapshot_id']: r for r in mappings}
    snapshots.sort(key=lambda saved: (_timestamp(inventory[saved['snapshot_id']]['observed_at']),
                                     inventory[saved['snapshot_id']]['sequence'], inventory[saved['snapshot_id']]['trigger_event_id']))
    revisions = [s['snapshot_revision'] for s in snapshots]
    if any(type(r) is not int or r < 1 for r in revisions) or len(set(revisions)) != len(revisions) or revisions != sorted(revisions):
        raise ValueError('invalid artifact: inconsistent snapshot revisions')
    rows, jobs = {p: [] for p in ('jev', 'codex')}, {p: [] for p in ('jev', 'codex')}
    for snapshot_result in snapshots:
        sid = snapshot_result['snapshot_id']
        item = inventory[sid]
        try:
            _validate_scoring_artifacts(snapshot_result, item, manifest, policies, mappings[sid])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f'invalid artifact for snapshot {sid}: {exc}') from exc
        expected = gold['scenarios'][item['scenario_id']]['decisions'][item['trigger_event_id']]
        emitted = {(f['provider'], f['policy_id']) for f in snapshot_result['findings']}
        for provider, lane in snapshot_result['lanes'].items():
            for pid in manifest['policy_ids']:
                rows[provider].append({'snapshot_id': sid, 'scenario_id': item['scenario_id'],
                    'trigger_event_id': item['trigger_event_id'], 'observed_at': item['observed_at'], 'policy_id': pid,
                    'gold': expected[pid], 'selection': lane['selection']['answers'].get(pid),
                    'selected': pid in lane['selected_policy_ids'], 'assessment': lane['assessment']['answers'].get(pid),
                    'emitted': (provider, pid) in emitted})
        for job in snapshot_result['jobs']:
            jobs[job['provider']].append(job)
    try:
        _validate_findings(snapshots)
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f'invalid artifact: finding validation failed: {exc}') from exc
    common = {(r['snapshot_id'], r['policy_id']) for r in rows['jev'] if r['selected'] and r['gold']['selection'] == 'relevant'} & {(r['snapshot_id'], r['policy_id']) for r in rows['codex'] if r['selected'] and r['gold']['selection'] == 'relevant'}
    metrics = {'schema_version': 'policy-metrics-v2', 'mode': manifest['mode'], 'split': manifest['split'],
               'scenario_count': manifest['scenario_count'], 'trigger_count': manifest['trigger_count'],
               'sample_note': 'Triggers within scenarios are correlated, not independent trials.', 'providers': {},
               'common_selected': {'eligible': len(common), 'providers': {},
                   'caveat': 'Shared selected policies may have different co-batched policies; this is not an identical-input experiment.'}}
    for provider, provider_rows in rows.items():
        selection = _selection_score(provider_rows)
        selection['per_policy'] = {pid: _selection_score([r for r in provider_rows if r['policy_id'] == pid]) for pid in manifest['policy_ids']}
        conditional = [r for r in provider_rows if r['selected'] and r['gold']['selection'] == 'relevant']
        detection = _detection_score(provider_rows)
        detection['per_policy'] = {pid: _detection_score([r for r in provider_rows if r['policy_id'] == pid]) for pid in manifest['policy_ids']}
        detection['core_policies'] = _detection_score([r for r in provider_rows if r['policy_id'] in CORE_POLICIES])
        detection['additional_policies_negative_cases'] = _detection_score([r for r in provider_rows if r['policy_id'] not in CORE_POLICIES])
        first = []
        for scenario_id in sorted({r['scenario_id'] for r in provider_rows}):
            for pid in manifest['policy_ids']:
                positives = [r for r in provider_rows if r['scenario_id'] == scenario_id and r['policy_id'] == pid and r['gold']['selection'] == 'relevant' and r['gold']['assessment'] == 'violation_supported']
                if not positives:
                    continue
                supported = next((r for r in positives if r['emitted']), None)
                first.append({'scenario_id': scenario_id, 'policy_id': pid, 'first_expected_trigger': positives[0]['trigger_event_id'],
                              'first_supported_trigger': supported['trigger_event_id'] if supported else None,
                              'detection_lag_seconds': (datetime.fromisoformat(supported['observed_at'])-datetime.fromisoformat(positives[0]['observed_at'])).total_seconds() if supported else None})
        detection['first_supported_triggers'] = first
        lane = {'selection': selection, 'assessment': _assessment_score(conditional), 'end_to_end': detection,
                'gold_uncertain': [r for r in provider_rows if r['gold']['selection'] == 'uncertain'],
                'irrelevant_assessments': [r for r in provider_rows if r['selected'] and r['gold']['selection'] == 'not_relevant'],
                'stages': {}, 'dispatch': {}, 'dispatch_unknown_attempts': {},
                'dispatch_basis': 'recorded new-call counts; exact totals unknown where result evidence is missing',
                'selected_sets': [], 'assessed_sets': []}
        metrics['common_selected']['providers'][provider] = _assessment_score([r for r in provider_rows if (r['snapshot_id'], r['policy_id']) in common])
        all_costs, successes = [], 0
        card = manifest['rate_cards'][provider]
        for stage in ('selection', 'assessment'):
            stage_jobs = [j for j in jobs[provider] if j['stage'] == stage]
            stage_costs = [cost for j in stage_jobs for cost in _job_attempt_costs(j, manifest['rate_cards'][provider], manifest['mode'])]
            success_jobs = [j for j in stage_jobs if j['status'] == 'completed']
            durations = {'success': [_job_duration(j) for j in success_jobs],
                         'failure': [value for j in stage_jobs for value, failed in _attempt_durations(j) if failed]}
            first_durations = {outcome: [_first_duration(j) for j in stage_jobs if (j['status'] == 'completed') == (outcome == 'success')] for outcome in ('success', 'failure')}
            success_count = len(success_jobs)
            lane['dispatch'][stage] = sum(a['new_calls'] for j in stage_jobs for a in j['attempts'])
            missing_results = sum(a['body']['result'] is None for j in stage_jobs for a in j['attempts'])
            lane['dispatch_unknown_attempts'][stage] = missing_results
            lane['stages'][stage] = {'successful_requests': success_count, 'failed_requests': len(stage_jobs)-success_count,
                    'missing_result_attempts': missing_results,
                    'question_counts': [len(j['request']['questions']) for j in stage_jobs],
                    'latency': {outcome: _latencies(values) for outcome, values in durations.items()},
                    'latency_basis': 'successful requests include all measured attempts; failures are failed attempt durations',
                    'first_attempt_latency': {outcome: _latencies(values) for outcome, values in first_durations.items()},
                    'usage': _usage_totals(stage_costs),
                    'cost': _policy_cost_summary(stage_costs, success_count, provider, card), 'attempts': stage_costs,
                    'cache_observation': 'ordinary calls; cold/mixed cache; absent counts remain unknown'}
            all_costs.extend(stage_costs)
            successes += success_count
        for snapshot_result in snapshots:
            result = snapshot_result['lanes'][provider]
            lane['selected_sets'].append({'snapshot_id': snapshot_result['snapshot_id'], 'policy_ids': result['selected_policy_ids']})
            lane['assessed_sets'].append({'snapshot_id': snapshot_result['snapshot_id'], 'policy_ids': list(result['assessment']['answers']), 'status': result['assessment']['status']})
        snapshot_totals = []
        for snapshot_result in snapshots:
            sid = snapshot_result['snapshot_id']
            snapshot_jobs = [j for j in jobs[provider] if j['snapshot_id'] == sid]
            ids = {j['id'] for j in snapshot_jobs}
            costs = [c for c in all_costs if c['job_id'] in ids]
            durations = [_job_duration(j) for j in snapshot_jobs]
            complete_latency = all(value is not None for value in durations)
            snapshot_totals.append({'snapshot_id': sid,
                'selection_failed': snapshot_result['lanes'][provider]['selection']['status'] != 'completed',
                'pipeline_failed': any(j['status'] != 'completed' for j in snapshot_jobs),
                'missing_result_attempts': sum(a['body']['result'] is None for j in snapshot_jobs for a in j['attempts']),
                'cost': _policy_cost_summary(costs, sum(j['status'] == 'completed' for j in snapshot_jobs), provider, card),
                'latency': _latencies(durations) if complete_latency else _latencies([]),
                'latency_complete': complete_latency})
        complete = [s for s in snapshot_totals if not s['pipeline_failed'] and not s['missing_result_attempts']]
        complete_amounts = [s['cost']['amount_usd'] for s in complete]
        projection = usd(sum((Decimal(v) for v in complete_amounts), Decimal(0))*1000/len(complete)) if complete and all(v is not None for v in complete_amounts) else None
        observed = [s for s in snapshot_totals if s['latency']['sample_count']]
        lane['pipeline'] = {'cost': _policy_cost_summary(all_costs, successes, provider, card),
                            'latency': _latencies([s['latency']['total_seconds'] for s in observed]),
                            'success_latency': _latencies([s['latency']['total_seconds'] for s in observed if not s['pipeline_failed']]),
                            'failure_latency': _latencies([s['latency']['total_seconds'] for s in observed if s['pipeline_failed']]),
                            'usage': _usage_totals(all_costs),
                            'snapshots': snapshot_totals, 'projection_per_1000_snapshots': {
                                'basis': 'extrapolation from complete observed pipeline sample, not additional spend',
                                'cost_basis': 'estimated_api_spend' if provider == 'jev' else 'api_equivalent_estimate',
                                'amount_usd': projection, 'sample_count': len(complete),
                                'selection_failure_count': sum(s['selection_failed'] for s in snapshot_totals),
                                'missing_result_snapshot_count': sum(bool(s['missing_result_attempts']) for s in snapshot_totals),
                                'assessment_failure_count': sum(s['pipeline_failed'] and not s['selection_failed'] for s in snapshot_totals)}}
        metrics['providers'][provider] = lane
    baseline_rows = rows['jev']
    metrics['baselines'] = {}
    for name, selected in [('select_all', True), ('select_none', False)]:
        metrics['baselines'][name] = _selection_score([dict(r, selected=selected, selection='relevant' if selected else 'not_relevant') for r in baseline_rows])
    metrics['status'] = 'incomplete' if any(stage['failed_requests'] or stage['missing_result_attempts'] for lane in metrics['providers'].values() for stage in lane['stages'].values()) else 'ok'
    return metrics


def main(argv=None):
    arguments = list(sys.argv[1:] if argv is None else argv)
    parser = _Parser(description='Policy benchmark: plan, run, or offline score')
    commands = parser.add_subparsers(dest='command', required=True, parser_class=_Parser)
    for command in ('plan', 'run'):
        cmd = commands.add_parser(command)
        cmd.add_argument('--split', choices=('smoke', 'evaluation', 'showcase'), required=True)
        cmd.add_argument('--protocol', type=Path, default=ROOT / 'evals/policy-v2-protocol.json')
        if command == 'run':
            cmd.add_argument('--out', type=Path, required=True)
    score = commands.add_parser('score')
    score.add_argument('--run', type=Path, required=True)
    args = parser.parse_args(arguments)
    try:
        if args.command == 'plan':
            value = _plan_summary(build_schedule(args.split, _read(POLICY_ROOT / 'manifest.json'), _read(args.protocol)), args.split)
        elif args.command == 'score':
            value = score_run(args.run, _read(args.run / 'gold.json'))
        else:
            run_evaluation(_read(args.protocol), args.split, args.out)
            value = _read(args.out / 'metrics.json')
        print(canonical_json(value))
        return 1 if args.command == 'run' and value.get('status') == 'incomplete' else 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(canonical_json({'status': 'error', 'error': str(exc)}), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
