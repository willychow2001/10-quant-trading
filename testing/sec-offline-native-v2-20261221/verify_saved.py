"""Run from repository root using existing offline IANA data; no installs."""
import json
from pathlib import Path
import socket

def blocked(*args, **kwargs):
    raise RuntimeError('Offline saved-file verification')
socket.socket.connect = socket.socket.connect_ex = socket.socket.sendto = blocked
socket.create_connection = socket.getaddrinfo = blocked

from tenseat.research.derive import derive
from tenseat.research.download import sha

root = Path('.sec-local')
old = json.loads(Path('testing/sec-offline-derivation-v1-20261221/derivation-v1.json').read_text(encoding='utf-8'))
for name, digest in old['input_inventory'].items():
    assert sha((root/name).read_bytes()) == digest
output = root/'derivations/offline-v2-native.json'
result = derive(root/'run-20261221T083215346603.json', output)
total = 0
for entry in result['files']:
    body = (root/'cache'/(sha(entry['sources']['source']['source'].encode())+'.raw')).read_bytes()
    source = body.decode('utf-8')
    for span in entry['evidence']:
        assert source[span['start']:span['end']] == span['text']
        assert body[span['byte_start']:span['byte_end']] == span['text'].encode()
        assert sha(body[span['byte_start']:span['byte_end']]) == span['sha256']
        total += 1
    print(entry['accessionNumber'], entry['time_status'], entry['parse_status'], len(entry['evidence']))
    entry['full_derivation_evidence_count'] = len(entry['evidence'])
    entry['evidence'] = [max(entry['evidence'], key=lambda s:len(s['text']))] if entry['evidence'] else []
for name, digest in old['input_inventory'].items():
    assert sha((root/name).read_bytes()) == digest
assert total == 128
result['full_local_derivation_sha256'] = sha(output.read_bytes())
Path(__file__).with_name('derivation-v2.json').write_text(json.dumps(result, indent=2, ensure_ascii=False)+'\n', encoding='utf-8')
print('Verified 128 exact character/byte/hash spans and 33 unchanged original input hashes')
