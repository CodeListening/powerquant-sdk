# R13sdk-E 报告（ops/sdk_install_compat.ps1）

依据桌面 `CODEX-BLOCKERS-FIXDESIGN2` §E 与 `CODEX-P1P4-UI-REAUDIT` ⑨。仅改 `ops/sdk_install_compat.ps1`（及本报告、progress），未碰 src/tests/git/桌面仓。

## 改动清单
1. **SelfTest 绿**：tgz 改用内嵌 Python `tarfile` 打包（脱离 GNU tar `C:` 远程语义）；npm 解析 `node.exe` 同级 `npm.cmd`（避开 `npm.ps1` 的 `exit`），预建 prefix + 最小 `package.json` + `--offline --no-audit --no-fund`；缺 npm 打 `SKIPPED:` 且拒报全绿（本机 npm 真实走通）。`Run-Child` 用 .NET `Process` 异步读流 + 超时 `taskkill /T /F`；临时目录 GUID 隔离并 `finally` 清理。
2. **driver 异步/回收**：删 `spawnSync`（建票改异步 `spawn` + 超时 kill 树），端口 `listen(0)` 取空闲，子服务/桩/代理在 `finally` 有界回收。
3. **真实四格不造假**：`/case` 与 `SYNTH CASE` 仅在 `fake=1` SelfTest 分支，输出标 `SYNTHETIC ONLY`。真模式直接打真实桌面（只经字节透传计数观测器转发，不生成应答），跑 4 项：`discover`、`empty_auth`（无凭证被真服务 401/403 拒）、`supported_cmd`（`get_md_permission_policy`，不吞 `ProtocolError`）、`reject_once`（真服务拒未知命令，按唯一 `req_id` 严断计数==1 零重发）。缺包/CLI/桩等 `BLOCKED:` 非零，断言失败 `FAIL:` 非零，带阶段码。
4. **映射/自检**：`Get-CellPkgSha`（PY→wheel SHA，TS→tgz SHA-256），每格及 `SUMMARY_CELL` 同记 `exe_sha256`；`Assert-CellEvidence` 出门禁，内嵌 `compat_real_cells_and_artifact_hash` 自检覆盖映射与 6 类拒绝（错映射×2、缺格、错 exe、合成冒充、零证据）+ 坏 tgz 经真 `npm install` 拒绝。

## 自检实测输出
`Parser::ParseFile('ops/sdk_install_compat.ps1',...)` 错误数：**0**（UTF-8 BOM 保留）。
`powershell -NoProfile -File ops/sdk_install_compat.ps1 -SelfTest` → **exit 0**：
```text
SelfTest missing_param OK exit=1 (BLOCKED: PARAM)
SelfTest missing_file OK exit=1 (BLOCKED: MISSING)
SelfTest compat_real_cells_and_artifact_hash OK exit=0 (mapping + 6 in-proc + 6 child mutations rejected)
SelfTest bad_package_tgz OK exit=1 (FAIL: npm_only/npm)
OK: installed_root_exports new py=powerquant@0.5.0 ts=powerquant@0.5.0 dts=1
OK: installed_root_exports old py=powerquant@0.4.0 ts=powerquant@0.4.0 dts=1
OK(synthetic-selftest-only): compat_old_py_new_desktop lang=py pkg_kind=wheel pkg_sha256=d3850de7... synth_cases=7
OK(synthetic-selftest-only): compat_old_ts_new_desktop lang=ts pkg_kind=tgz pkg_sha256=b90d40f3... synth_cases=7
OK(synthetic-selftest-only): compat_new_py_old_desktop lang=py pkg_kind=wheel pkg_sha256=e85582c8... synth_cases=7
OK(synthetic-selftest-only): compat_new_ts_old_desktop lang=ts pkg_kind=tgz pkg_sha256=79b0c205... synth_cases=7
SELFTEST GREEN: installed_root_exports 2/2, fixture cells 4/4 (SYNTHETIC ONLY, not real desktop acceptance)
DONE: SelfTest pass (missing_param/missing_file exit=1, bad_tgz rejected, compat_real_cells_and_artifact_hash OK, fixture-only install/exports green)
```
单跑 `-SelfCase missing_param` / `missing_file` 均 exit=1；无残留子进程或新增临时目录。

## 真实四格状态与已知限制
- **真实四格：未执行 / 待两代包+冻结候选**。缺两代真 wheel/tgz 与冻结 `powerquant-cli.exe`（及 DLL/桩），未填任何真实结果。复跑：去掉 `-SelfTest`，传 `-PythonWheel/-TsTgz/-OldWheel/-OldTgz/-NewService/-OldService/-OutDir`；会在 CLI 上级目录找 `ops/e2e_auth_stub.mjs`。
- 限制：① 桌面桩固定端口 `19701`（已标 `shortcut:`），被占即 `BLOCKED: STUB_START`；② `supported_cmd` 允许真服务 `unreachable`/`forbidden`/`unauthorized` 信封（拒 `ProtocolError`）；`empty_auth` 断无凭证 `discover` 被拒，未另测细粒度 scope 门；③ 真桌面端到端分支经门禁单测，但未经两代真包实跑。

DONE: 脚本修复与 SelfTest exit 0 完成；真实四格未执行（待两代 wheel/tgz + 冻结桌面 CLI 后实跑）
