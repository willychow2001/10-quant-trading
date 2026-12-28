"""Offline isolated tests for scripts/Neon-Small-Once-v1.ps1 using fake temp state only."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest

REPO = Path(__file__).resolve().parents[1]
RUNNER = REPO / "scripts" / "Neon-Small-Once-v1.ps1"
GIT_EXE = r"C:\Program Files\Git\cmd\git.exe"
FAKE_KEY = "AQ.offline_runner_test_key_1234567890"
PIN_NAMES = (
    "__init__.py",
    "research/__init__.py",
    "research/common.py",
    "subscription.py",
    "neon_budget.py",
    "neon.py",
    "neon-v1.json",
    "neon-small-v1.json",
)


def _runner_text():
    return RUNNER.read_text("utf-8-sig")


def _extract_py(text):
    return text.split("$code=@'\n", 1)[1].split("\n'@", 1)[0]


def _run_git(cwd, *args):
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH", "USERPROFILE") if k in os.environ}
    env.update(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    return subprocess.check_output([GIT_EXE, "-c", "core.fsmonitor=false", *args], cwd=str(cwd), env=env, stderr=subprocess.DEVNULL)


def _lf_sha256(path):
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def test_runner_static_pins_and_safety():
    text = _runner_text()
    py = _extract_py(text)
    assert py.isascii()
    compile(py, "Neon-Small-Once-v1.py", "exec")
    assert "activate_once(" not in py
    assert "reconcile(" not in py
    assert "SMALL 64512" in text
    assert "SEPARATELY_AUTHORIZED_SECOND_ATTEMPT" in py
    assert "neon-synthetic-01" in py
    assert "neon-synthetic-small-01" in py
    # All 8 source pins must match current repo files verbatim.
    m = re.search(r"pins=\{([^}]+)\}", py, re.S)
    assert m is not None
    found_pins = dict(re.findall(r"'([^']+)':\s*'([0-9a-f]{64})'", m.group(1)))
    assert set(found_pins) == set(PIN_NAMES)
    for name in PIN_NAMES:
        assert found_pins[name] == _lf_sha256(REPO / "tenseat" / name)
    # code_head must be an ancestor with identical tenseat/ tree.
    m_head = re.search(r"code_head='([0-9a-f]{40})'", py)
    assert m_head is not None
    code_head = m_head.group(1)
    subprocess.check_call([GIT_EXE, "merge-base", "--is-ancestor", code_head, "HEAD"], cwd=str(REPO))
    subprocess.check_call([GIT_EXE, "diff", "--quiet", code_head, "HEAD", "--", "tenseat"], cwd=str(REPO))


def _make_fake_env(tmp_path, *, env_content=f"GEMINI_API_KEY={FAKE_KEY}\n", branch="feat/gate-d-neon-small-budget",
                   setup_authority=True, old_state="UNKNOWN", extra_small=False,
                   post_mode="ok", diag_fail=False, poison_pyc=False):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "tenseat" / "research").mkdir(parents=True)
    for name in PIN_NAMES:
        dst = root / "tenseat" / name
        dst.write_bytes((REPO / "tenseat" / name).read_bytes().replace(b"\r\n", b"\n"))
    if poison_pyc:
        import py_compile
        py_path = root / "tenseat" / "neon.py"
        pyc_dir = root / "tenseat" / "__pycache__"
        pyc_dir.mkdir(exist_ok=True)
        pyc = pyc_dir / "neon.cpython-313.pyc"
        py_compile.compile(str(py_path), cfile=str(pyc), doraise=True)
        # Overwrite compiled pyc with tampered bytes of the same mtime/size marker.
        raw = bytearray(pyc.read_bytes())
        if len(raw) > 20:
            raw[-1] ^= 0xFF
        pyc.write_bytes(bytes(raw))
    (root / ".gitignore").write_text(".env\n", "utf-8")
    _run_git(root, "init", "-b", branch)
    _run_git(root, "add", ".gitignore", "tenseat")
    _run_git(root, "commit", "-m", "fake-base")
    fake_code_head = _run_git(root, "rev-parse", "HEAD").strip().decode("ascii")
    if env_content is not None:
        (root / ".env").write_bytes(env_content.encode("utf-8"))

    state_dir = tmp_path / "state"
    state_dir.mkdir()
    ledger = state_dir / "ledger.sqlite"
    anchor = state_dir / "anchor.sqlite"
    out = state_dir / "gate-d-small-01-once"
    post_log = state_dir / "posts.txt"

    if setup_authority:
        from tenseat import neon as n, neon_budget as b
        old_l, old_a = b.LEDGER, b.ANCHOR
        try:
            b.LEDGER, b.ANCHOR = ledger, anchor
            b.activate_once(b.RUN, 10_000, n.digest("fake-e581-audit"))
            b.reserve("neon-synthetic-01", n.digest("old-req"), n.digest("old-wire"))
            b.record("neon-synthetic-01", old_state)
            if extra_small:
                b.reserve("neon-synthetic-small-01", n.digest("dup-req"), n.digest("dup-wire"),
                          envelope=b.SMALL_ENVELOPE)
        finally:
            b.LEDGER, b.ANCHOR = old_l, old_a

    # Build a test-only copy of the runner with ONLY paths, codeHead, fake socket guard, and mock _post injected.
    txt = _runner_text()
    txt = txt.replace(
        "$root='C:/Users/VisMed/orca/workspaces/十席量化模擬交易台/chiton'",
        f"$root='{root.as_posix()}'",
    )
    txt = txt.replace(
        "$py='C:/Users/VisMed/orca/workspaces/十席量化模擬交易台/chiton/.venv/Scripts/python.exe'",
        f"$py='{Path(sys.executable).as_posix()}'",
    )
    real_ticks = int(subprocess.check_output(
        ["powershell.exe", "-NoProfile", "-Command",
         f"(Get-Item -Force -LiteralPath '{(root / '.git').as_posix()}').CreationTimeUtc.Ticks"],
        text=True,
    ).strip())
    txt = txt.replace("639330056787145438", str(real_ticks))
    txt = txt.replace("146d34b706f1e4cd21ba3296026bd39ff96a8d04", fake_code_head)
    txt = txt.replace(
        "C:/Users/VisMed/.tenseat-neon-v1.sqlite",
        ledger.as_posix(),
    )
    txt = txt.replace(
        "C:/Users/VisMed/AppData/Local/tenseat-neon-activation-v1.sqlite",
        anchor.as_posix(),
    )
    txt = txt.replace(
        "C:/Users/VisMed/AppData/Local/gate-d-small-01-once",
        out.as_posix(),
    )
    # Force non-network audit hook + redirect LEDGER/ANCHOR + mock _post inside the loaded module.
    inject = f"""
    def _deny_net(event, args):
        if event.startswith('socket.'):
            raise RuntimeError('NETWORK_FORBIDDEN')
    sys.addaudithook(_deny_net)
    b.LEDGER=Path('{ledger.as_posix()}')
    b.ANCHOR=Path('{anchor.as_posix()}')
    def _fake_post(data, key):
        with open('{post_log.as_posix()}','a',encoding='utf8') as pf:
            pf.write(str(len(data))+'\\n')
        if key!='{FAKE_KEY}': raise ValueError('KEY_MISMATCH')
        mode='{post_mode}'
        if mode=='timeout': raise TimeoutError('SECRET_'+key)
        if mode=='breach':
            return json.dumps({{'modelVersion':b.MODEL,'usageMetadata':{{'promptTokenCount':8193,'thoughtsTokenCount':1,'candidatesTokenCount':1,'totalTokenCount':8195}},'candidates':[{{'finishReason':'STOP','content':{{'parts':[{{'text':'{{"status":"COMPLETE","claims":[]}}'}}]}}}}]}}).encode()
        return json.dumps({{'modelVersion':b.MODEL,'usageMetadata':{{'promptTokenCount':90,'thoughtsTokenCount':20,'candidatesTokenCount':10,'totalTokenCount':120}},'candidates':[{{'finishReason':'STOP','content':{{'parts':[{{'text':'{{"status":"COMPLETE","claims":[]}}'}}]}}}}]}}).encode()
    n._post=_fake_post
