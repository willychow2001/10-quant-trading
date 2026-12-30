"""Offline socket-blocked tests for scripts/CountTokens-Once-v1.ps1."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import pytest

REPO = Path(__file__).resolve().parents[1]
LAUNCHER = REPO / "scripts" / "CountTokens-Once-v1.ps1"
GIT_EXE = r"C:\Program Files\Git\cmd\git.exe"
FAKE_KEY = "AQ.ct_launcher_fake_key_1234567890"
CONFIRM = "COUNT_TOKENS e5e8a018caf50d28"
PIN_NAMES = (
    "__init__.py",
    "research/__init__.py",
    "research/common.py",
    "subscription.py",
    "neon_budget.py",
    "neon.py",
    "neon_count_tokens.py",
    "neon-v1.json",
    "neon-small-v1.json",
)
_CLEAR_VARS_PS = "; ".join(
    f"Remove-Item Env:{v} -ErrorAction SilentlyContinue"
    for v in (
        "GEMINI_API_KEY", "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "PYTHONUSERBASE", "PYTHONINSPECT",
        "SSLKEYLOGFILE", "SSL_CERT_FILE", "SSL_CERT_DIR",
        "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "NODE_EXTRA_CA_CERTS",
        "HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY",
    )
)


def _launcher_text():
    return LAUNCHER.read_text("utf-8-sig")


def _extract_py(text):
    return text.split("$code=@'\n", 1)[1].split("\n'@", 1)[0]


def _lf_sha256(path):
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def _run_git(cwd, *args):
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH", "USERPROFILE") if k in os.environ}
    env.update(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    return subprocess.check_output([GIT_EXE, "-c", "core.fsmonitor=false", *args], cwd=str(cwd), env=env, stderr=subprocess.DEVNULL)


def test_launcher_static_pins_and_isolation():
    text = _launcher_text()
    py = _extract_py(text)
    assert py.isascii()
    compile(py, "CountTokens-Once-v1.py", "exec")
    assert "activate_once(" not in py
    assert "reserve(" not in py
    assert "reconcile(" not in py
    assert "generateContent" not in py or "generateContent" in "ct.fingerprint"
    assert "?key=" not in py
    assert "require_expected_msix_namespace(" in py
    assert "assert_safe_env_overrides(" in py
    assert "SSL_CERT_FILE" in text and "SSL_CERT_DIR" in text and "PYTHONUSERBASE" in text
    assert "[string]$Mode = 'Preflight'" in text
    # All 9 source pins match current repo files verbatim.
    m = re.search(r"pins=\{([^}]+)\}", py, re.S)
    assert m is not None
    found_pins = dict(re.findall(r"'([^']+)':\s*'([0-9a-f]{64})'", m.group(1)))
    assert set(found_pins) == set(PIN_NAMES)
    for name in PIN_NAMES:
        assert found_pins[name] == _lf_sha256(REPO / "tenseat" / name)
    m_head = re.search(r"code_head='([0-9a-f]{40})'", py)
    assert m_head is not None
    code_head = m_head.group(1)
    subprocess.check_call([GIT_EXE, "merge-base", "--is-ancestor", code_head, "HEAD"], cwd=str(REPO))
    subprocess.check_call(
        [GIT_EXE, "diff", "--quiet", code_head, "HEAD", "--", *[f"tenseat/{name}" for name in PIN_NAMES]],
        cwd=str(REPO),
    )


def _make_fake_env(tmp_path, *, env_content=f"GEMINI_API_KEY={FAKE_KEY}\n",
                   branch="feat/gate-d-counttokens-launcher",
                   post_mode="ok", poison_pyc=False, finalize_fail=False,
                   use_parent_dir=None):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "tenseat" / "research").mkdir(parents=True)
    for name in PIN_NAMES:
        dst = root / "tenseat" / name
        dst.write_bytes((REPO / "tenseat" / name).read_bytes().replace(b"\r\n", b"\n"))
    if poison_pyc:
        import py_compile
        py_path = root / "tenseat" / "neon_count_tokens.py"
        pyc_dir = root / "tenseat" / "__pycache__"
        pyc_dir.mkdir(exist_ok=True)
        pyc = pyc_dir / "neon_count_tokens.cpython-313.pyc"
        py_compile.compile(str(py_path), cfile=str(pyc), doraise=True)
        raw = bytearray(pyc.read_bytes())
        raw[-1] ^= 0xFF
        pyc.write_bytes(bytes(raw))
    (root / ".gitignore").write_text(".env\n", "utf-8")
    _run_git(root, "init", "-b", branch)
    _run_git(root, "add", ".gitignore", "tenseat")
    _run_git(root, "commit", "-m", "fake-base")
    fake_code_head = _run_git(root, "rev-parse", "HEAD").strip().decode("ascii")
    if env_content is not None:
        (root / ".env").write_bytes(env_content.encode("utf-8"))

    state_dir = use_parent_dir if use_parent_dir is not None else (tmp_path / "state")
    state_dir.mkdir(exist_ok=True)
    ledger = tmp_path / "fake_ledger.sqlite"
    anchor = tmp_path / "fake_anchor.sqlite"
    from tenseat import neon as n, neon_budget as b
    old_l, old_a = b.LEDGER, b.ANCHOR
    try:
        b.LEDGER, b.ANCHOR = ledger, anchor
        b.activate_once(b.RUN, 10_000, n.digest("fake-audit"))
        b.reserve("neon-synthetic-01", n.digest("old-r"), n.digest("old-w"))
        b.record("neon-synthetic-01", "UNKNOWN")
    finally:
        b.LEDGER, b.ANCHOR = old_l, old_a
    out = state_dir / "gate-d-counttokens-v2-once"
    post_log = tmp_path / "posts.txt"

    txt = _launcher_text()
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
    txt = txt.replace("467ef3057bf6eae219b9b7033e56c489025d5041", fake_code_head)
    txt = txt.replace("C:/Users/VisMed/AppData/Local/gate-d-counttokens-v2-once", out.as_posix())
    inject = f"""
        def _deny_net(event, args):
            if event.startswith('socket.'):
                raise RuntimeError('NETWORK_FORBIDDEN')
        sys.addaudithook(_deny_net)
        b.LEDGER=Path('{ledger.as_posix()}')
        b.ANCHOR=Path('{anchor.as_posix()}')
        def _fake_ct_post(data, key):
            with open('{post_log.as_posix()}','a',encoding='utf8') as pf:
                pf.write(str(len(data))+'\\n')
            if key!='{FAKE_KEY}': raise ValueError('KEY_MISMATCH')
            mode='{post_mode}'
            if mode=='timeout': raise TimeoutError('SECRET_'+key)
            if mode=='high5000':
                return json.dumps({{'totalTokens':5000}}).encode('utf-8')
            return json.dumps({{'totalTokens':420,'cachedContentTokenCount':0,'promptTokensDetails':[{{'modality':'TEXT','tokenCount':420}}],'cacheTokensDetails':[]}}).encode('utf-8')
        ct._post_count_tokens=_fake_ct_post
