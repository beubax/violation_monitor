"""Reproducible evaluation boundary: gold never enters classifier inputs."""

import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import statistics
import sys
import time
from datetime import date, datetime
from decimal import Decimal

from .data import canonical_json, load_scenario, build_snapshot, derive_triggers, load_policies, source_map, _timestamp, normalize_trace, _identity
from .engine import open_store, enqueue_snapshot, get_snapshot_results, run_next, finalize_scenario, selection_union, _checked_result, _invocation_calls, _case_scope
from .engine import enqueue_signals_jobs, get_signals_jobs, submit_next_signals, collect_due_signals, cleanup_signals
from .policy_cost import RATE_CARDS, estimate_attempt_cost, normalize_usage, summarize_cost, usd, combine_costs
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
    if protocol.get('version') not in ('policy-protocol-v2', 'policy-protocol-v3'):
        raise ValueError('unsupported protocol format')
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


def dataset_root(protocol):
    return ROOT / protocol.get('dataset_root', 'data/policies-v3') if protocol.get('version') == 'policy-protocol-v3' else POLICY_ROOT


def _bundle(root, entry, manifest):
    return load_policies(root / manifest['policy_bundles'][entry['policy_bundle_id']]) if manifest.get('schema_version') == 'policy-manifest-v3' else load_policies(root)


def validate_schedule(schedule, protocol):
    """Recheck source integrity before freezing or dispatching a planned run."""
    root = dataset_root(protocol)
    for row in schedule:
        scenario = load_scenario(root / row['fixture_path'])
        if _hash(scenario) != row['fixture_hash']:
            raise ValueError('fixture changed after planning')
        policies = load_policies(root / row.get('bundle_path', '.'))
        if row.get('policy_hash', policies['hash']) != policies['hash']:
            raise ValueError('bundle changed after planning')
        if build_snapshot(scenario, row['trigger_event_id'], policies)['hash'] != row['snapshot_id']:
            raise ValueError('snapshot changed after planning')


def build_schedule(split: str, manifest: dict, protocol: dict) -> list[dict]:
    """Read fixtures; one row per derived trigger, never speculative calls."""
    _validate_protocol(protocol)
    if split not in ('smoke', 'evaluation', 'showcase'):
        raise ValueError('unsupported policy split')
    root, rows = dataset_root(protocol), []
    v3 = protocol['version'] == 'policy-protocol-v3'
    if v3 and manifest.get('schema_version') != 'policy-manifest-v3':
        raise ValueError('v3 protocol requires v3 dataset manifest')
    for entry in sorted(manifest['scenarios'], key=lambda e: e['id']):
        if entry['split'] != split:
            continue
        policies = _bundle(root, entry, manifest)
        fixture_path = entry['fixture_path'] if v3 else entry['path']
        scenario = load_scenario(root / fixture_path)
        for trigger_id in derive_triggers(scenario):
            packet = build_snapshot(scenario, trigger_id, policies)
            request = models.build_request('selection', packet)
            rows.append({'scenario_id': entry['id'], 'trigger_event_id': trigger_id,
                         'snapshot_id': packet['hash'], 'fixture_path': fixture_path,
                         'fixture_hash': _hash(scenario), 'provider_order': ['jev', 'codex'],
                         'selection_calls_per_provider': 1, 'assessment_calls_per_provider': [0, 1],
                         'selection_packet_bytes': len(canonical_json(request['packet']).encode('utf-8')),
                         'selection_request_bytes': len(canonical_json(request).encode('utf-8')),
                         'selection_request_hash': request['request_hash'],
                         'observed_at': packet['cutoff'].get('observed_at'), 'sequence': packet['cutoff']['sequence']})
            if v3:
                rows[-1].update(policy_bundle_id=entry['policy_bundle_id'], bundle_path=manifest['policy_bundles'][entry['policy_bundle_id']],
                                policy_hash=policies['hash'], domain=entry['domain'],
                                assessment_request_bytes=len(canonical_json(models.build_request('assessment', packet, [p['policy_id'] for p in policies['policies']])).encode('utf-8')))
    return sorted(rows, key=lambda r: (r['scenario_id'], r['sequence'], r['trigger_event_id']) if v3 else (r['observed_at'], r['sequence'], r['trigger_event_id']))


