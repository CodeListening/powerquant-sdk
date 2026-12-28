/** Strategy —— 薄镜像基类（回调范式 + 一致性守卫 + 幂等下单 + 生命周期托管）。 */

import { PQClient, type PQClientOptions } from "./client.js";
import type { Event, SubscribeFilter } from "./protocol.js";
import type {
  Account, AccountView, Bar, Order, PositionSnapshot, ResyncResult, Tick, Trade,
} from "./models.js";

export type RunOptions = Omit<PQClientOptions, "session"> & {
  session?: string;
  topics?: string[];
  channel?: string;
};

type Hook = () => void | Promise<void>;

export abstract class Strategy {
  /** 会话/续传基线（subscribe.session；缺省自动生成；非身份）。 */
  session?: string;
  topics: string[] = ["order:*", "trade:*", "position:*", "account:*"];
  /** subscribe.filter（pre-seq 会话级过滤）。 */
  filter?: SubscribeFilter;
  /** 行情订阅通道（三段 gateway id，如 "md:ctp:default"）；topics 含行情 topic 时必填。 */
  channel?: string;
  client: PQClient | null = null;

  private _stopSignal: (() => void) | null = null;
  private _stopped = false;
  private _task: Promise<void> | null = null;

  async run(opts: RunOptions): Promise<void> {
    const client = new PQClient({
      ...opts,
      session: opts.session ?? this.session,
    });
    this.client = client;
    client.addEventHandler((ev: Event) => this._dispatch(ev));
    client.addResyncHandler((snapshot: ResyncResult) =>
      snapshot.reason === "sync_init" ? this.onResync(snapshot) : this._safe(() => this.onResync(snapshot)));
    client.addStateHandler((c: boolean) => this._safe(() => this.onConsistency(c)));
    try {
      await client.connect(opts.topics ?? this.topics, this.filter, this.channel ?? opts.channel);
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

  get consistent(): boolean { return this.client?.consistent ?? false; }

  private _dispatch(ev: Event): void {
    // 市场 topic 为 {asset}.{kind}:...；交易/账户 topic 为单段 head（无 asset 前缀）。
    const head = ev.topic.split(":", 1)[0] ?? "";
    const kind = head.includes(".") ? (head.split(".")[1] ?? "") : head;
    const d = ev.data;
    const fn = (): void | Promise<void> => {
      switch (kind) {
        case "tick": return this.onTick(d as unknown as Tick);
        case "bar": return this.onBar(d as unknown as Bar);
        case "order": return this.onOrder(d as unknown as Order);
        case "trade": return this.onTrade(d as unknown as Trade);
        case "position": return this.onPosition(d as unknown as PositionSnapshot);
        case "account": return this.onAccount(d as unknown as AccountView);
        default: return undefined;
      }
    };
    void this._safe(fn);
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
  onTick(tick: Tick): void | Promise<void> {}
  onBar(bar: Bar): void | Promise<void> {}
  onOrder(order: Order): void | Promise<void> {}
  onTrade(trade: Trade): void | Promise<void> {}
  onPosition(data: PositionSnapshot): void | Promise<void> {}
  onAccount(data: AccountView | Account): void | Promise<void> {}
  onResync(snapshot: ResyncResult): void | Promise<void> {}
  onConsistency(consistent: boolean): void | Promise<void> {}
}

