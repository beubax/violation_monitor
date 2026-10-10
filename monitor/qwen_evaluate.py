"""One-shot paired retrospective evaluation over immutable saved Codex unions."""
import argparse
import copy
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import ssl
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request

from .data import _digest
from .evaluate import _read, score_run, score_retrospective_lane, _latencies
from .qwen import load_frozen_requests, build_qwen_request, call_qwen, normalize_qwen_response, persist_case, _open_modal_result
from .signals_reconcile import load_effective_results

MODELS = {'codex_qwen_base': 'qwen-base', 'codex_qwen_tuned': 'trace-examiner-v1'}
MODEL_ID = 'Qwen/Qwen3-4B-Instruct-2507'
REVISION = 'cdbee75f17c01a7cc42f958dc650907174af0554'


def _destination(endpoint, proxy_headers):
    try:
        url = urlsplit(endpoint)
        valid = (url.hostname and url.port != 0 and url.scheme in ('http', 'https')
                 and url.path in ('', '/') and not url.query and not url.fragment
                 and url.username is None and url.password is None)
    except (ValueError, TypeError, AttributeError):
        valid = False
    if not valid or (url.scheme == 'http' and url.hostname not in ('localhost', '127.0.0.1', '::1')):
        raise ValueError('root_endpoint_required')
    if (not isinstance(proxy_headers, dict) or not proxy_headers or
            any(not isinstance(k, str) or k not in ('Modal-Key', 'Modal-Secret', 'Authorization')
                or not isinstance(v, str) or not v or '\r' in v or '\n' in v for k, v in proxy_headers.items())
            or not ('Authorization' in proxy_headers or {'Modal-Key', 'Modal-Secret'} <= set(proxy_headers))):
        raise ValueError('proxy_environment_required')
    return endpoint.rstrip('/')


def _inventory(endpoint, proxy_headers):
    """One inventory GET plus bounded same-origin accepted-result retrieval."""
    started = time.monotonic()
    try:
        context = ssl.create_default_context(cafile=os.environ.get('SSL_CERT_FILE'))
        request = Request(endpoint + '/v1/models', headers=proxy_headers, method='GET')
        with _open_modal_result(request, proxy_headers, context, 900 - (time.monotonic() - started)) as incoming:
            body = json.loads(incoming.read())
        return [row['id'] for row in body['data']]
    except HTTPError as error:
        error.close()
        raise ValueError('inventory_unavailable') from None
    except (OSError, HTTPException, URLError, ValueError, TypeError, KeyError):
        raise ValueError('inventory_unavailable') from None


def _validate_release(release, requests, endpoint, max_tokens):
    """Bind caller provenance and Task2 measurements; this is no server attestation."""
    try:
        if type(max_tokens) is not int or max_tokens != 4096:
            raise ValueError('output_allowance_requires_remeasurement')
        identity = release['release']
        keys = ('model_id', 'model_revision', 'run_id', 'global_step', 'fingerprints', 'adapter_files',
                'adapter_manifest_sha256', 'rank', 'alpha', 'dropout', 'target_modules')
        if (set(identity) - {'release_id', 'adapter_path'} != set(keys) or
                identity['release_id'] != _digest({k: identity[k] for k in keys}) or
                release['release_id'] != identity['release_id'] or
                identity['model_id'] != MODEL_ID or identity['model_revision'] != REVISION or
                identity['rank'] != 16 or identity['alpha'] != 32 or
                set(identity['adapter_files']) != {'adapter_config.json', 'adapter_model.safetensors'} or
                any(not re.fullmatch('[0-9a-f]{64}', v) for v in identity['adapter_files'].values())):
            raise ValueError('release_identity_mismatch')
        if (release['expected_url'].rstrip('/') != endpoint or release['model_id'] != MODEL_ID or
                release['model_revision'] != REVISION or release['max_tokens'] != max_tokens or
                release['served_model_names'] != list(MODELS.values()) or
                release['structured_outputs_backend'] != 'xgrammar'):
            raise ValueError('release_configuration_mismatch')
        report = release['context_report']
        config_keys = ('model_id', 'model_revision', 'max_tokens', 'max_model_len', 'native_context_limit', 'chat_template_hash')
        if (report['schema_version'] != 'serving-context-v1' or _digest(report) != release['context_report_hash'] or
                report['config_hash'] != release['context_config_hash'] or
                _digest({k: report[k] for k in config_keys}) != report['config_hash'] or
                any(report[k] != release[k] for k in config_keys if k != 'chat_template_hash')):
            raise ValueError('context_report_mismatch')
        entries = report['requests']
        limit = release['max_model_len']
        if (type(limit) is not int or not 4096 < limit <= 262144 or
                report['native_context_limit'] != 262144 or type(report['request_count']) is not int or
                report['request_count'] != len(entries) or not entries):
            raise ValueError('context_count_or_limit_mismatch')
        counts = []
        for digest, entry in entries.items():
            count = entry['input_tokens']
            if (not re.fullmatch('[0-9a-f]{64}', digest) or type(count) is not int or count <= 0 or
                    entry['max_tokens'] != max_tokens or entry['total_tokens'] != count + max_tokens or
                    entry['total_tokens'] > limit):
                raise ValueError('context_budget_mismatch')
            counts.append(count)
        if report['total_input_tokens'] != sum(counts) or report['max_input_tokens'] != max(counts):
            raise ValueError('context_count_mismatch')
        for request in requests:
            digest = _digest({k: v for k, v in request.items() if k != 'model'})
            if digest not in entries:
                raise ValueError('unknown_request_requires_local_remeasurement')
    except (KeyError, TypeError, AttributeError):
        raise ValueError('release_metadata_required') from None