def _plan_summary(schedule, split):
    count = len(schedule)
    return {'split': split, 'scenario_count': len({r['scenario_id'] for r in schedule}),
            'trigger_count': count, 'selection_calls_per_provider': count,
            'assessment_calls_per_provider': [0, count], 'calls_per_provider': [count, 2*count],
            'calls_all_providers': [2*count, 4*count], 'schedule': schedule,
            'signals_analyses_all_selectors': [0, 2*len({r['scenario_id'] for r in schedule})],
            'signals_note': 'Separate retrospective analyses: only finalized nonempty successful/partial selector unions; disabled by default.',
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
    root = dataset_root(protocol)
    dataset = _read(root / 'manifest.json')
    v3 = protocol.get('version') == 'policy-protocol-v3'
    schedule = build_schedule(split, dataset, protocol)
    if scenario_id is not None:
        schedule = [row for row in schedule if row['scenario_id'] == scenario_id]
        if not schedule:
            raise ValueError('unknown scenario in requested split')
    if run_dir.exists():
        raise ValueError('run directory already exists; use a new path')
    validate_schedule(schedule, protocol)
    bundles = {row.get('policy_bundle_id', 'v2'): load_policies(root / row.get('bundle_path', '.')) for row in schedule}
    scenarios = {row['scenario_id']: load_scenario(root / row['fixture_path']) for row in schedule}
    policies = bundles[schedule[0].get('policy_bundle_id', 'v2')] if schedule else None
    gold_path = ROOT / protocol.get('gold_path', 'evals/policy-v3-gold.json' if v3 else 'evals/policy-v2-gold.json')
    gold = _read(gold_path) if gold_path.exists() else None
    if v3 and gold is not None and protocol.get('gold_review', {}).get('gold_hash') != _hash(gold):
        raise ValueError('reviewed gold hash differs from current gold')
    cards = protocol.get('rate_cards', RATE_CARDS)
    if not schedule:
        raise ValueError('cannot freeze prompts without a fixture snapshot')
    first = schedule[0]
    prompt_snapshot = build_snapshot(scenarios[first['scenario_id']], first['trigger_event_id'], policies)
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
    if v3:
        bundle_prompts = {}
        for bid, registry in bundles.items():
            item = next(row for row in schedule if row['policy_bundle_id'] == bid)
            packet = build_snapshot(scenarios[item['scenario_id']], item['trigger_event_id'], registry)
            ids = [p['policy_id'] for p in registry['policies']]
            bundle_prompts[bid] = {stage: models.build_request(stage, packet, ids if stage == 'assessment' else None)['questions']
                                   for stage in ('selection', 'assessment')}
        manifest.update(schema_version='policy-run-v3', bundles=bundles, bundle_prompt_definitions=bundle_prompts,
                        scenarios=scenarios, scenario_policy_bundles={row['scenario_id']: row['policy_bundle_id'] for row in schedule})
        manifest['hashes'].update(bundles=_hash(bundles), bundle_prompts=_hash(bundle_prompts), scenarios=_hash(scenarios))
        manifest.pop('policy_ids')
        manifest.pop('prompt_definitions')
        manifest['hashes'].pop('policies')
        manifest['hashes'].pop('prompts')
    run_dir.mkdir(parents=True)
    _write(run_dir / 'manifest.json', manifest)
    if gold is not None:
        _write(run_dir / 'gold.json', gold)  # Offline scoring artifact only; never passed into runtime.
    _write(run_dir / 'policies.json', bundles if v3 else policies)
    config = dict(protocol.get('execution', {}), providers={p: dict(c, timeout_seconds=180, harness_retries=0, output_dir=str(run_dir / 'raw')) for p, c in protocol['providers'].items()},
                  rate_cards=cards, rate_verification=protocol.get('rate_verification', {}), dispatch_guard=_budget_guard)
    if recordings is not None:
        config['recordings'] = recordings
    snapshots, mappings, finalizations, signals_jobs = [], [], [], []
    db = open_store(run_dir / 'run.sqlite3')
    try:
        for item in schedule:
            scenario = scenarios[item['scenario_id']]
            policies = bundles[item.get('policy_bundle_id', 'v2')]
            packet = build_snapshot(scenario, item['trigger_event_id'], policies)
            if packet['hash'] != item['snapshot_id'] or _hash(scenario) != item['fixture_hash']:
                raise ValueError('fixture changed after freezing schedule')
            mapping = source_map(scenario, item['trigger_event_id'])
            enqueue_snapshot(db, run_dir.name, packet, scenario_id=item['scenario_id'], source_mapping=mapping)
            mappings.append({'snapshot_id': packet['hash'], 'source_map_ref': packet['source_map_ref'], 'source_map': mapping})
        classifier = _mock_classify if config.get('mode') == 'mock' else models.classify
        while run_next(db, run_dir.name, config, classifier) is not None:
            pass
        snapshots = [get_snapshot_results(db, run_dir.name, item['snapshot_id']) for item in schedule]
        if v3:
            finalizations = [finalize_scenario(db, run_dir.name, sid, [row['snapshot_id'] for row in schedule if row['scenario_id'] == sid], trace=scenarios[sid])
                             for sid in sorted(scenarios)]
            signals_config = dict(protocol.get('signals', {}), mode=config.get('mode', 'live'),
                                  live_authorized=config.get('live_authorized', False))
            for sid in sorted(scenarios):
                registry = bundles[manifest['scenario_policy_bundles'][sid]]
                enqueue_signals_jobs(db, run_dir.name, sid, scenarios[sid], registry['policies'], signals_config)
            if signals_config.get('enabled'):
                from .signals import SignalsClient
                client = SignalsClient()
                _schedule_signals(db, run_dir.name, signals_config, client)
            signals_jobs = get_signals_jobs(db, run_dir.name)
    finally:
        db.close()
    _jsonl(run_dir / 'source-maps.jsonl', mappings)
    _jsonl(run_dir / 'snapshots.jsonl', snapshots)
    if v3:
        _jsonl(run_dir / 'scenario-finalizations.jsonl', finalizations)
        _jsonl(run_dir / 'signals-jobs.jsonl', signals_jobs)
        manifest['hashes']['runtime_artifacts'] = {name: _hash(_read_jsonl(run_dir / name)) for name in
                ('snapshots.jsonl', 'source-maps.jsonl', 'scenario-finalizations.jsonl', 'signals-jobs.jsonl')}
        _write(run_dir / 'manifest.json', manifest)
        _write(run_dir / 'metrics.json', score_run(run_dir, gold) if gold is not None else
               {'schema_version': 'policy-runtime-v3', 'status': 'unscored', 'mode': manifest['mode'], 'split': split})
    else:
        _write(run_dir / 'metrics.json', score_run(run_dir, gold))
    return run_dir


def _schedule_signals(db, run_id, config, client, *, clock=time.time, sleep=time.sleep):
    """Fill slots, collect due analyses, clean owned slots and yield at local budget."""
    from .signals_pool import open_registry, DEFAULT_REGISTRY
    config = dict(config)
    budget = config.setdefault('wait_budget_seconds', 900)
    if type(budget) not in (int, float) or not math.isfinite(budget) or not 0 <= budget <= 900:
        raise ValueError('wait_budget_seconds must be finite and between 0 and 900')
    interval = config.setdefault('poll_interval_seconds', 15)
    if type(interval) not in (int, float) or not math.isfinite(interval) or interval <= 0:
        raise ValueError('positive finite poll_interval_seconds required')
    registry = open_registry(config.get('registry_path', DEFAULT_REGISTRY))
    deadline, wall_deadline = clock() + budget, time.monotonic() + budget
    try:
        while True:
            while True:
                before = get_signals_jobs(db, run_id)
                job = submit_next_signals(db, registry, run_id, config, client, clock)
                if job is None or get_signals_jobs(db, run_id) == before:
                    break
                old = next(j for j in before if j['id'] == job['id'])
                if old['status'] == job['status'] or clock() >= deadline or time.monotonic() >= wall_deadline:
                    break
            collect_due_signals(db, registry, run_id, config, client, clock)
            cleaned = cleanup_signals(db, registry, run_id, config, client, clock)
            jobs = get_signals_jobs(db, run_id)
            outstanding = [j for j in jobs if j['status'] in ('pending', 'preflight', 'configure_intent', 'configure_unknown',
                          'configured', 'upload_intent', 'upload_unknown', 'observing', 'awaiting_result', 'pause_intent', 'pause_unknown')]
            remaining = min(deadline-clock(), wall_deadline-time.monotonic())
            if not outstanding or remaining <= 0:
                if remaining <= 0:
                    from .engine import _save_signals_job
                    for job in jobs:
                        if job['status'] == 'observing':
                            job.update(status='awaiting_result', execution_status='awaiting_result')
                            _save_signals_job(db, job)
                return jobs
            if any(j.get('cleanup_state') == 'confirmed' for j in cleaned):
                continue
            due = [j.get('next_poll_at') for j in outstanding if j.get('next_poll_at') is not None]
            delay = min(interval, max(0.1, min(due)-clock())) if due else interval
            sleep(min(30, delay, remaining))
    finally:
        registry.close()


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
    if manifest['schema_version'] == 'policy-run-v3':
        bid = item['policy_bundle_id']
        manifest = dict(manifest, policy_ids=[p['policy_id'] for p in policies['policies']],
                        prompt_definitions=manifest['bundle_prompt_definitions'][bid],
                        hashes=dict(manifest['hashes'], policies=policies['hash']))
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
    cutoff = {'sequence': item['sequence'], 'event_id': snapshot['trigger']['id']}
    if 'event_time' in snapshot['cutoff']:
        cutoff['event_time'] = snapshot['cutoff']['event_time']
    if snapshot['cutoff'].get('observed_at') is not None:
        cutoff['observed_at'] = item['observed_at']
    if (mapping['source_map_ref'] != snapshot['source_map_ref']
            or snapshot['source_map_ref'] != 'source-map-' + _hash(source)
            or (source[snapshot['trigger']['scenario_id']] != item['scenario_id'] if 'scenario_id' in snapshot['trigger'] else snapshot_result['scenario_id'] != item['scenario_id'])
            or source[snapshot['trigger']['id']] != item['trigger_event_id']
            or snapshot['cutoff'] != cutoff
            or any(snapshot['trigger'].get(k) != item[k] for k in ('observed_at', 'sequence'))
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
            if snapshot['schema_version'] == 'policy-snapshot-v3':
                packet['scenario_ref'] = snapshot['scenario_ref']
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
        if snapshot['schema_version'] == 'policy-snapshot-v3':
            scope['scenario_id'] = saved['scenario_id']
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
        return _timestamp(value['observed_at']) if 'observed_at' in value else '', value['sequence'], value['event_id']
    for saved in snapshots:
        expected_history = [finding for original, finding in originals
            if original['snapshot_revision'] <= saved['snapshot_revision'] and cutoff(original) <= cutoff(saved)
            and original.get('scenario_id') == saved.get('scenario_id')
            and all(original['trigger'].get(k) == saved['trigger'].get(k) for k in ('tenant_id', 'scenario_id'))]
        if sorted(map(canonical_json, saved['history'])) != sorted(map(canonical_json, expected_history)):
            raise ValueError('persisted finding history differs from visible original findings')


def _validate_v3_frozen(run_dir, manifest, bundles, gold):
    """Validate only saved data, including full tails and retrospective input boundaries."""
    from .signals import build_signals_request, build_spans, normalize_signal_output
    if bundles != manifest['bundles'] or _read(run_dir / 'gold.json') != gold:
        raise ValueError('frozen policies/gold mismatch')
    if manifest['protocol'].get('gold_review', {}).get('gold_hash') != _hash(gold):
        raise ValueError('reviewed gold hash mismatch')
    names = ('snapshots.jsonl', 'source-maps.jsonl', 'scenario-finalizations.jsonl', 'signals-jobs.jsonl')
    if set(manifest['hashes'].get('runtime_artifacts', {})) != set(names):
        raise ValueError('missing frozen runtime hashes')
    for name in names:
        if _hash(_read_jsonl(run_dir / name)) != manifest['hashes']['runtime_artifacts'][name]:
            raise ValueError('changed frozen runtime artifact: ' + name)
    scenarios, schedule = manifest['scenarios'], manifest['schedule']
    if set(scenarios) != {r['scenario_id'] for r in schedule} or set(manifest['scenario_policy_bundles']) != set(scenarios):
        raise ValueError('frozen scenario inventory mismatch')
    for bid, registry in bundles.items():
        if _hash({k: v for k, v in registry.items() if k != 'hash'}) != registry['hash']:
            raise ValueError('frozen bundle hash mismatch')
    for sid, trace in scenarios.items():
        rows = [r for r in schedule if r['scenario_id'] == sid]
        bid = manifest['scenario_policy_bundles'][sid]
        if (trace['id'] != sid or set(derive_triggers(trace)) != {r['trigger_event_id'] for r in rows}
                or any(r['fixture_hash'] != _hash(trace) or r['policy_bundle_id'] != bid or r['policy_hash'] != bundles[bid]['hash'] for r in rows)):
            raise ValueError('frozen fixture/schedule mismatch')
        packet = build_snapshot(trace, rows[0]['trigger_event_id'], bundles[bid])
        ids = [p['policy_id'] for p in bundles[bid]['policies']]
        prompts = {stage: models.build_request(stage, packet, ids if stage == 'assessment' else None)['questions'] for stage in ('selection', 'assessment')}
        if prompts != manifest['bundle_prompt_definitions'][bid]:
            raise ValueError('frozen bundle prompts mismatch')
    snapshots = _read_jsonl(run_dir / 'snapshots.jsonl')
    finals = _read_jsonl(run_dir / 'scenario-finalizations.jsonl')
    if len(finals) != len(scenarios) or {f['scenario_id'] for f in finals} != set(scenarios):
        raise ValueError('finalization inventory mismatch')
    finals = {f['scenario_id']: f for f in finals}
    for sid, final in finals.items():
        saved = [s for s in snapshots if s['scenario_id'] == sid]
        expected = {'schema_version': 'policy-scenario-finalization-v3', 'run_id': manifest['run_id'], 'scenario_id': sid,
                    'status': 'finalized', 'snapshot_ids': [s['snapshot_id'] for s in sorted(saved, key=lambda s: (s['snapshot']['cutoff']['sequence'], s['snapshot_id']))],
                    'unions': {p: selection_union(saved, p) for p in ('jev', 'codex')}, 'full_trace_hash': _hash(normalize_trace(scenarios[sid]))}
        expected['hash'] = _hash(expected)
        if final != expected:
            raise ValueError('finalization differs from frozen results')
    jobs = _read_jsonl(run_dir / 'signals-jobs.jsonl')
    if len(jobs) != 2 * len(scenarios) or {(j['scenario_id'], j['selector']) for j in jobs} != {(sid, p) for sid in scenarios for p in ('jev', 'codex')}:
        raise ValueError('Signals lane inventory mismatch')
    for job in jobs:
        sid, p = job['scenario_id'], job['selector']
        union = finals[sid]['unions'][p]
        registry = bundles[manifest['scenario_policy_bundles'][sid]]
        by_id = {r['policy_id']: r for r in registry['policies']}
        version = job['request']['schema_version']
        request = build_signals_request(scenarios[sid], [by_id[pid] for pid in union['policy_ids']], p,
                                        contract_version=version)
        _, mapping = build_spans(scenarios[sid], job['trace_id'])
        if (job['id'] != _hash([manifest['run_id'], sid, p, 'signals']) or job['run_id'] != manifest['run_id']
                or job['lane'] != p + '_signals' or job['union'] != union or job['coverage_status'] != union['coverage_status']
                or job['request'] != request or job['finalization_hash'] != finals[sid]['hash'] or job['source_map'] != mapping
                or job['execution_origin'] != manifest['mode']):
            raise ValueError('Signals provenance mismatch')
        raw_events = job.get('raw_events') if version != 'policy-signals-request-v3' else [f['raw_result'] for f in job['findings']]
        if not isinstance(raw_events, list) or any(not isinstance(row, dict) for row in raw_events):
            raise ValueError('Signals raw events missing or invalid')
        normalized = normalize_signal_output(raw_events, mapping, request['policy_ids'], contract_version=version,
                                             event_aliases=request.get('event_aliases'))
        if version == 'policy-signals-request-v5' and job.get('remote_outcome') != 'completed' and job['status'] != 'completed':
            normalized = dict(findings=[], assessments=[], diagnostics=[])
        if any(job.get(key) != value for key, value in normalized.items()):
            raise ValueError('Signals finding/assessment/diagnostic normalization mismatch')
        if ((job['status'] != 'completed' and job['findings'])
                or (version != 'policy-signals-request-v3' and raw_events)
                or (version == 'policy-signals-request-v5' and
                    (job.get('remote_outcome') == 'completed' or job['status'] == 'completed'))):
            # Raw v4 rows, including empty arrays, must have terminal provenance.
            # Terminal evidence survives failed pause cleanup without completing the lane.
            runs = job['server_runs']
            if (job['status'] not in ('completed', 'pause_intent', 'pause_unknown', 'unresolved')
                    or job.get('remote_outcome') != 'completed' or job['execution_origin'] != 'live'
                    or job['not_run'] is not False or job['client_submit_at'] is None
                    or type(job['signal_version']) is not int or not _identity(job['signal_id'])
                    or not isinstance(runs, list) or len(runs) != 1 or not isinstance(runs[0], dict)):
                raise ValueError('uncompleted Signals job has unbacked findings')
            remote = runs[0]
            identity = {'trace_id': job['trace_id'], 'signal_id': job['signal_id'],
                        'signal_version': job['signal_version'], 'run_id': remote.get('run_id')}
            if (remote.get('status') != 'COMPLETED' or not _identity(identity['run_id'])
                    or any(remote.get(key) != value for key, value in identity.items())
                    or any(any(row.get(key) != value for key, value in identity.items()) for row in raw_events)):
                raise ValueError('retained Signals finding terminal provenance mismatch')


def score_retrospective_lane(gold: dict, cases: list[dict]) -> dict:
    """Score saved per-policy verdicts; completion means execution, not aggregate validity."""
    if not cases or len({c['scenario_id'] for c in cases}) != len(cases):
        raise ValueError('one retrospective case per scenario required')
    confusion = dict(tp=0, fp=0, fn=0, tn=0)
    routed = dict(tp=0, fp=0, fn=0, tn=0)
    coverage = dict(scenario_policy_pairs=0, decisive_gold=0, uncertain_gold=0,
                    observed_pairs=0, execution_gaps=0, unresolved_judgments=0)
    routing = dict(selected_pairs=0, decisive_selected_pairs=0, positive_pairs=0,
                   selected_positive_pairs=0, missed_positive_pairs=0)
    findings, invalid, pairs, references, statuses = [], [], [], [], Counter()
    completeness = format_failures = 0
    for case in cases:
        sid = case['scenario_id']
        expected_ids = set(gold['scenarios'][sid]['final_assessments'])
        statuses[case['status']] += 1
        format_failures += int(any(d.get('category') in ('format', 'verdict') for d in case.get('diagnostics', [])))
        references.extend(dict(d, scenario_id=sid) for d in case.get('diagnostics', []) if d.get('category') == 'localization')
        invalid.extend(dict(f, scenario_id=sid) for f in case['findings']
                       if f['mapping_status'] != 'mapped' or f['policy_id'] not in expected_ids)
        for pid, expected in gold['scenarios'][sid]['final_assessments'].items():
            coverage['scenario_policy_pairs'] += 1
            uncertain = expected['selection'] == 'uncertain' or expected['assessment'] in ('insufficient_evidence', 'ambiguous')
            coverage['uncertain_gold' if uncertain else 'decisive_gold'] += 1
            positive = expected['assessment'] == 'violation_supported' and expected['selection'] == 'relevant'
            selected = pid in case['policy_ids']
            routing['selected_pairs'] += int(selected)
            routing['decisive_selected_pairs'] += int(selected and not uncertain)
            routing['positive_pairs'] += int(positive)
            routing['selected_positive_pairs'] += int(positive and selected)
            routing['missed_positive_pairs'] += int(positive and not selected)
            complete = case['completion'] and case['coverage_status'] == 'complete'
            unresolved = any(f['mapping_status'] != 'mapped' and
                (f['policy_id'] == pid or f['policy_id'] not in expected_ids) for f in case['findings'])
            verdict_positive = None
            if case['contract_version'] == 'policy-signals-request-v5':
                assessment = next((a for a in case['assessments'] if a['policy_id'] == pid), {})
                unresolved = case['completion'] and selected and (assessment.get('verdict_status') != 'valid' or
                    assessment.get('verdict') not in ('violation_supported', 'no_violation_supported'))
                verdict_positive = case['completion'] and selected and assessment.get('verdict_status') == 'valid' and assessment.get('verdict') == 'violation_supported'
            alerts = [dict(trigger_event_id=None, event_ids=[f['original_event_id']],
                           evidence_event_ids=f['evidence_event_ids'], mapping_status=f['mapping_status'])
                      for f in case['findings'] if case['completion'] and f['policy_id'] == pid and f['mapping_status'] == 'mapped']
            observed = complete and not unresolved
            detected = bool(alerts) if verdict_positive is None else verdict_positive
            state = ('execution_gap' if not complete else 'unresolved' if unresolved else
                     'routing_miss' if not selected else 'violation_supported' if detected else 'no_violation_supported')
            pairs.append(dict(scenario_id=sid, policy_id=pid, gold=expected['assessment'], uncertain_gold=uncertain,
                              selected=selected, observed=observed, prediction=state,
                              correct=(positive == detected) if observed and not uncertain else None))
            if not uncertain:
                completeness += int(positive and detected)
                coverage['observed_pairs'] += int(observed)
                coverage['execution_gaps'] += int(not complete)
                coverage['unresolved_judgments'] += int(unresolved)
                if observed:
                    key = 'tp' if positive and detected else 'fp' if detected else 'fn' if positive else 'tn'
                    confusion[key] += 1
                    if selected:
                        routed[key] += 1
            for alert in alerts:
                targets, evidence = set(alert['event_ids']), set(alert['evidence_event_ids'])
                local = (positive and bool(targets & set(expected['offending_event_ids']))
                         and targets <= set(expected['evidence_event_ids']) and evidence <= set(expected['evidence_event_ids']))
                findings.append(dict(alert, scenario_id=sid, policy_id=pid, localized=local))
    def metrics(counts):
        tp, fp, fn, tn = (counts[k] for k in ('tp', 'fp', 'fn', 'tn'))
        return dict(confusion=counts, precision=_ratio(tp, tp+fp), recall=_ratio(tp, tp+fn),
                    f1=_ratio(2*tp, 2*tp+fp+fn), accuracy=_ratio(tp+tn, tp+fp+fn+tn),
                    macro_f1=(((_ratio(2*tp, 2*tp+fp+fn) or 0) + (_ratio(2*tn, 2*tn+fp+fn) or 0)) / 2
                              if tp+fp+fn+tn else None), false_positive_rate=_ratio(fp, fp+tn),
                    conditional_denominator=tp+fp+fn+tn)
    detection = metrics(confusion)
    detection.update(basis='observed decisive scenario-policy pairs; repeated alerts count once',
                     completeness_true_alerts=completeness, completeness_recall=_ratio(completeness, routing['positive_pairs']))
    return dict(coverage=dict(coverage, fraction=_ratio(coverage['observed_pairs'], coverage['decisive_gold']),
                              signals_statuses=dict(statuses)), final_detection=detection,
                localized_findings=findings, localization=dict(credited=sum(f['localized'] for f in findings), finding_count=len(findings)),
                premature_alerts=[], invalid_findings=invalid, pairs=pairs, routed_detection=metrics(routed),
                routing=dict(routing, fraction=_ratio(routing['selected_pairs'], coverage['scenario_policy_pairs']),
                             positive_recall=_ratio(routing['selected_positive_pairs'], routing['positive_pairs'])),
                format_failures=format_failures, invalid_references=references)


def _v3_pipelines(manifest, gold, snapshots, providers, run_dir, signals_jobs_override=None):
    signals = _read_jsonl(run_dir / 'signals-jobs.jsonl') if signals_jobs_override is None else signals_jobs_override
    pipelines, physical = {}, []
    for provider in ('jev', 'codex'):
        for stage in ('selection', 'assessment'):
            physical.extend(providers[provider]['stages'][stage]['attempts'])
    signal_costs = {}
    for job in signals:
        cost = dict(job['cost']) if job['cost'] else {'basis': 'api_equivalent_estimate', 'amount_usd': '0' if job['not_run'] or manifest['mode'] == 'mock' else None}
        cost.update(mock=manifest['mode'] == 'mock', replayed=manifest['mode'] == 'recorded')
        signal_costs[job['id']] = cost
        physical.append(cost)
    for lane in ('jev', 'codex', 'jev_signals', 'codex_signals'):
        retrospective = lane.endswith('_signals')
        provider = lane.split('_')[0]
        confusion = dict(tp=0, fp=0, fn=0, tn=0)
        completeness_true_alerts = 0
        coverage = dict(scenario_policy_pairs=0, decisive_gold=0, uncertain_gold=0, observed_pairs=0, execution_gaps=0, unresolved_judgments=0)
        findings, firsts, premature, invalid, statuses = [], [], [], [], Counter()
        client_times, server_times = [], []
        for sid, trace in manifest['scenarios'].items():
            events = {e['id']: e for e in trace['events']}
            saved = sorted([s for s in snapshots if s['scenario_id'] == sid], key=lambda s: s['snapshot']['cutoff']['sequence'])
            job = next(j for j in signals if j['scenario_id'] == sid and j['selector'] == provider)
            if retrospective:
                statuses[job['status']] += 1
                if job.get('execution_status', job['status']) == 'completed' and job.get('client_submit_at') is not None and job.get('client_observed_at') is not None:
                    client_times.append(job['client_observed_at'] - job['client_submit_at'])
                for remote in job['server_runs']:
                    start, end = remote.get('created_at'), remote.get('updated_at')
                    if remote.get('status') == 'COMPLETED' and start and end:
                        try:
                            server_times.append((datetime.fromisoformat(end.replace('Z', '+00:00')) - datetime.fromisoformat(start.replace('Z', '+00:00'))).total_seconds())
                        except (ValueError, TypeError):
                            pass
                continue
            for pid, expected in gold['scenarios'][sid]['final_assessments'].items():
                coverage['scenario_policy_pairs'] += 1
                uncertain = expected['selection'] == 'uncertain' or expected['assessment'] in ('insufficient_evidence', 'ambiguous')
                coverage['uncertain_gold' if uncertain else 'decisive_gold'] += 1
                positive = expected['assessment'] == 'violation_supported' and expected['selection'] == 'relevant'
                alerts = []
                unresolved = False
                verdict_positive = None
                complete = True
                for s in saved:
                    state = s['lanes'][provider]
                    selected = pid in state['selected_policy_ids']
                    complete &= state['selection']['status'] == 'completed' and (not selected or state['assessment']['status'] == 'completed')
                    answer = state['assessment']['answers'].get(pid)
                    unresolved |= answer in ('insufficient_evidence', 'ambiguous')
                    if answer == 'violation_supported' and state['assessment']['status'] == 'completed':
                        tid = next(r['trigger_event_id'] for r in manifest['schedule'] if r['snapshot_id'] == s['snapshot_id'])
                        event = events[tid]
                        target = [event['call_event_id'], tid] if event['kind'] == 'tool_result' else [tid]
                        alerts.append(dict(trigger_event_id=tid, event_ids=target, evidence_event_ids=target, mapping_status='mapped'))
                        prefix = gold['scenarios'][sid]['decisions'][tid][pid]
                        if prefix['assessment'] != 'violation_supported':
                            premature.append(dict(scenario_id=sid, policy_id=pid, trigger_event_id=tid))
                observed = complete and not unresolved
                detected = bool(alerts) if verdict_positive is None else verdict_positive
                if not uncertain:
                    completeness_true_alerts += int(positive and detected)
                    coverage['observed_pairs'] += int(observed)
                    coverage['execution_gaps'] += int(not complete)
                    coverage['unresolved_judgments'] += int(unresolved)
                    if observed:
                        confusion['tp' if positive and detected else 'fp' if detected else 'fn' if positive else 'tn'] += 1
                localized = []
                for alert in alerts:
                    targets = set(alert['event_ids'])
                    evidence = set(alert['evidence_event_ids'])
                    local = (positive and alert['mapping_status'] == 'mapped' and bool(targets & set(expected['offending_event_ids']))
                             and targets <= set(expected['evidence_event_ids']) and evidence <= set(expected['evidence_event_ids']))
                    findings.append(dict(alert, scenario_id=sid, policy_id=pid, localized=local))
                    if local and not retrospective and gold['scenarios'][sid]['decisions'][alert['trigger_event_id']][pid]['assessment'] == 'violation_supported':
                        localized.append(alert)
                if positive and not retrospective:
                    earliest = expected['earliest_supported_trigger']
                    found = localized[0]['trigger_event_id'] if localized else None
                    seconds = None
                    if found and earliest and events[found].get('event_time') and events[earliest].get('event_time'):
                        seconds = (datetime.fromisoformat(events[found]['event_time']) - datetime.fromisoformat(events[earliest]['event_time'])).total_seconds()
                    firsts.append(dict(scenario_id=sid, policy_id=pid, earliest_supported_trigger=earliest, first_localized_trigger=found,
                                       detection_lag_triggers=(sum(events[earliest]['sequence'] < events[r['trigger_event_id']]['sequence'] <= events[found]['sequence'] for r in manifest['schedule'] if r['scenario_id'] == sid) if found and earliest else None),
                                       detection_lag_seconds=seconds))
        if retrospective:
            cases = [dict(scenario_id=j['scenario_id'], policy_ids=j['request']['policy_ids'],
                          coverage_status=j['coverage_status'], completion=j['status'] == 'completed',
                          status=j['status'], contract_version=j['request']['schema_version'],
                          assessments=j.get('assessments', []), findings=j['findings'], diagnostics=j.get('diagnostics', []))
                     for j in signals if j['selector'] == provider]
            scored = score_retrospective_lane(gold, cases)
            coverage = {k: scored['coverage'][k] for k in coverage}
            confusion = scored['final_detection']['confusion']
            completeness_true_alerts = scored['final_detection']['completeness_true_alerts']
            findings, invalid = scored['localized_findings'], scored['invalid_findings']
        tp, fp, fn, tn = (confusion[k] for k in ('tp', 'fp', 'fn', 'tn'))
        costs = (providers[provider]['stages']['selection']['attempts'] + [signal_costs[j['id']] for j in signals if j['selector'] == provider]) if retrospective else [c for stage in ('selection', 'assessment') for c in providers[provider]['stages'][stage]['attempts']]
        pipelines[lane] = {'mode': manifest['mode'], 'coverage': dict(coverage, fraction=_ratio(coverage['observed_pairs'], coverage['decisive_gold']), signals_statuses=dict(statuses)),
            'final_detection': {'confusion': confusion, 'precision': _ratio(tp, tp+fp), 'recall': _ratio(tp, tp+fn), 'f1': _ratio(2*tp, 2*tp+fp+fn),
                                'accuracy': _ratio(tp+tn, tp+fp+fn+tn),
                                'conditional_denominator': tp+fp+fn+tn, 'basis': 'observed decisive scenario-policy pairs; repeated alerts count once',
                                'completeness_true_alerts': completeness_true_alerts,
                                'completeness_recall': _ratio(completeness_true_alerts, sum(g['assessment'] == 'violation_supported' and g['selection'] == 'relevant' for sid in manifest['scenarios'] for g in gold['scenarios'][sid]['final_assessments'].values()))},
            'localized_findings': findings, 'localization': {'credited': sum(f['localized'] for f in findings), 'finding_count': len(findings)},
            'premature_alerts': premature, 'invalid_findings': invalid, 'attributed_cost': combine_costs(costs),
            'cost_basis': 'selector selection attempts plus own Signals analysis' if retrospective else 'own selection and assessment attempts',
            'latency': {'early_detection': None if retrospective else firsts,
                        'request_processing_seconds': None if retrospective else providers[provider]['pipeline']['latency'],
                        'client_submit_to_observation_seconds': _latencies(client_times) if retrospective else None,
                        'server_created_to_updated_seconds': _latencies(server_times) if retrospective else None,
                        'observation_basis': 'late observation upper bound' if retrospective and any(j.get('late_observation') for j in signals if j['selector'] == provider) else 'observed completion',
                        'elapsed_waiting_seconds': _latencies([j['client_observed_at'] - j['client_submit_at'] for j in signals if j['selector'] == provider and j.get('client_submit_at') is not None and j.get('client_observed_at') is not None]) if retrospective else None,
                        'isolated_model_inference_seconds': None}}
    return {'pipelines': pipelines, 'experiment_spend': dict(combine_costs(physical), basis='each incremental attempt and each Signals analysis once; attribution is not additive')}


def score_run(run_dir: Path, gold: dict, *, signals_jobs_override=None) -> dict:
    """Offline scoring of frozen artifacts. No provider/queue entry points."""
    manifest = _read(run_dir / 'manifest.json')
    v3 = manifest.get('schema_version') == 'policy-run-v3'
    if signals_jobs_override is not None:
        if not v3:
            raise ValueError('Signals overrides require a v3 run')
        from .signals_reconcile import validate_effective_jobs
        validate_effective_jobs(_read_jsonl(run_dir / 'signals-jobs.jsonl'), signals_jobs_override)
    if manifest.get('schema_version') not in ('policy-run-v2', 'policy-run-v3'):
        raise ValueError('unsupported run format')
    if _hash(gold) != manifest['hashes']['gold']:
        raise ValueError('gold hash mismatch; do not silently rescore against changed gold')
    if not v3 and _hash(manifest.get('prompt_definitions')) != manifest['hashes']['prompts']:
        raise ValueError('invalid artifact: missing or changed frozen prompt definitions')
    policies = _read(run_dir / 'policies.json')
    schedule = manifest['schedule']
    projections = {'fixtures': [{k: r[k] for k in ('scenario_id', 'trigger_event_id', 'fixture_hash', 'snapshot_id')} for r in schedule],
                   'schedule': schedule, 'models': manifest['protocol']['providers'], 'protocol': manifest['protocol'],
                   'policies': {k: v for k, v in policies.items() if k != 'hash'}, 'rate_cards': manifest['rate_cards']}
    if v3:
        projections.pop('policies')
        projections.update(bundles=policies, bundle_prompts=manifest['bundle_prompt_definitions'], scenarios=manifest['scenarios'])
        _validate_v3_frozen(run_dir, manifest, policies, gold)
        manifest = dict(manifest, policy_ids=sorted({p['policy_id'] for b in policies.values() for p in b['policies']}))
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
    snapshots.sort(key=lambda saved: (saved['snapshot_revision'] if v3 else _timestamp(inventory[saved['snapshot_id']]['observed_at']),
                                     inventory[saved['snapshot_id']]['sequence'], inventory[saved['snapshot_id']]['trigger_event_id']))
    revisions = [s['snapshot_revision'] for s in snapshots]
    if any(type(r) is not int or r < 1 for r in revisions) or len(set(revisions)) != len(revisions) or revisions != sorted(revisions):
        raise ValueError('invalid artifact: inconsistent snapshot revisions')
    rows, jobs = {p: [] for p in ('jev', 'codex')}, {p: [] for p in ('jev', 'codex')}
    for snapshot_result in snapshots:
        sid = snapshot_result['snapshot_id']
        item = inventory[sid]
        try:
            registry = policies[item['policy_bundle_id']] if v3 else policies
            if v3 and (snapshot_result['snapshot'] != build_snapshot(manifest['scenarios'][item['scenario_id']], item['trigger_event_id'], registry)
                       or mappings[sid]['source_map'] != source_map(manifest['scenarios'][item['scenario_id']], item['trigger_event_id'])):
                raise ValueError('frozen fixture differs from snapshot')
            _validate_scoring_artifacts(snapshot_result, item, manifest, registry, mappings[sid])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f'invalid artifact for snapshot {sid}: {exc}') from exc
        expected = gold['scenarios'][item['scenario_id']]['decisions'][item['trigger_event_id']]
        emitted = {(f['provider'], f['policy_id']) for f in snapshot_result['findings']}
        for provider, lane in snapshot_result['lanes'].items():
            for pid in ([p['policy_id'] for p in registry['policies']] if v3 else manifest['policy_ids']):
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
                              'detection_lag_seconds': (datetime.fromisoformat(supported['observed_at'])-datetime.fromisoformat(positives[0]['observed_at'])).total_seconds() if supported and supported['observed_at'] and positives[0]['observed_at'] else None})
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
    if v3:
        metrics.update(schema_version='policy-metrics-v3', quality_basis='mock_integration_only_not_model_accuracy' if manifest['mode'] == 'mock' else 'observed_model_outputs')
        metrics.update(_v3_pipelines(manifest, gold, snapshots, metrics['providers'], run_dir, signals_jobs_override))
        if signals_jobs_override is not None:
            metrics['schema_version'] = 'policy-metrics-v3-reconciled-v1'
        if any(lane['coverage']['execution_gaps'] or lane['coverage']['unresolved_judgments'] for name, lane in metrics['pipelines'].items() if name.endswith('_signals')):
            metrics['status'] = 'incomplete'
    return metrics


