# R13sdk-F 报告（批 F：安装导出与四格兼容脚本准备）

依据桌面 `CODEX-SDK-GAP-AUDIT-2026-12-30.md` §3、§4 批 F。本批**只交付可复用 fail-closed 脚本与自检**，未跑真实验收（两代包与冻结桌面/服务尚未就绪）。

## 交付与用法
新增 `ops/sdk_install_compat.ps1`（UTF-8 BOM，兼容 Windows PowerShell 5.1 / pwsh）。参数：
`-RepoRoot`（缺省脚本父目录）、`-PythonWheel`、`-TsTgz`（新候选）、`-OldWheel`、`-OldTgz`（已发布 0.5.0）、`-NewService`、`-OldService`（`powerquant-cli.exe` 或所在目录）、`-OutDir`、`-SelfTest`。

真实模式：任一参数/包/服务缺失 → `BLOCKED: PARAM|MISSING_*` 并非零退出；全程隔离 venv（`pip install --no-index --find-links`）+ 临时 npm 前缀（`npm install --offline --no-save --prefix`），不联网、不改全局环境、不打印凭据。
- `installed_root_exports`：两代安装后根导入（Python `__all__`/异常继承/旧导出收敛；TS `package.json` main/types、`.d.ts` 声明与根导出/异常继承）。
- 四格 `compat_{old_py_new,old_ts_new,new_py_old,new_ts_old}_desktop`：各用对应 wheel/tgz + 服务，逐格记包版本/包摘要/服务 SHA-256；每格独立 `POWERQUANT_DATA_DIR` + 回环合成票；7 项断言覆盖缺 meta、版本提示、未知命令/码、`v` 错、空授权、拒绝不重发（计数=1）。服务真启并探 `/health`（真实模式复用桌面 `ops/e2e_auth_stub.mjs` 起回环账号桩并建只读合成票）；任一格缺证/失败打印 `BLOCKED:`/`FAIL:` + 阶段码并非零退出；全绿打印逐格结果与摘要。

## 自检（`-SelfTest`：脚本内最小假包/假服务桩）
| 命令（cwd=SDK 仓根） | exit | 关键输出 |
|---|---|---|
| `powershell -NoProfile -Command "[System.Management.Automation.Language.Parser]::ParseFile('ops/sdk_install_compat.ps1',[ref]$null,[ref]$e); $e.Count"` | 0 | `0`（本机无 `pwsh`，仅 `powershell` 5.1.19041.6456） |
| `powershell -NoProfile -File ops/sdk_install_compat.ps1 -SelfTest` | 0 | `missing_param` exit=1 `BLOCKED: PARAM`；`missing_file` exit=1 `BLOCKED: MISSING`；`installed_root_exports` 2/2；四格各 `cases=7/7`；`ALL GREEN` |

自检仅验证分派、隔离安装、导出断言与 fail-closed 分支；假包/假服务桩不证明真实 SDK 行为。

## 真实验收（留空待两代包与冻结桌面/服务）
| 项 | 包版本/摘要 | 服务 SHA-256 | 结果 |
|---|---|---|---|
| installed_root_exports | 待填 | — | 未做 |
| compat_old_py_new_desktop | 待填 | 待填 | 未做 |
| compat_old_ts_new_desktop | 待填 | 待填 | 未做 |
| compat_new_py_old_desktop | 待填 | 待填 | 未做 |
| compat_new_ts_old_desktop | 待填 | 待填 | 未做 |

未做：未构建/安装真实两代 wheel/tgz，未启动冻结桌面/旧端服务，未跑真实四格；未改 `python/src`、`ts/src`、现有测试、docs/strategy-api、桌面仓；无 git 写/外网/真实凭据。
已知限制：真实模式依赖服务同级目录下 `ops/e2e_auth_stub.mjs`（缺失即 `BLOCKED: STUB_MISSING`）；`pip install --no-index` 需候选 wheel 依赖（websockets/httpx）在同目录或 venv 可离线解析，否则 `BLOCKED: install_*/pip`。

DONE: 脚本与自检完成（解析 0 错、自检 exit 0）；真实验收 BLOCKED，待两代包与冻结桌面就绪。
