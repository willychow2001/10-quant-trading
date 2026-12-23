"""Explicit, single-shot Gate D Neon path. Never imported by subscription."""
import argparse
import http.client
import json
import os
import re
import ssl
from datetime import datetime, timezone
from pathlib import Path

from . import neon_budget as budget
from .research.common import canonical, digest, instant
from .subscription import Adapter, fixture, manifest


def manifests():
    gemini = manifest("gemini", "neon-api")
    gemini.update(model=budget.MODEL, provenance="NEON_API_LOCAL_UNATTESTED",
                  parameters={"thinkingLevel": "LOW", "maxOutputTokens": budget.OUTPUT,
                              "candidateCount": 1, "tier": "standard", "price": budget.VERSION})
    gemini["cost"].update(api_cash="SEE_SEPARATE_LEDGER")
    return {"gemini": gemini, "gpt": manifest("gpt", "recorded")}


class NeonAdapter(Adapter):
    @staticmethod
    def _validate_manifest(value, seat):
        if canonical(value) != canonical(manifests()[seat]):
            raise ValueError("CONTROL")


def now():
    return datetime.now(timezone.utc).isoformat()


def wire(bundle):
    text = ("Return only one JSON object with status and claims. Follow the prompt field. "
            + canonical(bundle))
    body = {"contents": [{"role": "user", "parts": [{"text": text}]}],
            "generationConfig": {"candidateCount": 1, "maxOutputTokens": budget.OUTPUT,
                                 "thinkingConfig": {"thinkingLevel": "LOW"},
                                 "responseMimeType": "application/json"}}
    data = canonical(body).encode()
    if len(data) > 32000:
        raise ValueError("INPUT")
    return data


def _body(response):
    headers = response.headers
    lengths = headers.get_all("Content-Length", [])
    encodings = headers.get_all("Transfer-Encoding", [])
    if headers.defects or headers.get_all("Content-Encoding"):
        raise ValueError("FRAMING")
    if not encodings:
        if len(lengths) != 1 or not re.fullmatch("[0-9]{1,5}", lengths[0]):
            raise ValueError("LENGTH")
        size = int(lengths[0])
        if not 0 < size <= 65536:
            raise ValueError("SIZE")
        data = response.read(size)
        if len(data) != size:
            raise ValueError("SHORT")
        return data
    if lengths or len(encodings) != 1 or encodings[0].lower() != "chunked":
        raise ValueError("FRAMING")
    # HTTPResponse accepts EOF in lieu of the final empty trailer line.
    # Require exact framing, bounded overhead, no extensions or trailers.
    fp = response.fp
    data = bytearray()
    for _ in range(1025):
        line = fp.readline(16)
        if not re.fullmatch(rb"[a-fA-F0-9]{1,8}\r\n", line):
            raise ValueError("CHUNK")
        size = int(line, 16)
        if size + len(data) > 65536:
            raise ValueError("SIZE")
        chunk = fp.read(size)
        if len(chunk) != size or fp.read(2) != b"\r\n":
            raise ValueError("SHORT")
        if not size:
            return bytes(data)
        data.extend(chunk)
    raise ValueError("CHUNKS")


class _NeonResponse(http.client.HTTPResponse):
    """Validate the one supported final status before http.client normalizes it."""

    status_checked = False

    def _read_status(self):
        # No Expect/Continue, upgrades, redirects or other response sequences.
        line = self.fp.readline(8193)
        match = re.fullmatch(rb"HTTP/1\.1 200 ([\t\x20-\x7e\x80-\xff]*)\r\n", line)
        if len(line) > 8192 or not match:
            raise ValueError("HTTP_STATUS")
        self.status_checked = True
        return "HTTP/1.1", 200, match[1].decode("latin-1")