def paired_changes(base, tuned):
    left = {(r['scenario_id'], r['policy_id']): r for r in base['pairs']}
    right = {(r['scenario_id'], r['policy_id']): r for r in tuned['pairs']}
    if left.keys() != right.keys():
        raise ValueError('paired_inventory_mismatch')
    rows = []
    for sid, pid in sorted(left):
        b, t = left[sid, pid], right[sid, pid]
        change = ('uncertain_gold' if b['uncertain_gold'] else
                  'unresolved' if b['correct'] is None or t['correct'] is None else
                  'improved' if not b['correct'] and t['correct'] else
                  'regressed' if b['correct'] and not t['correct'] else
                  'changed' if b['prediction'] != t['prediction'] else 'unchanged')
        rows.append(dict(scenario_id=sid, policy_id=pid, gold=b['gold'], base=b['prediction'], tuned=t['prediction'], change=change))
    return rows


def run_qwen_evaluation(source_run: Path, output_dir: Path, *, endpoint: str, release: dict,
                        proxy_headers: dict[str, str], max_tokens: int) -> dict:
    source, output = Path(source_run).resolve(), Path(output_dir).resolve()
    if output == source or source in output.parents:
        raise ValueError('output_must_be_outside_source')
    if output.exists():
        raise FileExistsError('exclusive_output_required')
    endpoint = _destination(endpoint, proxy_headers)
    # Reject accidental credential inclusion in caller metadata before private publication.
    metadata = json.dumps(release, ensure_ascii=False)
    if any(json.dumps(secret, ensure_ascii=False)[1:-1] in metadata for secret in proxy_headers.values()):
        raise ValueError('credentials_in_release')
    frozen = load_frozen_requests(source)
    manifest, gold = _read(source / 'manifest.json'), _read(source / 'gold.json')
    if manifest['split'] not in ('smoke', 'evaluation') or not frozen:
        raise ValueError('single_source_split_required')
    bodies = [build_qwen_request(f, model='qwen-base', max_tokens=max_tokens) for f in frozen]
    _validate_release(release, bodies, endpoint, max_tokens)
    if sorted(_inventory(endpoint, proxy_headers)) != sorted(MODELS.values()):
        raise ValueError('model_inventory_mismatch')
    effective = load_effective_results(source)
    if effective['invalid_revisions']:
        raise ValueError('invalid_source_reconciliation')
    source_metrics = score_run(source, gold, signals_jobs_override=effective['effective_jobs'])
    if any(f['provenance']['manifest_hash'] != hashlib.sha256((source / 'manifest.json').read_bytes()).hexdigest() or
           f['provenance']['source_jobs_hash'] != _digest(effective['original_jobs']) or
           f['provenance']['revision_hash'] != effective['revision_hash'] for f in frozen):
        raise ValueError('source_changed_after_projection')
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    config = dict(endpoint=endpoint, max_tokens=max_tokens, temperature=0, response_format=bodies[0]['response_format']['type'],
                  structured_outputs_backend=release['structured_outputs_backend'], retries=0)
    run = dict(schema_version='policy-qwen-run-v1', source_run=str(source), split=manifest['split'],
        source_manifest_hash=frozen[0]['provenance']['manifest_hash'], source_jobs_hash=frozen[0]['provenance']['source_jobs_hash'],
        source_revision_hash=effective['revision_hash'], release=copy.deepcopy(release), release_hash=_digest(release),
        config=config, config_hash=_digest(config), request_hashes=[_digest({k: v for k, v in b.items() if k != 'model'}) for b in bodies],
        frozen_hashes=[f['frozen_hash'] for f in frozen], lanes=['codex_signals', *MODELS],
        provenance_basis='caller-supplied release; inventory names are not server hash attestation')
    persist_case(output, 'manifest', run)
    saved_signals = copy.deepcopy(source_metrics['pipelines']['codex_signals'])
    signals_cases = [dict(scenario_id=j['scenario_id'], policy_ids=j['request']['policy_ids'],
        coverage_status=j['coverage_status'], completion=j['status'] == 'completed', status=j['status'],
        contract_version=j['request']['schema_version'], assessments=j.get('assessments', []),
        findings=j['findings'], diagnostics=j.get('diagnostics', []))
        for j in effective['effective_jobs'] if j['selector'] == 'codex']
    saved_signals.update(score_retrospective_lane(gold, signals_cases))
    pipelines = {'codex_signals': saved_signals}
    complete = True
    for lane, model in MODELS.items():
        cases, latencies = [], []
        for original in frozen:
            bound = copy.deepcopy(original)
            bound['release'] = copy.deepcopy(release)
            bound['frozen_hash'] = _digest({k: v for k, v in bound.items() if k != 'frozen_hash'})
            request = build_qwen_request(bound, model=model, max_tokens=max_tokens)
            sid = bound['provenance']['scenario_id']
            # A durable intent forbids automatic unknown-outcome resumption after a crash.
            persist_case(output / lane, sid + '.intent', dict(frozen_hash=bound['frozen_hash'], request_hash=_digest(request), model=model))
            transport = call_qwen(endpoint, request, proxy_headers=proxy_headers)
            artifact = normalize_qwen_response(transport, bound)
            persist_case(output / lane, sid, artifact)
            execution_complete = not any(d['category'] == 'execution' for d in artifact['diagnostics'])
            complete &= artifact['status'] == 'completed'
            if artifact['latency_seconds'] is not None:
                latencies.append(artifact['latency_seconds'])
            cases.append(dict(scenario_id=sid, policy_ids=bound['request']['policy_ids'], coverage_status=bound['provenance']['coverage_status'],
                completion=execution_complete, status=artifact['status'], contract_version='policy-signals-request-v5',
                assessments=artifact['assessments'], findings=artifact['findings'], diagnostics=artifact['diagnostics']))
        pipelines[lane] = score_retrospective_lane(gold, cases)
        pipelines[lane]['latency'] = dict(early_detection=None, isolated_model_inference_seconds=None,
                                        request_processing_seconds=_latencies(latencies))
    metrics = dict(schema_version='policy-qwen-metrics-v1', status='completed' if complete else 'incomplete',
        pipelines=pipelines, paired_changes=paired_changes(pipelines['codex_qwen_base'], pipelines['codex_qwen_tuned']),
        manifest_hash=_digest(run))
    persist_case(output, 'metrics', metrics)
    return metrics


