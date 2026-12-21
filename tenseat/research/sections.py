"""Offline static 10-K text sections. No financial or XBRL interpretation."""
import argparse
import difflib
import html
import json
import re
import socket
import zoneinfo
from pathlib import Path

from .visible import Visible, MAX_BYTES, VOID, safe_style
from .download import cached, sha, replay, instant, time_status

VERSION = '10k-static-v2'
NORMALIZATION = 'adjacent-inline-block-whitespace-v2'
ITEMS = '1 1A 1B 1C 2 3 4 5 6 7 7A 8 9 9A 9B 9C 10 11 12 13 14 15 16'.split()
FOCUS = ['1', '1A', '7', '7A', '8']
TITLES = {
 '1': r'business', '1A': r'risk factors', '1B': r'unresolved staff comments',
 '1C': r'cybersecurity', '2': r'properties', '3': r'legal proceedings',
 '4': r'mine safety disclosures',
 '5': r"market for registrant's common equity, related stockholders? matters and issuer purchases of equity securities",
 '6': r'\[reserved\]',
 '7': r"management's discussion and analysis of financial condition and results of(?: operations)?",
 '7A': r'quantitative and qualitative disclosures about market risk',
 '8': r'financial statements and supplementary data',
 '9': r'changes in and disagreements with accountants on accounting and financial disclosure',
 '9A': r'controls and procedures', '9B': r'other information',
 '9C': r'disclosure regarding foreign jurisdictions that prevent inspections',
 '10': r'directors, executive officers and corporate governance',
 '11': r'executive compensation',
 '12': r'security ownership of certain beneficial owners and management and related stockholder matters',
 '13': r'certain relationships and related transactions, and director independence',
 '14': r'principal accountant fees and services',
 '15': r'exhibits? and financial statement schedules', '16': r'form 10-k summary',
}
LIMITATIONS = ['Conservative CSS exclusions; omitted subtrees are not recovered.',
 'Tables are flattened text only; no cell relationships, XBRL numbers or accounting comparability.',
 'Cross references are not resolved; page headers may remain; block boundaries are HTML blocks, not semantic paragraphs.',
 'Text changes are not financial conclusions or investment advice. Historical PIT is not established.']