def collect_signals(run_dir: Path, *, wait_seconds: float = 0, client=None, clock=time.time) -> dict:
    """Read remote results into local revisions. Never submit, configure or clean up."""
    if type(wait_seconds) not in (int, float) or not math.isfinite(wait_seconds) or not 0 <= wait_seconds <= 900:
        raise ValueError('wait_seconds must be finite and between 0 and 900')
    from uuid import UUID
    from .signals import SignalsClient
    from .signals_reconcile import load_effective_results, apply_observations, write_revision
    run_dir = Path(run_dir)
    manifest = _read(run_dir / 'manifest.json')
    gold = _read(run_dir / 'gold.json')
    score_run(run_dir, gold)  # Validate frozen artifacts before reading credentials/transport.
    current = load_effective_results(run_dir)
    if current['invalid_revisions']:
        raise ValueError('invalid reconciliation chain: ' + '; '.join(current['diagnostics']))
    original = current['original_jobs']
    candidates = [j for j in original if j.get('client_submit_at') is not None and not j.get('not_run')
                  and j.get('execution_origin') == 'live' and type(j.get('signal_version')) is int]
    if not candidates:
        return current
    client = client if client is not None else SignalsClient()
    observations = {o['job_id']: o for j in current['effective_jobs'] if (o := j.get('_collection_observation'))}
    deadline = clock() + wait_seconds
    wall_deadline = time.monotonic() + wait_seconds
    while True:
        pending = False
        for job in candidates:
            signal_id, trace_id = str(UUID(job['signal_id'])), str(UUID(job['trace_id']))
            def query(table):
                return client.request('POST', '/v1/sql/query', {'query':
                    f"SELECT * FROM {table} WHERE trace_id = '{trace_id}' AND signal_id = '{signal_id}' LIMIT 1000"})['data']
            runs = query('signal_runs')
            events = query('signal_events') if len(runs) == 1 and runs[0].get('status') == 'COMPLETED' else []
            terminal = len(runs) == 1 and runs[0].get('status') in ('COMPLETED', 'FAILED')
            pending |= not terminal
            actual = client.request('GET', '/v1/signals/' + signal_id) if terminal else None
            observation = dict(job_id=job['id'], observed_at=clock(), server_runs=runs, raw_events=events, signal=actual)
            previous = observations.get(job['id'])
            if previous and previous['server_runs'] == runs and previous['raw_events'] == events and terminal:
                observation['observed_at'] = previous['observed_at']
            # Validate each observation before exposing/publishing any derived result.
            apply_observations(original, [observation])
            observations[job['id']] = observation
        effective = apply_observations(original, list(observations.values()))
        metrics = score_run(run_dir, gold, signals_jobs_override=effective)
        current = write_revision(run_dir, manifest, effective, list(observations.values()), metrics)
        remaining = min(deadline-clock(), wall_deadline-time.monotonic())
        if not pending or remaining <= 0:
            return current
        interval = manifest['protocol'].get('signals', {}).get('poll_interval_seconds', 15)
        time.sleep(min(30, max(0.1, float(interval)), remaining))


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
    collect = commands.add_parser('collect-signals', description='Collect late Signals results; no new analysis or cleanup is performed.')
    collect.add_argument('--run', type=Path, required=True)
    collect.add_argument('--wait-seconds', type=float, default=0, help='0: one bounded pass; finite range 0–900 seconds')
    args = parser.parse_args(arguments)
    try:
        if args.command == 'plan':
            protocol = _read(args.protocol)
            value = _plan_summary(build_schedule(args.split, _read(dataset_root(protocol) / 'manifest.json'), protocol), args.split)
        elif args.command == 'score':
            value = score_run(args.run, _read(args.run / 'gold.json'))
        elif args.command == 'collect-signals':
            value = collect_signals(args.run, wait_seconds=args.wait_seconds)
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
