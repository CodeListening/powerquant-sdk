#requires -Version 5.1
<#
  R13sdk-E: 隔离安装导出 + 四格兼容 fail-closed 验证。
  真实模式：四格直接打对应真实桌面/CLI 服务（仅经字节透传计数观测器），记录真实包与 exe SHA-256；
            bad_v/未知码等人工异常只在 -SelfTest 夹具分支运行，绝不冒充真实四格。
  -SelfTest：用最小假包/假服务自检安装、根导出、fail-closed 与 compat_real_cells_and_artifact_hash。
  不联网（pip/npm 均 --offline/--no-index，npm --no-audit）、不打印凭据；每格独立 POWERQUANT_DATA_DIR。
#>
[CmdletBinding()]
param(
  [string]$RepoRoot, [string]$PythonWheel, [string]$TsTgz,
  [string]$OldWheel, [string]$OldTgz, [string]$NewService, [string]$OldService,
  [string]$OutDir, [switch]$SelfTest,
  [Parameter(DontShow)][string]$SelfCase = ''
)
$ErrorActionPreference = 'Stop'
if (-not $RepoRoot) { $RepoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path }

function Die([string]$stage, [string]$msg) { Write-Output "BLOCKED: $stage $msg"; exit 1 }
function Fail([string]$stage, [string]$msg) { Write-Output "FAIL: $stage $msg"; exit 1 }
function Say([string]$line) { Write-Host $line }
function Write-Utf8([string]$path, [string]$text) {
  [System.IO.File]::WriteAllText($path, $text, (New-Object System.Text.UTF8Encoding $false))
}
function Need-File([string]$p, [string]$stage) {
  if (-not $p -or -not (Test-Path -LiteralPath $p -PathType Leaf)) { Die $stage "missing file: $p" }
  return (Resolve-Path -LiteralPath $p).Path
}
function Resolve-Service([string]$p, [string]$stage) {
  if (-not $p) { Die $stage 'missing service' }
  if ((Test-Path -LiteralPath $p -PathType Leaf) -and $p -match '\.exe$') {
    return (Resolve-Path -LiteralPath $p).Path
  }
  if (Test-Path -LiteralPath $p -PathType Container) {
    $cand = Join-Path $p 'powerquant-cli.exe'
    if (Test-Path -LiteralPath $cand -PathType Leaf) { return (Resolve-Path -LiteralPath $cand).Path }
  }
  Die $stage "service exe not found: $p"
}
function Invoke-Native([string]$exe, [string[]]$cmdArgs) {
  $old = $ErrorActionPreference
  $ErrorActionPreference = 'Continue'
  try {
    $lines = @(& $exe @cmdArgs 2>&1 | ForEach-Object { [string]$_ })
    $code = $LASTEXITCODE
  } finally { $ErrorActionPreference = $old }
  if ($null -eq $code) { $code = 1 }
  return @{ code = [int]$code; out = ($lines -join "`n") }
}
function Run-Check([string]$stage, [string]$exe, [string[]]$cmdArgs, [string]$pattern) {
  $r = Invoke-Native $exe $cmdArgs
  $out = $r.out
  if ($r.code -ne 0) {
    $first = ($out -split "`r?`n" | Where-Object { $_ } | Select-Object -First 1)
    Fail $stage "exit=$($r.code) $first"
  }
  if ($pattern -and $out -notmatch $pattern) { Fail $stage "missing evidence /$pattern/ out=$($out.Substring(0,[Math]::Min(200,$out.Length)))" }
  return $out
}
function Run-Child([string[]]$cmdArgs, [int]$timeoutMs = 240000) {
  $psi = New-Object System.Diagnostics.ProcessStartInfo
  $psi.FileName = (Get-Process -Id $PID).Path
  $all = @('-NoProfile','-File',$PSCommandPath) + $cmdArgs
  $psi.Arguments = (($all | ForEach-Object {
    if ($_ -match '[\s"]') { '"' + (($_ -replace '(\\+)"','$1$1\"') -replace '(\\+)$','$1$1') + '"' } else { $_ }
  }) -join ' ')
  $psi.UseShellExecute = $false
  $psi.RedirectStandardOutput = $true
  $psi.RedirectStandardError = $true
  $psi.CreateNoWindow = $true
  $p = [System.Diagnostics.Process]::Start($psi)
  $so = $p.StandardOutput.ReadToEndAsync()
  $se = $p.StandardError.ReadToEndAsync()
  if (-not $p.WaitForExit($timeoutMs)) {
    try { & taskkill.exe /PID $p.Id /T /F 2>&1 | Out-Null } catch {}
    try { $p.Kill() } catch {}
    $p.WaitForExit(10000) | Out-Null
    return @{ code = -1; out = "CHILD_TIMEOUT after $timeoutMs ms" }
  }
  return @{ code = $p.ExitCode; out = (($so.Result + "`n" + $se.Result).Trim()) }
}
function Require-Inputs([bool]$fake) {
  foreach ($pair in @(
    @('PythonWheel',$PythonWheel), @('TsTgz',$TsTgz), @('OldWheel',$OldWheel),
    @('OldTgz',$OldTgz), @('NewService',$NewService), @('OldService',$OldService), @('OutDir',$OutDir)
  )) {
    if (-not $pair[1]) { Die 'PARAM' "missing -$($pair[0])" }
  }
  $script:PyNewWheel = Need-File $PythonWheel 'MISSING_PY_NEW'
  $script:TsNewTgz   = Need-File $TsTgz 'MISSING_TS_NEW'
  $script:PyOldWheel = Need-File $OldWheel 'MISSING_PY_OLD'
  $script:TsOldTgz   = Need-File $OldTgz 'MISSING_TS_OLD'
  if ($fake) {
    $script:SvcNew = Need-File $NewService 'MISSING_SVC_NEW'
    $script:SvcOld = Need-File $OldService 'MISSING_SVC_OLD'
  } else {
    $script:SvcNew = Resolve-Service $NewService 'MISSING_SVC_NEW'
    $script:SvcOld = Resolve-Service $OldService 'MISSING_SVC_OLD'
  }
  New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
  $script:OutDirAbs = (Resolve-Path -LiteralPath $OutDir).Path
}

# 摘要映射唯一入口：PY 格绑 wheel SHA，TS 格绑 tgz SHA（自检直接测本函数）。
function Get-CellPkgSha([string]$lang, [string]$pySha, [string]$tsSha) {
  if ($lang -eq 'py') { return $pySha }
  if ($lang -eq 'ts') { return $tsSha }
  throw "ARTIFACT_HASH unknown lang=$lang"
}
# 真实四格证据门禁：四格齐全、SHA 与包/CLI 匹配、非合成、真实用例数达标；失败 throw 供自检断言。
function Assert-CellEvidence([array]$records, [hashtable]$expected) {
  $names = @($expected.Keys)
  if (@($records).Count -ne $names.Count) { throw "REAL_CELLS count=$(@($records).Count) expected=$($names.Count)" }
  foreach ($n in $names) {
    $r = @($records | Where-Object { $_.cell -eq $n })
    if ($r.Count -ne 1) { throw "REAL_CELLS missing/duplicate cell $n" }
    $e = $expected[$n]; $x = $r[0]
    if ($x.lang -ne $e.lang) { throw "REAL_CELLS $n lang mismatch" }
    if ($x.pkg_sha256 -ne (Get-CellPkgSha $x.lang $e.py_sha $e.ts_sha)) {
      throw "ARTIFACT_HASH $n pkg_sha256 mismatch"
    }
    if (-not $x.svc_sha256 -or $x.svc_sha256 -ne $e.svc_sha256) { throw "ARTIFACT_HASH $n exe_sha256 mismatch" }
    if ($x.synthetic -or $x.real_cases -lt 4) { throw "REAL_CELLS $n synthetic or insufficient evidence" }
  }
}

