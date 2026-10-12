"""Shared durable Signal ownership. No lease expires without terminal safe pause."""
import json
import sqlite3
from pathlib import Path
from uuid import UUID

from .data import canonical_json

DEFAULT_REGISTRY = Path(__file__).resolve().parents[1] / 'runs' / 'signals-control.sqlite3'


def signal_ids(config):
    ids = config.get('signal_ids')
    legacy = config.get('signal_id')
    if ids is None:
        ids = [legacy] if legacy else []
    if legacy is not None and ids != [legacy]:
        raise ValueError('conflicting signal_id and signal_ids')
    if not isinstance(ids, list) or len(ids) > 4 or (not ids and config.get('enabled')):
        raise ValueError('one to four supplied Signal UUIDs required when enabled')
    try:
        if len(set(ids)) != len(ids) or any(not isinstance(s, str) or str(UUID(s)) != s for s in ids):
            raise ValueError('distinct canonical Signal UUIDs required')
    except (TypeError, AttributeError):
        raise ValueError('distinct canonical Signal UUIDs required') from None
    return ids


def open_registry(path: Path = DEFAULT_REGISTRY) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    db.executescript('''
        CREATE TABLE IF NOT EXISTS slots (
            signal_id TEXT PRIMARY KEY, job_id TEXT NOT NULL, body TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS reservations (
            store_path TEXT NOT NULL, run_id TEXT NOT NULL, job_id TEXT NOT NULL,
            PRIMARY KEY(store_path,run_id,job_id));
    ''')
    return db


def claim_slot(registry, signal_ids: list[str], owner: dict) -> str | None:
    # The registry commit deliberately precedes the run-store commit. A crash in
    # between retains ownership rather than making a remote effect retryable.
    with registry:
        registry.execute('BEGIN IMMEDIATE')
        if registry.execute('SELECT 1 FROM slots WHERE job_id=? AND json_extract(body,\'$.store_path\')=?',
                            (owner['job_id'], owner['store_path'])).fetchone():
            return None
        for sid in signal_ids:
            if not registry.execute('SELECT 1 FROM slots WHERE signal_id=?', (sid,)).fetchone():
                registry.execute('INSERT INTO slots VALUES (?,?,?)', (sid, owner['job_id'], canonical_json(owner)))
                return sid
    return None


def slot_owner(registry, signal_id):
    row = registry.execute('SELECT body FROM slots WHERE signal_id=?', (signal_id,)).fetchone()
    return json.loads(row[0]) if row else None


def update_owner(registry, signal_id, owner, **fields):
    with registry:
        registry.execute('BEGIN IMMEDIATE')
        saved = slot_owner(registry, signal_id)
        if not saved or any(saved.get(k) != owner.get(k) for k in ('store_path', 'job_id', 'trace_id', 'request_hash')):
            raise ValueError('Signal ownership mismatch')
        if 'configuration_intent' in fields and saved.get('configuration_intent') is not None:
            raise ValueError('configuration intent already reserved; reconciliation required')
        if fields.get('pause_intent') and saved.get('pause_intent'):
            raise ValueError('pause intent already reserved; reconciliation required')
        saved.update(fields)
        registry.execute('UPDATE slots SET body=? WHERE signal_id=?', (canonical_json(saved), signal_id))
    return saved


def reserve_upload(registry, signal_id, owner, cap):
    with registry:
        registry.execute('BEGIN IMMEDIATE')
        saved = slot_owner(registry, signal_id)
        if not saved or saved != owner:
            raise ValueError('Signal ownership changed before upload reservation')
        key = (owner['store_path'], owner['run_id'], owner['job_id'])
        if registry.execute('SELECT 1 FROM reservations WHERE store_path=? AND run_id=? AND job_id=?', key).fetchone():
            return False
        used = registry.execute('SELECT count(*) FROM reservations WHERE store_path=? AND run_id=?', key[:2]).fetchone()[0]
        if type(cap) is not int or cap <= used:
            return False
        registry.execute('INSERT INTO reservations VALUES (?,?,?)', key)
        saved['upload_reserved'] = True
        registry.execute('UPDATE slots SET body=? WHERE signal_id=?', (canonical_json(saved), signal_id))
    return True


def release_slot(registry, signal_id: str, job_id: str, paused_version: int) -> None:
    with registry:
        registry.execute('BEGIN IMMEDIATE')
        owner = slot_owner(registry, signal_id)
        if (not owner or owner['job_id'] != job_id or owner.get('remote_outcome') not in ('completed', 'failed')
                or type(paused_version) is not int or owner.get('paused_version') != paused_version
                or type(owner.get('signal_version')) is not int or paused_version <= owner['signal_version']):
            raise ValueError('matching terminal evidence and confirmed safe pause required')
        registry.execute('DELETE FROM slots WHERE signal_id=? AND job_id=?', (signal_id, job_id))
