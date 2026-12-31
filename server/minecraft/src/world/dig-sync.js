import pf from 'mineflayer-pathfinder';
import { droppedItem } from './drops.js';
import { nearFeet } from './collection.js';

// Bound a direct digDown by loaded terrain. Keep the upstream fluid and fall checks.
export function depthBeforeBedrock(bot, requested) {
  const feet = bot.entity.position.floored();
  const minY = bot.game?.minY;
  if (!Number.isSafeInteger(minY) || !Number.isSafeInteger(requested)) return null;
  const limit = Math.min(requested, feet.y - minY);
  for (let i = 1; i <= limit; i++) {
    const block = bot.blockAt(feet.offset(0, -i, 0));
    if (!block || block.name === 'water' || block.name === 'lava') break;
    if (block.name === 'bedrock') return i - 1;
  }
  return null;
}

// In a vertical shaft the highest block in the bot's own column is its floor.
// Only redirect an open, single-cell shaft with a level, walkable rim.
const shaftWalls = new Set(['grass_block', 'dirt', 'stone', 'deepslate', 'cobblestone', 'andesite', 'diorite', 'granite']);
export function shaftExit(bot) {
  const feet = bot.entity.position.floored();
  const { minY, height } = bot.game ?? {};
  if (!Number.isInteger(minY) || !Number.isInteger(height)) return null;
  const sides = [feet.offset(1, 0, 0), feet.offset(-1, 0, 0), feet.offset(0, 0, 1), feet.offset(0, 0, -1)];
  const air = b => b?.name === 'air' || b?.name === 'cave_air';
  for (let dy = 0; dy <= 16; dy++) {
    const ring = sides.map(p => bot.blockAt(p.offset(0, dy, 0)));
    if (ring.every(air)) {
      if (!dy || !sides.every(p => air(bot.blockAt(p.offset(0, dy + 1, 0))))) return null;
      for (let y = feet.y; y < minY + height; y++) {
        if (!air(bot.blockAt(feet.offset(0, y - feet.y, 0)))) return null;
      }
      return sides[0].offset(0, dy, 0);
    }
    if (!ring.every(b => shaftWalls.has(b?.name))) return null;
  }
  return null;
}

// Mineflayer predicts air before the server sends the dropped entity. Mindcraft's
// in-reach path looks for nearby items immediately after dig() resolves.
export function syncDirectDig(bot, current, limitMs = 350) {
  if (typeof bot.dig !== 'function') return;
  const dig = bot.dig.bind(bot);
  if (bot.pathfinder?.goto) {
    const go = bot.pathfinder.goto.bind(bot.pathfinder);
    bot.pathfinder.goto = (goal, ...args) => {
      const command = current();
      if (command?.directDrop && goal instanceof pf.goals.GoalFollow && goal.entity === command.directDrop) {
        command.directDrop = null;
        if (goal.rangeSq === 1 && !command.token.signal.aborted && bot.collectBlock.targets.empty
            && levelLanding(bot, goal.entity.position)) {
          goal = new pf.goals.GoalFollow(goal.entity, 0);
          command.dropSync.closer = (command.dropSync.closer ?? 0) + 1;
        }
      }
      return go(goal, ...args);
    };
  }
  bot.dig = (block, ...args) => {
    const command = current();
    const at = command?.breakAt;
    // A distant break can expose a drop before the next decision. Only match
    // the requested block, never a block dug by the pathfinder on the way.
    const exact = at?.length === 3 && block?.position && at[0] === block.position.x
      && at[1] === block.position.y && at[2] === block.position.z;
    const target = exact && !nearFeet(bot, at) ? block.name : command?.collection?.[0];
    if (command?.collection) command.directDrop = null;
    // The collectblock plugin already subscribes to drops and waits ten ticks.
    if (!target || !bot.collectBlock?.targets?.empty || !block?.position) return dig(block, ...args);
    const drops = bot.registry.blocksByName[block.name]?.drops;
    const item = drops?.length === 1 && bot.registry.items[drops[0]]?.name;
    if (!item || (target !== block.name && target !== item)) return dig(block, ...args);
    return waitForDrop(bot, command, item, block.position.offset(0.5, 0.5, 0.5),
      () => dig(block, ...args), limitMs);
  };
}

// A one-block goal can finish on the neighbouring tile before pickup. Only
// tighten the existing route on level, clear ground for this exact drop.
function levelLanding(bot, position) {
  const feet = position.floored();
  return feet.y === Math.floor(bot.entity.position.y)
    && bot.blockAt(feet)?.name === 'air'
    && bot.blockAt(feet.offset(0, 1, 0))?.name === 'air'
    && bot.blockAt(feet.offset(0, -1, 0))?.boundingBox === 'block';
}

async function waitForDrop(bot, command, item, center, dig, limitMs) {
  const signal = command.token.signal;
  let finish, timer;
  const ready = new Promise(resolve => { finish = resolve; });
  const onDrop = entity => {
    if (entity.position?.distanceTo(center) <= 1 && droppedItem(entity)?.name === item) finish(entity);
  };
  const cancel = () => finish('cancelled');
  bot.on('itemDrop', onDrop);
  bot.once('end', cancel);
  signal.addEventListener('abort', cancel, { once: true });
  try {
    const result = await dig();
    const start = performance.now();
    timer = setTimeout(() => finish('timeout'), limitMs);
    const outcome = signal.aborted ? 'cancelled' : await ready;
    const reason = typeof outcome === 'string' ? outcome : 'appeared';
    if (reason === 'appeared' && command.collection) command.directDrop = outcome;
    const stats = command.dropSync ??= { appeared: 0, timeout: 0, cancelled: 0, ms: 0 };
    if (reason === 'appeared' && command.breakAt) {
      stats.item = item;
      command.removalDrop = outcome;
    }
    stats[reason]++;
    stats.ms += Math.round(performance.now() - start);
    return result;
  } finally {
    clearTimeout(timer);
    bot.off('itemDrop', onDrop);
    bot.off('end', cancel);
    signal.removeEventListener('abort', cancel);
  }
}