# ---- embedded probes / driver ----
$PY_PROBE = @'
import asyncio, sys
import powerquant as pq

REQUIRED = ["PQClient","ClientConfig","Strategy","PQError","CommandError","GateDenied",
  "SubscriptionLimitError","UnsupportedFeature","ProtocolError","Req","Rsp","Event",
  "PlaceReceipt","MdPermissionSummary","MdPermissionPolicyView","__version__"]
LEGACY = ["BarGenerator","ClientOrderIdGenerator","build_hello_params","validate_filter","ws_subprotocols","parse_frame"]

def exports():
    missing = [s for s in REQUIRED if not hasattr(pq, s)]
    bad = [s for s in LEGACY if s in getattr(pq, "__all__", []) or hasattr(pq, s)]
    inh = [issubclass(pq.GateDenied, pq.CommandError), issubclass(pq.SubscriptionLimitError, pq.CommandError),
           issubclass(pq.UnsupportedFeature, pq.CommandError), issubclass(pq.ProtocolError, pq.CommandError)]
    assert not missing and not bad and all(inh), f"exports missing={missing} legacy={bad} inherit={inh}"
    print("EXPORTS OK version=%s all=%d" % (pq.__version__, len(pq.__all__)))

async def compat(url, token):
    # 仅 SelfTest 假服务夹具分支使用，输出显式标 SYNTH。
    def cli(case):
        return pq.PQClient(pq.ClientConfig(ws_url="ws://127.0.0.1/ignored",
            rest_base=url.rstrip("/") + "/case/" + case, token=token))
    ok = []
    b = await cli("missing_meta").get_bars("600519.SH", "D1", channel="md:stock1:default")
    meta = b.get("meta") or {}
    assert set(meta) == {"source","actual_begin_ts","actual_end_ts","gaps","remote"}, "meta keys"
    ok.append("missing_meta")
    async def err(case, fn, check):
        try: await fn()
        except pq.CommandError as e:
            assert check(e), f"{case}: code={e.code} msg={e.message}"
            ok.append(case)
        else: raise AssertionError(case + ": no error")
    await err("version_hint", cli("version_hint").get_md_permission_policy,
        lambda e: e.code == "malformed" and ("版本" in (e.message or "") or "未知命令" in (e.message or "")))
    await err("unknown_cmd", cli("unknown_cmd").get_md_permission_policy,
        lambda e: e.code == "malformed" and "未知命令" in (e.message or ""))
    await err("unknown_code", lambda: cli("unknown_code").get_bars("600519.SH","D1",channel="md:stock1:default"),
        lambda e: type(e) is pq.CommandError and e.code == "future_gate_v9" and getattr(e,"details",None)=={"x":1})
    await err("bad_v", cli("bad_v").get_md_permission_policy,
        lambda e: e.code == "malformed" and ("v 非 1" in (e.message or "") or "v=1" in (e.message or "")))
    d = await cli("empty_auth").discover()
    assert d.accounts == [] and d.channels == [] and d["permissions"].get("permission") == "readonly", "empty_auth"
    ok.append("empty_auth")
    await err("reject_no_resend", cli("reject_no_resend").get_md_permission_policy,
        lambda e: e.code == "malformed")
    for k in ok: print("SYNTH CASE %s OK" % k)

async def real(url, token):
    # 真模式：全部应答来自真实桌面服务（url 为字节透传观测器），无任何本地合成包络。
    import json, uuid, urllib.request, urllib.error
    base = url.rstrip("/")
    def mk(t):
        return pq.PQClient(pq.ClientConfig(ws_url="ws://127.0.0.1/ignored", rest_base=base, token=t))
    out = []
    d = await mk(token).discover()
    assert isinstance(d.accounts, list) and isinstance(d.channels, list) and isinstance(d.permissions, dict), "discover shape"
    out.append("discover")
    try:
        await mk("").discover()
        raise AssertionError("empty_auth: unauthenticated discover succeeded")
    except pq.CommandError as e:
        assert e.code in ("unauthorized", "forbidden"), "empty_auth code=%s" % e.code
    out.append("empty_auth")
    try:
        await mk(token).get_md_permission_policy()
    except pq.CommandError as e:
        assert not isinstance(e, pq.ProtocolError) and e.code in ("unreachable", "forbidden", "unauthorized"), "policy code=%s" % e.code
    out.append("supported_cmd")
    marker = "pqnr_" + uuid.uuid4().hex
    req = urllib.request.Request(base + "/api/v1/cmd",
        data=json.dumps({"v":1,"req_id":marker,"cmd":"pq_compat_noop_v9","params":{}}).encode(),
        headers={"Content-Type":"application/json","Authorization":"Bearer "+token})
    try:
        with urllib.request.urlopen(req, timeout=15) as r: env = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        env = json.loads(e.read().decode())
    assert env.get("ok") is False and (env.get("error") or {}).get("code"), "expected real rejection: %r" % (env,)
    print("REAL_MARKER %s" % marker)
    out.append("reject_once")
    for k in out: print("REAL CASE %s OK" % k)

if __name__ == "__main__":
    if sys.argv[1:] == ["--exports"]: exports()
    elif sys.argv[1:2] == ["--real"]: asyncio.run(real(sys.argv[2], sys.argv[3]))
    else: asyncio.run(compat(sys.argv[1], sys.argv[2]))
'@

$TS_PROBE = @'
import * as root from 'powerquant';
const REQ = ["VERSION","PQClient","PQError","CommandError","GateDeniedError","SubscriptionLimitError",
  "UnsupportedFeatureError","ProtocolError","Strategy","PlaceOrderInconsistentError","UnknownOutcomeError",
  "PlaceOrderError","SyncInconsistentError","InconsistentStateError","ChannelRequiredError"];
