"""Append-only local reconciliation; semantic scoring stays in evaluate."""
import copy
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile

from .data import canonical_json, _identity
from .signals import normalize_signal_output


def _hash(value):
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def _manifest_hash(run_dir):
    return hashlib.sha256((run_dir / 'manifest.json').read_bytes()).hexdigest()


def apply_observations(original_jobs, observations):
    """Reconstruct changed fields; never accept caller-provided normalized findings."""
    jobs = copy.deepcopy(original_jobs)
    by_id = {j['id']: j for j in jobs}
    seen = set()
    for observation in observations:
        identifier = observation['job_id']
        if identifier in seen or identifier not in by_id:
            raise ValueError('duplicate or unknown observed job')
        seen.add(identifier)
        job = by_id[identifier]
        timestamp = observation['observed_at']
        if (type(timestamp) not in (int, float) or not math.isfinite(timestamp)
                or job.get('client_submit_at') is None or timestamp < job['client_submit_at']
                or job.get('not_run') is not False or job.get('execution_origin') != 'live'
                or type(job.get('signal_version')) is not int or not _identity(job.get('signal_id'))):
            raise ValueError('observation has no frozen submitted identity')
        runs, events = observation['server_runs'], observation['raw_events']
        identity = dict(trace_id=job['trace_id'], signal_id=job['signal_id'], signal_version=job['signal_version'])
        if (not isinstance(runs, list) or len(runs) > 1 or not isinstance(events, list) or len(events) >= 1000
                or any(not isinstance(r, dict) or any(r.get(k) != v for k, v in identity.items()) for r in runs)):
            raise ValueError('remote run provenance mismatch')
        status = runs[0].get('status') if runs else None
        if status not in (None, 'PENDING', 'PROCESSING', 'COMPLETED', 'FAILED'):
            raise ValueError('unknown remote status')
        terminal = status in ('COMPLETED', 'FAILED')
        if terminal and not _identity(runs[0].get('run_id')):
            raise ValueError('remote run identity missing')
        prior_runs = job.get('server_runs', [])
        if len(prior_runs) == 1 and _identity(prior_runs[0].get('run_id')):
            if len(runs) != 1 or runs[0].get('run_id') != prior_runs[0]['run_id']:
                raise ValueError('frozen remote run identity mismatch')
            if prior_runs[0].get('status') in ('COMPLETED', 'FAILED') and runs != prior_runs:
                raise ValueError('conflicting original terminal observation')
            prior_events = job.get('raw_events', []) if job['request']['schema_version'] != 'policy-signals-request-v3' else [f['raw_result'] for f in job['findings']]
            if prior_runs[0].get('status') in ('COMPLETED', 'FAILED') and prior_events != events:
                raise ValueError('conflicting original terminal events')
        if (status != 'COMPLETED' and events or any(not isinstance(e, dict)
                or any(e.get(k) != v for k, v in identity.items())
                or e.get('run_id') != runs[0].get('run_id') for e in events)):
            raise ValueError('remote event provenance mismatch')
        normalized = normalize_signal_output(events, job['source_map'], job['request']['policy_ids'],
            contract_version=job['request']['schema_version'], event_aliases=job['request'].get('event_aliases'))
        if status != 'COMPLETED' and job['request']['schema_version'] == 'policy-signals-request-v5':
            normalized = dict(findings=[], assessments=[], diagnostics=[])
        job.update(server_runs=copy.deepcopy(runs), raw_events=copy.deepcopy(events), **normalized,
                   client_observed_at=timestamp, late_observation=True,
                   execution_status=status.lower() if terminal else 'awaiting_result',
                   remote_state=status.lower() if status else 'observing',
                   remote_outcome=status.lower() if terminal else None,
                   status=status.lower() if terminal else 'awaiting_result')
        if terminal:
            job['server_completed_at'] = runs[0].get('updated_at')
            job['error'] = runs[0].get('error_message')
        # Observing a pause is evidence, never authority to release/adopt a slot.
        actual = observation.get('signal')
        expected = job.get('configuration_intent')
        if terminal:
            job['cleanup_state'] = 'pending'
            if isinstance(actual, dict) and expected:
                matching = (actual.get('id') == job['signal_id'] and type(actual.get('version')) is int
                            and all(actual.get(k) == v for k, v in expected.items() if k != 'disabled'))
                if matching and actual.get('disabled') is True and actual['version'] > job['signal_version']:
                    job['cleanup_state'] = 'observed_paused'
                elif not matching or actual.get('version') != job['signal_version']:
                    job['cleanup_state'] = 'conflict'
        job['_collection_observation'] = copy.deepcopy(observation)
    return jobs


def validate_effective_jobs(original_jobs, effective_jobs):
    if not isinstance(effective_jobs, list) or len(effective_jobs) != len(original_jobs):
        raise ValueError('effective Signals inventory mismatch')
    observations = [j['_collection_observation'] for j in effective_jobs if '_collection_observation' in j]
    rebuilt = apply_observations(original_jobs, observations)
    if effective_jobs != rebuilt:
        raise ValueError('effective Signals identity or normalization mismatch')
    return observations


