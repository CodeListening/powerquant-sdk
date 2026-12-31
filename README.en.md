# PowerQuant Strategy SDK

<!-- Brand mark SVG to be added before release; text banner for now. -->

**PowerQuant Strategy SDK (Python + TypeScript)** — the connection, authentication, subscription, reconnection-recovery and idempotent-ordering patterns are handled for you, so your strategy code contains only logic.

`MIT License` · `Python ≥ 3.10` · `Node ≥ 18` · Current version `v0.5.0` (both packages in lockstep)

Built for developers writing **futures strategies** on the PowerQuant desktop application: you write the strategy logic; the SDK handles everything between your code and the desktop's local service (REST + WebSocket, default `127.0.0.1:9600`) — and the disconnect discipline is enforced in code, not just documented.

> This English page mirrors the Chinese [`README.md`](README.md), which is the primary version. The diagram sources (`docs/images/*.mmd`) and `docs/architecture.md` figures carry Chinese labels for now; the overview figure below is the English-labeled variant, and English-labeled figure exports are tracked as a follow-up.

## System overview

```mermaid
%% Figure 1 source: docs/images/01-system-overview.mmd (labels in Chinese)
flowchart LR
  subgraph PC["Your machine"]
    S["Your strategy process<br/>powerquant SDK (open source · this repo)"]
    D["PowerQuant desktop<br/>(closed source · free download)"]
  end
  B["Futures broker front (CTP)"]
  M["Market data sources"]
  S -- "REST + WebSocket<br/>127.0.0.1:9600" --> D
  D <--> B
  D <--> M
  classDef oss fill:#e6f4ea,stroke:#2da44e,color:#1a7f37,stroke-width:2px;
  classDef closed fill:#f6f8fa,stroke:#8c959f,color:#57606a;
  class S oss;
  class D,B,M closed;
```

Legend: **green = open source in this repo**, grey = closed-source products. The desktop app and your strategy run on the same machine; strategies connect over the local loopback interface, while the desktop handles broker and market-data connections.

## What the SDK manages for you

| Concern | SDK behavior |
|---|---|
| Identity / auth | Identity = token id (orders carry `source = strategy:<token-id>`); REST always sends `Authorization: Bearer`; WS uses the handshake subprotocol `Sec-WebSocket-Protocol: pq.v1, pq-token.<base64url(token)>` (token is never placed in URLs) |
| Session | Reconnects re-run `hello` automatically (empty params, no identity claims; the `md_source` preference is retired); `session` defaults to an auto-generated value that stays stable per connection instance |
| Subscription resume | Automatic `subscribe(topics, session, last_seq[, filter])`; the seq baseline survives reconnects |
| Subscription filter | `subscribe(filter=...)` with `{account?, asset?, kind?}`: OR within a field, AND across fields; pre-seq (filtered frames consume no seq); changing the filter requires resubscribing and triggers a resync |
| Gap replay | After reconnect, missing frames are replayed in original seq order; during replay the client is **inconsistent** (`consistent == false`) until every replayed frame is consumed |
| Full resync | Gaps beyond the replay window → REST snapshots (accounts/positions/orders) → `on_resync` calibration → consistent only when all three succeed |
| Consistency guard | Calling `place_order` while inconsistent is rejected locally (`InconsistentStateError`) — **no ordering before state is consistent** |
| Idempotent ordering | `client_order_id` is auto-generated (with a per-process random factor to avoid cross-restart collisions); retrying with the same key never creates a second broker order (`deduped=true` is reported); the server-side idempotency registry mirror is persisted in `idem_state.json` and restored after restart; corrupted/unknown-version state is fail-closed (keyed orders rejected loudly) |
| Divergence window | On reply timeout / closed reply channel, the SDK reconciles by key automatically; a confirmed acceptance returns `reconciled=True`; still unknown raises `UnknownOutcome` — **a second order is never sent automatically** |
| Risk semantics | Rejections raise `PlaceOrderError(code="risk_rejected")` with messages shaped `[gate] reason`; every order passes the server-side risk engine, no bypass |
| Heartbeat | Server heartbeat frames are ignored and refresh the silence timer; inbound silence beyond the timeout triggers reconnect (default 30 s, disableable) |
| Market-data routing | Strategy class attribute `channel` (three-segment gateway id, e.g. `md:ctp:default`; required for market subscriptions); historical queries pass `source` through; bar `extra.src` is passed through for verification |

