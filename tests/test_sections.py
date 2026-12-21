"""Synthetic safety regressions and opt-in saved-source boundary checks."""
import json
from pathlib import Path

import pytest
from tenseat.research.sections import extract, compare, ITEMS
from tenseat.research.download import cached, sha


def doc(body):
    return ('<html><body>'+body+'</body></html>').encode()


def test_boundaries_entities_and_unbounded_paragraph_count():
    raw = doc('<div>Item 1. Business</div>'+('<p>Unicode 中文 &amp; text</p>'*40)+'<div>Item 1A. Risk Factors</div>')
    r = extract(raw)
    section = r['coverage']['1']
    assert section['status'] == 'PARTIAL'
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
    assert extract(doc('<div>Item 1. Business</div><div>Item 7. MD&amp;A</div>'))['coverage']['1']['status'] == 'UNSUPPORTED_NONADJACENT_BOUNDARY'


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