"""
    if diag_fail:
        inject += "    n._write_diag=lambda *_: (_ for _ in ()).throw(PermissionError('diag-fail'))\n"
    txt = txt.replace(
        "    require(Path(b.__file__).resolve()==root/'tenseat/neon_budget.py')",
        "    require(Path(b.__file__).resolve()==root/'tenseat/neon_budget.py')\n" + inject,
    )
    script = tmp_path / "runner-test.ps1"
    script.write_text(txt, "utf-8-sig")
    return root, ledger, anchor, out, post_log, script


def _exec_runner(script, answer="SMALL 64512"):
    # Stub Read-Host non-interactively and verify GEMINI_API_KEY is cleared afterward.
    cmd = (
        f"$env:GEMINI_API_KEY=$null; "
        f"function Read-Host {{ param($Prompt) '{answer}' }}; "
        f"$res = & '{script.as_posix()}'; "
        f"$left = [bool]$env:GEMINI_API_KEY; "
        f"Write-Output ('__LEFT__=' + $left); "
        f"Write-Output ('__RES__=' + $res)"
    )
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd],
        capture_output=True, text=True, timeout=45, check=False,
    )
    out = proc.stdout
    left = re.search(r"__LEFT__=(True|False)", out)
    res = out.split("__RES__=", 1)[1].strip() if "__RES__=" in out else ""
    assert left is not None and left.group(1) == "False", f"Secret leaked in env! stdout={out!r} stderr={proc.stderr!r}"
    return res


def test_runner_happy_path_and_poisoned_pyc_ignored(tmp_path):
    _, _, _, out, post_log, script = _make_fake_env(tmp_path, poison_pyc=True)
    res = _exec_runner(script, "SMALL 64512")
    assert len(res.encode("utf-8")) <= 4096
    parsed = json.loads(res)
    assert parsed["identity"] == "neon-synthetic-small-01"
    assert parsed["envelope"] == "small-v1"
    assert parsed["attempt_kind"] == "SEPARATELY_AUTHORIZED_SECOND_ATTEMPT"
    assert parsed["status"] == "SEALED_AWAITING_INVOICE"
    assert parsed["used_before"] == 4_740_112
    assert parsed["used_after"] == 4_804_624
    assert parsed["remaining"] == 195_376
    assert parsed["actual_cash"] is None
    assert parsed["post"] == 1
    assert parsed["decision"] == "2/10 REVIEW"
    assert parsed["m1"] == 0
    assert parsed["diag"]["phase"] == "FINAL"
    assert parsed["diag"]["usage_state"] == "METERED"
    assert len(post_log.read_text("utf8").splitlines()) == 1
    assert FAKE_KEY not in res
    for f in out.iterdir():
        assert FAKE_KEY.encode() not in f.read_bytes()


def test_runner_timeout_unknown_and_diag_failure_isolated(tmp_path):
    _, _, _, out, post_log, script = _make_fake_env(tmp_path, post_mode="timeout", diag_fail=True)
    res = _exec_runner(script, "SMALL 64512")
    parsed = json.loads(res)
    assert parsed["status"] == "UNKNOWN"
    assert parsed["post"] == "UNKNOWN_0_OR_1"
    assert parsed["used_after"] == 4_804_624
    assert parsed["remaining"] == 195_376
    assert parsed["diag"]["phase"] == "FINAL"
    assert parsed["diag"]["outcome"] == "UNKNOWN"
    assert parsed["diag"]["error"] == "TIMEOUT"
    assert len(post_log.read_text("utf8").splitlines()) == 1
    assert FAKE_KEY not in res
    for f in out.iterdir():
        assert FAKE_KEY.encode() not in f.read_bytes()


def test_runner_breach_stops_ledger(tmp_path):
    _, _, _, _, post_log, script = _make_fake_env(tmp_path, post_mode="breach")
    res = _exec_runner(script, "SMALL 64512")
    parsed = json.loads(res)
    assert parsed["status"] == "BREACH"
    assert parsed["stopped"] is True
    assert parsed["post"] == 1
    assert parsed["used_after"] == 4_804_624
    assert len(post_log.read_text("utf8").splitlines()) == 1


@pytest.mark.parametrize("case", [
    "bad_confirm_v3", "bad_confirm_empty", "wrong_branch", "dirty_tree",
    "missing_ledger", "corrupt_anchor", "stopped_breach", "already_attempted",
    "existing_out", "bad_env_short", "bad_env_dup", "hardlink_env", "tampered_small_json",
])
def test_runner_fail_closed_zero_post(tmp_path, case):
    kwargs = {}
    answer = "SMALL 64512"
    if case == "bad_confirm_v3":
        answer = "CASH 10000"
    elif case == "bad_confirm_empty":
        answer = ""
    elif case == "wrong_branch":
        kwargs["branch"] = "main"
    elif case == "missing_ledger":
        kwargs["setup_authority"] = False
    elif case == "stopped_breach":
        kwargs["old_state"] = "BREACH"
    elif case == "already_attempted":
        kwargs["extra_small"] = True
    elif case == "bad_env_short":
        kwargs["env_content"] = "GEMINI_API_KEY=short\n"
    elif case == "bad_env_dup":
        kwargs["env_content"] = f"GEMINI_API_KEY={FAKE_KEY}\nGEMINI_API_KEY={FAKE_KEY}\n"

    root, ledger, anchor, out, post_log, script = _make_fake_env(tmp_path, **kwargs)
    if case == "dirty_tree":
        (root / "untracked.txt").write_text("x", "utf-8")
    elif case == "corrupt_anchor":
        anchor.write_bytes(b"corrupt")
    elif case == "existing_out":
        out.mkdir()
    elif case == "hardlink_env":
        os.link(root / ".env", root / ".env-link")
        _run_git(root, "add", ".env-link")
        _run_git(root, "commit", "-m", "link")
    elif case == "tampered_small_json":
        p = root / "tenseat" / "neon-small-v1.json"
        p.write_text(p.read_text("utf-8").replace("64512", "64511"), "utf-8")
        _run_git(root, "add", "tenseat/neon-small-v1.json")
        _run_git(root, "commit", "-m", "tamper")

    res = _exec_runner(script, answer)
    assert res == "STOP"
    assert not post_log.exists()


def test_runner_concurrent_race_one_wins(tmp_path):
    _, _, _, _, post_log, script = _make_fake_env(tmp_path)
    cmd = (
        f"$env:GEMINI_API_KEY=$null; "
        f"function Read-Host {{ param($Prompt) 'SMALL 64512' }}; "
        f"& '{script.as_posix()}'"
    )
    p1 = subprocess.Popen(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    p2 = subprocess.Popen(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    out1, _ = p1.communicate(timeout=45)
    out2, _ = p2.communicate(timeout=45)
    results = [out1.strip().splitlines()[-1], out2.strip().splitlines()[-1]]
    assert results.count("STOP") == 1
    winner = [r for r in results if r != "STOP"][0]
    assert json.loads(winner)["status"] == "SEALED_AWAITING_INVOICE"
    assert len(post_log.read_text("utf8").splitlines()) == 1
