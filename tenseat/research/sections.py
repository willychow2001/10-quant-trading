"""Offline static 10-K text sections. No financial or XBRL interpretation."""
import argparse
import difflib
import html
import json
import re
import socket
import zoneinfo
from pathlib import Path

from .visible import Visible, MAX_BYTES
from .download import cached, sha, replay, instant, time_status

VERSION = '10k-static-v1'
NORMALIZATION = 'html-entities-whitespace-v1'
ITEMS = '1 1A 1B 1C 2 3 4 5 6 7 7A 8 9 9A 9B 9C 10 11 12 13 14 15 16'.split()
FOCUS = ['1', '1A', '7', '7A', '8']
LIMITATIONS = ['Conservative CSS exclusions; omitted subtrees are not recovered.',
 'Tables are flattened text only; no cell relationships, XBRL numbers or accounting comparability.',
 'Cross references are not resolved; page headers may remain; block boundaries are HTML blocks, not semantic paragraphs.',
 'Text changes are not financial conclusions or investment advice. Historical PIT is not established.']


class Blocks(Visible):
    def __init__(self, source):
        super().__init__(source)
        self.blocks, self.parts, self.omitted = [], [], 0

    def flush(self):
        if self.parts:
            text = ' '.join(html.unescape(x[2]) for x in self.parts)
            text = ' '.join(text.split())
            if text:
                self.blocks.append(dict(start=self.parts[0][0], end=self.parts[-1][1], text=text,
                                        table=any(t == 'table' for t, _ in self.stack)))
            self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in {'div','p','tr','h1','h2','h3','br'}:
            self.flush()
        # Audited hanging indentation is safe only with equal positive padding.
        adjusted = []
        for key,value in attrs:
            if key == 'style' and value:
                value = re.sub(r'(?i)(^|;)-sec-extract:summary(?=;|$)', r'\1-sec-extract:exhibit', value)
                indent = re.search(r'(?:^|;)text-indent:-([0-9]+(?:\.[0-9]+)?)pt(?:;|$)',value)
                if indent and re.search(r'(?:^|;)padding-left:'+re.escape(indent[1])+r'pt(?:;|$)',value):
                    value = re.sub(r'text-indent:-'+re.escape(indent[1])+r'pt', 'text-indent:0',value)
            adjusted.append((key,value))
        super().handle_starttag(tag, adjusted)
        if self.stack and self.stack[-1][1]:
            self.omitted += 1

    def handle_endtag(self, tag):
        if tag in {'div','p','tr','h1','h2','h3'}:
            self.flush()
        super().handle_endtag(tag)

    def handle_data(self, data):
        self.tick()
        if not self.stack or self.stack[-1][1]:
            return
        line, col = self.getpos()
        start = self.lines[line-1]+col
        if self.source[start:start+len(data)] != data:
            raise ValueError('UNSUPPORTED: noncanonical text/entity span')
        self.parts.append((start,start+len(data),data))

    def handle_entityref(self, name):
        self.handle_data('&'+name+';')

    def handle_charref(self, name):
        self.handle_data('&#'+name+';')


def extract(raw):
    if len(raw) > MAX_BYTES:
        raise ValueError('PARTIAL: byte cap')
    source = raw.decode('utf-8', errors='strict')
    check = re.sub(r'^<\?xml[^?]*\?>', '', source)
    if re.search(r'<!\s*(DOCTYPE|ENTITY)|<\?', check, re.I):
        raise ValueError('UNSUPPORTED: declarations')
    p = Blocks(source)
    p.feed(source)
    p.close()
    p.flush()
    if p.stack or not re.search(r'</html\s*>\s*$', source, re.I):
        raise ValueError('UNSUPPORTED: incomplete HTML')
    # Byte map is linear, avoiding repeated prefix encoding of large filings.
    offsets, total = [0], 0
    for char in source:
        total += len(char.encode())
        offsets.append(total)
    def ref(a,b):
        a,b = offsets[a],offsets[b]
        return dict(byte_start=a,byte_end=b,sha256=sha(raw[a:b]))
    heads = []
    for i,b in enumerate(p.blocks):
        m = re.match(r'^Item\s+(\d{1,2}[ABC]?)\s*[.\u2014\-:]\s*(\S.*)$', b['text'], re.I)
        if m and len(b['text']) < 220 and not b['table'] and m[1].upper() in ITEMS:
            heads.append(dict(item=m[1].upper(), block=i, text=b['text'], **ref(b['start'],b['end'])))
    coverage = {}
    for item in ITEMS:
        candidates = [h for h in heads if h['item'] == item]
        row = dict(status='MISSING', candidates=candidates)
        if len(candidates) > 1:
            row['status'] = 'UNSUPPORTED_DUPLICATE_HEADING'
        elif candidates:
            h = candidates[0]
            following = [x for x in heads if x['block'] > h['block']]
            if not following:
                row['status'] = 'UNSUPPORTED_NO_END_BOUNDARY'
            else:
                end = following[0]
                if sum(x['item'] == end['item'] for x in heads) != 1 or ITEMS.index(end['item']) != ITEMS.index(item)+1:
                    row['status'] = 'UNSUPPORTED_NONADJACENT_BOUNDARY'
                else:
                    a,b = p.blocks[h['block']]['start'],p.blocks[end['block']]['start']
                    paragraphs = [dict(text=x['text'], **ref(x['start'],x['end']))
                                  for x in p.blocks[h['block']+1:end['block']]]
                    row.update(status='PARTIAL', heading=h, next_heading=end,
                               raw_range=ref(a,b), paragraphs=paragraphs,
                               reason='Static text only; exclusions and table semantics prevent completeness claim')
        coverage[item] = row
    return dict(status='PARTIAL', source_sha256=sha(raw), bytes=len(raw),
                normalization=NORMALIZATION, omitted_nodes=p.omitted, coverage=coverage,
                limitations=LIMITATIONS)


