"""Bounded visible source excerpts; deliberately makes no Item/section claim.

This is separate from bounded-html-v2 so frozen section-parser replay is stable.
Only unstyled text or an audited inline CSS subset can supply evidence. Layout
containers using positioning, clipping or unknown CSS are excluded
with their descendants. Stylesheets and external styles are rejected globally.
"""
import hashlib
import json
import re
import socket
import subprocess
import sys
from html.parser import HTMLParser

VERSION = 'visible-excerpts-v2'
MAX_BYTES = 4_000_000
MAX_NODES = 150_000
MAX_DEPTH = 128
VOID = {'area','base','br','col','embed','hr','img','input','link','meta','param','source','track','wbr'}


def safe_style(style):
    """Unknown or potentially concealing declarations exclude the subtree."""
    allowed = {
        'color': r'#000000',
        'background-color': r'#ffffff',
        'font-family': r"[a-zA-Z ,'\"-]+",
        'font-size': r'(?:[6-9]|[1-9][0-9]+)(?:\.[0-9]+)?pt',
        'font-weight': r'(?:[1-9]00|normal|bold)',
        'font-style': r'(?:normal|italic)',
        'text-decoration': r'(?:none|underline)',
        'line-height': r'[1-9][0-9]+%',
        'text-align': r'(?:left|right|center|justify)',
        '-sec-ix-hidden': r'[A-Za-z0-9_-]+',
        '-sec-extract': r'exhibit',
    }
    for prop in ('margin-top','margin-bottom','padding','padding-left','padding-right',
                 'text-indent','height','min-height','width'):
        allowed[prop] = r'(?:0|[0-9]+(?:\.[0-9]+)?(?:pt|px|%))'
    allowed.update({'border-collapse': r'collapse', 'vertical-align': r'(?:top|middle|bottom|baseline)',
                    'page-break-after': r'always', 'display': r'(?:block|inline|inline-block)'})
    for prop in ('border-top','border-bottom','border-left','border-right'):
        allowed[prop] = r'[0-9]+(?:\.[0-9]+)?pt solid #000000'
    for declaration in style.split(';'):
        if not declaration.strip():
            continue
        key, sep, value = declaration.partition(':')
        if not sep or not re.fullmatch(allowed.get(key.strip().lower(), r'(?!)'), value.strip(), re.I):
            return False
    return True


class Visible(HTMLParser):
    def __init__(self, source):
        super().__init__(convert_charrefs=False)
        self.source, self.stack, self.spans = source, [], []
        self.lines = [0] + [m.end() for m in re.finditer('\n', source)]
        self.count = 0

    def tick(self):
        self.count += 1
        if self.count > MAX_NODES:
            raise ValueError('Node limit')

    def handle_starttag(self, tag, attrs):
        self.tick()
        if len(attrs) != len(dict(attrs)):
            raise ValueError('Duplicate attributes')
        a = dict(attrs)
        if tag in {'style', 'link'} or 'class' in a:
            raise ValueError('Unsupported stylesheet/class')
        # Initial native HTML state, before any scripts/user interaction. Closed
        # details is deliberately excluded wholesale, including its otherwise
        # visible first summary: this parser does not emulate summary selection.
        # Named details groups can close another open member during tree build;
        # exclude all named groups rather than guessing which member wins.
        native_hidden = ('popover' in a or
                         (tag == 'dialog' and 'open' not in a) or
                         (tag == 'details' and ('open' not in a or 'name' in a)) or
                         tag == 'summary')
        excluded = (any(x[1] for x in self.stack) or tag in {'head','script','template','noscript','ix:hidden','ix:header',
                                                                         'svg','math','canvas','object','iframe','textarea','select'}
                    or native_hidden or 'hidden' in a or any(k in a for k in ('bgcolor','color','text'))
                    or not safe_style(a.get('style') or ''))
        if tag not in VOID:
            self.stack.append((tag, excluded))
        if len(self.stack) > MAX_DEPTH:
            raise ValueError('Depth limit')

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag in VOID:
            return
        if not self.stack or self.stack[-1][0] != tag:
            raise ValueError('Unbalanced HTML')
        self.stack.pop()

    def handle_data(self, data):
        self.tick()
        if not self.stack or self.stack[-1][1] or not any(t in {'p', 'div'} for t, _ in self.stack):
            return
        if len(data.strip()) < 80 or len(self.spans) >= 32:
            return
        line, col = self.getpos()
        start = self.lines[line-1] + col
        end = start + len(data)
        assert self.source[start:end] == data
        self.spans.append(dict(start=start, end=end, text=data,
                               sha256=hashlib.sha256(data.encode()).hexdigest()))


def extract(raw):
    if len(raw) > MAX_BYTES:
        raise ValueError('Byte limit')
    source = raw.decode('utf-8', errors='strict')
    source_check = re.sub(r'''^<\?xml version=(?:"1\.0"|'1\.0') encoding=(?:"UTF-8"|'ASCII')\?>''', '', source)
    if re.search(r'<!\s*(DOCTYPE|ENTITY)|<\?', source_check, re.I):
        raise ValueError('DTD/entities/processing instructions unsupported')
    parser = Visible(source)
    parser.feed(source)
    parser.close()
    if parser.stack or not re.search(r'</html\s*>\s*$', source, re.I):
        raise ValueError('Incomplete HTML')
    return parser.spans


def parse_visible(raw, timeout=5):
    if len(raw) > MAX_BYTES:
        raise ValueError('Byte limit')
    try:
        result = subprocess.run([sys.executable, '-m', 'tenseat.research.visible'], input=raw,
                                capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise ValueError('Parser deadline') from exc
    if result.returncode:
        raise ValueError(result.stderr.decode(errors='replace')[:500])
    return json.loads(result.stdout)


if __name__ == '__main__':
    def blocked(*args, **kwargs):
        raise RuntimeError('Network disabled')
    socket.socket = socket.create_connection = socket.getaddrinfo = blocked
    from .limits import memory_limit
    memory_limit()
    try:
        print(json.dumps(extract(sys.stdin.buffer.read(MAX_BYTES+1))))
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
