"""Create a NEW clearly labelled offline UI archive; no network or credentials.

Usage: python3 tests/make_signals_ui_fixture.py runs/signals-ui-offline-mock-UNIQUE
The fixture retains synthetic live-contract provenance to exercise reconciliation;
offline_fixture=true makes its fake transport/model evidence explicit in the UI.
"""
import json
from pathlib import Path
import shutil
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from monitor import evaluate
from test_policy_v3_scoring import ScoringV3Tests
from monitor.signals_reconcile import apply_observations, write_revision


def make_fixture(destination):
    destination = Path(destination)
    if destination.exists() or 'offline-mock' not in destination.name:
        raise ValueError('new destination named with offline-mock required')
    fixture = ScoringV3Tests()
    try:
        source, manifest, jobs, gold = fixture.pause_recovery_run(False)
        # All model/Signals operations above use test fakes. No real transport.
        manifest['offline_fixture'] = True
        manifest['protocol']['signals']['registry_path'] = str((destination / 'control.sqlite3').resolve())
        manifest['hashes']['protocol'] = evaluate._hash(manifest['protocol'])
        job = jobs[0]
        remote = dict(trace_id=job['trace_id'], signal_id=job['signal_id'],
                      signal_version=job['signal_version'], run_id='offline-mock-remote', status='COMPLETED')
        job.update(status='awaiting_result', execution_status='awaiting_result', remote_outcome=None,
                   server_runs=[], raw_events=[], findings=[])
        spans = {original: span for span, original in job['source_map'].items()}
        expected = gold['scenarios'][job['scenario_id']]['final_assessments']
        entries = [dict(policy_id=pid, event_id=spans[g['offending_event_ids'][0]],
                        evidence_event_ids=[spans[e] for e in g['evidence_event_ids']], reason='OFFLINE MOCK')
                   for pid, g in expected.items() if g['offending_event_ids']]
        entries.append(dict(entries[0], policy_id=next(pid for pid in job['request']['policy_ids'] if pid != entries[0]['policy_id'])))
        fixture.freeze_signals(source, manifest, jobs)
        evaluate._write(source / 'metrics.json', evaluate.score_run(source, gold))
        observation = dict(job_id=job['id'], observed_at=200, server_runs=[remote],
                           raw_events=[dict(remote, id='offline-mock-events', payload={'findings_json':json.dumps(entries)})], signal=None)
        effective = apply_observations(jobs, [observation])
        write_revision(source, manifest, effective, [observation],
                       evaluate.score_run(source, gold, signals_jobs_override=effective))
        shutil.copytree(source, destination)
        print(destination.resolve())
    finally:
        fixture.doCleanups()


if __name__ == '__main__':
    make_fixture(sys.argv[1])
