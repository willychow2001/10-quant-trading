"""Offline-only versioned derivation from a frozen collector run.

Configure PYTHONTZPATH explicitly to a trusted offline IANA installation.
Never changes the historical manifest or claims historical PIT reconstruction.
"""
import argparse
import json
from pathlib import Path
import socket
import zoneinfo

from .download import cached, replay, sha, time_status
from .visible import VERSION, parse_visible


def derive(manifest, output):
    manifest, output = Path(manifest), Path(output)
    if output.exists():
        raise ValueError('Derivation output already exists')
    state = json.loads(manifest.read_text(encoding='utf-8'))
    original = replay(manifest)
    inputs = [manifest, manifest.parent/'offline-summary.json', manifest.parent/'verification-zh.md']
    inputs += [p for directory in ('cache', 'raw') for p in (manifest.parent/directory).rglob('*') if p.is_file()]
    inventory = {str(p.relative_to(manifest.parent)): sha(p.read_bytes()) for p in inputs}
    files = []
    for entry in state['files']:
        sources = {}
        for kind in ('source', 'index_source', 'submissions_source'):
            raw, meta = cached(manifest.parent/'cache', entry[kind]['source'], 200*1024**2)
            if meta != entry[kind]:
                raise ValueError('Source mismatch')
            sources[kind] = raw
        rows = json.loads(sources['submissions_source'])['filings']['recent']
        for key in ('form','accessionNumber','reportDate','acceptanceDateTime','primaryDocument'):
            if rows[key][entry['row']] != entry[key]:
                raise ValueError('Submissions row mismatch')
        record = {k: entry[k] for k in ('company','form','reportDate','accessionNumber')}
        record.update(before_time=entry['time_status'], before_parse=entry['parse_status'],
                      time_status=time_status(sources['index_source'], entry['acceptanceDateTime']),
                      accepted_utc=entry['acceptanceDateTime'], sources={k:entry[k] for k in sources},
                      parser=VERSION, evidence=[])
        if entry['form'] == '20-F':
            record['parse_status'] = 'UNSUPPORTED'
        else:
            spans = parse_visible(sources['source'])
            source = sources['source'].decode('utf-8')
            for span in spans:
                assert source[span['start']:span['end']] == span['text']
                span['byte_start'] = len(source[:span['start']].encode())
                span['byte_end'] = len(source[:span['end']].encode())
                assert sha(sources['source'][span['byte_start']:span['byte_end']]) == span['sha256']
            record.update(parse_status='VISIBLE_EXCERPTS' if spans else 'NOT_PASSED', evidence=spans)
        files.append(record)
    tz = []
    for root in zoneinfo.TZPATH:
        p = Path(root)/'America/New_York'
        if p.exists():
            tz.append(dict(path=str(p), sha256=sha(p.read_bytes())))
    result = dict(version='offline-derivation-v1', historical_PIT=False, online_success=False,
                  historical_manifest_sha256=sha(manifest.read_bytes()), historical_replay=original,
                  historical_status=state['status'], timezone_files=tz,
                  input_inventory=inventory, files=files,
                  status='DERIVED_EXCERPTS_ONLY')
    for name, digest in inventory.items():
        assert sha((manifest.parent/name).read_bytes()) == digest
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2, ensure_ascii=False)+'\n', encoding='utf-8')
    return result


def main():
    def blocked(*args, **kwargs):
        raise RuntimeError('Offline derivation: network disabled')
    socket.socket = socket.create_connection = socket.getaddrinfo = blocked
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument('manifest')
    parser.add_argument('output')
    args = parser.parse_args()
    result = derive(args.manifest, args.output)
    for f in result['files']:
        print(f['accessionNumber'], f['time_status'], f['parse_status'], len(f['evidence']))


if __name__ == '__main__':
    main()