class Blocks(Visible):
    def __init__(self, source):
        super().__init__(source)
        self.blocks, self.parts, self.omitted = [], [], 0
        self.context, self.events = [], []

    def flush(self):
        if self.parts:
            text = ''.join(html.unescape(x[2]) for x in self.parts)
            text = ' '.join(text.split())
            if text:
                self.blocks.append(dict(start=self.parts[0][0], end=self.parts[-1][1], text=text,
                                        table=any(t == 'table' for t, _ in self.stack),
                                        heading_container=next((t for t,_ in reversed(self.stack) if t in {'div','p','li','h1','h2','h3'}),None) in {'div','h1','h2','h3'},
                                        boundary_forbidden=any(x[3] for x in self.parts)))
            self.parts = []

    def handle_starttag(self, tag, attrs):
        in_table = any(t == 'table' for t,_ in self.stack)
        block_layout = bool(re.search(r'(?:^|;)\s*display\s*:\s*block\s*(?:;|$)',dict(attrs).get('style') or '',re.I))
        if (tag in {'div','p','tr','td','th','li','ul','ol','h1','h2','h3','br'} or block_layout) and (not in_table or tag == 'tr'):
            self.flush()
        elif in_table and tag in {'div','p','td','th','br'} and self.parts:
            end = self.parts[-1][1]
            self.parts.append((end,end,' ',False))
        # Extend only audited, non-concealing inline layout declarations.
        adjusted = []
        for key,value in attrs:
            if key == 'style' and value:
                value = re.sub(r'(?i)(^|;)-sec-extract:summary(?=;|$)', r'\1-sec-extract:exhibit', value)
                indent = re.search(r'(?:^|;)text-indent:-([0-9]+(?:\.[0-9]+)?)pt(?:;|$)',value)
                padding = re.search(r'(?:^|;)padding-left:([0-9]+(?:\.[0-9]+)?)pt(?:;|$)',value)
                left_padding = float(padding[1]) if padding else 0
                shorthand = re.search(r'(?:^|;)padding:([^;]+)',value)
                if not padding and shorthand:
                    units = shorthand[1].split()
                    left = units[3] if len(units)==4 else units[1] if len(units)>1 else units[0]
                    if re.fullmatch(r'[0-9]+(?:\.[0-9]+)?pt',left):
                        left_padding = float(left[:-2])
                if indent and left_padding >= float(indent[1]):
                    value = re.sub(r'text-indent:-'+re.escape(indent[1])+r'pt', 'text-indent:0',value)
                # Small, explicitly bounded baseline shifts on inline spans.
                top = re.search(r'(?:^|;)top:(-?[0-9]+(?:\.[0-9]+)?)pt(?:;|$)',value)
                if tag == 'span' and top and abs(float(top[1])) <= 4 and 'position:relative' in value and not re.search(r'(?:^|;)(?:left|right|bottom):',value):
                    value = re.sub(r'(?:^|;)(?:position:relative|top:-?[0-9.]+pt)(?=;|$)','',value)
                    value = re.sub(r'font-size:([4-5](?:\.[0-9]+)?)pt', 'font-size:6pt',value)
                audited = {
                    'padding': r'(?:0|[0-9]+(?:\.[0-9]+)?(?:pt|px))(?:\s+(?:0|[0-9]+(?:\.[0-9]+)?(?:pt|px))){0,3}',
                    'background-color': r'#(?:ffffff|efefef|cceeff|cff0fc)',
                    'color': r'#(?:000000|0000ff|3051f2)',
                    'vertical-align': r'text-bottom',
                    'display': r'inline-table',
                }
                for side in ('top','bottom','left','right'):
                    audited['border-'+side] = r'[0-9]+(?:\.[0-9]+)?pt (?:solid|double) #(?:000|000000)'
                kept = []
                for declaration in value.split(';'):
                    prop,sep,val = declaration.strip().partition(':')
                    if sep and re.fullmatch(audited.get(prop.lower(),r'(?!)'),val.strip(),re.I):
                        continue
                    kept.append(declaration)
                value = ';'.join(kept)
            adjusted.append((key,value))
        a = dict(adjusted)
        parent_reason = next((x['reason'] for x in self.context if x['reason']), None)
        reason = parent_reason
        if not reason:
            if tag in {'head','script','template','noscript','ix:hidden','ix:header','svg','math','canvas','object','iframe','textarea','select'}:
                reason = 'excluded_element:'+tag
            elif 'hidden' in a or 'popover' in a or tag == 'summary' or (tag == 'dialog' and 'open' not in a) or (tag == 'details' and ('open' not in a or 'name' in a)):
                reason = 'hidden_or_native_state'
            elif not safe_style(a.get('style') or ''):
                reason = 'unsupported_style:'+str(dict(attrs).get('style',''))
            elif any(k in a for k in ('bgcolor','color','text')):
                reason = 'legacy_color_attribute'
        super().handle_starttag(tag, adjusted)
        if tag not in VOID:
            self.context.append(dict(reason=reason, boundary_forbidden=tag in {'nav','a','header','footer'}, block_layout=block_layout))
        if self.stack and self.stack[-1][1]:
            self.omitted += 1

    def handle_endtag(self, tag):
        in_table = any(t == 'table' for t,_ in self.stack)
        if (tag in {'div','p','tr','td','th','li','ul','ol','h1','h2','h3','nav','header','footer'} or (self.context and self.context[-1]['block_layout'])) and (not in_table or tag == 'tr'):
            self.flush()
        elif in_table and tag in {'div','p','td','th'} and self.parts:
            end = self.parts[-1][1]
            self.parts.append((end,end,' ',False))
        super().handle_endtag(tag)
        if tag not in VOID:
            self.context.pop()

    def handle_data(self, data):
        self.tick()
        line, col = self.getpos()
        start = self.lines[line-1]+col
        if self.source[start:start+len(data)] != data:
            raise ValueError('UNSUPPORTED: noncanonical text/entity span')
        reason = self.context[-1]['reason'] if self.context else 'outside_document'
        self.events.append(dict(start=start,end=start+len(data),chars=len(html.unescape(data)),reason=reason))
        if not self.stack or self.stack[-1][1]:
            return
        self.parts.append((start,start+len(data),data,any(x['boundary_forbidden'] for x in self.context)))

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
        if m and len(b['text']) < 220 and b['heading_container'] and not b['table'] and not b['boundary_forbidden'] and m[1].upper() in ITEMS:
            # Reject prose references and titles with trailing narrative/page numbers.
            title = m[2].replace('\u2019', "'").lower()
            if not re.fullmatch(TITLES[m[1].upper()],title):
                continue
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
                    paragraphs = [dict(text=x['text'], kind='table_row' if x['table'] else 'prose_block', **ref(x['start'],x['end']))
                                  for x in p.blocks[h['block']+1:end['block']]]
                    events = [e for e in p.events if a <= e['start'] < b]
                    included = sum(e['chars'] for e in events if not e['reason'])
                    excluded = sum(e['chars'] for e in events if e['reason'])
                    omissions = [dict(reason=e['reason'],chars=e['chars'],**ref(e['start'],e['end'])) for e in events if e['reason'] and e['chars']]
                    reasons = {}
                    for e in omissions:
                        reasons[e['reason']] = reasons.get(e['reason'],0)+e['chars']
                    if not paragraphs or not any(any(c.isalpha() for c in x['text']) for x in paragraphs):
                        row['status'] = 'UNSUPPORTED_EMPTY_OR_TOC'
                        coverage[item] = row
                        continue
                    row.update(status='PARTIAL' if excluded else 'STATIC_TEXT_EXTRACTED', heading=h, next_heading=end,
                               text_coverage=dict(included_chars=included,excluded_chars=excluded,source_chars=included+excluded,
                                                  excluded_by_reason=reasons,
                                                  table_blocks=sum(x['kind']=='table_row' for x in paragraphs)), omissions=omissions,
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
