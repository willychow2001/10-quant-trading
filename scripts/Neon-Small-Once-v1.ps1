# Only for the original Windows host and worktree. OFFLINE ONLY on other devices.
# DO NOT RUN before independent Neon review PASS and separate explicit live authorization.
# Never retries, never calls activate_once(), never resets/releases old e581 UNKNOWN (4730112).
$entered=$false
$result='STOP'
try {
$ErrorActionPreference='Stop'
$held=$env:GEMINI_API_KEY
Remove-Item Env:GEMINI_API_KEY -ErrorAction SilentlyContinue
$OutputEncoding=[Text.Encoding]::ASCII
$root='C:/Users/VisMed/orca/workspaces/十席量化模擬交易台/chiton'
$py='C:/Users/VisMed/orca/workspaces/十席量化模擬交易台/chiton/.venv/Scripts/python.exe'
$codeHead='146d34b706f1e4cd21ba3296026bd39ff96a8d04'
$seatId='neon-synthetic-small-01'
function Assert-TrialContext {
  if ((Get-Item -Force -LiteralPath "$root/.git").CreationTimeUtc.Ticks -ne 639330056787145438) {throw 'worktree mismatch'}
  if ($env:PYTHONPATH -or $env:PYTHONHOME -or $env:SSLKEYLOGFILE) {throw 'env override'}
}
$code=@'
import sys, os, re, uuid, json
from pathlib import Path
from datetime import datetime, timezone, timedelta
def require(ok):
    if not ok: raise ValueError()
def run():
    global stage
    require(sys.version_info[:3]==(3,13,14))
    root=Path.cwd()
    require(root==Path(sys.argv[-1]))
    import subprocess, types, hashlib
    code_head='146d34b706f1e4cd21ba3296026bd39ff96a8d04'
    branch='feat/gate-d-neon-small-budget'
    pins={
        '__init__.py': '15b80becb3cdd283288243a6597f0c4ba04801abc41911b1c192688c6bbcf677',
        'research/__init__.py': 'caf45ab58a535104c9af92ce4e48c9b0fd047fd21cb3513963efdcc73cd35b9a',
        'research/common.py': 'b03d8553063c6718bf6677e66f27b6b93db5fb2f601f0201e32402f965c9e7b6',
        'subscription.py': '838c2492cbf852644dc14c9d2901a2cb77c167ce24b0f5390f42927ade061fb6',
        'neon_budget.py': '40637c63fe2f6fecc181a389e6ab94b47fe98e7b3e6bc532f15f2e50f61d0f16',
        'neon.py': 'db3935b75e803bed16ac2da744daa3692af5d70ea9df53780f7657941367e2c5',
        'neon-v1.json': 'e1be352a9c976f9b016d2c25d050c1d9ee1e8426da825fe3bdb9683b6be4fe90',
        'neon-small-v1.json': '509b1e9531c11d3aa54b1d5828795b0f9873eafa6c2e936f7de771977818caaa',
    }
    def git(*args):
        env={k:os.environ[k] for k in ('SYSTEMROOT','WINDIR','TEMP','TMP','PATH','USERPROFILE') if k in os.environ}
        env.update(GIT_OPTIONAL_LOCKS='0',GIT_NO_LAZY_FETCH='1',GIT_NO_REPLACE_OBJECTS='1')
        return subprocess.check_output(['C:/Program Files/Git/cmd/git.exe','-c','core.fsmonitor=false',*args],
            env=env,stdin=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=15)
    def read_local_key():
        import stat
        path=root/'.env'
        info=path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_nlink==1 and
                not info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
        require(info.st_size<=4096 and path.resolve()==path)
        with path.open('rb') as stream:
            actual=os.fstat(stream.fileno())
            require(os.path.samestat(actual,info) and actual.st_nlink==1 and stat.S_ISREG(actual.st_mode))
            data=stream.read(4097)
        require(len(data)<=4096)
        lines=data.decode('utf-8-sig').replace('\r\n','\n').split('\n')
        found=[]
        for line in lines:
            require(line.isprintable())
            if not line.strip(' ') or line.startswith('#'): continue
            require(re.fullmatch('GEMINI_API_KEY=[A-Za-z0-9._-]{20,256}',line))
            found.append(line.split('=',1)[1])
        require(len(found)==1)
        return found[0]
    def validate():
        require(not git('ls-files','--','.env'))
        require(git('check-ignore','--','.env').strip()==b'.env')
        require(git('branch','--show-current').strip()==branch.encode())
        require(not git('status','--porcelain','--untracked-files=all'))
        head_now=git('rev-parse','HEAD').strip().decode('ascii')
        require(re.fullmatch('[0-9a-f]{40}',head_now))
        git('merge-base','--is-ancestor',code_head,head_now)
        git('diff','--quiet',code_head,head_now,'--','tenseat')
        files={}
        for name,pin in pins.items():
            path=root/'tenseat'/name
            require(path.resolve()==path)
            data=path.read_bytes().replace(b'\r\n',b'\n')
            require(hashlib.sha256(data).hexdigest()==pin)
            files[name]=data
        return head_now, files
    # Only execute pinned in-memory source. No project path on sys.path (immune to stale pyc).
    head_now, files=validate()
    for name,data in files.items():
        if not name.endswith('.py'): continue
        package=name.endswith('__init__.py')
        mod=('tenseat/'+name[:-3]).replace('/','.').removesuffix('.__init__')
        require(mod not in sys.modules)
        m=types.ModuleType(mod)
        m.__file__=str(root/'tenseat'/name)
        parent,_,child=mod.rpartition('.')
        m.__package__=mod if package else parent
        if package: m.__path__=[]
        sys.modules[mod]=m
        if parent: setattr(sys.modules[parent],child,m)
        exec(compile(data,m.__file__,'exec',dont_inherit=True),m.__dict__)
    from tenseat import neon as n, neon_budget as b
    from tenseat.research.common import digest, canonical
    from tenseat.subscription import Adapter
    require(Path(b.__file__).resolve()==root/'tenseat/neon_budget.py')
    run_id='gate-d-owner-20261223'
    old_seat='neon-synthetic-01'
    seat='neon-synthetic-small-01'
    prior=10000
    out=Path('C:/Users/VisMed/AppData/Local/gate-d-small-01-once')
    require(b.RUN==run_id and b.LIMIT==5000000 and b.HOLD==4730112 and b.SMALL_HOLD==64512)
    require(b.SMALL_HOLD<=b.SMALL_TARGET_CEILING==100000)
    require(b.LEDGER==Path('C:/Users/VisMed/.tenseat-neon-v1.sqlite'))
    require(b.ANCHOR==Path('C:/Users/VisMed/AppData/Local/tenseat-neon-activation-v1.sqlite'))
    require(not any(x.name.casefold().startswith(out.name.casefold()) for x in out.parent.iterdir()))
    b.verify_price('neon-standard-20261223-v1')
    b.verify_small_price('neon-small-20261228-v1')
    b.validate_small_identity(seat)
    # Require EXISTING valid authority with old e581 UNKNOWN still held at 4730112.
    pre=b.small_preflight_existing(prior,old_identity=old_seat,new_identity=seat)
    require(pre['used']==4740112 and pre['remaining']==259888 and not pre['stopped'])
    nonce=str(uuid.uuid4())
    deadline=(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()
    def freeze(s):
        return s.freeze(seat,nonce,n.fixture(),n.manifests(b.SMALL_ENVELOPE),deadline=deadline)
    probe=n.NeonAdapter()
    bundles=freeze(probe)
    probe.close()
    wire=n.wire(bundles['gemini'],envelope=b.SMALL_ENVELOPE)
    if sys.argv[1]=='check':
        print('PREFLIGHT_OK POST=0 ENVELOPE=small-v1 HOLD=64512')
        return
    require(sys.argv[1]=='send' and sys.argv[2]=='SMALL 64512')
    require(sys.argv[3]==code_head)
    key=os.environ.get('GEMINI_API_KEY') or read_local_key()
    require(re.fullmatch('[A-Za-z0-9._-]{20,256}',key) and key.encode() not in wire)
    os.environ['GEMINI_API_KEY']=key
    try:
        stage='evidence'
        out.mkdir()
        def save(name,obj):
            with (out/name).open('x',encoding='utf8') as f:
                f.write(canonical(obj))
                f.flush()
                os.fsync(f.fileno())
        audit=dict(run=run_id,identity=seat,old_identity=old_seat,
            attempt_kind='SEPARATELY_AUTHORIZED_SECOND_ATTEMPT',
            envelope=b.SMALL_ENVELOPE,utc=n.now(),code_head=code_head,runner_head=head_now,
            source_sha256=pins,price=b.VERSION,pin=b.PIN,
            small_price=b.SMALL_VERSION,small_pin=b.SMALL_PIN,
            authority='Original Windows host only. Separate explicit live authorization required.',
            prior_unknown_hold_micro_usd=b.HOLD,prior_micro_usd=prior,
            used_before=pre['used'],remaining_before=pre['remaining'],
            small_hold_micro_usd=b.SMALL_HOLD,
            token_bound_status=b.SMALL_TOKEN_BOUND_STATUS,
            max_wire_bytes=b.SMALL_MAX_WIRE_BYTES,wire_bytes=len(wire),
            max_input_tokens=b.SMALL_INPUT,max_output_tokens=b.SMALL_OUTPUT,
            buffer_ratio='2/1',
            request_hash=digest(bundles['gemini']),wire_hash=digest(wire),
            attestation='No vendor proof of offline token bound. Live preflight verified pricing, tax/FX/rounding/minimums/topups, shared spend, and no account-wide cap guarantee.')
        save('audit.json',audit)
        audit_hash=digest((out/'audit.json').read_bytes())
        require(audit_hash==digest(audit))
        store=n.NeonAdapter(out/'seat.db')
        require(freeze(store)==bundles)
        fake=dict(request_hash=digest(bundles['gpt']),nonce=nonce,output=dict(status='COMPLETE',claims=[]))
        save('fake-gpt.json',fake)
        stage='preflight-recheck'
        head_recheck, files_recheck = validate()
        require(head_recheck==head_now and files_recheck==files)
        b.small_preflight_existing(prior,old_identity=old_seat,new_identity=seat)
        before=b.report()
        require(before['used']==pre['used'] and not before['stopped'])
        save('before.json',before)
        stage='send-or-unknown'
        status=n.dispatch(store,seat,enabled=True,verified_price=b.VERSION,cash_bound=True,
                          envelope=b.SMALL_ENVELOPE,verified_small_price=b.SMALL_VERSION)
        diag_file=n.diag_path(store,seat)
        diag_obj=n.read_diag(diag_file,expected_identity=seat) if diag_file is not None else None
        if diag_obj is None and isinstance(store.last_diag,dict):
            diag_obj=store.last_diag
        store.close()
        os.environ.pop('GEMINI_API_KEY',None)
        save('status.json',status)
        after=b.report()
        save('after.json',after)
        diag_summary=None
        if isinstance(diag_obj,dict):
            diag_summary={k:diag_obj.get(k) for k in (
                'phase','outcome','stage','error','transport',
                'http_version','http_status','usage_state','elapsed_ms','truncated')
                if k in diag_obj}
        summary=dict(identity=seat,run=run_id,code_head=code_head,runner_head=head_now,
            envelope=b.SMALL_ENVELOPE,attempt_kind='SEPARATELY_AUTHORIZED_SECOND_ATTEMPT',
            status=status,used_before=before['used'],used_after=after['used'],
            remaining=after['remaining'],stopped=after['stopped'],
            prior_unknown_hold=b.HOLD,small_hold=b.SMALL_HOLD,
            actual_cash=None,gpt='FAKE_RECORDED_NO_PROVIDER',audit_sha256=audit_hash,
            diag=diag_summary,
            post=1 if status in ('SEALED_AWAITING_INVOICE','BREACH') else (0 if status in ('BLOCKED','BLOCKED_OR_UNKNOWN','ALREADY_STARTED_OR_EXPIRED') else 'UNKNOWN_0_OR_1'))
        if status=='SEALED_AWAITING_INVOICE':
            stage='post-sent-reveal'
            matched=[a for a in after['attempts'] if a['id']==digest(seat)]
            require(len(matched)==1 and matched[0]['usage_state']=='METERED' and matched[0]['amount']==b.SMALL_HOLD)
            require(after['used']==before['used']+b.SMALL_HOLD and not after['stopped'])
            s=Adapter(out/'seat.db')
            require(s.report(seat)['seats']['gemini']['status']=='SEALED_NOT_REVEALED')
            r=s.import_record(seat,'gpt',fake,n.now())
            s.close()
            require((r['decision'],r['coverage'],r['revealed_in_m1'])==('REVIEW','2/10',0))
            g=r['seats']['gemini']
            summary.update(modelVersion=b.MODEL,finishReason='STOP',
                output_sha256=digest(g['response']),commitment=digest(g),
                seat_status=g['status'],decision='2/10 REVIEW',m1=0)
        save('summary.json',summary)
        rendered=canonical(summary)
        require(len(rendered.encode('utf8'))<=4096)
        print(rendered)
        if status!='SEALED_AWAITING_INVOICE': raise SystemExit(2)
    finally:
        key=None
        os.environ.pop('GEMINI_API_KEY',None)
stage='preflight'
try:
    run()
except Exception:
    print('STOP '+stage+' NO RETRY')
    raise SystemExit(1) from None
'@
Push-Location -LiteralPath $root
  $entered=$true
  Assert-TrialContext
  $pre=$code | & $py -I -B -S - check $root 2>$null
  if ($LASTEXITCODE -ne 0 -or $pre -cne 'PREFLIGHT_OK POST=0 ENVELOPE=small-v1 HOLD=64512') {throw 'preflight failed'}
  Write-Host '僅限原機 Windows。其他裝置一律 OFFLINE ONLY。未獲獨立覆核 PASS 與另行實盤核准前禁止繼續。'
  Write-Host '既有 e581 UNKNOWN 維持全額鎖定 4,730,112 微美元 (+ prior 10,000 = 4,740,112，剩餘 259,888)。'
  Write-Host '本次為另案核准之第二次試跑 (neon-synthetic-small-01)，非重試 neon-synthetic-01，絕不呼叫 activate_once。'
  Write-Host '小額上限 64,512 微美元 (USD 0.064512)：8,192 in / 512 out / 2x 緩衝；非供應商 token 數學保證。'
  Write-Host '請先人工核實最新價格 (3/15)、稅/匯/進位/最低收費/自動增值與跨裝置共用消費（本機無全帳戶封頂保證）。'
  $answer=Read-Host '僅在全部核實且明確授權本次單次試跑時輸入 SMALL 64512（否則直接按 Enter 停止）'
  if ($answer -cne 'SMALL 64512') {throw 'not confirmed'}
  Assert-TrialContext
  if ($held) {$env:GEMINI_API_KEY=$held}
  $reply=$code | & $py -I -B -S - send $answer $codeHead $root 2>$null
  if (($LASTEXITCODE -in 0,2) -and ($reply -is [string]) -and $reply.Length -le 4096 -and $reply.StartsWith('{')) {
    $parsed=$reply | ConvertFrom-Json
    if ($parsed.identity -ceq $seatId -and $parsed.code_head -ceq $codeHead -and $parsed.envelope -ceq 'small-v1') {$result=$reply}
  }
} catch {
  $result='STOP'
} finally {
  $held=$null
  Remove-Item Env:GEMINI_API_KEY -ErrorAction SilentlyContinue
  if ($entered) {try {Pop-Location -ErrorAction Stop} catch {$result='STOP'}}
}
$result