const LEGACY = ["BarGenerator","createClientOrderIdGenerator","buildHelloParams","parseFrame","ERROR_CODES"];
function exports() {
  const missing = REQ.filter(k => !(k in root));
  const bad = LEGACY.filter(k => k in root);
  const inh = [root.GateDeniedError, root.SubscriptionLimitError, root.UnsupportedFeatureError, root.ProtocolError]
    .every(C => C.prototype instanceof root.CommandError);
  if (missing.length || bad.length || !inh) throw new Error("exports missing="+missing+" legacy="+bad+" inherit="+inh);
  console.log("EXPORTS OK version=" + root.VERSION + " keys=" + Object.keys(root).length);
}
async function compat(url, token) {
  const cli = (c) => new root.PQClient({ baseUrl: url.replace(/\/$/,"") + "/case/" + c, token });
  const ok = [];
  const b = await cli("missing_meta").getBars("600519.SH","D1",{channel:"md:stock1:default"});
  const meta = b.meta || {};
  if (JSON.stringify(Object.keys(meta).sort()) !== JSON.stringify(["actual_begin_ts","actual_end_ts","gaps","remote","source"]))
    throw new Error("missing_meta: keys=" + Object.keys(meta));
  ok.push("missing_meta");
  async function err(c, fn, check) {
    try { await fn(); } catch (e) {
      if (!(e instanceof root.CommandError) || !check(e)) throw new Error(c + ": " + (e && e.code) + " " + (e && e.message));
      ok.push(c);
      return;
    }
    throw new Error(c + ": no error");
  }
  await err("version_hint", () => cli("version_hint").getMdPermissionPolicy(),
    e => e.code==="malformed" && /版本|未知命令/.test(e.message||""));
  await err("unknown_cmd", () => cli("unknown_cmd").getMdPermissionPolicy(),
    e => e.code==="malformed" && String(e.message||"").includes("未知命令"));
  await err("unknown_code", () => cli("unknown_code").getBars("600519.SH","D1",{channel:"md:stock1:default"}),
    e => e.constructor===root.CommandError && e.code==="future_gate_v9" && e.details && e.details.x===1);
  await err("bad_v", () => cli("bad_v").getMdPermissionPolicy(),
    e => e.code==="malformed" && /v=1|v 非 1/.test(e.message||""));
  const d = await cli("empty_auth").discover();
  if (d.accounts.length || d.channels.length || d.permissions.permission!=="readonly") throw new Error("empty_auth");
  ok.push("empty_auth");
  await err("reject_no_resend", () => cli("reject_no_resend").getMdPermissionPolicy(), e => e.code==="malformed");
  for (const k of ok) console.log("SYNTH CASE " + k + " OK");
}
async function real(url, token) {
  const base = url.replace(/\/$/, "");
  const mk = (t) => new root.PQClient({ baseUrl: base, token: t });
  const out = [];
  const d = await mk(token).discover();
  if (!Array.isArray(d.accounts) || !Array.isArray(d.channels) || !d.permissions || typeof d.permissions !== "object")
    throw new Error("discover shape");
  out.push("discover");
  try { await mk("").discover(); throw new Error("empty_auth: unauthenticated discover succeeded"); }
  catch (e) { if (!(e instanceof root.CommandError) || !["unauthorized","forbidden"].includes(e.code)) throw e; }
  out.push("empty_auth");
  try { await mk(token).getMdPermissionPolicy(); }
  catch (e) {
    if (e instanceof root.ProtocolError || !(e instanceof root.CommandError) || !["unreachable","forbidden","unauthorized"].includes(e.code)) throw e;
  }
  out.push("supported_cmd");
  const marker = "pqnr_" + globalThis.crypto.randomUUID().replace(/-/g, "");
  const r = await fetch(base + "/api/v1/cmd", { method: "POST",
    headers: { "Content-Type": "application/json", "Authorization": "Bearer " + token },
    body: JSON.stringify({ v: 1, req_id: marker, cmd: "pq_compat_noop_v9", params: {} }) });
  const env = await r.json();
  if (!env || env.ok !== false || !env.error || !env.error.code)
    throw new Error("expected real rejection: " + JSON.stringify(env));
  console.log("REAL_MARKER " + marker);
  out.push("reject_once");
  for (const k of out) console.log("REAL CASE " + k + " OK");
}
if (process.argv[2] === "--exports") exports();
else if (process.argv[2] === "--real") await real(process.argv[3], process.argv[4]);
else await compat(process.argv[2], process.argv[3]);
'@

$DRIVER = @'
import { spawn } from "node:child_process";
import { createServer } from "node:http";
import { existsSync, mkdirSync } from "node:fs";
import { delimiter, dirname, join } from "node:path";
import { pathToFileURL } from "node:url";

// 全异步 driver：事件循环内绝不 spawnSync；子进程超时 kill 树 + 等待回收。
const a = Object.fromEntries(process.argv.slice(2).map((s,i,all)=> s.startsWith("--") ? [s.slice(2), all[i+1]] : null).filter(Boolean));
const FAKE = a.fake === "1";
const DATA = a.data;
mkdirSync(DATA, { recursive: true });

const freePort = () => new Promise((resolve, reject) => {
  const s = createServer();
  s.once("error", reject);
  s.listen(0, "127.0.0.1", () => { const p = s.address().port; s.close(() => resolve(p)); });
});
const killTree = (cp) => {
  if (!cp || cp.exitCode !== null || cp.signalCode) return;
  try { spawn("taskkill.exe", ["/PID", String(cp.pid), "/T", "/F"], { stdio: "ignore" }).unref(); } catch {}
  try { cp.kill("SIGKILL"); } catch {}
};
const runAsync = (cmd, args, opts = {}) => new Promise((resolve) => {
  const timeoutMs = opts.timeoutMs || 30000;
  const cp = spawn(cmd, args, { cwd: opts.cwd, env: opts.env || process.env, stdio: ["ignore","pipe","pipe"] });
  let stdout = "", stderr = "", done = false;
  const finish = (r) => { if (!done) { done = true; clearTimeout(t); resolve(r); } };
  const t = setTimeout(() => {
    killTree(cp);
    setTimeout(() => finish({ status: -1, stdout, stderr: stderr + " TIMEOUT" }), 2000).unref();
  }, timeoutMs);
  cp.stdout.on("data", d => stdout += d);
  cp.stderr.on("data", d => stderr += d);
  cp.on("error", e => finish({ status: -1, stdout, stderr: stderr + String(e) }));
  cp.on("close", code => finish({ status: code, stdout, stderr }));
});
const stopChild = async (cp) => {
  if (!cp || cp.exitCode !== null || cp.signalCode) return;
  const exited = new Promise(r => cp.once("close", () => r()));
  try { cp.kill(); } catch {}
  const timer = setTimeout(() => killTree(cp), 4000);
  await Promise.race([exited, new Promise(r => setTimeout(r, 8000))]);
  clearTimeout(timer);
};
const waitHttp = async (url, ms = 30000) => {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    try { const r = await fetch(url); if (r.ok) return true; } catch {}
    await new Promise(r => setTimeout(r, 250));
  }
  return false;
};