def _post(data, key):
    # No environment proxies, SSLKEYLOGFILE, SDK, redirects or retry loop.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs()
    conn = http.client.HTTPSConnection("generativelanguage.googleapis.com",
                                       timeout=30, context=context)
    conn.set_debuglevel(0)
    conn.response_class = _NeonResponse
    try:
        conn.request("POST", "/v1beta/models/gemini-4-neon:generateContent", data,
                     {"Content-Type": "application/json", "x-goog-api-key": key})
        response = conn.getresponse()
        if not isinstance(response, _NeonResponse) or not response.status_checked or response.status != 200:
            raise ValueError("HTTP")
        return _body(response)
    finally:
        conn.close()


def parse(raw):
    return json.loads(raw, object_pairs_hook=budget.unique)


def _check_optional(u, prompt, answer):
    cached = u.get("cachedContentTokenCount", 0)
    tools = u.get("toolUsePromptTokenCount", 0)
    if type(cached) is not int or not 0 <= cached <= prompt or type(tools) is not int or tools != 0:
        raise ValueError("USAGE")
    details = {"promptTokensDetails": prompt, "cacheTokensDetails": cached,
               "candidatesTokensDetails": answer, "toolUsePromptTokensDetails": 0}
    allowed = {"promptTokenCount", "thoughtsTokenCount", "candidatesTokenCount", "totalTokenCount",
               "cachedContentTokenCount", "toolUsePromptTokenCount", "serviceTier"}
    if set(u) - allowed - details.keys():
        raise ValueError("UNSUPPORTED_USAGE")
    for field, expected in details.items():
        if field not in u:
            continue
        rows = u[field]
        if type(rows) is not list or len(rows) > 1:
            raise ValueError("DETAILS")
        if not rows and expected == 0:
            continue
        [row] = rows
        if (set(row) != {"modality", "tokenCount"} or row["modality"] != "TEXT"
                or type(row["tokenCount"]) is not int or row["tokenCount"] != expected):
            raise ValueError("DETAILS")


def meter(response):
    u = response["usageMetadata"]
    if (response.get("modelVersion") != budget.MODEL
            or u.get("serviceTier", "standard") not in ("standard", "STANDARD")
            or u.get("toolUsePromptTokenCount", 0) != 0):
        return None
    for field, limit in (("totalTokenCount", budget.CONTEXT),
                         ("promptTokenCount", budget.CONTEXT),
                         ("thoughtsTokenCount", budget.OUTPUT),
                         ("candidatesTokenCount", budget.OUTPUT)):
        if type(u.get(field)) is int and u[field] > limit:
            return None
    p, t, a, total = (u[k] for k in ("promptTokenCount", "thoughtsTokenCount",
                                     "candidatesTokenCount", "totalTokenCount"))
    if any(type(n) is not int or n < 0 for n in (p, t, a, total)):
        raise ValueError("USAGE")
    if p + t + a != total or t + a > budget.OUTPUT or not p or not a:
        return None
    _check_optional(u, p, a)
    return p, t, a, p * 3 + (t + a) * 15


def output(response, key):
    candidates = response["candidates"]
    if type(candidates) is not list or len(candidates) != 1:
        raise ValueError("CANDIDATES")
    candidate = candidates[0]
    content = candidate["content"]
    if (candidate["finishReason"] != "STOP" or type(content) is not dict
            or set(content) - {"role", "parts"} or content.get("role", "model") != "model"
            or type(content["parts"]) is not list or len(content["parts"]) != 1):
        raise ValueError("INCOMPLETE")
    part = content["parts"][0]
    # An opaque thought signature may accompany final text. Never replay it.
    if (type(part) is not dict or set(part) - {"text", "thought", "thoughtSignature"}
            or type(part.get("text")) is not str or part.get("thought", False) is not False
            or ("thoughtSignature" in part and type(part["thoughtSignature"]) is not str)):
        raise ValueError("PART")
    value = parse(part["text"])
    if (not isinstance(value, dict) or key in canonical(value)
            or len(canonical(value).encode()) > 8000):
        raise ValueError("INVALID")
    return value


