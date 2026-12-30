import { awaitInventoryGain } from './inventory-sync.js';
import { getFuelSmeltOutput, getSmeltingFuel, isSmeltable } from '../vendor/mindcraft/src/utils/mcdata.js';
import { getInventoryCounts, getNearestBlock } from '../vendor/mindcraft/src/agent/library/world.js';

// Mirror the pinned smeltItem selection. A nearby furnace can have its own fuel.
// Without a carried furnace, Mindcraft may walk back to a station at the base.
export function smeltShortage(bot, [item, count = 1]) {
  if (!isSmeltable(item)) return null;
  const held = getInventoryCounts(bot);
  if (!held.furnace) return null;
  const fuel = getSmeltingFuel(bot);
  const needed = fuel && Math.ceil(count / getFuelSmeltOutput(fuel.name));
  let reason;
  if ((held[item] ?? 0) < count) reason = `You do not have enough ${item} to smelt.`;
  else if (!fuel) reason = `You have no fuel to smelt ${item}, you need coal, charcoal, or wood.`;
  else if (fuel.count < needed)
    reason = `You don't have enough ${fuel.name} to smelt ${count} ${item}; you need ${needed}.`;
  if (!reason || getNearestBlock(bot, 'furnace', 16)) return null;
  return reason;
}

// Mindcraft returns early on missing inputs or fuel without closing the
// furnace. The next inventory craft would then wait on the wrong window.
export function closeSmeltWindow(bot, previous) {
  const current = bot?.currentWindow;
  if (current && current !== previous &&
      ['minecraft:furnace', 'minecraft:blast_furnace', 'minecraft:smoker'].includes(current.type))
    return bot.closeWindow(current);
}

// The upstream command schedules an inventory refresh 500 ms after successful smelting.
export function awaitSmeltOutput(bot, before, [input, count = 1], output, signal, limitMs = 1000) {
  if (!before || typeof output !== 'string') return;
  const reports = [...output.matchAll(/^Successfully smelted (\w+), got (\d+) (\w+)\.$/gm)];
  if (reports.length !== 1) return;
  const [, source, quantity, item] = reports[0];
  if (source !== input || Number(quantity) !== count || !Number.isSafeInteger(count) || count < 1) return;
  return awaitInventoryGain(bot, item, (before[item] ?? 0) + count, signal, limitMs);
}
