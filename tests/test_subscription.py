"""Gate D acceptance: no runtime, process, credential or network integration."""
import copy
import json
import sqlite3
import subprocess

import pytest

from tenseat.research.common import digest
from tenseat.subscription import Adapter, SEATS, fixture, manifest, main

NOW = '2026-12-21T00:00:00Z'
END = '2026-12-22T00:00:00Z'
LATE = '2026-12-23T00:00:00Z'


@pytest.fixture(autouse=True)
def no_subprocess(monkeypatch):
    def forbidden(*a, **k):
        raise AssertionError('No subprocess allowed')
    monkeypatch.setattr(subprocess, 'Popen', forbidden)
    monkeypatch.setattr(subprocess, 'run', forbidden)
    monkeypatch.setattr('os.system', forbidden)
    monkeypatch.setattr('os.getenv', forbidden)


def frozen(path=':memory:', transport='fake', **kwargs):
    store = Adapter(path)
    store.freeze('r', 'n', fixture(), {s: manifest(s, transport) for s in SEATS},
                 deadline=END, **kwargs)
    return store


def response(status='COMPLETE', cite='synthetic:prior'):
    return {'status': status, 'claims': [{'text': 'Synthetic quotation only.',
            'citations': [{'id': cite, 'quote': 'Invented'}]}]}


def test_fake_replay_no_runtime_or_credentials(tmp_path):
    path = tmp_path / 'g.db'
    a = frozen(path)
    result = a.run_fake('r', NOW)
    assert result['decision'] == 'REVIEW' and result['coverage'] == '2/10'
    assert result['revealed_in_m1'] == 0
    assert result['seats']['gpt']['provenance'] == 'FAKE_NOT_BILLED'
    assert result['cost']['gpt']['tokens'] is None
    assert a.db.execute('select count(*) from gd_reveals').fetchone()[0] == 1
    a.close()
    a = frozen(path)
    assert a.run_fake('r', NOW) == result
    assert not a.begin('r', 'gpt', NOW)
    a.close()


def test_restart_unknown_never_resends_and_blind_until_both_sealed(tmp_path):
    path = tmp_path / 'g.db'
    a = frozen(path)
    assert a.begin('r', 'gpt', NOW)
    a.close()
    a = frozen(path)
    a.recover('r', NOW)
    assert a.report('r')['seats']['gpt'] == {'status': 'SEALED_NOT_REVEALED'}
    result = a.run_fake('r', NOW)
    assert result['seats']['gpt']['status'] == 'UNKNOWN'
    assert result['seats']['gemini']['status'] == 'VALID'
    assert a.run_fake('r', NOW) == result
    a.close()


@pytest.mark.parametrize('status', ['UNKNOWN', 'TIMEOUT', 'QUOTA', 'REFUSAL'])
def test_failure_no_retry(status):
    a = frozen()
    a.begin('r', 'gpt', NOW)
    a.seal('r', 'gpt', response(status), NOW)
    result = a.run_fake('r', NOW)
    assert result['seats']['gpt']['status'] == status
    assert result['decision'] == 'REVIEW'
    assert not a.begin('r', 'gpt', NOW)


@pytest.mark.parametrize('bad', [None, [], {'status': 'COMPLETE', 'claims': [None]},
    {'status': 'COMPLETE', 'claims': [{'text': 'x', 'citations': None}]}, response(cite='outside'),
    {'status': 'COMPLETE', 'claims': [{'text': 'x', 'citations': [{'id': 'synthetic:prior', 'quote': 'FAKE'}]}]}])
def test_invalid_outputs_review(bad):
    a = frozen()
    a.begin('r', 'gpt', NOW)
    a.seal('r', 'gpt', bad, NOW)
    assert a.run_fake('r', NOW)['seats']['gpt']['status'].startswith('INVALID')


def test_family_duplicates_are_not_independent():
    a = frozen()
    for seat in SEATS:
        a.begin('r', seat, NOW)
        a.seal('r', seat, response(), NOW)
    report = a.report('r')
    assert report['duplicate_source_family']
    assert not report['independent_evidence']
    assert report['seats']['gpt']['missing_ids'] == ['synthetic:current']


def test_deadline_and_output_limit():
    a = frozen(output_cap=100)
    a.begin('r', 'gpt', NOW)
    a.seal('r', 'gpt', {'status': 'COMPLETE', 'claims': ['x' * 1000]}, NOW)
    assert not a.begin('r', 'gemini', LATE)
    result = a.report('r')
    assert result['seats']['gpt']['status'] == 'OUTPUT_LIMIT'
    assert result['seats']['gemini']['status'] == 'TIMEOUT'


@pytest.mark.parametrize('change', ['api', 'api_key', 'model_version', 'retention', 'cost'])
def test_manifest_fail_closed(change):
    a = Adapter()
    manifests = {s: manifest(s) for s in SEATS}
    if change == 'api':
        manifests['gpt']['transport'] = 'api'
    elif change == 'api_key':
        manifests['gpt']['api_key'] = 'not-a-real-key'
    else:
        manifests['gpt'][change] = 'verified-without-proof'
    with pytest.raises(ValueError):
        a.freeze('r', 'n', fixture(), manifests, deadline=END)
    assert a.db.execute('select count(*) from gd_runs').fetchone()[0] == 0


