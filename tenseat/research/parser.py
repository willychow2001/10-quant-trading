"""Bounded HTML text extraction, executed in a disposable networkless process.

Offsets refer to UTF-8 decoded source characters, never byte offsets. Inline
XBRL is retained as HTML; facts/context interpretation is deliberately absent.
"""
import json
import re
import socket
import subprocess
import sys
from html.parser import HTMLParser

PARSER_VERSION = "bounded-html-v2"
MAX_BYTES = 2_000_000
MAX_NODES = 50_000
MAX_DEPTH = 128
ITEM = re.compile(r"^\s*Item\s+(\d{1,2}[A-C]?)\s*[.:\-]?\s*", re.I)
PART = re.compile(r"^\s*PART\s+(IV|III|II|I)\b", re.I)


class Extractor(HTMLParser):
    def __init__(self, source):
        super().__init__(convert_charrefs=True)
        self.source = source
        self.lines = [0]
        self.lines += [m.end() for m in re.finditer("\n", source)]
        self.stack = []
        self.tag_starts = []
        self.nodes = []
        self.count = 0

    def handle_starttag(self, tag, attrs):
        self.count += 1
        if self.count > MAX_NODES:
            raise ValueError("Node limit")
        attrs = dict(attrs)
        if "hidden" in attrs or re.search(r"display\s*:\s*none|visibility\s*:\s*hidden", attrs.get("style") or "", re.I):
            raise ValueError("PARTIAL_PARSE: hidden CSS content unsupported")
        if tag not in {"br", "hr", "img", "meta", "link", "input", "wbr", "source"}:
            self.stack.append(tag)
            line, col = self.getpos()
            self.tag_starts.append(self.lines[line - 1] + col)
        if len(self.stack) > MAX_DEPTH:
            raise ValueError("Depth limit")

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag in self.stack:
            index = len(self.stack) - 1 - self.stack[::-1].index(tag)
            del self.stack[index:]
            del self.tag_starts[index:]

    def handle_data(self, data):
        self.count += 1
        if self.count > MAX_NODES:
            raise ValueError("Node limit")
        if any(t in {"script", "style", "ix:hidden"} for t in self.stack):
            return
        if not data.strip():
            return
        line, col = self.getpos()
        start = self.lines[line - 1] + col
        boundary = next((self.tag_starts[i] for i in range(len(self.stack) - 1, -1, -1)
                         if self.stack[i] in {"h1", "h2", "h3", "h4", "h5", "h6", "p", "div"}), start)
        self.nodes.append((start, " ".join(data.split()), "table" in self.stack, boundary))


def _extract(raw):
    if len(raw) > MAX_BYTES:
        raise ValueError("Byte limit; compressed input unsupported")
    source = raw.decode("utf-8", errors="strict")
    if re.search(r"<!\s*(DOCTYPE|ENTITY)", source, re.I):
        raise ValueError("DTD/entities unsupported")
    parser = Extractor(source)
    parser.feed(source)
    parser.close()
    if parser.stack or not re.search(r"</html\s*>\s*$", source, re.I):
        raise ValueError("PARTIAL_PARSE: incomplete HTML envelope")
    headings, parts, part = [], [], None
    for i, (_, text, _, _) in enumerate(parser.nodes):
        if match := PART.match(text):
            part = match.group(1).upper()
            parts.append(i)
        if match := ITEM.match(text):
            headings.append((i, match, part))
    if not headings:
        raise ValueError("PARTIAL_PARSE: no complete Item headings")
    items = {}
    for n, (index, match, part) in enumerate(headings):
        key = (part + ":" if part else "") + match.group(1).upper()
        if key in items:
            raise ValueError("PARTIAL_PARSE: repeated Item (TOC/Part ambiguity)")
        end_index = headings[n + 1][0] if n + 1 < len(headings) else len(parser.nodes)
        end_index = min([end_index] + [part_index for part_index in parts if index < part_index < end_index])
        start = parser.nodes[index][0]
        end = parser.nodes[end_index][3] if end_index < len(parser.nodes) else len(source)
        if end <= start:
            raise ValueError("PARTIAL_PARSE: overlapping Item boundaries")
        nodes = parser.nodes[index:end_index]
        items[key] = {"start": start, "end": end, "raw": source[start:end],
                      "text": "\n".join(t for _, t, _, _ in nodes),
                      "tables": [t for _, t, table, _ in nodes if table]}
    return items


def parse(raw, timeout=5):
    if len(raw) > MAX_BYTES:
        raise ValueError("Byte limit")
    try:
        completed = subprocess.run([sys.executable, "-m", "tenseat.research.parser"],
                                   input=raw, capture_output=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise ValueError("PARTIAL_PARSE: parser deadline") from exc
    if completed.returncode:
        raise ValueError(completed.stderr.decode("utf-8", errors="replace")[:500])
    return json.loads(completed.stdout)


if __name__ == "__main__":
    def blocked(*args, **kwargs):
        raise RuntimeError("Parser network disabled")
    socket.socket = blocked
    socket.create_connection = blocked
    socket.getaddrinfo = blocked
    try:
        from .limits import memory_limit
        memory_limit()
        print(json.dumps(_extract(sys.stdin.buffer.read(MAX_BYTES + 1))))
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