### Market-data permissions and login gate (R10, additive)

- **Login gate (locked by default)**: until the desktop app logs in to the platform, only seven whitelisted commands are reachable; all others return `unauthorized` `[need_login]` (WS closes with `1008 need_login`). The SDK maps 401/403/1008 to `GateDenied`/`GateDeniedError` (keeping `reason`), stops auto-reconnect, never loops QR login or replays rejected commands; unreadable WS handshakes are probed via `GET /api/v1/status`.
- **Permission policy**: `getMdPermissionPolicy()` (Python `get_md_permission_policy()`) sends empty params and validates the 13-key response strictly (`ProtocolError` on missing/wrong types); unavailable policies return `unreachable` with `details.reason="policy_unavailable"`.
- **Subscription limit**: error code `subscription_limit` maps to `SubscriptionLimitError` (symbol capacity cap, not a time rate limit; attributes `limitType`/`limit`/`usedSymbols`/`requestedNewSymbols`/`policyVersion`); rejected commands are not auto-replayed.
- **Bars are final-only**: `getBars`/`get_bars` never return forming bars (desktop defaults to `include_forming=false`); empty results surface as `timeout`/`empty`/`unreachable`.
- **Compatibility**: older clients still fail with `CommandError` on the new `subscription_limit` code and ignore added response keys; new SDKs pass through `malformed` "unknown command" from older desktops; legacy long channel names are accepted on input while outputs use canonical short three-segment IDs.

## Installation

**Python** (package name `powerquant`, Python ≥ 3.10, runtime deps only `websockets` + `httpx`):

```bash
# Development install (run inside python/):
pip install -e ".[dev]"
# PyPI publication is on hold for now: when it ships, the package name will be powerquant.
```

**TypeScript** (package name `powerquant`, browsers and Node ≥ 22 work out of the box, zero runtime dependencies; Node 18/20 need a `ws` factory injected, see below and the FAQ):

```bash
# npm registry publication is on hold for now: the future package name is powerquant.
# Get the source package from Releases / the official site; build locally (inside ts/):
npm install --no-save typescript   # one-time toolchain
npm run build                      # produces dist/
```

## Upgrade notes (0.3.0 → 0.4.0, BREAKING)

- **Trade/account topics drop the asset prefix**: `order:<symbol>` / `trade:<symbol>` / `position:<account>` / `account:<account>` (wildcards `order:*` / `trade:*` / `position:*` / `account:*`); legacy forms such as `{asset}.order:...` are rejected, and `fut.*` no longer covers trade events.
- **Token management**: new `delete_token` / `deleteToken` (command `token_delete`, admin-level; physical delete, no tombstone, id reusable), distinct from `revoke_token` / `revokeToken` (revoke keeps a tombstone).
- Full migration notes: [`CHANGELOG.md`](CHANGELOG.md) and [`docs/versioning.md`](docs/versioning.md).

## Quick start

> **W-7 breaking**: public `request`/`rest_get`/`rest_cmd`, the six token methods and `get_strategies` are removed; low-level `sync_init`/`sync_confirm` are internal; Python `start` is renamed to `connect`; account reads/cancel/get-by-id require explicit non-empty `account` (`cancel_order(account, order_id)`); `discover()` calls `GET /api/v1/discover` strictly (raises `ProtocolError` on missing keys); `get_security_list` is renamed to `get_instruments`.
>
> The public surface is flat methods (`connect()`, `discover()`, `get_bars()`, `ensure_md_subscribed()`, `subscribe()`, `place_order()`, `cancel_order(account, order_id)`, etc.)

### Python

