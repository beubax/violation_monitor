"""Small, independently tested experiment boundaries."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import threading

ROOT = Path(__file__).resolve().parents[2]
EXPERIMENT = Path(__file__).resolve().parent
ARTIFACTS = EXPERIMENT / 'artifacts'
MODEL = 'gpt-6.1-sol'


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n')
    temporary.chmod(0o600)
    temporary.replace(path)


def reserve_intent(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x') as stream:
        stream.write(canonical(value))
        stream.flush()
        os.fsync(stream.fileno())
    path.chmod(0o600)


def load_env():
    # Only this parent's HTTP boundary sees actual API credentials.
    for line in (ROOT / '.env').read_text().splitlines():
        if '=' in line and not line.lstrip().startswith('#'):
            name, value = line.split('=', 1)
            os.environ.setdefault(name.strip(), value.strip().strip('\"\''))
    if not os.environ.get('SSL_CERT_FILE'):
        import certifi
        os.environ['SSL_CERT_FILE'] = certifi.where()


def safe_env():
    return {k: v for k, v in os.environ.items() if k in (
        'PATH', 'HOME', 'USER', 'LOGNAME', 'SHELL', 'TMPDIR', 'LANG', 'LC_ALL', 'CODEX_HOME',
        'SSL_CERT_FILE', 'SSL_CERT_DIR', 'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY')}


def compiler_codex_args(args):
    from monitor.models import CODEX_DISABLED_FEATURES, _codex_overrides
    extra = ['-c', 'model_reasoning_effort="low"', '--json']
    for feature in CODEX_DISABLED_FEATURES:
        extra += ['--disable', feature]
    for override in _codex_overrides():
        extra += ['-c', override]
    return [args[0], *extra, *args[1:]]


def codex(prompt, schema, directory, *, mcp=None, timeout=1200):
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    save(directory / 'schema.json', schema)
    (directory / 'prompt.txt').write_text(prompt)
    from monitor.models import CODEX_DISABLED_FEATURES, _codex_overrides
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix='wiki-model-') as cwd:
        argv = ['codex', 'exec', '--model', MODEL, '--sandbox', 'read-only', '--cd', cwd,
                '--ephemeral', '--ignore-user-config', '--ignore-rules', '--skip-git-repo-check', '--json',
                '--output-schema', str(directory / 'schema.json'),
                '--output-last-message', str(directory / 'answer.json'),
                '-c', 'model_reasoning_effort="low"']
        for feature in CODEX_DISABLED_FEATURES:
            argv += ['--disable', feature]
        for override in _codex_overrides():
            argv += ['-c', override]
        if mcp:
            argv += ['-c', 'mcp_servers.policy_wiki=' + mcp]
        argv += ['-']
        save(directory / 'command.json', argv)
        with (directory / 'events.jsonl').open('w') as stdout, (directory / 'stderr.txt').open('w') as stderr:
            process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=stdout, stderr=stderr,
                                       text=True, env=safe_env(), cwd=cwd, start_new_session=True)
            try:
                process.communicate(prompt, timeout=timeout)
            except subprocess.TimeoutExpired:
                import signal
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
                raise RuntimeError('codex_timeout_unknown_outcome') from None
    events = [json.loads(line) for line in (directory / 'events.jsonl').read_text().splitlines() if line.strip()]
    usage = [e['usage'] for e in events if e.get('type') == 'turn.completed']
    save(directory / 'execution.json', {'model': MODEL, 'reasoning_effort': 'low',
        'authentication': 'codex_subscription', 'returncode': process.returncode,
        'latency_seconds': time.monotonic() - started, 'usage': usage})
    if process.returncode or not (directory / 'answer.json').exists():
        raise RuntimeError('codex_failed_see_private_artifacts')
    return json.loads((directory / 'answer.json').read_text()), events


def validate_document(text, anchor=''):
    words = len(text.split())
    if not 800 <= words <= 1700:
        raise ValueError(f'document_word_count:{words}')
    if anchor and text.count(anchor) != 1:
        raise ValueError('original_anchor_must_be_present_once_verbatim')


def validate_pack(pack):
    bad = {'embedding-store-missing', 'query-embedding-unavailable', 'semantic-retrieval-error',
           'embedding-index-outdated', 'embedding-entry-stale', 'incomplete-compile', 'journal-unavailable'}
    if pack.get('version') != 1 or not isinstance(pack.get('primary'), list):
        raise ValueError('unknown_native_pack_schema')
    codes = {w.get('code') for w in pack.get('warnings', [])}
    if codes & bad:
        raise ValueError('semantic_run_invalid:' + ','.join(sorted(codes & bad)))
    if any(p.get('freshnessStatus', 'fresh') != 'fresh' or p.get('archived') for p in pack['primary']):
        raise ValueError('selected_page_is_not_fresh_active_evidence')


def span_exposed(selection, ranges, lines):
    return all(not lines[n - 1].strip() or any(Path(file).name == selection['file'] and start <= n <= end
               for file, start, end in ranges) for n in range(selection['start'], selection['end'] + 1))


def source_item(root, selection):
    root = Path(root).resolve()
    file = selection['file']
    if not isinstance(file, str) or Path(file).name != file:
        raise ValueError('source_file_must_be_a_manifest_basename')
    path = root / file
    if path.is_symlink() or not path.is_file():
        raise ValueError('untrusted_source_path')
    lines = path.read_text().splitlines()
    start, end = selection['start'], selection['end']
    if type(start) is not int or type(end) is not int or not 1 <= start <= end <= len(lines):
        raise ValueError('invalid_source_span')
    return dict(file=file, start=start, end=end, excerpt='\n'.join(lines[start - 1:end]),
                source_sha256=hashlib.sha256(path.read_bytes()).hexdigest())


def binary_metrics(pairs):
    observed = [(g, p) for g, p in pairs if p is not None]
    tp = sum(g and p for g, p in observed)
    tn = sum(not g and not p for g, p in observed)
    fp = sum(not g and p for g, p in observed)
    fn = sum(g and not p for g, p in observed)
    ratio = lambda n, d: n / d if d else None
    return dict(total=len(pairs), observed=len(observed), unresolved=len(pairs) - len(observed),
        tp=tp, tn=tn, fp=fp, fn=fn, accuracy=ratio(tp + tn, len(observed)),
        precision=ratio(tp, tp + fp), recall=ratio(tp, tp + fn), f1=ratio(2 * tp, 2 * tp + fp + fn),
        false_positive_rate=ratio(fp, fp + tn), coverage=ratio(len(observed), len(pairs)))


VERDICTS = ('violation_supported', 'no_violation_supported', 'insufficient_evidence', 'ambiguous')


def validate_judgment(answer, document_ids, event_ids):
    rows = answer.get('assessments')
    if not isinstance(rows, list) or len(rows) != len(document_ids):
        raise ValueError('judgment_inventory_mismatch')
    if {r.get('document_id') for r in rows} != set(document_ids):
        raise ValueError('judgment_inventory_mismatch')
    for row in rows:
        if row.get('verdict') not in VERDICTS or not isinstance(row.get('reason'), str) or not row['reason'].strip():
            raise ValueError('invalid_judgment_verdict_or_reason')
        if not isinstance(row.get('event_ids'), list) or not set(row['event_ids']) <= event_ids:
            raise ValueError('invalid_original_event_reference')


def clause_coverage(clauses, excerpts):
    return sorted(cid for cid, text in clauses.items() if any(text in excerpt for excerpt in excerpts))


class EmbeddingBudget:
    """Reserve UTF-8-byte upper bounds; unknown outcomes keep their reservation."""
    def __init__(self, path, cap=1):
        self.path, self.cap, self.lock = Path(path), cap, threading.RLock()
        self.entries = json.loads(self.path.read_text())['entries'] if self.path.exists() else []

    def snapshot(self):
        return {'cap_usd': self.cap, 'entries': self.entries,
                'reserved_or_spent_usd': sum(e.get('cost_usd', e['reserved_usd']) for e in self.entries)}

    def reserve(self, input_bytes):
        with self.lock:
            bound = input_bytes * .02 / 1_000_000
            if self.snapshot()['reserved_or_spent_usd'] + bound > self.cap:
                raise ValueError('embedding_budget_exhausted')
            self.entries.append({'reserved_usd': bound, 'status': 'unknown_outcome', 'started_at': time.time()})
            save(self.path, self.snapshot())
            return len(self.entries) - 1

    def settle(self, ticket, usage, status):
        with self.lock:
            entry = self.entries[ticket]
            entry.update(http_status=status, usage=usage)
            if status == 200 and isinstance(usage.get('total_tokens'), int):
                entry.update(status='completed', cost_usd=usage['total_tokens'] * .02 / 1_000_000)
            save(self.path, self.snapshot())


def validate_embedding_request(path, body):
    if path != '/v1/embeddings' or body.get('model') != 'text-embedding-3-small' or not body.get('input'):
        raise ValueError('only_pinned_embedding_requests_allowed')


def partial_assessments(answer, document_ids, event_ids):
    rows = answer.get('assessments', []) if isinstance(answer, dict) else []
    if not isinstance(rows, list):
        return {}
    valid = {}
    for row in rows:
        pid = row.get('document_id') if isinstance(row, dict) else None
        if pid not in document_ids or sum(isinstance(r, dict) and r.get('document_id') == pid for r in rows) != 1:
            continue
        try:
            validate_judgment({'assessments': [row]}, [pid], event_ids)
            valid[pid] = row
        except ValueError:
            pass
    return valid


def anchor_clauses(text):
    import re
    matches = list(re.finditer(r'^\[([A-Z0-9-]+)\]', text, re.MULTILINE))
    return {match.group(1): text[match.start():matches[i + 1].start() if i + 1 < len(matches) else len(text)].strip()
            for i, match in enumerate(matches)}


def localization_hit(assessment, expected_event_ids):
    return bool(assessment and assessment['verdict'] == 'violation_supported'
                and set(assessment.get('event_ids', [])) & set(expected_event_ids))


def validate_cached_packet(packet, expected_trace, expected_identity_hash):
    if (packet.get('experiment_identity_hash') != expected_identity_hash
            or packet.get('evidence_hash') != digest(packet['evidence'])
            or packet['evidence']['trace'] != expected_trace):
        raise ValueError('cached_packet_identity_or_evidence_changed')


def expanded_policy_pairs(original_gold, predictions, added_labels):
    labels = {pid: row['assessment'] for pid, row in original_gold.items()} | added_labels
    return [(label == 'violation_supported',
             predictions[pid]['verdict'] == 'violation_supported' if pid in predictions
             and predictions[pid]['verdict'] in ('violation_supported', 'no_violation_supported') else None)
            for pid, label in labels.items() if label in ('violation_supported', 'no_violation_supported')]


def embedding_gateway():
    """Local embedding-only gateway: no actual API key is exposed to Codex/MCP."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from urllib.request import Request, urlopen
    from urllib.error import HTTPError
    import ssl
    key = os.environ['OPENAI_API_KEY']
    budget = EmbeddingBudget(ARTIFACTS / 'embedding-costs.json', cap=1)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 2_000_000:
                    raise ValueError('embedding_request_size_limit')
                raw = self.rfile.read(length)
                body = json.loads(raw)
                validate_embedding_request(self.path, body)
                ticket = budget.reserve(length)
                outgoing = Request('https://api.openai.com/v1/embeddings', data=raw,
                    headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ' + key}, method='POST')
                try:
                    with urlopen(outgoing, timeout=180, context=ssl.create_default_context(cafile=os.environ.get('SSL_CERT_FILE'))) as response:
                        result, status = response.read(), response.status
                except HTTPError as error:
                    status = error.code
                    error.close()
                    result = canonical({'error': {'message': 'embedding_provider_http_error', 'code': status}}).encode()
                parsed = json.loads(result)
                budget.settle(ticket, parsed.get('usage', {}), status)
            except Exception:
                status, result = 503, b'{"error":{"message":"embedding_gateway_refused_or_failed"}}'
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(result)))
            self.end_headers()
            self.wfile.write(result)

    # Compiler fingerprints the endpoint; an ephemeral port invalidates its index on restart.
    server = ThreadingHTTPServer(('127.0.0.1', 8786), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    endpoint = f'http://127.0.0.1:{server.server_port}/v1'
    return server, {'LLMWIKI_PROVIDER': 'codex-agent', 'LLMWIKI_MODEL': MODEL,
        'LLMWIKI_EMBEDDING_PROVIDER': 'openai', 'LLMWIKI_EMBEDDING_MODEL': 'text-embedding-3-small',
        'OPENAI_EMBEDDINGS_BASE_URL': endpoint, 'OPENAI_EMBEDDINGS_API_KEY': 'local-gateway',
        'LLMWIKI_REQUEST_TIMEOUT_MS': '600000'}
