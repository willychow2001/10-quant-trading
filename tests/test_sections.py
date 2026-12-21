"""Synthetic safety regressions and opt-in saved-source boundary checks."""
import json
import html
import re
import shutil
from html.parser import HTMLParser
from pathlib import Path

import pytest
from tenseat.research.sections import extract, compare, derive, ITEMS, FOCUS
from tenseat.research.download import cached, sha


def doc(body):
    return ('<html><body>'+body+'</body></html>').encode()


def test_boundaries_entities_and_unbounded_paragraph_count():
    raw = doc('<div>Item 1. Business</div>'+('<p>Unicode 中文 &amp; text</p>'*40)+'<div>Item 1A. Risk Factors</div>')
    r = extract(raw)
    section = r['coverage']['1']
    assert section['status'] == 'STATIC_TEXT_EXTRACTED'
    assert len(section['paragraphs']) == 40
    assert section['paragraphs'][0]['text'] == 'Unicode 中文 & text'
    for p in section['paragraphs']:
        assert sha(raw[p['byte_start']:p['byte_end']]) == p['sha256']
    assert r['coverage']['1A']['status'] == 'UNSUPPORTED_NO_END_BOUNDARY'


@pytest.mark.parametrize('wrapper', ['<details>{}</details>', '<dialog>{}</dialog>', '<div popover>{}</div>',
 '<script>{}</script>', '<div hidden>{}</div>', '<div style="opacity:0">{}</div>',
 '<details open name="g">{}</details>'])
def test_hidden_headings_do_not_establish_boundary(wrapper):
    r = extract(doc('<div>Item 1. Business</div>'+wrapper.format('<div>Item 1A. Risk Factors</div>')))
    assert r['coverage']['1']['status'] == 'UNSUPPORTED_NO_END_BOUNDARY'


def test_toc_duplicate_and_nonadjacent():
    r = extract(doc('<table><tr><td><div>Item 1. Business</div></td></tr></table>'
                    '<div>Item 1. Business</div><p>real</p><div>Item 1A. Risk Factors</div>'))
    assert len(r['coverage']['1']['candidates']) == 1
    r = extract(doc('<div>Item 1. Business</div>'*2+'<div>Item 1A. Risk Factors</div>'))
    assert r['coverage']['1']['status'] == 'UNSUPPORTED_DUPLICATE_HEADING'
    assert extract(doc('<div>Item 1. Business</div><div>Item 8. Financial Statements and Supplementary Data</div>'))['coverage']['1']['status'] == 'UNSUPPORTED_NONADJACENT_BOUNDARY'


def test_css_and_malformed_fail_closed():
    for body in ['<style>p{color:white}</style>', '<p class="x">bad</p>', '<p><div></p>']:
        with pytest.raises(ValueError):
            extract(doc(body))


def test_diff_references_and_caps():
    a = [dict(text='old',byte_start=10,byte_end=13,sha256='a')]
    b = [dict(text='new',byte_start=20,byte_end=23,sha256='b')]
    d = compare(a,b)
    assert d['changes'] == [dict(kind='modified',old=a,new=b)]
    assert compare(a,b,cap=0)['status'] == 'PARTIAL'
    assert compare([a[0]]*2001,[b[0]]*2001)['status'] == 'PARTIAL'


def test_saved_four_sources_boundaries():
    manifest = Path('.sec-local/run-20261221T083215346603.json')
    if not manifest.exists():
        pytest.skip('Saved private sources unavailable; synthetic suite remains portable')
    state = json.loads(manifest.read_text())
    for entry in state['files'][:4]:
        raw,_ = cached(manifest.parent/'cache',entry['source']['source'],200*1024**2)
        r = extract(raw)
        assert len(r['coverage']) == len(ITEMS)
        for item in ['1','1A','7','7A','8']:
            section = r['coverage'][item]
            assert section['status'] == 'PARTIAL'
            assert len(section['candidates']) == 1
            for span in [section['heading'],section['next_heading'],section['raw_range'],*section['paragraphs']]:
                assert sha(raw[span['byte_start']:span['byte_end']]) == span['sha256']
            assert section['raw_range']['byte_end'] == section['next_heading']['byte_start']


@pytest.mark.parametrize('plain,markup', [
 ('USD 1,000; risks; A&amp;B', 'USD 1<span>,000</span>; risk<em>s</em>; A&amp;B'),
 ('before after.', '<span>before </span><strong>after</strong>.'),
 ('A&#8217;s (10%).', 'A<span>&#8217;</span>s (<b>10</b>%).'),
 ('nested words', 'nest<span><em>ed</em> wo</span>rds'),
 ('see note 2.', 'see <a href="#note">note</a> 2.'),
])
def test_markup_only_changes_produce_no_diff(plain, markup):
    def section(text):
        return extract(doc('<div>Item 1. Business</div><p>'+text+'</p><div>Item 1A. Risk Factors</div>'))['coverage']['1']['paragraphs']
    a,b = section(plain),section(markup)
    assert [x['text'] for x in a] == [x['text'] for x in b]
    assert compare(a,b)['changes'] == []


