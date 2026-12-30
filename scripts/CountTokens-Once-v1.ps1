# Isolated single-shot countTokens launcher (Item 52). OFFLINE ONLY elsewhere.
# Default -Mode Preflight makes ZERO API calls, reads NO keys/.env, and creates NO marker.
# Even -Mode MeasureOnce requires separate explicit owner authorization and interactive confirmation.
# A countTokens result is NOT a billable-input ceiling, does NOT unlock small-v1, and does NOT touch LEDGER/ANCHOR.
param(
  [ValidateSet('Preflight','MeasureOnce')]
  [string]$Mode = 'Preflight',
  [switch]$PromptKey
)
$entered=$false
$held=$null
$sec=$null
$keyPlain=$null
$result='STOP'
try {
$ErrorActionPreference='Stop'
$held=$env:GEMINI_API_KEY
Remove-Item Env:GEMINI_API_KEY -ErrorAction SilentlyContinue
$OutputEncoding=[Text.Encoding]::ASCII
$root='C:/Users/VisMed/orca/workspaces/十席量化模擬交易台/chiton'
$py='C:/Users/VisMed/orca/workspaces/十席量化模擬交易台/chiton/.venv/Scripts/python.exe'
$codeHead='467ef3057bf6eae219b9b7033e56c489025d5041'
$confirmPhrase='COUNT_TOKENS e5e8a018caf50d28'
$blockedEnvVars=@(
  'PYTHONPATH','PYTHONHOME','PYTHONSTARTUP','PYTHONUSERBASE','PYTHONINSPECT',
  'SSLKEYLOGFILE','SSL_CERT_FILE','SSL_CERT_DIR',
  'REQUESTS_CA_BUNDLE','CURL_CA_BUNDLE','NODE_EXTRA_CA_CERTS',
  'HTTPS_PROXY','HTTP_PROXY','ALL_PROXY','NO_PROXY',
  'https_proxy','http_proxy','all_proxy','no_proxy'
)
function Assert-LauncherContext {
  if ((Get-Item -Force -LiteralPath "$root/.git").CreationTimeUtc.Ticks -ne 639330056787145438) {throw 'worktree mismatch'}
  foreach ($v in $blockedEnvVars) {
    if ([Environment]::GetEnvironmentVariable($v)) {throw 'unsafe env override'}
  }
}
$code=@'
import sys, os, re, json, stat, hashlib, subprocess, types
from pathlib import Path

def require(ok):
    if not ok: raise ValueError()

def _has_unc_prefix(raw_str):
    return type(raw_str) is str and raw_str.startswith(('\\\\','//'))

def run():
    global stage
    key = None
    try:
        stage='runtime-check'
        require(sys.version_info[:3]==(3,13,14))
        root=Path.cwd()
        require(root==Path(sys.argv[-1]))
        code_head='467ef3057bf6eae219b9b7033e56c489025d5041'
        branch='feat/gate-d-counttokens-launcher'
        pins={
            '__init__.py': '15b80becb3cdd283288243a6597f0c4ba04801abc41911b1c192688c6bbcf677',
            'research/__init__.py': 'caf45ab58a535104c9af92ce4e48c9b0fd047fd21cb3513963efdcc73cd35b9a',
            'research/common.py': 'b03d8553063c6718bf6677e66f27b6b93db5fb2f601f0201e32402f965c9e7b6',
            'subscription.py': '838c2492cbf852644dc14c9d2901a2cb77c167ce24b0f5390f42927ade061fb6',
            'neon_budget.py': '2d0bb9f2685056c3165396aaa5b854dbf6f0b3bb9c43c1797e2774faea7ddbb1',
            'neon.py': '8bfe6393f21249b348cfa3ba869b06d43a5191e97a2928ac7b02ae40b254ad0f',
            'neon_count_tokens.py': 'f3aa0969b4409a018c1eb4f62d1d6785b32f66a54aa5df42451dca26fa32dd93',
            'neon-v1.json': 'e1be352a9c976f9b016d2c25d050c1d9ee1e8426da825fe3bdb9683b6be4fe90',
            'neon-small-v1.json': 'e6557dcba7dec9b38721b5c5f7dc01901a568853c77141479b2750a974d2ca0c',
        }
        def git(*args):
            env={k:os.environ[k] for k in ('SYSTEMROOT','WINDIR','TEMP','TMP','PATH','USERPROFILE') if k in os.environ}
            env.update(GIT_OPTIONAL_LOCKS='0',GIT_NO_LAZY_FETCH='1',GIT_NO_REPLACE_OBJECTS='1')
            return subprocess.check_output(['C:/Program Files/Git/cmd/git.exe','-c','core.fsmonitor=false',*args],
                env=env,stdin=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=15)
        def read_local_key():
            path=root/'.env'
            require(not _has_unc_prefix(str(path)))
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
            git('diff','--quiet',code_head,head_now,'--',*[f'tenseat/{name}' for name in pins])
            files={}
            for name,pin in pins.items():
                path=root/'tenseat'/name
                info=path.lstat()
                require(stat.S_ISREG(info.st_mode) and info.st_nlink==1 and
                        not info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
                require(path.resolve()==path)
                data=path.read_bytes().replace(b'\r\n',b'\n')
                require(hashlib.sha256(data).hexdigest()==pin)
                files[name]=data
            return head_now, files
        # Extract & clear any env key immediately so preflight never holds secrets.
        env_key = os.environ.pop('GEMINI_API_KEY', None)
        action = sys.argv[1]
        if action == 'check':
            require(env_key is None)
        stage='source-pin'
        head_now, files = validate()
        # Only execute pinned in-memory source. No project path on sys.path (immune to stale pyc).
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
        from tenseat import neon_budget as b, neon_count_tokens as ct
        from tenseat.research.common import canonical
        require(Path(ct.__file__).resolve()==root/'tenseat/neon_count_tokens.py')
        stage='env-check'
        b.assert_safe_env_overrides()
        stage='runtime-namespace'
        ns_info=b.require_expected_msix_namespace()
        stage='fingerprint'
        fp=ct.fingerprint()
        require(fp['model']=='models/gemini-4-neon')
        require(fp['endpoint_host']=='generativelanguage.googleapis.com')
        require(fp['endpoint_path']=='/v1beta/models/gemini-4-neon:countTokens')
        require('?' not in fp['endpoint_path'] and 'key=' not in fp['endpoint_path'].lower())
        require(fp['request_hash']==ct.EXPECTED_REQUEST_HASH)
        require(fp['wire_bytes']==1990 and fp['wire_hash']==ct.EXPECTED_WIRE_HASH)
        require(fp['ct_bytes']==2048 and fp['ct_hash']==ct.EXPECTED_CT_HASH)
        stage='path-safety'
        out=Path('C:/Users/VisMed/AppData/Local/gate-d-counttokens-v2-once')
        state=out/'state.json'
        require(not _has_unc_prefix(str(out)) and not _has_unc_prefix(str(state)))
        ct._check_raw_windows_path(str(out))
        ct._check_raw_windows_path(str(state))
        require(out.parent.is_dir() and not out.exists())
        for p in (b.LEDGER,b.ANCHOR,out,out.parent):
            require(not _has_unc_prefix(str(p)) and not b._has_link_component(p))
        require(not any(x.name.casefold().startswith(out.name.casefold()) for x in out.parent.iterdir()))
        if action=='check':
            print('PREFLIGHT_OK POST=0 MODE=COUNT_TOKENS_ONLY CT_HASH='+fp['ct_hash'])
            return
        require(action=='measure' and sys.argv[2]=='COUNT_TOKENS e5e8a018caf50d28' and sys.argv[3]==code_head)
        key_source_mode=sys.argv[4] if len(sys.argv)==6 else ''
        require(key_source_mode in ('AUTO','PROMPT_ONLY'))
        stage='recheck-source'
        b.assert_safe_env_overrides()
        head_recheck, files_recheck = validate()
        require(head_recheck==head_now and files_recheck==files)
        stage='key-load'
        if key_source_mode=='PROMPT_ONLY':
            require(bool(env_key))
            key_source='PROMPT'
            key=env_key
            env_key=None
        elif env_key:
            key_source='ENV'
            key=env_key
            env_key=None
        else:
            key_source='DOTENV'
            key=read_local_key()
        require(re.fullmatch('[A-Za-z0-9._-]{20,256}',key))
        built=ct.build_fixed_request()
        require(key.encode('utf-8') not in built['data'])
        stage='evidence'
        require(not _has_unc_prefix(str(out)) and not b._has_link_component(out) and not b._has_link_component(out.parent))
        out.mkdir()
        ct._check_state_path_safe(state)
        stage='measure-or-unknown'
        res=ct.measure_count_tokens(
            state_path=state,
            mode='live',
            enabled=True,
            owner_approval=True,
            verified_plan=ct.PLAN_VERSION,
            verified_ct_hash=ct.EXPECTED_CT_HASH,
            api_key=key,
        )
        disk_state=ct.read_state(state)
        state_finalized=bool(isinstance(disk_state,dict) and disk_state.get('phase')=='FINAL')
        transport=res.get('transport')
        if transport=='RESPONSE_RECEIVED':
            req_outcome='CONFIRMED_RESPONSE_RECEIVED'
        elif transport=='NOT_SENT':
            req_outcome='NOT_SENT'
        else:
            req_outcome='UNKNOWN_0_OR_1'
        summary={
            'schema': ct.SCHEMA,
            'mode': 'COUNT_TOKENS_ONLY',
            'code_head': code_head,
            'runner_head': head_now,
            'key_source': key_source,
            'runtime_namespace': ns_info,
            'request_hash': fp['request_hash'],
            'wire_bytes': fp['wire_bytes'],
            'wire_hash': fp['wire_hash'],
            'ct_bytes': fp['ct_bytes'],
            'ct_hash': fp['ct_hash'],
            'status': res.get('status'),
            'measurement_valid': bool(res.get('measurement_valid')),
            'state_finalized': state_finalized,
            'error': res.get('error'),
            'transport': transport,
            'request_outcome': req_outcome,
            'http_version': res.get('http_version'),
            'http_status': res.get('http_status'),
            'framing_code': res.get('framing_code'),
            'response_bytes': res.get('response_bytes'),
            'elapsed_ms': res.get('elapsed_ms'),
            'truncated': res.get('truncated', False),
            'total_tokens': res.get('total_tokens'),
            'cached_content_token_count': res.get('cached_content_token_count'),
            'unexpected_cached_tokens': res.get('unexpected_cached_tokens'),
            'meets_or_exceeds_current_cache_floor_4096': res.get('meets_or_exceeds_current_cache_floor_4096'),
            'exceeds_prototype_input_assumption_8192': res.get('exceeds_prototype_input_assumption_8192'),
            'measurement_only': True,
            'billing_guarantee': False,
            'authorizes_generation': False,
            'small_v1_unlocked': False,
            'old_unknown_hold_untouched': True,
        }
        rendered=canonical(summary)
        require(key not in rendered and len(rendered.encode('utf-8'))<=4096)
        with (out/'summary.json').open('x',encoding='utf-8') as f:
            f.write(rendered)
            f.flush()
            os.fsync(f.fileno())
        print(rendered)
        if res.get('status')=='MEASURED':
            return
        raise SystemExit(2)
    finally:
        key=None
        env_key=None
        os.environ.pop('GEMINI_API_KEY',None)

stage='preflight'
try:
    run()
except SystemExit:
    raise
except Exception:
    print('STOP '+stage+' NO RETRY')
    raise SystemExit(1) from None
'@
Push-Location -LiteralPath $root
  $entered=$true
  Assert-LauncherContext
  $pre=$code | & $py -I -B -S - check $root 2>$null
  if ($LASTEXITCODE -ne 0 -or $pre -cne 'PREFLIGHT_OK POST=0 MODE=COUNT_TOKENS_ONLY CT_HASH=e5e8a018caf50d289ae26b8d841073a69fbd8851037588e577f0a088043706d2') {
    if (($pre -is [string]) -and ($pre -cmatch '\ASTOP [a-z0-9_-]{1,32} NO RETRY\z')) {$result=$pre}
    throw 'preflight blocked'
  }
  if ($Mode -ceq 'Preflight') {
    $result=$pre
  } else {
    Write-Host '單次 countTokens 量測包裝（非生成、不解鎖 small-v1、不動舊 e581 4,730,112 + 10,000）。'
    Write-Host '僅限原機 Windows。未獲獨立覆核 PASS 與持有人單獨執行授權前請按 Enter 停止。'
    Write-Host 'AI Studio 免費條文僅載於舊名 GetTokens；量測值非供應商保證之計費輸入上界。'
    $answer=Read-Host '僅在明確授權執行一次固定 countTokens 量測時輸入 COUNT_TOKENS e5e8a018caf50d28（否則按 Enter 停止）'
    if ($answer -cne $confirmPhrase) {throw 'not confirmed'}
    Assert-LauncherContext
    $keySourceMode='AUTO'
    if ($PromptKey) {
      $keySourceMode='PROMPT_ONLY'
      $held=$null
      $sec=Read-Host 'API key (hidden input)' -AsSecureString
      if ($null -eq $sec) {throw 'empty prompt key'}
      $keyPlain=[System.Net.NetworkCredential]::new('',$sec).Password
      $sec.Dispose()
      $sec=$null
      if ([string]::IsNullOrWhiteSpace($keyPlain) -or ($keyPlain -cnotmatch '\A[A-Za-z0-9._-]{20,256}\z')) {
        $keyPlain=$null
        throw 'invalid prompt key'
      }
      $held=$keyPlain
      $keyPlain=$null
      Assert-LauncherContext
    }
    if ($held) {$env:GEMINI_API_KEY=$held}
    $reply=$code | & $py -I -B -S - measure $answer $codeHead $keySourceMode $root 2>$null
    if (($LASTEXITCODE -in 0,2) -and ($reply -is [string]) -and $reply.Length -le 4096 -and $reply.StartsWith('{')) {
      $parsed=$reply | ConvertFrom-Json
      if ($parsed.code_head -ceq $codeHead -and $parsed.mode -ceq 'COUNT_TOKENS_ONLY' -and $parsed.ct_hash -ceq 'e5e8a018caf50d289ae26b8d841073a69fbd8851037588e577f0a088043706d2') {$result=$reply}
    } elseif (($reply -is [string]) -and ($reply -cmatch '\ASTOP [a-z0-9_-]{1,32} NO RETRY\z')) {
      $result=$reply
    }
  }
} catch {
  if ($result -cnotmatch '\ASTOP [a-z0-9_-]{1,32} NO RETRY\z') {$result='STOP'}
} finally {
  if ($sec) {try {$sec.Dispose()} catch {}; $sec=$null}
  $keyPlain=$null
  $held=$null
  Remove-Item Env:GEMINI_API_KEY -ErrorAction SilentlyContinue
  if ($entered) {try {Pop-Location -ErrorAction Stop} catch {$result='STOP'}}
}
$result