def dispatch(store, identity, *, enabled=False, verified_price=None, cash_bound=False):
    if enabled is not True or cash_bound is not True:
        return "DISABLED"
    try:
        return _dispatch(store, identity, verified_price)
    except Exception:
        return "BLOCKED_OR_UNKNOWN"


def _dispatch(store, identity, version):
    budget.verify_price(version)
    bundles = store.bundles(identity)
    bundle = bundles["gemini"]
    # Reconstruct both bundles from the fixed synthetic fixture before spending.
    check = NeonAdapter()
    try:
        expected = check.freeze(identity, bundle["nonce"], fixture(), manifests(),
                                deadline=bundle["deadline"])
        if canonical(expected) != canonical(bundles) or instant(now()) > instant(bundle["deadline"]):
            raise ValueError("BINDING")
    finally:
        check.close()
    data = wire(bundle)
    key = os.environ.get("GEMINI_API_KEY", "")
    if not re.fullmatch(r"[A-Za-z0-9._-]{20,256}", key) or key.encode() in data:
        return "BLOCKED"
    if not store.begin(identity, "gemini", now()):
        return "ALREADY_STARTED_OR_EXPIRED"
    reserved = False
    try:
        budget.reserve(identity, digest(bundle), digest(data))
        reserved = True
        if instant(now()) > instant(bundle["deadline"]):
            raise ValueError("EXPIRED")
        response = parse(_post(data, key))
        usage = meter(response)
        if usage is None:
            budget.record(identity, "BREACH")
            store._seal(identity, "gemini", None, now(), control="UNKNOWN")
            return "BREACH"
        value = output(response, key)
        store.seal(identity, "gemini", value, now())
        budget.record(identity, "METERED", usage)
        return "SEALED_AWAITING_INVOICE"
    except Exception:
        if reserved:
            budget.record(identity, "UNKNOWN")
        store._seal(identity, "gemini", None, now(), control="UNKNOWN")
        return "UNKNOWN" if reserved else "BLOCKED"


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    setup = commands.add_parser("setup", allow_abbrev=False)
    setup.add_argument("--confirmed-prior-micro", required=True, type=int)
    commands.add_parser("balance")
    bill = commands.add_parser("invoice", allow_abbrev=False)
    bill.add_argument("--identity", required=True)
    bill.add_argument("--verified-final-gross-credit-cash", nargs=3, type=int, required=True)
    for action in ("prepare", "send"):
        sub = commands.add_parser(action, allow_abbrev=False)
        sub.add_argument("--db", required=True)
        sub.add_argument("--identity", required=True)
        if action == "prepare":
            sub.add_argument("--nonce", required=True)
            sub.add_argument("--deadline", required=True)
        else:
            sub.add_argument("--enable-neon-api", action="store_true", required=True)
            sub.add_argument("--verified-price", required=True)
            sub.add_argument("--verified-cash-bound", action="store_true", required=True)
    args = parser.parse_args()
    if args.action == "setup":
        budget.setup(args.confirmed_prior_micro)
        return "READY"
    if args.action == "balance":
        return budget.report()
    if args.action == "invoice":
        return budget.reconcile(args.identity, *args.verified_final_gross_credit_cash)
    if args.action == "send" and not Path(args.db).is_file():
        return "BLOCKED"
    store = NeonAdapter(args.db)
    try:
        if args.action == "prepare":
            return store.freeze(args.identity, args.nonce, fixture(), manifests(), deadline=args.deadline)
        return dispatch(store, args.identity, enabled=args.enable_neon_api,
                        verified_price=args.verified_price, cash_bound=args.verified_cash_bound)
    finally:
        store.close()


if __name__ == "__main__":
    try:
        result = main()
        print(canonical(result))
        if isinstance(result, str) and result not in ("READY", "VERIFIED", "SEALED_AWAITING_INVOICE"):
            raise SystemExit(1)
    except Exception:
        raise SystemExit("BLOCKED_OR_UNKNOWN") from None