def test_limits_identity_and_seal_immutability():
    with pytest.raises(ValueError, match='INPUT_LIMIT'):
        frozen(input_cap=10)
    a = frozen()
    with pytest.raises(ValueError, match='IDENTITY_CONFLICT'):
        a.freeze('r', 'different', fixture(), {s: manifest(s) for s in SEATS}, deadline=END)
    a.run_fake('r', NOW)
    with pytest.raises(sqlite3.IntegrityError):
        a.db.execute("update gd_seats set payload='{}'")
    with pytest.raises(ValueError, match='SEALED_CONFLICT'):
        a.seal('r', 'gpt', response(), NOW)


def test_tampered_seal_and_run_detected():
    a = frozen()
    a.run_fake('r', NOW)
    a.db.execute('drop trigger frozen_seal')
    a.db.execute("update gd_seats set commitment='bad' where seat='gpt'")
    with pytest.raises(ValueError, match='SEAL_TAMPER'):
        a.report('r')
    b = frozen()
    b.db.execute('drop trigger frozen_run')
    b.db.execute("update gd_runs set hash='bad'")
    with pytest.raises(ValueError, match='RUN_TAMPER'):
        b.report('r')


def test_refuses_existing_databases_without_changes(tmp_path):
    for table in ['accounts', 'research_identity']:
        path = tmp_path / f'{table}.db'
        db = sqlite3.connect(path)
        db.execute(f'create table {table}(id text)')
        db.close()
        before = path.read_bytes()
        with pytest.raises(ValueError, match='REFUSE_SHARED'):
            Adapter(path)
        assert path.read_bytes() == before


def test_import_request_binding_and_idempotency():
    a = frozen(transport='recorded')
    for seat, bundle in a.bundles('r').items():
        assert 'seats' not in bundle
        record = {'request_hash': digest(bundle), 'nonce': 'n', 'output': response()}
        bad = copy.deepcopy(record)
        bad['request_hash'] = 'wrong'
        with pytest.raises(ValueError, match='IMPORT_BINDING'):
            a.import_record('r', seat, bad, NOW)
        a.import_record('r', seat, record, NOW)
        a.import_record('r', seat, record, NOW)
    result = a.report('r')
    assert result['seats']['gpt']['provenance'] == 'IMPORTED_UNVERIFIED'
    assert result['duplicate_source_family']


def test_cli_demo_prepare_import(tmp_path, capsys):
    main(['--db', str(tmp_path / 'demo.db'), 'demo', '--now', NOW])
    assert json.loads(capsys.readouterr().out)['decision'] == 'REVIEW'
    db = str(tmp_path / 'record.db')
    out = tmp_path / 'bundles'
    main(['--db', db, 'prepare', '--nonce', 'n', '--deadline', END, '--input-cap', '32000',
          '--output-cap', '8000', '--output', str(out)])
    capsys.readouterr()
    for seat in SEATS:
        bundle = json.loads((out / f'{seat}.json').read_text())
        path = tmp_path / f'{seat}-response.json'
        path.write_text(json.dumps({'request_hash': digest(bundle), 'nonce': 'n', 'output': response()}))
        main(['--db', db, 'import', '--seat', seat, '--response', str(path), '--now', NOW])
        capsys.readouterr()
    main(['--db', db, 'report'])
    assert json.loads(capsys.readouterr().out)['seats']['gemini']['status'] == 'VALID'


def test_restart_after_first_seal_only_runs_pending(tmp_path):
    path = tmp_path / 'g.db'
    a = frozen(path)
    a.begin('r', 'gpt', NOW)
    a.seal('r', 'gpt', response(), NOW)
    payload = a.db.execute("select payload,commitment from gd_seats where seat='gpt'").fetchone()
    original = tuple(payload)
    a.close()
    a = frozen(path)
    a.run_fake('r', NOW)
    assert tuple(a.db.execute("select payload,commitment from gd_seats where seat='gpt'").fetchone()) == original
    assert a.report('r')['seats']['gpt']['response'] == response()
    a.close()


def test_recovery_late_remains_unknown():
    a = frozen()
    a.begin('r', 'gpt', NOW)
    a.recover('r', LATE)
    assert a.run_fake('r', LATE)['seats']['gpt']['status'] == 'UNKNOWN'


def test_file_limits_before_unbounded_read(tmp_path):
    from tenseat.subscription import read_json
    path = tmp_path / 'large.json'
    path.write_bytes(b' ' * 100)
    with pytest.raises(ValueError, match='FILE_LIMIT'):
        read_json(path, 10)
    with pytest.raises(ValueError, match='INVALID_LIMIT'):
        read_json(path, -1)


def test_reveal_tamper_and_no_early_reveal():
    a = frozen()
    a.begin('r', 'gpt', NOW)
    a.seal('r', 'gpt', response(), NOW)
    a.report('r')
    assert a.db.execute('select count(*) from gd_reveals').fetchone()[0] == 0
    a.run_fake('r', NOW)
    a.db.execute('drop trigger frozen_reveal')
    a.db.execute("update gd_reveals set hash='bad'")
    with pytest.raises(ValueError, match='REVEAL_TAMPER'):
        a.report('r')
