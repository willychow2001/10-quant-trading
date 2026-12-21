"""Run from repository root: .venv/Scripts/python testing/gate-d-offline/demo.py."""
import json
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tenseat.subscription import Adapter, SEATS, fixture, manifest
from tenseat.research.common import digest


def blocked(*args, **kwargs):
    raise AssertionError('Demo forbids network and subprocess')


socket.socket.connect = socket.socket.connect_ex = socket.socket.sendto = blocked
socket.create_connection = socket.getaddrinfo = blocked
subprocess.Popen = subprocess.run = blocked
with tempfile.TemporaryDirectory() as directory:
    path = Path(directory) / 'gate-d.db'
    store = Adapter(path)
    bundles = store.freeze('recorded-demo', 'synthetic-nonce', fixture(),
        {s: manifest(s, 'recorded') for s in SEATS}, deadline='2026-12-22T00:00:00Z')
    for seat, bundle in bundles.items():
        record = {'request_hash': digest(bundle), 'nonce': 'synthetic-nonce',
                  'output': {'status': 'COMPLETE', 'claims': [{'text': 'Synthetic quotation.',
                      'citations': [{'id': 'synthetic:prior', 'quote': 'Invented'}]}]}}
        store.import_record('recorded-demo', seat, record, '2026-12-21T00:00:00Z')
    report = store.report('recorded-demo')
    store.close()
    store = Adapter(path)
    assert store.report('recorded-demo') == report
    print(json.dumps({'bundles': bundles, 'replayed_report': report}, ensure_ascii=False, indent=2))
    store.close()