def compare(old, new, cap=20000):
    changes = []
    if len(old)*len(new) > 4_000_000:
        return dict(status='PARTIAL', reason='diff work cap', changes=[])
    matcher = difflib.SequenceMatcher(a=[p['text'] for p in old], b=[p['text'] for p in new], autojunk=False)
    for tag,a,b,c,d in matcher.get_opcodes():
        if tag == 'equal':
            continue
        if len(changes) >= cap:
            return dict(status='PARTIAL', reason='change output cap', changes=changes)
        changes.append(dict(kind={'replace':'modified','delete':'deleted','insert':'added'}[tag],
                            old=old[a:b], new=new[c:d]))
    return dict(status='TEXT_DIFF_COMPLETE', changes=changes)


def derive(manifest, output):
    manifest, output = Path(manifest), Path(output)
    if output.exists():
        raise ValueError('Output already exists')
    state = json.loads(manifest.read_text(encoding='utf-8'))
    replay(manifest)
    inputs = [manifest, manifest.parent/'offline-summary.json', manifest.parent/'verification-zh.md']
    inputs += [p for directory in ('cache','raw') for p in (manifest.parent/directory).rglob('*') if p.is_file()]
    inventory = {str(p.relative_to(manifest.parent)):sha(p.read_bytes()) for p in inputs}
    files = []
    for e in state['files']:
        if e['company'] not in {'Apple','Bloom Energy'} or e['form'] != '10-K':
            continue
        raw, meta = cached(manifest.parent/'cache',e['source']['source'],200*1024**2)
        if meta != e['source']:
            raise ValueError('Source mismatch')
        index,_ = cached(manifest.parent/'cache',e['index_source']['source'],200*1024**2)
        f = {k:e[k] for k in ('company','reportDate','form','accessionNumber','acceptanceDateTime','source')}
        f['cik'] = re.search(r'/data/(\d+)/', e['source']['source'])[1]
        f['time_status'] = time_status(index,e['acceptanceDateTime'])
        try:
            f.update(extract(raw))
        except ValueError as exc:
            f.update(status='PARTIAL', error=str(exc), coverage={i:dict(status='UNSUPPORTED') for i in ITEMS})
        files.append(f)
    diffs = []
    for company in ('Apple','Bloom Energy'):
        pair = sorted([f for f in files if f['company']==company], key=lambda f:f['reportDate'])
        if len(pair)!=2:
            raise ValueError('Requires two periods')
        a,b = pair
        days = (instant(b['reportDate']+'T00:00:00Z')-instant(a['reportDate']+'T00:00:00Z')).days
        if a['cik'] != b['cik'] or not 300 <= days <= 430 or not instant(a['acceptanceDateTime']) < instant(b['acceptanceDateTime']) <= instant(state['cutoff']):
            raise ValueError('Invalid pair ordering/identity/cutoff')
        for item in FOCUS:
            x,y = a['coverage'][item],b['coverage'][item]
            diff = compare(x['paragraphs'],y['paragraphs']) if 'paragraphs' in x and 'paragraphs' in y else dict(status='BLOCKED',changes=[])
            diffs.append(dict(company=company,item=item,old_accession=a['accessionNumber'],new_accession=b['accessionNumber'],**diff))
    timezone_files = {str(Path(root)/'America/New_York'): sha((Path(root)/'America/New_York').read_bytes())
                      for root in zoneinfo.TZPATH if (Path(root)/'America/New_York').is_file()}
    result = dict(timezone_files=timezone_files, version=VERSION,status='PARTIAL',historical_status=state['status'],historical_PIT=False,
                  cutoff=state['cutoff'],input_inventory=inventory,files=files,diffs=diffs,limitations=LIMITATIONS)
    for name,digest in inventory.items():
        if sha((manifest.parent/name).read_bytes()) != digest:
            raise ValueError('Input changed')
    encoded = json.dumps(result,ensure_ascii=False,indent=2)
    if len(encoded.encode()) > 32_000_000:
        raise ValueError('PARTIAL: output cap; no output published')
    output.parent.mkdir(parents=True,exist_ok=True)
    with output.open('x',encoding='utf-8') as handle:
        handle.write(encoded)
    return result


def main():
    def blocked(*args,**kwargs):
        raise RuntimeError('Network disabled')
    socket.socket = socket.create_connection = socket.getaddrinfo = blocked
    from .limits import memory_limit
    memory_limit(512)
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument('manifest')
    parser.add_argument('output')
    args = parser.parse_args()
    result = derive(args.manifest,args.output)
    print(result['status'],len(result['files']),len(result['diffs']))


if __name__ == '__main__':
    main()
