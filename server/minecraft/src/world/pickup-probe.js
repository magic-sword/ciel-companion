// Opt-in measurement. No polling, movement or extra calls to the model.
function droppedItem(entity) {
  // Metadata can arrive after spawn. A missing observation must never interrupt a command.
  try { return entity.getDroppedItem?.(); } catch { return null; }
}

export class PickupProbe {
  constructor(bot, events) {
    this.bot = bot;
    this.events = events;
    this.collect = (who, drop) => {
      if (who?.id !== bot.entity?.id || !this.active) return;
      const item = droppedItem(drop);
      this.events.push('pickup_notice', { action_id: this.active.id, entity: drop.id, item: item?.name ?? null });
    };
    bot.on('playerCollect', this.collect);
  }

  sample(phase, next) {
    const { bot, active } = this;
    if (!bot.entity?.position || !bot.inventory) {
      this.events.push('pickup_sample', { action_id: active.id, phase, inventory: null, nearby: null });
      return;
    }
    const inventory = {};
    for (const item of bot.inventory.items()) inventory[item.name] = (inventory[item.name] ?? 0) + item.count;
    const nearby = [];
    for (const entity of Object.values(bot.entities)) {
      if (entity.name !== 'item' || !entity.position) continue;
      const distance = bot.entity.position.distanceTo(entity.position);
      if (distance > 8) continue;
      const item = droppedItem(entity);
      nearby.push({ id: entity.id, distance: +distance.toFixed(2), item: item?.name ?? null, count: item?.count ?? null });
    }
    this.events.push('pickup_sample', { action_id: active.id, phase, inventory, nearby, ...(next && { next }) });
  }

  start(id) {
    this.active = { id, done: false, observed: false };
    this.sample('start');
  }

  finish(id, ok) {
    if (this.active?.id !== id) return;
    this.sample('finish');
    if (ok) this.active.done = true;
    else this.active = null;
  }

  observe() {
    if (!this.active?.done || this.active.observed) return;
    this.active.observed = true;
    this.sample('observe');
  }

  beforeAction(name) {
    if (!this.active?.done) return;
    this.sample('before_action', name);
    this.active = null;
  }

  close() {
    this.bot.off('playerCollect', this.collect);
  }
}
