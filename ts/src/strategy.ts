/** Strategy —— 薄镜像基类（回调范式 + 一致性守卫 + 幂等下单 + 生命周期托管）。 */

import {
  PQClient, type PlaceOrderParams, type PlaceReceipt, type PQClientOptions,
} from "./client.js";
import type { Event, SubscribeFilter } from "./protocol.js";
import type { Json } from "./errors.js";

export type RunOptions = Omit<PQClientOptions, "session"> & {
  session?: string;
  topics?: string[];
};

type Hook = () => void | Promise<void>;

export abstract class Strategy {
  /** 会话/续传基线（subscribe.session；缺省自动生成；非身份）。 */
  session?: string;
  topics: string[] = ["order:*", "trade:*", "position:*", "account:*"];
  /** subscribe.filter（pre-seq 会话级过滤）。 */
  filter?: SubscribeFilter;
  mdSource?: string;
  client: PQClient | null = null;

  private _stopSignal: (() => void) | null = null;
  private _stopped = false;
  private _task: Promise<void> | null = null;

  async run(opts: RunOptions): Promise<void> {
    const client = new PQClient({
      ...opts,
      session: opts.session ?? this.session,
      mdSource: this.mdSource ?? opts.mdSource,
    });
    this.client = client;
    client.addEventHandler((ev: Event) => this._dispatch(ev));
    client.addResyncHandler((snapshot: Json) => this._safe(() => this.onResync(snapshot)));
    client.addStateHandler((c: boolean) => this._safe(() => this.onConsistency(c)));
    try {
      await client.connect(opts.topics ?? this.topics, this.filter);
      // 启动校准失败保持不一致态：等恢复一致后再调 onStart（不抢跑）
      while (!client.consistent && !this._stopped) {
        await new Promise<void>((resolve) => setTimeout(resolve, 25));
      }
      if (!this._stopped) await this._safe(() => this.onStart());
      await new Promise<void>((resolve) => {
        this._stopSignal = resolve;
        if (this._stopped) resolve();
      });
    } finally {
      // try/finally：异常与 Ctrl-C 都保证 onStop + close 收尾。
      try {
        await this._safe(() => this.onStop());
      } finally {
        await client.close();
        this.client = null;
        this._stopSignal = null;
      }
    }
  }

  startInTask(opts: RunOptions): Promise<void> {
    this._task = this.run(opts);
    return this._task;
  }

  async stop(): Promise<void> {
    this._stopped = true;
    this._stopSignal?.();
    if (this._task) {
      try { await this._task; } catch { /* 运行异常由调用方从 run/startInTask 观察 */ }
      this._task = null;
    }
  }

  placeOrder(p: PlaceOrderParams): Promise<PlaceReceipt> {
    if (!this.client) throw new Error("策略未运行（run/startInTask 之后再下单）");
    return this.client.placeOrder(p);
  }

  retryPlaceOrder(receipt: PlaceReceipt, overrides: Partial<PlaceOrderParams> = {}): Promise<PlaceReceipt> {
    if (!this.client) throw new Error("策略未运行");
    return this.client.retryPlaceOrder(receipt, overrides);
  }

  get consistent(): boolean { return this.client?.consistent ?? false; }

  private _dispatch(ev: Event): void {
    const table: Record<string, (payload: Json) => void | Promise<void>> = {
      tick: (p) => this.onTick(p),
      bar: (p) => this.onBar(p),
      order: (p) => this.onOrder(p),
      trade: (p) => this.onTrade(p),
      position: (p) => this.onPosition(p),
      account: (p) => this.onAccount(p),
    };
    // 市场 topic 为 {asset}.{kind}:...；交易/账户 topic 为单段 head（无 asset 前缀）。
    const head = ev.topic.split(":", 1)[0] ?? "";
    const kind = head.includes(".") ? (head.split(".")[1] ?? "") : head;
    const fn = table[kind];
    if (fn) void this._safe(() => fn(ev.data));
  }

  private async _safe(fn: Hook): Promise<void> {
    try {
      await fn();
    } catch {
      // 回调异常不拖垮事件泵。
    }
  }

  // 缺省 no-op 钩子（可同步或 async）。
  onStart(): void | Promise<void> {}
  onStop(): void | Promise<void> {}
  onTick(tick: Json): void | Promise<void> {}
  onBar(bar: Json): void | Promise<void> {}
  onOrder(order: Json): void | Promise<void> {}
  onTrade(trade: Json): void | Promise<void> {}
  onPosition(data: Json): void | Promise<void> {}
  onAccount(data: Json): void | Promise<void> {}
  onResync(snapshot: Json): void | Promise<void> {}
  onConsistency(consistent: boolean): void | Promise<void> {}
}

