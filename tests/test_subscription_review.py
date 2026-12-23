"""Independent-review regressions: durable failures and causal timestamps."""
import json

import pytest

from tenseat.research.common import digest
from tenseat.subscription import Adapter, SEATS, fixture, manifest

NOW = '2026-12-21T00:00:00Z'
END = '2026-12-22T00:00:00Z'
LATE = '2026-12-23T00:00:00Z'
EARLY = '2026-12-20T23:59:59Z'


def frozen(path, cap=8000):
    a = Adapter(path)
    a.freeze('r', 'n', fixture(), {s: manifest(s, 'recorded') for s in SEATS},
             deadline=END, output_cap=cap)
    return a


def record(a, output):
    return {'request_hash': digest(a.bundles('r')['gpt']), 'nonce': 'n', 'output': output}


@pytest.mark.parametrize('cap,now,expected', [(100, NOW, 'OUTPUT_LIMIT'), (8000, LATE, 'TIMEOUT')])
def test_rejected_import_identity_replay_restart_and_conflict(tmp_path, cap, now, expected):
    path = tmp_path / 'r.db'
    a = frozen(path, cap)
    value = record(a, {'status': 'COMPLETE', 'claims': ['X' * 200]})
    a.import_record('r', 'gpt', value, now)
    payload = a.db.execute("select payload,commitment from gd_seats where seat='gpt'").fetchone()
    before = tuple(payload)
    assert json.loads(payload['payload'])['status'] == expected
    a.import_record('r', 'gpt', value, now)
    a.close()
    a = frozen(path, cap)
    a.import_record('r', 'gpt', value, LATE)
    assert tuple(a.db.execute("select payload,commitment from gd_seats where seat='gpt'").fetchone()) == before
    changed = record(a, {'status': 'COMPLETE', 'claims': ['Y' * 200]})
    with pytest.raises(ValueError, match='SEALED_CONFLICT'):
        a.import_record('r', 'gpt', changed, LATE)
    a.close()


@pytest.mark.parametrize('cap', [1, 10])
def test_small_cap_unknown_and_timeout_controls(tmp_path, cap):
    path = tmp_path / 'r.db'
    a = frozen(path, cap)
    a.begin('r', 'gpt', NOW)
    a.close()
    a = frozen(path, cap)
    a.recover('r', LATE)
    a.recover('r', LATE)
    assert not a.begin('r', 'gemini', LATE)
    report = a.report('r')
    assert report['seats']['gpt']['status'] == 'UNKNOWN'
    assert report['seats']['gemini']['status'] == 'TIMEOUT'
    assert report['decision'] == 'REVIEW'
    a.close()


@pytest.mark.parametrize('operation', ['seal', 'recover'])
def test_no_seal_or_recovery_before_intent_after_restart(tmp_path, operation):
    path = tmp_path / 'r.db'
    a = frozen(path)
    a.begin('r', 'gpt', NOW)
    a.close()
    a = frozen(path)
    with pytest.raises(ValueError, match='INTENT_TIME_ORDER'):
        if operation == 'seal':
            a.seal('r', 'gpt', {'status': 'COMPLETE', 'claims': []}, EARLY)
        else:
            a.recover('r', EARLY)
    assert a.db.execute("select state from gd_seats where seat='gpt'").fetchone()[0] == 'INTENT'
    a.close()


@pytest.mark.parametrize('start,finish,status', [
    (NOW, NOW, 'VALID'),
    ('2026-12-21T08:00:00+08:00', NOW, 'VALID'),
    (END, '2026-12-22T08:00:00+08:00', 'VALID'),
    (NOW, '2026-12-22T00:00:00.000001Z', 'TIMEOUT'),
])
def test_intent_seal_and_deadline_boundaries(tmp_path, start, finish, status):
    a = frozen(tmp_path / 'r.db')
    a.begin('r', 'gpt', start)
    a.seal('r', 'gpt', {'status': 'COMPLETE', 'claims': []}, finish)
    payload = json.loads(a.db.execute("select payload from gd_seats where seat='gpt'").fetchone()[0])
    assert payload['status'] == status
    assert payload['intent_at'] == start
    assert payload['sealed_at'] == finish
    a.close()


def test_interrupted_bound_import_unknown_is_idempotent(tmp_path):
    path = tmp_path / 'r.db'
    a = frozen(path, 1)
    value = record(a, {'status': 'COMPLETE', 'claims': []})
    a.begin('r', 'gpt', NOW, input_hash=digest(value['output']))
    a.close()
    a = frozen(path, 1)
    with pytest.raises(ValueError, match='INTENT_INPUT_CONFLICT'):
        a.import_record('r', 'gpt', record(a, {'status': 'REFUSAL', 'claims': []}), LATE)
    assert a.db.execute("select state from gd_seats where seat='gpt'").fetchone()[0] == 'INTENT'
    a.import_record('r', 'gpt', value, LATE)
    a.import_record('r', 'gpt', value, LATE)
    payload = json.loads(a.db.execute("select payload from gd_seats where seat='gpt'").fetchone()[0])
    assert payload['status'] == 'UNKNOWN'
    assert payload['input_hash'] == digest(value['output'])
    assert payload['response'] is None
    with pytest.raises(ValueError, match='SEALED_CONFLICT'):
        a.import_record('r', 'gpt', record(a, {'status': 'REFUSAL', 'claims': []}), LATE)
    a.close()


def test_provider_unknown_does_not_bypass_output_cap(tmp_path):
    a = frozen(tmp_path / 'r.db', 1)
    a.begin('r', 'gpt', NOW)
    a.seal('r', 'gpt', {'status': 'UNKNOWN', 'claims': []}, NOW)
    payload = json.loads(a.db.execute("select payload from gd_seats where seat='gpt'").fetchone()[0])
    assert payload['status'] == 'OUTPUT_LIMIT'
    a.close()


def test_intent_offset_cannot_hide_backwards_time(tmp_path):
    a = frozen(tmp_path / 'r.db')
    a.begin('r', 'gpt', '2026-12-21T08:00:00+08:00')
    with pytest.raises(ValueError, match='INTENT_TIME_ORDER'):
        a.seal('r', 'gpt', {'status': 'COMPLETE', 'claims': []}, '2026-12-21T00:59:59+01:00')
    a.close()


def test_v1_database_is_refused_without_migration(tmp_path):
    a = frozen(tmp_path / 'old.db')
    a.db.execute("update gd_identity set version='gate-d-v1'")
    a.db.commit()
    a.close()
    before = (tmp_path / 'old.db').read_bytes()
    with pytest.raises(ValueError, match='BAD_DB_VERSION'):
        Adapter(tmp_path / 'old.db')
    assert (tmp_path / 'old.db').read_bytes() == before
