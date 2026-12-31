// Opt-in measurement. No polling, movement or extra calls to the model.
import { droppedItem, nearbyDrops, position } from './drops.js';
import { inventory as playerInventory } from './inventory-sync.js';

export class PickupProbe {
  constructor(bot, events) {
    this.bot = bot;
    this.events = events;
    this.collect = (who, drop) => {
      if (who?.id !== bot.entity?.id) return;
      const item = droppedItem(drop);
      this.events.push('pickup_notice', { action_id: this.active?.id ?? null, entity: drop.id, item: item?.name ?? null,
        position: position(bot.entity), during: this.active?.nextId ?? null });
    };
    this.drop = entity => {
      if (!this.active) return;
      const item = droppedItem(entity);
      this.active.drops.add(entity.id);
      this.events.push('pickup_drop', { action_id: this.active.id, entity: entity.id, item: item?.name ?? null,
        count: item?.count ?? null, position: position(entity), during: this.active.nextId ?? null });
    };
    this.gone = entity => {
      if (!this.active?.drops.delete(entity.id)) return;
      // Leaving the client's entity list alone cannot prove pickup or despawn.
      this.events.push('pickup_gone', { action_id: this.active.id, entity: entity.id,
        position: position(entity), bot_position: position(bot.entity), during: this.active.nextId ?? null });
    };
    // The pathfinder can place scaffolding without emitting blockPlaced.
    // Observe nearby changes, including those not attributable to this bot.
    this.placed = (old, block) => {
      if (!this.active || !old || !block?.position || !bot.entity?.position
          || !['air', 'cave_air'].includes(old.name) || !['dirt', 'cobblestone'].includes(block.name)
          || block.position.distanceTo(bot.entity.position) > 6) return;
      this.events.push('pickup_place', { action_id: this.active.id, during: this.active.nextId ?? null,
        block: block.name, position: position(block), bot_position: position(bot.entity),
        building: bot.pathfinder?.isBuilding?.() ?? null });
    };
    bot.on('blockUpdate', this.placed);
    this.dug = block => {
      // Include pathfinding digs outside direct break/collection windows.
      const action = this.active?.done ? this.active.nextId : this.active?.id;
      this.events.push('pickup_dig', { action_id: action ?? null, position: position(block),
        plugin: bot.collectBlock?.targets ? !bot.collectBlock.targets.empty : null,
        held: bot.heldItem?.name ?? null, bot_position: position(bot.entity) });
    };
    const track = kind => goal => {
      const entity = goal?.entity;
      if (!this.active || this.active.done || entity?.name !== 'item') return;
      this.events.push(kind, { action_id: this.active.id, entity: entity.id,
        item: droppedItem(entity)?.name ?? null, position: position(entity), bot_position: position(bot.entity) });
    };
    this.approach = track('pickup_approach');
    this.arrive = track('pickup_arrive');
    bot.on('goal_updated', this.approach);
    bot.on('goal_reached', this.arrive);
    bot.on('diggingCompleted', this.dug);
    bot.on('entityGone', this.gone);
    bot.on('itemDrop', this.drop);
    bot.on('playerCollect', this.collect);
  }

  sample(phase, next) {
    const { bot, active } = this;
    if (!bot.entity?.position || !bot.inventory) {
      this.events.push('pickup_sample', { action_id: active.id, phase, inventory: null, nearby: null });
      return;
    }
    const inventory = playerInventory(bot);
    const nearby = nearbyDrops(bot);
    this.events.push('pickup_sample', { action_id: active.id, phase, inventory, nearby, position: position(bot.entity),
      grounded: bot.entity.onGround, held: bot.heldItem?.name ?? null,
      ...(active.nextId && { next_id: active.nextId }), ...(next && { next }) });
  }

  start(id) {
    this.active = { id, done: false, observed: false, drops: new Set() };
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

  observe(surroundings) {
    if (surroundings) this.events.push('pickup_view', { surroundings });
    if (!this.active?.done || this.active.observed || this.active.nextId) return;
    this.active.observed = true;
    this.sample('observe');
  }

  beforeAction(name, id) {
    if (!this.active?.done || this.active.nextId) return;
    this.active.nextId = id;
    this.sample('before_action', name);
    // Each collection or direct break starts its own window.
    if (name === '!collectBlocks' || name === '!breakBlockAt') this.active = null;
  }

  close() {
    this.bot.off('blockUpdate', this.placed);
    this.bot.off('goal_updated', this.approach);
    this.bot.off('goal_reached', this.arrive);
    this.bot.off('diggingCompleted', this.dug);
    this.bot.off('entityGone', this.gone);
    this.bot.off('itemDrop', this.drop);
    this.bot.off('playerCollect', this.collect);
  }
}
