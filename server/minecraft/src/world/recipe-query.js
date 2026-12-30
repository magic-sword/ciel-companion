import { getItemCraftingRecipes } from '../vendor/mindcraft/src/utils/mcdata.js';
import { getInventoryCounts, getNearestBlock } from '../vendor/mindcraft/src/agent/library/world.js';

// Look for a short recipe using only held materials. No mining, movement or
// execution. If no combination is found, leave the full plan to Mindcraft.
export function heldRecipe(item, quantity, inventory, table) {
  if (!Number.isSafeInteger(quantity) || quantity < 1) return null;
  const cache = new Map();
  let budget = 128;
  function supply(name, needed, stock, path) {
    if (path.length >= 3 || path.includes(name) || budget <= 0) return null;
    if (!cache.has(name)) cache.set(name, getItemCraftingRecipes(name) ?? []);
    for (const [inputs, result] of cache.get(name)) {
      if (--budget < 0) return null;
      if (result.requiresTable && !table) continue;
      const runs = Math.ceil(needed / result.craftedCount);
      const output = runs * result.craftedCount;
      if (!Number.isSafeInteger(output) || output < needed) continue;
      const costs = Object.entries(inputs).map(([key, n]) => [key, n * runs]);
      if (!costs.length || costs.some(([, n]) => !Number.isSafeInteger(n) || n <= 0)) continue;
      // Reserve all direct ingredients before spending any on subrecipes.
      let remaining = { ...stock };
      const missing = [];
      for (const [key, n] of costs) {
        const take = Math.min(remaining[key] ?? 0, n);
        remaining[key] = (remaining[key] ?? 0) - take;
        if (take < n) missing.push([key, n - take]);
      }
      const steps = [];
      for (const [key, n] of missing) {
        const part = supply(key, n, remaining, [...path, name]);
        if (!part) { remaining = null; break; }
        remaining = part.remaining;
        steps.push(...part.steps);
      }
      if (!remaining) continue;
      remaining[name] = (remaining[name] ?? 0) + output - needed;
      steps.push({ item: name, runs, inputs: Object.fromEntries(costs), output });
      return { steps, remaining };
    }
    return null;
  }
  return supply(item, quantity, inventory, [])?.steps ?? null;
}

export function heldRecipeText(bot, [item, quantity], craftItems = false) {
  const stock = getInventoryCounts(bot);
  const table = stock.crafting_table > 0 || getNearestBlock(bot, 'crafting_table', 16) != null;
  const steps = heldRecipe(item, quantity, stock, table);
  if (!steps) return null;
  const lines = steps.map(({ item, runs, inputs, output }) => {
    const materials = Object.entries(inputs).map(([key, n]) => `${key} ×${n}`).join(' + ');
    const call = craftItems ? `craftItems("${item}", ${output})` : `craftRecipe("${item}", ${runs})`;
    return `${call}：${materials} → ${item} ×${output}（1回で${output / runs}個）`;
  });
  return [`手持ちの材料で追加製作する例（${item} の所持数 ${stock[item] ?? 0}、追加希望 ${quantity}個）`, ...lines].join('\n');
}
