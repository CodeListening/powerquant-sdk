# R13sdk-DTO 报告（批 D：双端严格 DTO）

## 结论与改动面
- 审计 `CODEX-SDK-GAP-AUDIT-2026-12-30.md` §2「严格 DTO」与 §4 批 D 已读。核验 `python/src/powerquant/models.py:569–632`、`ts/src/models.ts:486,533–577`：现有 `validate_md_permission_policy` / `parseMdPermissionPolicyView` 已完整满足全部规则，**本批 models 零改动**（仅新增测试）：
  - `policy` 必有键、不得 null、五键（`policy_version,qps_per_sec,daily_limit,subscription_symbol_limit,effective_at_ms`）均整数；Python `_is_int` 拒 bool 与非 int float，TS `isInt` 用 `Number.isInteger`。
  - `pending` 必有键，可 `null` 或同形五整数对象；`source` 仅 `server`/`cache`/`default`。
  - 13 键视图其余必需键（含 `day`、`day_used`、`day_limit`、`used_symbols`、`last_fetch_ms`/`last_fetch_ok`/`last_reject_reason` 可空类型）逐一校验。
  - 扩展键保留透传（`qps_burst`、自定义扩展键原样保留），**未实现公开五键裁剪**（ask 未裁定）。
- 6 键用量摘要单独验：`MdPermissionSummary.__required_keys__` / `MD_PERMISSION_SUMMARY_KEYS`（`day_limit` 而非 `daily_limit`、无 `policy`/`source`），核对 fixture `md-status-policy-six-keys`、`md-status-no-policy-zero-summary` 精确 pointer 键与整数类型，并验证 6 键摘要单独传给 13 键视图校验器必抛 `ProtocolError`。
- 新测：`python/tests/test_policy_dto.py`（`test_policy_five_integer_keys` + 6 键摘要分验，2 例）、`ts/tests/policy_dto.test.ts`（2 例 `policy_five_integer_keys` 命名测试）。覆盖五键逐字段缺键/错型/布尔/非整数（含 TS NaN/Infinity）、`policy=null`、pending 缺键/null/非法、source 非法/缺键、扩展保留、13 键逐键缺失、正控三 source。
- 未改 `ts/tsconfig.test.json`（`include` 已含 `tests`）、`ts/package.json`（`test` 脚本通配已含新测）、fixture JSON（只读消费，断言 ID 唯一无重复，与既有 101 计数不冲突）；未碰 client/exceptions/docs/ops/桌面仓，无 git 写/外网/凭据。

## 先红后绿与逐条验收命令（cwd=SDK 仓根）
1. 红（变异证明非空测）：内存 `patch.object(models, '_valid_policy', lambda p: True)` 后跑 pytest 新测 → **exit 1**（`test_policy_five_integer_keys` 在 `policy=None` 处 AssertionError，1 failed/1 passed），日志 `scratch/r13sdk_dto_py_red.log`。models 原已合规，故未对源码做破坏性改动。
2. `PYTHONPATH=python/src python -B -m pytest python/tests/test_policy_dto.py -q` → **exit 0，2 passed**。
3. `PYTHONPATH=python/src python -B -m pytest python/tests/test_policy_dto.py python/tests/test_fixture_contract.py -q` → **exit 0，6 passed**。
4. `PYTHONPATH=python/src python -B -m pytest python/tests/test_fixture_contract.py python/tests/test_client_mock.py python/tests/test_dto_parity.py -q` → **exit 0，90 passed**（耗时 144.63s）。
5. `cd ts && npx --no-install tsc -p tsconfig.test.json` → **exit 0**。
6. `node --test dist-test/tests/policy_dto.test.js` → **exit 0，pass 2 / fail 0**。
7. `npm test --prefix ts` → **exit 0，tests 115 / pass 115 / fail 0**（日志 `scratch/r13sdk_dto_npm.log`）。

注：编写测试中曾出现测试脚本自身小误（`pending=None` 上做字段 pop、旧 pytest 不支持 `raises(msg=)`、TS 访问未声明扩展键类型），均已在测试文件内修正后重跑，上列 2–7 全为修正后结果；同签名源码未发生重试。

DONE: 双端严格 DTO 既有校验核验完备（models 0 diff、不裁剪五键），新增双端契约测试全绿（Py 2 + 回归 90；TS tsc 0 错、全量 115/115）。