```python
import asyncio
from powerquant import Strategy


class MaCross(Strategy):
    channel = "md:ctp:default"          # market subscriptions need an explicit three-segment gateway id
    session = "ma-cross/i-01"           # session/resume baseline (auto-generated by default; not identity)
    topics = ["fut.tick:rb2705.SHFE", "order:*", "trade:*",
              "position:*", "account:*"]
    # Optional subscription filter (OR within a field, AND across fields)
    filter = {"account": ["<your-account>"]}

    async def on_tick(self, tick):
        # Event callbacks keep firing while inconsistent; ordering is guarded by the SDK
        if not self.consistent:
            return
        receipt = await self.client.place_order(
            account="<your-account>", inst="rb2705.SHFE",
            direction="buy", offset="open", order_type="gfd",
            price=tick["last"] - 5, volume=1,
        )
        print("accepted:", receipt.order_ref, receipt.state)   # accepted ≠ filled

    async def on_order(self, order):
        print("order:", order["status"], order.get("client_order_id"), order.get("source"))

    async def on_trade(self, trade):
        print("trade:", trade["price"], trade["volume"])


async def main():
    await MaCross().run("ws://127.0.0.1:9600/ws", token="pq_xxx")


if __name__ == "__main__":
    asyncio.run(main())
```

### TypeScript

```ts
import { PQClient } from "powerquant";

const client = new PQClient({
  baseUrl: "http://127.0.0.1:9600",
  token: "<token>",            // auth is always on: REST Bearer + WS subprotocol
  session: "node-demo/i-1",    // resume baseline (auto-generated by default; not identity)
});
await client.connect(["order:*"]);
const receipt = await client.placeOrder({
  account: "<your-account>", inst: "au2612.SHFE", direction: "buy", offset: "open",
  price: 3000, volume: 1,
});
console.log(receipt.orderRef, receipt.clientOrderId, receipt.source); // accepted ≠ filled
await client.close();
```

> Node 18/20 lack a global `WebSocket`: install `ws` and inject a factory (Node ≥ 22 and browsers need nothing), see [`ts/README.md`](ts/README.md).

## Download the desktop app

> **The PowerQuant desktop application is the server your SDK connects to: closed source, free to use.** It connects to the futures broker and market-data sources and exposes the REST + WebSocket API locally (authentication is always on).
>
> **[Download PowerQuant Desktop](https://www.powerquant.top/download)**

## Documentation index

| Document | Contents |
|---|---|
| [`docs/quickstart.md`](docs/quickstart.md) | First run: install the desktop app → enable the API → create a token → run your first strategy |
| [`docs/architecture.md`](docs/architecture.md) | Architecture reference: figures 1–6 plus lifecycle / idempotency / reconnection chapters |
| [`docs/topics.md`](docs/topics.md) | Event topic vocabulary, asset and period tables, subscription filters |
| [`docs/contract.md`](docs/contract.md) | Trading contract (human-readable, strategy-facing) |
| [`docs/strategy-api/README.md`](docs/strategy-api/README.md) | Machine-readable contract glossary (OpenAPI / AsyncAPI / JSON Schema) |
| [`docs/troubleshooting.md`](docs/troubleshooting.md) | Common errors and fixes (401 / 403 / risk_rejected / divergence window…) |
| [`docs/faq.md`](docs/faq.md) | FAQ (closed-source impact, token permissions, remote access, release cadence) |
| [`docs/versioning.md`](docs/versioning.md) | Versioning and compatibility policy (SemVer, additive-only contract, deprecation windows) |
| [`python/README.md`](python/README.md) / [`ts/README.md`](ts/README.md) | Per-language install / API reference / examples |

## Open / closed source boundary

- **This repo contains only the strategy SDK and the strategy API contract** (MIT): `python/`, `ts/`, `docs/`, examples and tests.
- **The PowerQuant desktop application is not open source** (closed source, free to download and use); the market-data server is not open source either.
- The SDK is a **client** of the desktop app: this repo explains how to connect; the desktop implementation is out of scope here.
- Single-source contract: there is exactly one machine-readable contract (`docs/strategy-api/`); SDKs and the contract share versions and tests validate against the same source.

## Contributing & license

- Released under the MIT license, see [`LICENSE`](LICENSE); version history in [`CHANGELOG.md`](CHANGELOG.md).
- Issues and PRs are welcome; before contributing read [`CONTRIBUTING.md`](CONTRIBUTING.md) and [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md); report vulnerabilities privately via [`SECURITY.md`](SECURITY.md); support channels in [`SUPPORT.md`](SUPPORT.md).
- Contract changes (commands / topics / fields) must land in lockstep across the server, both SDKs and the contract docs — see [`docs/versioning.md`](docs/versioning.md).