let child = null, stub = null, server = null;
try {
  const SVC_PORT = await freePort();
  const PORT = await freePort();
  const BASE = `http://127.0.0.1:${SVC_PORT}`;
  const env = { ...process.env, POWERQUANT_DATA_DIR: DATA, PQ_ACCOUNTS_STUB_ALLOW_HTTP: "1",
                PATH: `${dirname(a.svc)}${delimiter}${process.env.PATH || ""}` };
  const reqIds = new Map();
  const counts = {};
  let token = "", obsUrl = `http://127.0.0.1:${PORT}`;

  if (FAKE) {
    child = spawn(process.execPath, [a.svc, "serve", "--port", String(SVC_PORT)], { env, stdio: "ignore" });
    token = "pq-selftest-synthetic-ticket";
    // 夹具响应只在 FAKE SelfTest 分支存在，真实模式绝不挂载 /case。
    const CASES = {
      missing_meta: { ok:true, data:{ symbol:"600519.SH", period:"D1", actual_begin_ts:1765500000000, actual_end_ts:1765500000000, ts_convention:"end", bars:[{ts:1765500000000,close:1.5}], meta:{source:"memory",actual_begin_ts:1765500000000,actual_end_ts:1765500000000,gaps:[],remote:null} } },
      version_hint: { ok:false, error:{ code:"malformed", message:"未知命令 get_md_permission_policy；请确认桌面与 SDK 版本匹配" } },
      unknown_cmd: { ok:false, error:{ code:"malformed", message:"未知命令 pq_compat_unknown_v9" } },
      unknown_code: { ok:false, error:{ code:"future_gate_v9", message:"未来错误码", details:{x:1} } },
      bad_v: { ok:false, error:{ code:"malformed", message:"v 非 1" } },
      empty_auth: { ok:true, data:{ count:0, channels:[], accounts:[], permissions:{permission:"readonly",local_session:true,visible_scopes:[],accounts_visible:true} } },
      reject_no_resend: { ok:false, error:{ code:"malformed", message:"未知命令 get_md_permission_policy" } },
    };
    server = createServer((req, res) => {
      const u = new URL(req.url, "http://127.0.0.1");
      const send = (code, body) => { res.writeHead(code, {"Content-Type":"application/json"}); res.end(JSON.stringify(body)); };
      const m = u.pathname.match(/^\/case\/([a-z_]+)(\/.*)$/);
      if (!m) { fetch(`${BASE}${u.pathname}`).then(async r => send(r.status, await r.json())).catch(() => send(503, { ok:false })); return; }
      const c = m[1];
      counts[c] = (counts[c] || 0) + 1;
      let raw = "";
      req.on("data", d => raw += d);
      req.on("end", () => {
        const q = JSON.parse(raw || "{}");
        const isGet = m[2] === "/api/v1/discover";
        let body = isGet ? CASES.empty_auth : CASES[c];
        body = { v: c === "bad_v" ? 2 : 1, type: "rsp", req_id: isGet ? "-" : (q.req_id ?? "-"), cmd: isGet ? "discover" : (q.cmd ?? ""), ...body };
        send(200, body);
      });
    });
    await new Promise(r => server.listen(PORT, "127.0.0.1", r));
  } else {
    // 真实模式：账号桩 + 真实 CLI serve + 真登录建票 + 字节透传计数观测器（不生成任何应答）。
    let dir = dirname(a.svc), stubPath = "";
    while (dir && dir !== dirname(dir)) {
      const cand = join(dir, "ops", "e2e_auth_stub.mjs");
      if (!stubPath && existsSync(cand)) stubPath = cand;
      dir = dirname(dir);
    }
    if (!stubPath) throw new Error("BLOCKED: STUB_MISSING ops/e2e_auth_stub.mjs not found near service");
    const auth = await import(pathToFileURL(stubPath).href);
    // shortcut: e2e_auth_stub 固定监听 19701，端口占用时 fail-closed BLOCKED；桩支持随机端口参数后升级
    try { stub = await auth.startE2eAuthStub(DATA); }
    catch (e) { throw new Error("BLOCKED: STUB_START " + String(e.message || e)); }
    child = spawn(a.svc, ["serve", "--port", String(SVC_PORT)], { env, stdio: "ignore" });
    if (!await waitHttp(`${BASE}/health`, 30000)) throw new Error("BLOCKED: SERVICE_NOT_READY health timeout");
    try {
      const first = await auth.readFirstPartySession(DATA, SVC_PORT, 20000);
      await auth.e2ePlatformLogin(BASE, first);
    } catch (e) { throw new Error("BLOCKED: LOGIN_FAILED " + String(e.message || e).slice(0, 200)); }
    const id = "pq-compat-" + a.cell + "-" + String(Date.now() % 100000);
    const c = await runAsync(a.svc, ["token","create","--id",id,"--permission","readonly","--url",BASE], { env, timeoutMs: 20000 });
    if (c.status !== 0) throw new Error("BLOCKED: TOKEN_CREATE_FAILED exit=" + c.status);
    const s = await runAsync(a.svc, ["token","secret","--id",id,"--json","--url",BASE], { env, timeoutMs: 20000 });
    if (s.status !== 0) throw new Error("BLOCKED: TOKEN_SECRET_FAILED exit=" + s.status);
    try { token = JSON.parse(s.stdout.trim().split(/\r?\n/).pop()).token; } catch {}
    if (!token) throw new Error("BLOCKED: TOKEN_SECRET_EMPTY");

    server = createServer((req, res) => {
      const chunks = [];
      req.on("data", d => chunks.push(d));
      req.on("end", async () => {
        const raw = Buffer.concat(chunks);
        try { const j = JSON.parse(raw.toString("utf8") || "{}"); if (j.req_id) reqIds.set(j.req_id, (reqIds.get(j.req_id) || 0) + 1); } catch {}
        try {
          const headers = { ...req.headers, host: `127.0.0.1:${SVC_PORT}` };
          delete headers["content-length"]; delete headers["connection"]; delete headers["transfer-encoding"];
          const r = await fetch(`${BASE}${req.url}`, { method: req.method, headers, body: raw.length ? raw : undefined, redirect: "manual" });
          const buf = Buffer.from(await r.arrayBuffer());
          const h = {};
          r.headers.forEach((v, k) => { if (!["content-encoding","content-length","transfer-encoding","connection"].includes(k)) h[k] = v; });
          res.writeHead(r.status, h); res.end(buf);
        } catch (e) { res.writeHead(502); res.end(String(e)); }
      });
    });
    await new Promise(r => server.listen(PORT, "127.0.0.1", r));
    if (!await waitHttp(`${BASE}/health`, 5000)) throw new Error("BLOCKED: SERVICE_NOT_READY pre-probe");
  }

  const probeArgs = FAKE ? [a.probe, obsUrl, token] : [a.probe, "--real", obsUrl, token];
  const p = a.lang === "py"
    ? await runAsync(a.venv, probeArgs, { cwd: a.cwd, timeoutMs: 60000 })
    : await runAsync(process.execPath, probeArgs, { cwd: a.cwd, timeoutMs: 60000 });
  if (p.status !== 0) throw new Error("PROBE_FAILED " + String(p.stderr || p.stdout || "").trim().slice(-900).replace(/\r?\n/g, " | "));

  if (FAKE) {
    const lines = String(p.stdout).split(/\r?\n/).filter(l => l.startsWith("SYNTH CASE ") && l.endsWith(" OK"));
    for (const l of lines) console.log(l);
    if (lines.length < 7 || (counts["reject_no_resend"] || 0) !== 1) throw new Error("SYNTH_CASES_INCOMPLETE n=" + lines.length);
    console.log(`SERVICE OK mode=fake SYNTH_SUMMARY cases=${lines.length} reject_no_resend_n=${counts["reject_no_resend"]}`);
  } else {
    const lines = String(p.stdout).split(/\r?\n/).filter(l => l.startsWith("REAL CASE ") && l.endsWith(" OK"));
    for (const l of lines) console.log(l);
    const mk = String(p.stdout).match(/REAL_MARKER (\S+)/);
    if (lines.length < 4 || !mk) throw new Error("REAL_CASES_INCOMPLETE n=" + lines.length);
    const marker = mk[1];
    await new Promise(r => setTimeout(r, 300));
    const n = reqIds.get(marker) || 0;
    if (n !== 1) throw new Error("REJECT_RESEND req_id=" + marker + " n=" + n);
    console.log("NO_RESEND OK n=1");
    console.log(`SERVICE OK mode=real REAL_SUMMARY cases=${lines.length} reject_req_id_n=${n}`);
  }
} catch (e) {
  const msg = String(e.message || e).slice(0, 1200);
  if (msg.startsWith("BLOCKED:")) { console.log(msg); process.exitCode = 2; }
  else { console.log("DRIVER_FAIL " + msg); process.exitCode = 1; }
} finally {
  await stopChild(child);
  if (stub) { try { await stub.close(); } catch {} }
  if (server) { try { server.closeAllConnections && server.closeAllConnections(); } catch {} await new Promise(r => server.close(() => r())); }
}
process.exit(process.exitCode || 0);
'@

$FAKE_PKG_PY = @'
"""Minimal fake powerquant package for install/compat script self-test."""
__version__ = "__VERSION__"
class PQError(Exception): pass
class CommandError(PQError):
    def __init__(self, code, message, details=None):
        super().__init__(message); self.code=code; self.message=message; self.details=details
