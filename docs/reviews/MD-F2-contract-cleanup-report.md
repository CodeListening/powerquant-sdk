# MD-F2 · 旧契约 fixture/schema 清理（`[unsupported]` 期望）SDK 同步报告

日期：2026-12-29
工作树：`D:/Projects/pq/dev/powerquant-sdk-wt/ARCH-P01`（分支 `wp/ARCH-P01`）
桌面同款报告：`D:/Projects/pq/dev/powerquant-desktop-wt/ARCH-P01/docs/reviews/MD-F2-contract-cleanup-report.md`（改动文件、6 条新旧期望与桌面验证数字详见该报告）。
边界：仅同步契约文件与本报告；未改任何 SDK 生产代码、未改桌面生产代码、未 git commit / push、未实盘 / GUI / 子代理。

## 1. 改动文件清单（SDK）

| 文件 | 改动 |
|---|---|
| `fixtures/contract/strategy-api-cases.json` | 从桌面最终字节级复制（6 条 `expect_msg_contains` 清理） |
| `docs/strategy-api/schema/envelope.rsp.json` | 从桌面最终字节级复制（`error.message.description` 去掉 `[unsupported]` 起头旧口径） |
| `docs/reviews/MD-F2-contract-cleanup-report.md` | 本报告（新建） |

按最小改动核查后**未改**：
- `docs/strategy-api/openapi.yaml`：桌面本单未改（原已无旧出参示例/旧起头说明），SDK 副本与桌面字节一致，无需复制。
- SDK 契约文档（`docs/contract.md`、`docs/strategy-api/README.md`、`python/README.md`、`python/docs/api.md`、`ts/README.md`）：MD-S2 已清除旧前缀起头与单数 `get_snapshot` 措辞；本次 grep 核查无旧 fixture 期望残留，无需改动。
- `docs/reviews/MD-S2-sdk-sync-report.md` §4.1 为历史记录，未改。

## 2. 6 条 fixture 新旧期望（与桌面一致）

| 用例 id | 旧 `expect_msg_contains` | 新 `expect_msg_contains` |
|---|---|---|
| `get-security-list-unsupported` | `[unsupported]` | `不支持 证券宇宙查询` |
| `get-finance-unsupported` | `[unsupported]` | `不支持 财务资料查询` |
| `get-xdxr-unsupported` | `[unsupported]` | `不支持 除权除息查询` |
| `get-f10-unsupported` | `[unsupported]` | `不支持 F10 资料查询` |
| `get-bars-unsupported-ctp` | `[unsupported]` | `不支持 get_bars` |
| `get-detail-unsupported-kind` | `[unsupported]` | `不支持 get_detail kind=` |

6 条 `expect_code: "unsupported"` 保持原样；SDK 生产代码无按 `message` 含 `[unsupported]` 做分支的逻辑（MD-S2 §1.2 已核查），无需改动。

## 3. 真实验证命令与数字

| 命令 | 退出码 | 真实结果 |
|---|---|---|
| `python ops/check_desktop_contract.py D:/Projects/pq/dev/powerquant-desktop-wt/ARCH-P01` | 0 | `matched 14 contract files` |
| `npm test --prefix ts` | 0 | **85 pass / 0 fail / 0 cancelled / 0 skipped / 0 todo**（3370.97 ms） |

字节一致性：`fixtures/contract/strategy-api-cases.json` 与 `docs/strategy-api/schema/envelope.rsp.json` 双仓 `read_bytes()` 相等；`docs/strategy-api/openapi.yaml` `cmp` 一致。

## 4. 残余风险与未检查项

1. 共享 fixture 6 条新文案依赖 server 稳定业务文案，日后改文案须双仓同步以维持 14 文件字节一致。
2. 未跑 SDK Python `pytest`（工单验证项仅要求 `check_desktop_contract.py` 与 `npm test --prefix ts`），未做实盘 / 真实网络联调。
3. 桌面 `cargo test --offline -p server` 全量 359 passed / 1 failed，唯一失败 `quote_api::rest_kline_returns_native_m1_bars` 属并行席位 kline 改动，非本单引入（详见桌面报告 §3/§4）。

DONE: SDK 共享 fixture 与 envelope.rsp.json 已字节级同步，`check_desktop_contract.py` matched 14 contract files，`npm test --prefix ts` 85/85 全绿。