def test_nested_blocks_cells_and_hidden_inline():
    raw = doc('<div>Item 1. Business</div><div>first<span>word</span><p>second <em>word</em></p>third</div>'
              '<p>net<span hidden>SECRET</span>loss</p><p>one<span style="display:block">two</span>three</p>'
              '<table><tr><td>USD <span>1</span>,000</td><td>risks</td></tr></table>'
              '<div>Item 1A. Risk Factors</div>')
    section = extract(raw)['coverage']['1']
    assert [x['text'] for x in section['paragraphs']] == ['firstword','second word','third','netloss','one','two','three','USD 1,000 risks']
    assert section['text_coverage']['excluded_chars'] == 6
    assert section['text_coverage']['excluded_by_reason'] == {'hidden_or_native_state':6}


@pytest.mark.parametrize('body', [
 '<nav><a>Item 1. Business</a><br><a>Item 1A. Risk Factors</a></nav>',
 '<div><a href="#one">Item 1. Business</a></div><div><a href="#risk">Item 1A. Risk Factors</a></div>',
 '<div>Item 1. Business</div><div>Item 1A. Risk Factors</div>',
 '<div>Item 1. Business</div><div>12</div><div>Item 1A. Risk Factors</div>',
 '<p>Item 1. Business is described below.</p><p>Item 1A. Risk Factors are described below.</p>',
 '<p>Item 1. Business</p><p>Referenced text.</p><p>Item 1A. Risk Factors</p>',
 '<div>Item 1. Business 12</div><div>Item 1A. Risk Factors 13</div>',
])
def test_non_table_toc_and_references_cannot_supply_sections(body):
    assert 'paragraphs' not in extract(doc(body))['coverage']['1']


def test_recovered_real_prose_and_independent_text_accounting():
    manifest = Path('.sec-local/run-20261221T083215346603.json')
    if not manifest.exists():
        pytest.skip('Private saved sources unavailable')
    state = json.loads(manifest.read_text())
    class TextCounter(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.chars = 0
        def handle_data(self, data):
            self.chars += len(data)
    for n,e in enumerate(state['files'][:4]):
        raw,_ = cached(manifest.parent/'cache',e['source']['source'],200*1024**2)
        r = extract(raw)
        for item in FOCUS:
            sec = r['coverage'][item]
            rr = sec['raw_range']
            counter = TextCounter()
            counter.feed(raw[rr['byte_start']:rr['byte_end']].decode())
            assert counter.chars == sec['text_coverage']['source_chars']
            # Every excluded non-whitespace token in all twenty focus sections is
            # only page furniture, never prose, table labels or audit language.
            for span in sec['omissions']:
                text = html.unescape(raw[span['byte_start']:span['byte_end']].decode())
                assert not text.strip() or re.fullmatch(r'(?:Apple Inc\. \| 202[56] Form 10-K \| )?\s*\d+',text)
                assert sha(raw[span['byte_start']:span['byte_end']]) == span['sha256']
        probes = [(421220,'1','AI compute environments'),(814123,'1A','The current administration')] if n == 2 else [(1481338,'8',"s assessment of which tax positions")] if n == 0 else []
        for pos,item,phrase in probes:
            matches = [p for p in r['coverage'][item]['paragraphs'] if p['byte_start'] <= pos < p['byte_end']]
            assert len(matches) == 1 and phrase in matches[0]['text']


def test_real_inventory_tamper_and_cutoff_rejected(tmp_path):
    manifest = Path('.sec-local/run-20261221T083215346603.json')
    if not manifest.exists():
        pytest.skip('Private saved sources unavailable')
    inventory = json.loads(Path('testing/sections-v1/summary.json').read_text(encoding='utf-8'))['input_inventory']
    assert len(inventory) == 33
    for name,digest in inventory.items():
        assert sha((manifest.parent/name).read_bytes()) == digest
        dest = tmp_path/name
        dest.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(manifest.parent/name,dest)
    state = json.loads((tmp_path/manifest.name).read_text())
    key = sha(state['files'][0]['source']['source'].encode())
    target = tmp_path/'cache'/(key+'.raw')
    original = target.read_bytes()
    target.write_bytes(original+b'x')
    with pytest.raises(ValueError,match='hash mismatch'):
        derive(tmp_path/manifest.name,tmp_path/'tampered.json')
    target.write_bytes(original)
    state['cutoff'] = '2000-01-01T00:00:00Z'
    (tmp_path/manifest.name).write_text(json.dumps(state))
    with pytest.raises(ValueError,match='Acceptance after cutoff'):
        derive(tmp_path/manifest.name,tmp_path/'future.json')


def test_chinese_report_has_reviewable_traditional_chinese():
    report = Path('docs/10k-sections-v2-zh.md').read_text(encoding='utf-8')
    for phrase in ['正文遺漏','兩期文字比較','逐筆比對','獨立覆核','未知樣式仍排除','審計程序文字已確認']:
        assert phrase in report
    assert '\ufffd' not in report and '??' not in report
    historical = Path('docs/10k-sections-v1-zh.md').read_text(encoding='utf-8')
    assert '第一版提交' in historical and '不能視為已驗收' in historical