def _validate_successor(previous, jobs):
    by_id = {job['id']: job for job in jobs}
    for old in previous:
        if '_collection_observation' in old and '_collection_observation' not in by_id[old['id']]:
            raise ValueError('successor dropped a predecessor observation')
        if '_collection_observation' in old and by_id[old['id']]['_collection_observation']['observed_at'] < old['_collection_observation']['observed_at']:
            raise ValueError('successor observation timestamp regressed')
        if '_collection_observation' in old and len(old.get('server_runs', [])) == 1:
            runs = by_id[old['id']].get('server_runs', [])
            if _identity(old['server_runs'][0].get('run_id')) and (len(runs) != 1 or runs[0].get('run_id') != old['server_runs'][0]['run_id']):
                raise ValueError('conflicting observed remote run identity')
        if '_collection_observation' in old and old.get('remote_outcome') in ('completed', 'failed'):
            new = by_id[old['id']]
            if (new.get('server_runs') != old.get('server_runs') or new.get('raw_events') != old.get('raw_events')):
                raise ValueError('conflicting terminal observation')


def _original(run_dir):
    from .evaluate import _read, _read_jsonl
    manifest = _read(run_dir / 'manifest.json')
    jobs = _read_jsonl(run_dir / 'signals-jobs.jsonl') if (run_dir / 'signals-jobs.jsonl').exists() else []
    metrics = _read(run_dir / 'metrics.json') if (run_dir / 'metrics.json').exists() else None
    return manifest, jobs, metrics


def load_effective_results(run_dir: Path) -> dict:
    from .evaluate import _read, score_run
    run_dir = Path(run_dir)
    manifest, original, metrics = _original(run_dir)
    result = dict(original_jobs=original, effective_jobs=original, original_metrics=metrics,
                  effective_metrics=metrics, revision_id=None, revision_hash=None, diagnostics=[], invalid_revisions=False)
    directory = run_dir / 'reconciliations'
    if not directory.exists():
        return result
    if list(directory.glob('.revision-*.tmp')):
        result['diagnostics'].append('interrupted revision temporary write ignored')
    predecessor = None
    try:
        pending = []
        for path in sorted(directory.glob('*.json')):
            revision = _read(path)
            if not isinstance(revision, dict):
                raise ValueError('revision must be a JSON object')
            if revision.get('schema_version') != 'policy-signals-reconciliation-v1':
                raise ValueError('unsupported revision schema')
            digest = revision.pop('revision_hash', None)
            if digest != _hash(revision) or path.stem != digest:
                raise ValueError('revision hash mismatch')
            if revision['manifest_hash'] != _manifest_hash(run_dir) or revision['original_jobs_hash'] != _hash(original):
                raise ValueError('revision original binding mismatch')
            pending.append((digest, revision))
        while pending:
            children = [(digest, rev) for digest, rev in pending if rev['predecessor_hash'] == predecessor]
            if len(children) != 1:
                raise ValueError('conflicting or missing revision predecessor')
            digest, revision = children[0]
            jobs = apply_observations(original, revision['observations'])
            _validate_successor(result['effective_jobs'], jobs)
            if jobs != revision['effective_jobs']:
                raise ValueError('revision finding normalization mismatch')
            recomputed = score_run(run_dir, _read(run_dir / 'gold.json'), signals_jobs_override=jobs)
            if recomputed != revision['metrics']:
                raise ValueError('revision metric binding mismatch')
            result.update(effective_jobs=jobs, effective_metrics=recomputed, revision_id=digest, revision_hash=digest)
            predecessor = digest
            pending.remove((digest, revision))
    except (OSError, ValueError, TypeError, KeyError) as error:
        # An ambiguous/tampered chain supplies no effective result, including its prefix.
        result.update(effective_jobs=original, effective_metrics=metrics, revision_id=None, revision_hash=None)
        result['invalid_revisions'] = True
        result['diagnostics'].append(str(error))
    return result


def write_revision(run_dir: Path, original_manifest: dict, effective_jobs: list[dict], observations: list[dict], metrics: dict) -> dict:
    from .evaluate import _read, score_run
    run_dir = Path(run_dir)
    manifest, original, _ = _original(run_dir)
    if manifest != original_manifest or apply_observations(original, observations) != effective_jobs:
        raise ValueError('revision identity or normalization mismatch')
    recomputed = score_run(run_dir, _read(run_dir / 'gold.json'), signals_jobs_override=effective_jobs)
    if metrics != recomputed:
        raise ValueError('revision metrics mismatch')
    directory = run_dir / 'reconciliations'
    directory.mkdir(exist_ok=True)
    with (directory / '.writer.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        current = load_effective_results(run_dir)
        if current['invalid_revisions']:
            raise ValueError('cannot append to invalid revision chain')
        _validate_successor(current['effective_jobs'], effective_jobs)
        def terminal_signature(jobs):
            return [(j['id'], j.get('server_runs'), j.get('raw_events'), j.get('cleanup_state'),
                     None if j.get('remote_outcome') in ('completed', 'failed') else j.get('client_observed_at')) for j in jobs]
        if current['revision_id'] and terminal_signature(current['effective_jobs']) == terminal_signature(effective_jobs):
            return current
        revision = dict(schema_version='policy-signals-reconciliation-v1', manifest_hash=_manifest_hash(run_dir),
                        original_jobs_hash=_hash(original), predecessor_hash=current['revision_hash'],
                        observations=observations, effective_jobs=effective_jobs, metrics=recomputed)
        digest = _hash(revision)
        revision['revision_hash'] = digest
        fd, temporary = tempfile.mkstemp(prefix='.revision-', suffix='.tmp', dir=directory)
        try:
            with os.fdopen(fd, 'w') as stream:
                stream.write(canonical_json(revision) + '\n')
                stream.flush()
                os.fsync(stream.fileno())
            os.link(temporary, directory / (digest + '.json'))  # exclusive atomic publication
            directory_fd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            os.unlink(temporary)
    return load_effective_results(run_dir)