class GateDenied(CommandError): pass
class SubscriptionLimitError(CommandError): pass
class UnsupportedFeature(CommandError): pass
class ProtocolError(CommandError): pass
class PlaceOrderError(CommandError): pass
class PlaceOrderInconsistentError(PlaceOrderError): pass
class SyncInconsistentError(CommandError): pass
class InconsistentStateError(PQError): pass
class UnknownOutcome(CommandError): pass
class ChannelRequiredError(PQError): pass
class Req: pass
class Rsp: pass
class Event: pass
class PlaceReceipt: pass
class MdPermissionSummary: pass
class MdPermissionPolicyView: pass
class ClientConfig:
    def __init__(self, ws_url=None, rest_base=None, token=None, **kw):
        self.rest_base = rest_base; self.token = token
class DiscoverResult(dict):
    @property
    def accounts(self): return self["accounts"]
    @property
    def channels(self): return self["channels"]
    @property
    def permissions(self): return self["permissions"]
class Strategy: pass
class PQClient:
    def __init__(self, config): self.cfg=config
    def _get(self, path):
        import json, urllib.request
        req = urllib.request.Request(self.cfg.rest_base.rstrip("/")+path,
            headers={"Authorization":"Bearer "+str(self.cfg.token or "")})
        with urllib.request.urlopen(req, timeout=10) as r: return json.loads(r.read().decode())
    def _cmd(self, cmd, params=None):
        import json, urllib.request
        body = json.dumps({"v":1,"req_id":"fake","cmd":cmd,"params":params or {}}).encode()
        req = urllib.request.Request(self.cfg.rest_base.rstrip("/")+"/api/v1/cmd", data=body,
            headers={"Content-Type":"application/json","Authorization":"Bearer "+str(self.cfg.token or "")})
        with urllib.request.urlopen(req, timeout=10) as r: return json.loads(r.read().decode())
    def _unwrap(self, env):
        if env.get("v") != 1: raise CommandError("malformed", "应答信封无效（v 非 1）")
        if not env.get("ok"):
            e = env.get("error") or {}; raise CommandError(e.get("code","malformed"), e.get("message",""), e.get("details"))
        return env.get("data")
    async def discover(self): return DiscoverResult(self._unwrap(self._get("/api/v1/discover")))
    async def get_bars(self, symbol, period="D1", *, channel=None, **kw):
        return self._unwrap(self._cmd("get_bars", {"symbol":symbol,"period":period,"channel":channel}))
    async def get_md_permission_policy(self): return self._unwrap(self._cmd("get_md_permission_policy", {}))
__all__ = ["PQClient","ClientConfig","Strategy","PQError","CommandError","GateDenied",
  "SubscriptionLimitError","UnsupportedFeature","ProtocolError","Req","Rsp","Event",
  "PlaceReceipt","PlaceOrderError","PlaceOrderInconsistentError","SyncInconsistentError",
  "InconsistentStateError","UnknownOutcome","ChannelRequiredError","MdPermissionSummary",
  "MdPermissionPolicyView"]
'@

$MK_FAKE_WHEEL = @'
import sys, zipfile
src, out, ver = sys.argv[1], sys.argv[2], sys.argv[3]
code = open(src, encoding="utf-8").read().replace("__VERSION__", ver)
di = "powerquant-%s.dist-info" % ver
files = {
  "powerquant/__init__.py": code,
  di + "/METADATA": "Metadata-Version: 2.1\nName: powerquant\nVersion: %s\n" % ver,
  di + "/WHEEL": "Wheel-Version: 1.0\nGenerator: selftest\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
  di + "/RECORD": "",
}
with zipfile.ZipFile(out, "w") as z:
    for k,v in files.items(): z.writestr(k, v)
'@

$MK_FAKE_TGZ = @'
import sys, tarfile
src_dir, out = sys.argv[1], sys.argv[2]
with tarfile.open(out, "w:gz", format=tarfile.PAX_FORMAT) as t:
    t.add(src_dir, arcname="package")
'@

$FAKE_TS_JS = @'
export const VERSION = "__VERSION__";
export class PQError extends Error {}
export class CommandError extends PQError {
  constructor(code, message, details=null){ super(message); this.code=code; this.message=message; this.details=details; }
}
export class GateDeniedError extends CommandError {}
export class SubscriptionLimitError extends CommandError {}
export class UnsupportedFeatureError extends CommandError {}
export class ProtocolError extends CommandError {}
export class PlaceOrderError extends CommandError {}
export class PlaceOrderInconsistentError extends PlaceOrderError {}
export class SyncInconsistentError extends CommandError {}
export class InconsistentStateError extends PQError {}
export class UnknownOutcomeError extends CommandError {}
export class ChannelRequiredError extends PQError {}
export class Strategy {}
export class PQClient {
  constructor(opts){ this.baseUrl=opts.baseUrl; this.token=opts.token; }
  async _get(path){ const r = await fetch(this.baseUrl.replace(/\/$/,"")+path,
    {headers:{"Authorization":"Bearer "+(this.token||"")}}); return r.json(); }
  async _cmd(cmd, params={}){ const r = await fetch(this.baseUrl.replace(/\/$/,"")+"/api/v1/cmd",
    {method:"POST", headers:{"Content-Type":"application/json","Authorization":"Bearer "+(this.token||"")},
     body:JSON.stringify({v:1,req_id:"fake",cmd,params})}); return r.json(); }
  _unwrap(env){ if(env.v!==1) throw new CommandError("malformed","应答信封版本非 v=1");
    if(!env.ok){ const e=env.error||{}; throw new CommandError(e.code||"malformed", e.message||"", e.details||null); }
    return env.data; }
  async discover(){ return this._unwrap(await this._get("/api/v1/discover")); }
  async getBars(symbol, period, opts){ return this._unwrap(await this._cmd("get_bars",{symbol,period,channel:opts?.channel})); }
  async getMdPermissionPolicy(){ return this._unwrap(await this._cmd("get_md_permission_policy",{})); }
}
'@

$FAKE_TS_DTS = @'
export declare const VERSION: string;
export declare class PQError extends Error {}
export declare class CommandError extends PQError { code: string; message: string; details: unknown; }
export declare class GateDeniedError extends CommandError {}
export declare class PQClient { constructor(opts: { baseUrl: string; token?: string }); discover(): Promise<any>; }
'@

$FAKE_SVC = @'
import { createServer } from "node:http";
const port = Number(process.argv[process.argv.indexOf("--port")+1] || 19799);
createServer((req,res)=>{ res.writeHead(200,{"Content-Type":"application/json"});
  res.end(JSON.stringify({ok:true,status:"selftest"})); }).listen(port,"127.0.0.1");
'@

