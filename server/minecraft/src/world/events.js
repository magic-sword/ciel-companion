// 世界APIの出来事の列（docs/games/world-api-ja.md）。番号付きで残し、呼ぶ側は「この番号より後」を読む。
// 古いものから捨てる。読む側が待つときは、新しい出来事か期限まで待つ。

export class EventLog {
  constructor({ max = 1000 } = {}) {
    this.max = max;
    this.items = [];
    this.seq = 0;
    this.waiters = new Set();
  }

  push(kind, data = {}) {
    const e = { seq: ++this.seq, at: Date.now() / 1000, kind, ...data };
    this.items.push(e);
    if (this.items.length > this.max) this.items.splice(0, this.items.length - this.max);
    for (const wake of this.waiters) wake();
    this.waiters.clear();
    return e;
  }

  // after より後の出来事。捨てた範囲を読もうとしたら dropped で知らせる
  since(after = 0, limit = 100) {
    const first = this.items[0]?.seq ?? this.seq + 1;
    const events = this.items.filter(e => e.seq > after).slice(0, limit);
    return { events, next: events.length ? events[events.length - 1].seq : Math.max(after, 0), dropped: after + 1 < first && this.items.length > 0 };
  }

  async wait(after = 0, ms = 0, limit = 100) {
    let r = this.since(after, limit);
    if (r.events.length || ms <= 0) return r;
    await new Promise(resolve => {
      const timer = setTimeout(() => { this.waiters.delete(done); resolve(); }, ms);
      const done = () => { clearTimeout(timer); resolve(); };
      this.waiters.add(done);
    });
    return this.since(after, limit);
  }

  wakeAll() {
    for (const wake of this.waiters) wake();
    this.waiters.clear();
  }
}