"""
    if finalize_fail:
        inject += "        ct._finalize_marker=lambda *a,**k: False\n"
    txt = txt.replace(
        "        require(Path(ct.__file__).resolve()==root/'tenseat/neon_count_tokens.py')",
        "        require(Path(ct.__file__).resolve()==root/'tenseat/neon_count_tokens.py')\n" + inject,
    )
    script = tmp_path / "ct-launcher-test.ps1"
    script.write_text(txt, "utf-8-sig")
    return root, ledger, anchor, out, post_log, script


def _exec_launcher(script, *, args="", answer=CONFIRM, extra_ps="", read_host_body=None):
    rh_body = read_host_body if read_host_body is not None else f"$global:prompted=$true; '{answer}'"
    cmd = (
        f"{_CLEAR_VARS_PS}; {extra_ps} "
        f"$global:prompted=$false; "
        f"function Read-Host {{ param($Prompt, [switch]$AsSecureString) "
        f"if ($AsSecureString) {{ return ConvertTo-SecureString '{FAKE_KEY}' -AsPlainText -Force }} "
        f"{rh_body} }}; "
        f"$res = & '{script.as_posix()}' {args}; "
        f"$left = [bool]$env:GEMINI_API_KEY; "
        f"Write-Output ('__LEFT__=' + $left); "
        f"Write-Output ('__PROMPTED__=' + $global:prompted); "
        f"Write-Output ('__RES__=' + $res)"
    )
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd],
        capture_output=True, text=True, timeout=45, check=False,
    )
    out = proc.stdout
    left = re.search(r"__LEFT__=(True|False)", out)
    prompted = re.search(r"__PROMPTED__=(True|False)", out)
    res = out.split("__RES__=", 1)[1].strip() if "__RES__=" in out else ""
    assert left is not None and left.group(1) == "False", f"Secret leaked! stdout={out!r}"
    return res, (prompted.group(1) == "True" if prompted else False)


def test_default_preflight_zero_requests_no_dotenv_no_marker(tmp_path):
    _, ledger, anchor, out, post_log, script = _make_fake_env(tmp_path, env_content=None)
    res, prompted = _exec_launcher(script, args="", extra_ps=f"$env:GEMINI_API_KEY='{FAKE_KEY}';")
    assert res == "PREFLIGHT_OK POST=0 MODE=COUNT_TOKENS_ONLY CT_HASH=e5e8a018caf50d289ae26b8d841073a69fbd8851037588e577f0a088043706d2"
    assert prompted is False
    assert not out.exists() and not post_log.exists()


def test_measure_once_happy_poisoned_pyc_and_ledger_untouched(tmp_path):
    _, ledger, anchor, out, post_log, script = _make_fake_env(tmp_path, poison_pyc=True)
    l_before = hashlib.sha256(ledger.read_bytes()).hexdigest()
    a_before = hashlib.sha256(anchor.read_bytes()).hexdigest()

    res, prompted = _exec_launcher(script, args="-Mode MeasureOnce")
    assert prompted is True
    assert len(res.encode("utf-8")) <= 4096
    parsed = json.loads(res)
    assert parsed["status"] == "MEASURED"
    assert parsed["measurement_valid"] is True
    assert parsed["state_finalized"] is True
    assert parsed["request_outcome"] == "CONFIRMED_RESPONSE_RECEIVED"
    assert parsed["key_source"] == "DOTENV"
    assert parsed["total_tokens"] == 420
    assert parsed["meets_or_exceeds_current_cache_floor_4096"] is False
    assert parsed["exceeds_prototype_input_assumption_8192"] is False
    assert parsed["measurement_only"] is True
    assert parsed["billing_guarantee"] is False
    assert parsed["authorizes_generation"] is False
    assert parsed["small_v1_unlocked"] is False
    assert parsed["old_unknown_hold_untouched"] is True
    assert len(post_log.read_text("utf-8").splitlines()) == 1
    assert FAKE_KEY not in res
    for f in out.iterdir():
        assert FAKE_KEY.encode() not in f.read_bytes()
    assert hashlib.sha256(ledger.read_bytes()).hexdigest() == l_before
    assert hashlib.sha256(anchor.read_bytes()).hexdigest() == a_before

    # Second invocation MUST stop (zero retry).
    res2, _ = _exec_launcher(script, args="-Mode MeasureOnce")
    assert res2.startswith("STOP")
    assert len(post_log.read_text("utf-8").splitlines()) == 1


def test_measure_once_timeout_unknown_and_finalize_fail_truthful(tmp_path):
    sub1 = tmp_path / "t1"
    sub1.mkdir()
    _, _, _, out1, post_log1, script1 = _make_fake_env(sub1, post_mode="timeout")
    res1, _ = _exec_launcher(script1, args="-Mode MeasureOnce")
    p1 = json.loads(res1)
    assert p1["status"] == "FAILED"
    assert p1["measurement_valid"] is False
    assert p1["error"] == "TIMEOUT"
    assert p1["request_outcome"] == "UNKNOWN_0_OR_1"
    assert p1["state_finalized"] is True
    assert FAKE_KEY not in res1
    assert len(post_log1.read_text("utf-8").splitlines()) == 1

    # Re-run after timeout MUST NOT retry.
    res1_retry, _ = _exec_launcher(script1, args="-Mode MeasureOnce")
    assert res1_retry.startswith("STOP")
    assert len(post_log1.read_text("utf-8").splitlines()) == 1

    # Finalize failure MUST report state_finalized=False truthfully.
    sub2 = tmp_path / "t2"
    sub2.mkdir()
    _, _, _, _, _, script2 = _make_fake_env(sub2, finalize_fail=True)
    res2, _ = _exec_launcher(script2, args="-Mode MeasureOnce")
    p2 = json.loads(res2)
    assert p2["status"] == "MEASURED"
    assert p2["state_finalized"] is False


def test_measure_once_high_5000_flags_and_prompt_key(tmp_path):
    _, _, _, _, post_log, script = _make_fake_env(tmp_path, env_content=None, post_mode="high5000")
    res, _ = _exec_launcher(script, args="-Mode MeasureOnce -PromptKey")
    parsed = json.loads(res)
    assert parsed["status"] == "MEASURED"
    assert parsed["key_source"] == "ENV_OR_PROMPT"
    assert parsed["total_tokens"] == 5000
    assert parsed["meets_or_exceeds_current_cache_floor_4096"] is True
    assert parsed["exceeds_prototype_input_assumption_8192"] is False
    assert FAKE_KEY not in res
    assert len(post_log.read_text("utf-8").splitlines()) == 1


def test_source_tamper_during_prompt_and_cancellation_cleanup(tmp_path):
    sub1 = tmp_path / "tamper"
    sub1.mkdir()
    root, _, _, out, post_log, script = _make_fake_env(sub1)
    rh = f"Add-Content -LiteralPath '{(root / 'tenseat' / 'neon_count_tokens.py').as_posix()}' -Value '#tamper'; '{CONFIRM}'"
    res, _ = _exec_launcher(script, args="-Mode MeasureOnce", read_host_body=rh)
    assert res == "STOP source-pin NO RETRY"
    assert not out.exists() and not post_log.exists()

    # Simulated cancellation (exception during Read-Host) clears secret and stops cleanly.
    sub2 = tmp_path / "cancel"
    sub2.mkdir()
    _, _, _, out2, post_log2, script2 = _make_fake_env(sub2)
    res2, _ = _exec_launcher(
        script2, args="-Mode MeasureOnce",
        extra_ps=f"$env:GEMINI_API_KEY='{FAKE_KEY}';",
        read_host_body="throw 'cancelled'",
    )
    assert res2 == "STOP"
    assert not out2.exists() and not post_log2.exists()


@pytest.mark.parametrize("case", [
    "wrong_confirm_cash", "wrong_confirm_small", "empty_confirm",
    "missing_env", "short_env", "dup_env", "hardlink_env",
    "wrong_branch", "dirty_tree", "existing_out",
    "env_ssl_cert_file", "env_ssl_cert_dir", "env_https_proxy",
    "env_pythonuserbase", "env_pythonpath", "env_sslkeylogfile",
])
def test_launcher_fail_closed_zero_post(tmp_path, case):
    kwargs = {}
    answer = CONFIRM
    extra_ps = ""
    if case == "wrong_confirm_cash":
        answer = "CASH 10000"
    elif case == "wrong_confirm_small":
        answer = "SMALL 64512"
    elif case == "empty_confirm":
        answer = ""
    elif case == "missing_env":
        kwargs["env_content"] = None
    elif case == "short_env":
        kwargs["env_content"] = "GEMINI_API_KEY=short\n"
    elif case == "dup_env":
        kwargs["env_content"] = f"GEMINI_API_KEY={FAKE_KEY}\nGEMINI_API_KEY={FAKE_KEY}\n"
    elif case == "wrong_branch":
        kwargs["branch"] = "main"
    elif case == "env_ssl_cert_file":
        extra_ps = "$env:SSL_CERT_FILE='fake.pem';"
    elif case == "env_ssl_cert_dir":
        extra_ps = "$env:SSL_CERT_DIR='fake_dir';"
    elif case == "env_https_proxy":
        extra_ps = "$env:HTTPS_PROXY='http://127.0.0.1:9';"
    elif case == "env_pythonuserbase":
        extra_ps = "$env:PYTHONUSERBASE='fake_base';"
    elif case == "env_pythonpath":
        extra_ps = "$env:PYTHONPATH='fake_path';"
    elif case == "env_sslkeylogfile":
        extra_ps = "$env:SSLKEYLOGFILE='fake.log';"

    root, _, _, out, post_log, script = _make_fake_env(tmp_path, **kwargs)
    if case == "dirty_tree":
        (root / "untracked.txt").write_text("x", "utf-8")
    elif case == "existing_out":
        out.mkdir()
    elif case == "hardlink_env":
        os.link(root / ".env", root / ".env-link")
        _run_git(root, "add", ".env-link")
        _run_git(root, "commit", "-m", "link")

    res, _ = _exec_launcher(script, args="-Mode MeasureOnce", answer=answer, extra_ps=extra_ps)
    assert res.startswith("STOP")
    assert not post_log.exists()


def test_launcher_rejects_junction_parent(tmp_path):
    real_parent = tmp_path / "real_parent"
    real_parent.mkdir()
    junc_parent = tmp_path / "junc_parent"
    mkj = subprocess.run(["cmd", "/c", "mklink", "/J", str(junc_parent), str(real_parent)], capture_output=True)
    if mkj.returncode != 0:
        pytest.skip("mklink /J unavailable in this environment")
    try:
        _, _, _, _, post_log, script = _make_fake_env(tmp_path, use_parent_dir=junc_parent)
        res, _ = _exec_launcher(script, args="-Mode MeasureOnce")
        assert res.startswith("STOP")
        assert not post_log.exists()
    finally:
        subprocess.run(["cmd", "/c", "rmdir", str(junc_parent)], capture_output=True)


def test_launcher_concurrent_race_one_wins(tmp_path):
    _, _, _, _, post_log, script = _make_fake_env(tmp_path)
    cmd = (
        f"{_CLEAR_VARS_PS}; "
        f"function Read-Host {{ param($Prompt) '{CONFIRM}' }}; "
        f"& '{script.as_posix()}' -Mode MeasureOnce"
    )
    p1 = subprocess.Popen(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    p2 = subprocess.Popen(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    out1, _ = p1.communicate(timeout=45)
    out2, _ = p2.communicate(timeout=45)
    results = [out1.strip().splitlines()[-1], out2.strip().splitlines()[-1]]
    stops = [r for r in results if r.startswith("STOP")]
    winners = [r for r in results if not r.startswith("STOP")]
    assert len(stops) == 1 and len(winners) == 1
    assert json.loads(winners[0])["status"] == "MEASURED"
    assert len(post_log.read_text("utf-8").splitlines()) == 1