# ---- install / export helpers ----
function Resolve-Npm {
  # 只用 npm.cmd（绝不用 npm.ps1，避免其内部 exit 终止宿主脚本）。
  $nodeCmd = Get-Command node.exe -ErrorAction SilentlyContinue
  if ($nodeCmd) {
    $sib = Join-Path (Split-Path -Parent $nodeCmd.Source) 'npm.cmd'
    if (Test-Path -LiteralPath $sib -PathType Leaf) { return $sib }
  }
  $c = Get-Command npm.cmd -ErrorAction SilentlyContinue
  if ($c -and $c.Source) { return $c.Source }
  return $null
}
function Install-PyPkg([string]$stage, [string]$venv, [string]$whl) {
  [void](Run-Check "$stage/pyvenv" 'python' @('-m','venv',$venv) '.*')
  $py = Join-Path $venv 'Scripts\python.exe'
  if (-not (Test-Path -LiteralPath $py -PathType Leaf)) { Die "$stage/pyvenv" 'python.exe missing' }
  [void](Run-Check "$stage/pip" $py @('-m','pip','install','--no-index','--find-links',(Split-Path -Parent $whl),$whl) 'Successfully installed|already satisfied')
  return $py
}
function Install-NpmPkg([string]$stage, [string]$prefix, [string]$tgz) {
  $npm = Resolve-Npm
  if (-not $npm) {
    Say "SKIPPED: $stage/npm npm.cmd not found (not counted as pass)"
    return $false
  }
  New-Item -ItemType Directory -Force -Path $prefix | Out-Null
  $pj = Join-Path $prefix 'package.json'
  if (-not (Test-Path -LiteralPath $pj -PathType Leaf)) {
    Write-Utf8 $pj '{"name":"pq-compat-prefix","private":true,"version":"1.0.0"}'
  }
  [void](Run-Check "$stage/npm" $npm @('install','--offline','--no-audit','--no-fund','--no-save','--prefix',$prefix,$tgz) 'added|up to date|changed')
  return $true
}
function Check-Exports([string]$stage, [string]$py, [string]$prefix, [string]$work, [bool]$tsInstalled) {
  $probePy = Join-Path $work "probe_$stage.py"
  Write-Utf8 $probePy $PY_PROBE
  $po = Run-Check "$stage/py_exports" $py @($probePy,'--exports') 'EXPORTS OK'
  $pv = [regex]::Match($po,'version=(\S+)').Groups[1].Value
  if (-not $tsInstalled) {
    Say "SKIPPED: $stage/ts_exports npm skipped (py=$pv)"
    return @($pv, $null, $probePy)
  }
  $probeTs = Join-Path $prefix 'probe.mjs'
  Write-Utf8 $probeTs $TS_PROBE
  $to = Run-Check "$stage/ts_exports" 'node' @($probeTs,'--exports') 'EXPORTS OK'
  $pkg = Join-Path $prefix 'node_modules\powerquant'
  $pjPath = Join-Path $pkg 'package.json'
  if (-not (Test-Path -LiteralPath $pjPath -PathType Leaf)) { Fail "$stage/ts_exports" "missing $pjPath" }
  $pj = Get-Content -LiteralPath $pjPath -Raw | ConvertFrom-Json
  $mainRel = $pj.main
  $typesRel = $pj.types
  if ($pj.exports -and $pj.exports.'.') {
    if (-not $typesRel -and $pj.exports.'.'.types) { $typesRel = $pj.exports.'.'.types }
    if (-not $mainRel -and $pj.exports.'.'.import) { $mainRel = $pj.exports.'.'.import }
  }
  if (-not $mainRel -or -not $typesRel) { Fail "$stage/ts_exports" 'package.json missing main/types' }
  foreach ($rel in @($mainRel, $typesRel)) {
    $f = Join-Path $pkg ($rel -replace '^\.[\\/]','')
    if (-not (Test-Path -LiteralPath $f -PathType Leaf)) { Fail "$stage/ts_exports" "missing installed file: $f" }
  }
  $dts = Get-Content -LiteralPath (Join-Path $pkg ($typesRel -replace '^\.[\\/]','')) -Raw
  if ($dts -notmatch 'export' -or $dts -notmatch 'PQClient' -or $dts -notmatch 'CommandError') {
    Fail "$stage/ts_exports" '.d.ts missing root declarations'
  }
  $tv = [regex]::Match($to,'version=(\S+)').Groups[1].Value
  Say "OK: installed_root_exports $stage py=powerquant@$pv ts=powerquant@$tv dts=1"
  return @($pv, $tv, $probePy)
}
function Run-Cell([string]$name, [string]$lang, [string]$py, [string]$prefix, [string]$exe,
                  [string]$pkgSha, [string]$pkgVer, [string]$work, [bool]$fake) {
  $cellDir = Join-Path $OutDirAbs $name
  $dataDir = Join-Path $cellDir 'data'
  New-Item -ItemType Directory -Force -Path $cellDir | Out-Null
  $svcSha = (Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash.ToLowerInvariant()
  $probe = if ($lang -eq 'py') { Join-Path $work 'probe_cell.py' } else { Join-Path $prefix 'probe.mjs' }
  if ($lang -eq 'py') { Write-Utf8 $probe $PY_PROBE }
  $cwd = if ($lang -eq 'ts') { $prefix } else { $work }
  $kind = if ($lang -eq 'py') { 'wheel' } else { 'tgz' }
  $cmdArgs = @((Join-Path $work 'cell_driver.mjs'),'--lang',$lang,'--svc',$exe,'--data',$dataDir,
               '--probe',$probe,'--cwd',$cwd,'--cell',$name,'--venv',$py,
               '--fake',$(if ($fake) {'1'} else {'0'}))
  $r = Invoke-Native 'node' $cmdArgs
  $out = $r.out
  if ($r.code -ne 0 -or $out -match '^BLOCKED:') {
    $line = ($out -split "`r?`n" | Where-Object { $_ -match '^(BLOCKED:|DRIVER_FAIL)' } | Select-Object -First 1)
    if (-not $line) { $line = $out.Substring(0, [Math]::Min(400, $out.Length)) }
    if ($r.code -eq 2 -or $line -match '^BLOCKED:') { Die $name $line }
    Fail $name $line
  }
  if (-not $fake) {
    $realCases = @($out -split "`r?`n" | Where-Object { $_ -match '^REAL CASE .* OK$' })
    if ($realCases.Count -lt 4 -or $out -notmatch 'mode=real' -or $out -notmatch 'NO_RESEND OK n=1') {
      Fail $name "real evidence incomplete cases=$($realCases.Count)"
    }
    Say "OK: $name lang=$lang pkg_kind=$kind pkg_sha256=$pkgSha exe_sha256=$svcSha real_cases=4 no_resend=1"
    return @{ cell = $name; lang = $lang; pkg_sha256 = $pkgSha; svc_sha256 = $svcSha; real_cases = $realCases.Count; synthetic = $false }
  }
  $synth = @($out -split "`r?`n" | Where-Object { $_ -match '^SYNTH CASE .* OK$' })
  if ($synth.Count -lt 7 -or $out -notmatch 'mode=fake') { Fail $name "synthetic fixture cases=$($synth.Count)/7" }
  Say "OK(synthetic-selftest-only): $name lang=$lang pkg_kind=$kind pkg_sha256=$pkgSha svc_sha256=$svcSha synth_cases=$($synth.Count)"
  return $null
}
function Run-Pipeline([bool]$fake) {
  $work = Join-Path $OutDirAbs 'work'
  New-Item -ItemType Directory -Force -Path $work | Out-Null
  Write-Utf8 (Join-Path $work 'cell_driver.mjs') $DRIVER
  $pyNew = Install-PyPkg 'install_new' (Join-Path $work 'venv_new') $PyNewWheel
  $tsNew = Install-NpmPkg 'install_new' (Join-Path $work 'npm_new') $TsNewTgz
  $pyOld = Install-PyPkg 'install_old' (Join-Path $work 'venv_old') $PyOldWheel
  $tsOld = Install-NpmPkg 'install_old' (Join-Path $work 'npm_old') $TsOldTgz
  $exNew = Check-Exports 'new' $pyNew (Join-Path $work 'npm_new') $work $tsNew
  $exOld = Check-Exports 'old' $pyOld (Join-Path $work 'npm_old') $work $tsOld
  $shaNewPy = (Get-FileHash -LiteralPath $PyNewWheel -Algorithm SHA256).Hash.ToLowerInvariant()
  $shaOldPy = (Get-FileHash -LiteralPath $PyOldWheel -Algorithm SHA256).Hash.ToLowerInvariant()
  $shaNewTs = (Get-FileHash -LiteralPath $TsNewTgz -Algorithm SHA256).Hash.ToLowerInvariant()
  $shaOldTs = (Get-FileHash -LiteralPath $TsOldTgz -Algorithm SHA256).Hash.ToLowerInvariant()
  $cells = @(
    @('compat_old_py_new_desktop','py',$pyOld,'npm_old',$SvcNew,(Get-CellPkgSha 'py' $shaOldPy $shaOldTs),$exOld[0]),
    @('compat_old_ts_new_desktop','ts',$pyOld,'npm_old',$SvcNew,(Get-CellPkgSha 'ts' $shaOldPy $shaOldTs),$exOld[1]),
    @('compat_new_py_old_desktop','py',$pyNew,'npm_new',$SvcOld,(Get-CellPkgSha 'py' $shaNewPy $shaNewTs),$exNew[0]),
    @('compat_new_ts_old_desktop','ts',$pyNew,'npm_new',$SvcOld,(Get-CellPkgSha 'ts' $shaNewPy $shaNewTs),$exNew[1])
  )
  $records = @()
  foreach ($c in $cells) {
    if (-not $c[6] -and -not $fake) { Die $c[0] 'TS npm install SKIPPED; cannot claim real cell pass' }
    $rec = Run-Cell $c[0] $c[1] $c[2] (Join-Path $work $c[3]) $c[4] $c[5] $c[6] $work $fake
    if ($rec) { $records += $rec }
  }
  if ($fake) {
    if (-not $tsNew -or -not $tsOld) { Fail 'SelfTest/npm' 'npm SKIPPED; refusing to report full self-test green' }
    Say 'SELFTEST GREEN: installed_root_exports 2/2, fixture cells 4/4 (SYNTHETIC ONLY, not real desktop acceptance)'
    Say 'DONE: install/compat self-test pipeline complete (fixture mode)'
    return
  }
  $expected = @{
    'compat_old_py_new_desktop' = @{ lang='py'; py_sha=$shaOldPy; ts_sha=$shaOldTs; svc_sha256=(Get-FileHash -LiteralPath $SvcNew -Algorithm SHA256).Hash.ToLowerInvariant() }
    'compat_old_ts_new_desktop' = @{ lang='ts'; py_sha=$shaOldPy; ts_sha=$shaOldTs; svc_sha256=(Get-FileHash -LiteralPath $SvcNew -Algorithm SHA256).Hash.ToLowerInvariant() }
    'compat_new_py_old_desktop' = @{ lang='py'; py_sha=$shaNewPy; ts_sha=$shaNewTs; svc_sha256=(Get-FileHash -LiteralPath $SvcOld -Algorithm SHA256).Hash.ToLowerInvariant() }
    'compat_new_ts_old_desktop' = @{ lang='ts'; py_sha=$shaNewPy; ts_sha=$shaNewTs; svc_sha256=(Get-FileHash -LiteralPath $SvcOld -Algorithm SHA256).Hash.ToLowerInvariant() }
  }
  try { Assert-CellEvidence $records $expected } catch { Fail 'REAL_CELLS_EVIDENCE' $_.Exception.Message }
  Say "SUMMARY wheel_new_sha256=$shaNewPy wheel_old_sha256=$shaOldPy tgz_new_sha256=$shaNewTs tgz_old_sha256=$shaOldTs"
  foreach ($n in $expected.Keys) {
    $x = @($records | Where-Object { $_.cell -eq $n })[0]
    $kind = if ($x.lang -eq 'py') { 'wheel' } else { 'tgz' }
    Say "SUMMARY_CELL $n lang=$($x.lang) pkg_kind=$kind pkg_sha256=$($x.pkg_sha256) exe_sha256=$($x.svc_sha256)"
  }
  Say 'ALL GREEN: installed_root_exports 2/2, real compat 4/4 (real desktop services)'
  Say 'DONE: install/compat verification complete'
}

# compat_real_cells_and_artifact_hash：摘要映射 + 缺格/错包/错 exe/合成冒充拒绝自检。
function Invoke-HashMappingCheck {
  $pySha = 'a' * 64; $tsSha = 'b' * 64; $exeNew = 'c' * 64; $exeOld = 'd' * 64
  if ((Get-CellPkgSha 'py' $pySha $tsSha) -ne $pySha) { Fail 'compat_real_cells_and_artifact_hash' 'py did not map to wheel sha' }
  if ((Get-CellPkgSha 'ts' $pySha $tsSha) -ne $tsSha) { Fail 'compat_real_cells_and_artifact_hash' 'ts did not map to tgz sha' }
  $expected = @{
    'c1' = @{ lang='py'; py_sha=$pySha; ts_sha=$tsSha; svc_sha256=$exeNew }
    'c2' = @{ lang='ts'; py_sha=$pySha; ts_sha=$tsSha; svc_sha256=$exeNew }
    'c3' = @{ lang='py'; py_sha=$pySha; ts_sha=$tsSha; svc_sha256=$exeOld }
    'c4' = @{ lang='ts'; py_sha=$pySha; ts_sha=$tsSha; svc_sha256=$exeOld }
  }
  $good = @(
    @{ cell='c1'; lang='py'; pkg_sha256=$pySha; svc_sha256=$exeNew; real_cases=4; synthetic=$false },
    @{ cell='c2'; lang='ts'; pkg_sha256=$tsSha; svc_sha256=$exeNew; real_cases=4; synthetic=$false },
    @{ cell='c3'; lang='py'; pkg_sha256=$pySha; svc_sha256=$exeOld; real_cases=4; synthetic=$false },
    @{ cell='c4'; lang='ts'; pkg_sha256=$tsSha; svc_sha256=$exeOld; real_cases=4; synthetic=$false }
  )
  Assert-CellEvidence $good $expected
  $mutations = @(
    { $m = @($good) | ForEach-Object { $_.Clone() }; $m[1].pkg_sha256 = $pySha; $m },                        # TS 格错记 wheel SHA
    { $m = @($good) | ForEach-Object { $_.Clone() }; $m[0].pkg_sha256 = $tsSha; $m },                        # PY 格错记 tgz SHA
    { @($good[0], $good[1], $good[2]) },                                                                     # 缺一格
    { $m = @($good) | ForEach-Object { $_.Clone() }; $m[3].svc_sha256 = '0' * 64; $m },                      # 错 exe SHA
    { $m = @($good) | ForEach-Object { $_.Clone() }; $m[2].synthetic = $true; $m },                          # 合成冒充真实
    { $m = @($good) | ForEach-Object { $_.Clone() }; $m[0].real_cases = 0; $m }                              # 缺真实用例证据
  )
  $rejected = 0
  foreach ($mut in $mutations) {
    $threw = $false
    try { Assert-CellEvidence (& $mut) $expected } catch { $threw = $true }
    if (-not $threw) { Fail 'compat_real_cells_and_artifact_hash' 'a negative mutation was NOT rejected' }
    $rejected++
  }
  return $rejected
}

switch ($SelfCase) {
  'missing_param' {
    $PythonWheel=''; $TsTgz=''; $OldWheel=''; $OldTgz=''; $NewService=''; $OldService=''; $OutDir=''
    Require-Inputs $false
    Die 'UNREACHABLE' 'missing_param did not fail'
  }
  'missing_file' {
    $PythonWheel = Join-Path $env:TEMP 'pq-sdk-compat-no-such.whl'
    $TsTgz = 'dummy.tgz'; $OldWheel = 'dummy.whl'; $OldTgz = 'dummy.tgz'
    $NewService = 'dummy.exe'; $OldService = 'dummy.exe'
    $OutDir = Join-Path $env:TEMP 'pq-sdk-compat-missing'
    Require-Inputs $false
    Die 'UNREACHABLE' 'missing_file did not fail'
  }
  'npm_only' {
    $tgz = Need-File $TsTgz 'MISSING_TS_NEW'
    $dir = Join-Path $OutDir 'npm'
    [void](Install-NpmPkg 'npm_only' $dir $tgz)
    exit 0
  }
  'compat_real_cells_and_artifact_hash' {
    $n = Invoke-HashMappingCheck
    Say "SelfTest compat_real_cells_and_artifact_hash OK (mapping + $n negative mutations rejected)"
    exit 0
  }
}

if ($SelfTest) {
  $tmp = Join-Path $env:TEMP ('pq-sdk-compat-selftest-' + [guid]::NewGuid().ToString('N').Substring(0,8))
  New-Item -ItemType Directory -Force -Path $tmp | Out-Null
  try {
    $r1 = Run-Child @('-SelfCase','missing_param') 60000
    if ($r1.code -ne 1 -or $r1.out -notmatch 'BLOCKED: PARAM') { Fail 'SelfTest/missing_param' "exit=$($r1.code) out=$($r1.out)" }
    Say "SelfTest missing_param OK exit=$($r1.code) (BLOCKED: PARAM)"
    $r2 = Run-Child @('-SelfCase','missing_file','-OutDir',$tmp) 60000
    if ($r2.code -ne 1 -or $r2.out -notmatch 'BLOCKED: MISSING') { Fail 'SelfTest/missing_file' "exit=$($r2.code) out=$($r2.out)" }
    Say "SelfTest missing_file OK exit=$($r2.code) (BLOCKED: MISSING)"

    $nMut = Invoke-HashMappingCheck
    $rHash = Run-Child @('-SelfCase','compat_real_cells_and_artifact_hash') 60000
    if ($rHash.code -ne 0 -or $rHash.out -notmatch 'compat_real_cells_and_artifact_hash OK') { Fail 'SelfTest/hash_case' "exit=$($rHash.code)" }
    Say "SelfTest compat_real_cells_and_artifact_hash OK exit=$($rHash.code) (mapping + $nMut in-proc + 6 child mutations rejected)"

    $fakeDir = Join-Path $tmp 'fake'
    New-Item -ItemType Directory -Force -Path $fakeDir | Out-Null
    Write-Utf8 (Join-Path $fakeDir 'fake_pkg.py') $FAKE_PKG_PY
    Write-Utf8 (Join-Path $fakeDir 'mk_whl.py') $MK_FAKE_WHEEL
    Write-Utf8 (Join-Path $fakeDir 'mk_tgz.py') $MK_FAKE_TGZ
    Write-Utf8 (Join-Path $fakeDir 'fake_svc.mjs') $FAKE_SVC
    $whlNew = Join-Path $fakeDir 'powerquant-0.5.0-py3-none-any.whl'
    $whlOld = Join-Path $fakeDir 'powerquant-0.4.0-py3-none-any.whl'
    [void](Run-Check 'SelfTest/mk_whl_new' 'python' @((Join-Path $fakeDir 'mk_whl.py'),(Join-Path $fakeDir 'fake_pkg.py'),$whlNew,'0.5.0') '.*')
    [void](Run-Check 'SelfTest/mk_whl_old' 'python' @((Join-Path $fakeDir 'mk_whl.py'),(Join-Path $fakeDir 'fake_pkg.py'),$whlOld,'0.4.0') '.*')
    $tgzNew = Join-Path $fakeDir 'powerquant-new.tgz'
    $tgzOld = Join-Path $fakeDir 'powerquant-old.tgz'
    foreach ($gen in @(@('new','0.5.0',$tgzNew),@('old','0.4.0',$tgzOld))) {
      $src = Join-Path $fakeDir ('ts_' + $gen[0])
      New-Item -ItemType Directory -Force -Path (Join-Path $src 'package\dist') | Out-Null
      $pj = '{"name":"powerquant","version":"' + $gen[1] + '","type":"module","main":"./dist/index.js","types":"./dist/index.d.ts"}'
      Write-Utf8 (Join-Path $src 'package\package.json') $pj
      Write-Utf8 (Join-Path $src 'package\dist\index.js') ($FAKE_TS_JS.Replace('__VERSION__',$gen[1]))
      Write-Utf8 (Join-Path $src 'package\dist\index.d.ts') $FAKE_TS_DTS
      # 用 Python tarfile 打 tgz，彻底避开 GNU tar C: 远程主机语义与 PATH 差异。
      [void](Run-Check ('SelfTest/tgz_' + $gen[0]) 'python' @((Join-Path $fakeDir 'mk_tgz.py'),(Join-Path $src 'package'),$gen[2]) '.*')
      if (-not (Test-Path -LiteralPath $gen[2] -PathType Leaf)) { Fail 'SelfTest/tgz' 'tgz missing after build' }
    }
    # 错包拒绝（真实 npm install 子进程打坏归档，须非零 FAIL）。
    $badTgz = Join-Path $fakeDir 'corrupted-powerquant.tgz'
    Write-Utf8 $badTgz 'this is not a tar/gzip archive'
    $rBad = Run-Child @('-SelfCase','npm_only','-TsTgz',$badTgz,'-OutDir',(Join-Path $tmp 'badout')) 90000
    if ($rBad.code -eq 0 -or $rBad.out -notmatch 'FAIL: npm_only/npm') { Fail 'SelfTest/bad_tgz' "exit=$($rBad.code) out=$($rBad.out)" }
    Say "SelfTest bad_package_tgz OK exit=$($rBad.code) (FAIL: npm_only/npm)"

    $r3 = Run-Child @('-SelfCase','success','-PythonWheel',$whlNew,'-TsTgz',$tgzNew,
      '-OldWheel',$whlOld,'-OldTgz',$tgzOld,
      '-NewService',(Join-Path $fakeDir 'fake_svc.mjs'),'-OldService',(Join-Path $fakeDir 'fake_svc.mjs'),
      '-OutDir',(Join-Path $tmp 'out')) 240000
    if ($r3.code -ne 0 -or $r3.out -notmatch 'SELFTEST GREEN' -or $r3.out -match 'SKIPPED:') {
      Fail 'SelfTest/success' "exit=$($r3.code)`n$($r3.out)"
    }
    Say ($r3.out.Trim())
    Say 'DONE: SelfTest pass (missing_param/missing_file exit=1, bad_tgz rejected, compat_real_cells_and_artifact_hash OK, fixture-only install/exports green)'
    exit 0
  } finally {
    if ((Test-Path -LiteralPath $tmp) -and $tmp.StartsWith($env:TEMP) -and (Split-Path -Leaf $tmp) -like 'pq-sdk-compat-selftest-*') {
      Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
    }
  }
}

Require-Inputs ($SelfCase -eq 'success')
Run-Pipeline ($SelfCase -eq 'success')
