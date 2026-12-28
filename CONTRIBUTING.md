# 贡献指南（CONTRIBUTING）

感谢参与 PowerQuant Strategy SDK。本仓包含 Python 与 TypeScript 两套 SDK 及策略 API 契约，以 MIT 许可开源（见 [`LICENSE`](LICENSE)）。

## 开发环境与测试

Python（≥ 3.10）：

```bash
cd python
pip install -e ".[dev]"
pytest -q
```

TypeScript（Node ≥ 18，推荐 22）：

```bash
cd ts
npm ci
npm run build
npm test
```

`python/tests/test_schema_contract.py` 用 `docs/strategy-api/schema/` 校验 SDK 构造帧；改动契约或协议代码请确保两端测试通过。

## 真源与 PR 流程（D8）

**私有仓是唯一开发真源，本公开仓是导出镜像。**

1. 在 GitHub 提 issue 或 PR 讨论改动；不要在本公开镜像直接合入源码。
2. 维护者评审通过后，将改动回落到私有真源仓。
3. 下一次版本同步时由导出流程统一发布到本公开镜像（不带私有历史）。

也因此，公开镜像不接受直接改 SDK 源码并合入的 PR；文档错别字、链接与模板类小修可按同样流程提交后同步。

## 提交规范

采用 Conventional Commits：`<type>(<scope>): <subject>`，常用 `feat` / `fix` / `docs` / `test` / `ci` / `chore`；正文说明原因，一行一个变更主题。

## 契约改动纪律

命令、topic、字段等契约改动须服务端、Python SDK、TypeScript SDK 与 `docs/strategy-api/` 同波同步，兼容与弃用窗口见 [`docs/versioning.md`](docs/versioning.md)。

## 安全与行为准则

- 请勿在 issue、PR、日志或示例中粘贴 token、账户口令、真实账户、密钥或任何真实凭据。
- 漏洞请按 [`SECURITY.md`](SECURITY.md) 私密报告，不开公开 issue。
- 参与讨论请遵守 [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md)；使用问题见 [`SUPPORT.md`](SUPPORT.md)。