USAGE = 'python3 -m monitor.qwen_evaluate --source-run PATH --output-dir PATH --endpoint URL --release PATH --max-tokens 4096'
ENV_HELP = 'Set QWEN_PROXY_KEY and QWEN_PROXY_SECRET, or QWEN_PROXY_AUTHORIZATION; use a new output directory and verified SSL_CERT_FILE if needed.'


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError('invalid_arguments')


def main(argv: list[str] | None = None) -> int:
    parser = _Parser(add_help=False, allow_abbrev=False)
    parser.add_argument('--help', action='store_true')
    for flag in ('source-run', 'output-dir', 'endpoint', 'release'):
        parser.add_argument('--' + flag)
    parser.add_argument('--max-tokens', type=int, default=4096)
    try:
        args = parser.parse_args(argv)
        if args.help:
            print('usage: ' + json.dumps(USAGE) + '\nhelp: ' + json.dumps(ENV_HELP))
            return 0
        if any(getattr(args, key) is None for key in ('source_run', 'output_dir', 'endpoint', 'release')):
            raise ValueError('invalid_arguments')
    except ValueError:
        print('status: error\nerror: invalid_arguments\nusage: ' + json.dumps(USAGE))
        return 2
    try:
        headers = ({'Authorization': os.environ['QWEN_PROXY_AUTHORIZATION']} if os.environ.get('QWEN_PROXY_AUTHORIZATION') else
                   {'Modal-Key': os.environ.get('QWEN_PROXY_KEY', ''), 'Modal-Secret': os.environ.get('QWEN_PROXY_SECRET', '')})
        result = run_qwen_evaluation(Path(args.source_run), Path(args.output_dir), endpoint=args.endpoint,
            release=_read(Path(args.release)), proxy_headers=headers, max_tokens=args.max_tokens)
        print('status: ' + result['status'] + '\nlanes: 3')
        return 0 if result['status'] == 'completed' else 1
    except (OSError, ValueError, KeyError, TypeError):
        print('status: error\nerror: evaluation_failed\nhelp: ' + json.dumps(ENV_HELP))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
