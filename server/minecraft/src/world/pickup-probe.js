// Opt-in measurement. No polling, movement or extra calls to the model.
function droppedItem(entity) {
  // Metadata can arrive after spawn. A missing observation must never interrupt a command.
  try { return entity.getDroppedItem?.(); } catch { return null; }
}

function position(entity) {
  const p = entity?.position;
  return p ? [p.x, p.y, p.z].map(x => +x.toFixed(2)) : null;
}

export class PickupProbe {
  constructor(bot, events) {
    this.bot = bot;
    this.events = events;
    this.collect = (who, drop) => {
      if (who?.id !== bot.entity?.id || !this.active) return;
      const item = droppedItem(drop);
      this.events.push('pickup_notice', { action_id: this.active.id, entity: drop.id, item: item?.name ?? null,
        position: position(bot.entity), during: this.active.nextId ?? null });
    };
    this.drop = entity => {
      if (!this.active) return;
      const item = droppedItem(entity);
      this.events.push('pickup_drop', { action_id: this.active.id, entity: entity.id, item: item?.name ?? null,
        count: item?.count ?? null, position: position(entity), during: this.active.nextId ?? null });
    };
    bot.on('itemDrop', this.drop);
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
      nearby.push({ id: entity.id, position: position(entity), distance: +distance.toFixed(2), item: item?.name ?? null, count: item?.count ?? null });
    }
    this.events.push('pickup_sample', { action_id: active.id, phase, inventory, nearby, position: position(bot.entity),
      ...(active.nextId && { next_id: active.nextId }), ...(next && { next }) });
  }

  start(id) {
    this.active = { id, done: false, observed: false };
    this.sample('start');
  }

  finish(id, ok) {
    if (this.active?.nextId === id) {
      this.sample('after_action');
      this.active = null;
      return;
    }
    if (this.active?.id !== id) return;
    this.sample('finish');
    if (ok) this.active.done = true;
    else this.active = null;
  }

  observe() {
    if (!this.active?.done || this.active.observed || this.active.nextId) return;
    this.active.observed = true;
    this.sample('observe');
  }

  beforeAction(name, id) {
    if (!this.active?.done || this.active.nextId) return;
    this.active.nextId = id;
    this.sample('before_action', name);
    // Another collection starts its own window. Never credit its pickups to the previous one.
    if (name === '!collectBlocks') this.active = null;
  }

  close() {
    this.bot.off('itemDrop', this.drop);
    this.bot.off('playerCollect', this.collect);
  }
}
