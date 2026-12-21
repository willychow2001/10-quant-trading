"""Real IANA DST boundaries and conservative visible-source excerpt regression."""
import hashlib
import json
from pathlib import Path

import pytest
from zoneinfo import ZoneInfo
from tenseat.research.download import time_status
from tenseat.research.visible import extract, parse_visible, MAX_BYTES, MAX_NODES, MAX_DEPTH

TEXT = 'This is a visible original paragraph with enough source text to locate and hash exactly without including any hidden facts.'


@pytest.mark.parametrize('local,utc,status', [
    ('2025-03-09 01:59:59', '2025-03-09T06:59:59Z', 'CROSSCHECKED_ACCEPTANCE'),
    ('2025-03-09 03:00:00', '2025-03-09T07:00:00Z', 'CROSSCHECKED_ACCEPTANCE'),
    ('2025-03-09 02:30:00', '2025-03-09T07:30:00Z', 'TIME_UNVERIFIED'),
    ('2025-11-02 01:30:00', '2025-11-02T05:30:00Z', 'TIME_UNVERIFIED'),
    ('2025-11-02 01:30:00', '2025-11-02T06:30:00Z', 'TIME_UNVERIFIED'),
    ('2025-11-02 00:59:59', '2025-11-02T04:59:59Z', 'CROSSCHECKED_ACCEPTANCE'),
    ('2025-11-02 02:00:00', '2025-11-02T07:00:00Z', 'CROSSCHECKED_ACCEPTANCE'),
])
def test_real_iana_boundaries(local, utc, status):
    assert ZoneInfo('America/New_York').key == 'America/New_York'
    assert time_status(f'<div>Accepted</div><div>{local}</div>'.encode(), utc) == status


@pytest.mark.parametrize('attr', ['hidden', 'style="display:none"', 'style="visibility:hidden"',
    'style="opacity:0"', 'style="color:#ffffff"', 'style="font-size:0pt"',
    'style="position:absolute;left:-999px"', 'style="color:var(--x)"',
    'style="d/**/isplay:none"', 'style="unknown:value"'])
def test_hidden_unknown_css_excludes_descendants(attr):
    raw = f'<html><body><div {attr}><p>{TEXT}</p></div><p>{TEXT}</p></body></html>'.encode()
    result = parse_visible(raw)
    assert len(result) == 1
    assert result[0]['start'] == raw.decode().rindex(TEXT)


def test_ix_hidden_and_exact_unicode_span():
    raw = f'<html><body><ix:hidden><p>{TEXT}</p></ix:hidden><p>原文 {TEXT}</p></body></html>'.encode()
    span, = parse_visible(raw)
    assert span['text'] == '原文 '+TEXT
    assert raw.decode()[span['start']:span['end']] == span['text']
    assert hashlib.sha256(span['text'].encode()).hexdigest() == span['sha256']


@pytest.mark.parametrize('prefix', ['<style>p{display:none}</style>', '<link href="x.css">',
                                      '<div class="x"></div>', '<!DOCTYPE html>', '<!ENTITY x "x">'])
def test_global_unsupported_rejected(prefix):
    with pytest.raises(ValueError):
        parse_visible(f'<html><body>{prefix}<p>{TEXT}</p></body></html>'.encode())


def test_caps_and_deadline():
    with pytest.raises(ValueError, match='Byte limit'):
        parse_visible(b'x'*(MAX_BYTES+1))
    with pytest.raises(ValueError, match='Depth limit'):
        parse_visible(b'<html>'+b'<div>'*(MAX_DEPTH+1))
    with pytest.raises(ValueError, match='Node limit'):
        parse_visible(b'<html>'+b'<br>'*(MAX_NODES+1)+b'</html>')
    with pytest.raises(ValueError, match='deadline'):
        parse_visible(b'<html></html>', timeout=0.000001)
    # Large input reaches the bounded child, with its 256 MiB memory ceiling.
    assert parse_visible(b'<html><body><!--'+b'x'*(MAX_BYTES-50)+b'--></body></html>') == []


def test_output_cap_and_styles():
    raw = ('<html><body>'+f'<p style="color:#000000;font-size:9pt">{TEXT}</p>'*40+'</body></html>').encode()
    assert len(parse_visible(raw)) == 32
