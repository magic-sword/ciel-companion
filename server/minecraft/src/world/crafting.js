// Resolve after any previous command has settled. Match the recipe order of
// Mindcraft's craftRecipe, including alternate recipes with different yields.
export function itemCraft(bot, [item, quantity], recipes) {
  const id = bot.registry.itemsByName[item]?.id;
  const recipe = id && (bot.recipesFor(id, null, 1, null)[0] ?? bot.recipesFor(id, null, 1, true)[0]);
  const perRun = recipe?.result?.count ?? recipes(item)?.[0]?.[1].craftedCount ?? null;
  // With no recipe, let Mindcraft report that fact without assuming a yield.
  const runs = perRun ? Math.ceil(quantity / perRun) : 1;
  return { craft: [item, runs], quantity, perRun, text: `!craftRecipe("${item}", ${runs})` };
}

// The pinned Mindcraft command reports recipe runs. A run can produce several items.
export function craftReport([item, requested], output) {
  const unknown = { item, requested, reported: null, status: 'unknown' };
  if (typeof output !== 'string' || !Number.isSafeInteger(requested) || requested < 1) return unknown;
  const matches = [];
  for (const line of output.split(/\r?\n/)) {
    const success = /^Successfully crafted (\w+), you now have \d+ (\w+)\.$/.exec(line);
    if (success && success[1] === item && success[2] === item)
      matches.push({ reported: requested, status: 'complete' });
    else if (line.startsWith(`You do not have the resources to craft a ${item}. It requires: `))
      matches.push({ reported: 0, status: 'blocked', reason: 'missing_materials' });
    else if (line.startsWith(`Crafting ${item} requires a crafting table.`))
      matches.push({ reported: 0, status: 'blocked', reason: 'missing_table' });
    else if (line === `${item} is either not an item, or it does not have a crafting recipe!`)
      matches.push({ reported: 0, status: 'blocked', reason: 'no_recipe' });
    else {
      const partial = /^Not enough (\w+) to craft (\d+), crafted (\d+)\. You now have \d+ (\w+)\.$/.exec(line);
      if (partial && partial[4] === item && Number(partial[2]) === requested) {
        const reported = Number(partial[3]);
        matches.push(reported < requested ? { reported, status: reported ? 'partial' : 'blocked',
          reason: 'missing_materials', limiting: partial[1] } : unknown);
      }
    }
  }
  return matches.length === 1 ? { item, requested, ...matches[0] } : unknown;
}

// Compare the same batch size across material variants. These are direct
// ingredient counts, not a promise that all subrecipes can run together.
export function materialEvidence(craft, inventory, recipes) {
  if (!inventory || craft.status !== 'blocked' || craft.reason !== 'missing_materials') return {};
  const variants = recipes(craft.item);
  if (!variants?.length) return {};
  let materials, best = Infinity;
  for (const [inputs, result] of variants) {
    if (result.craftedCount !== variants[0][1].craftedCount) continue;
    const candidate = Object.entries(inputs).map(([item, count]) => {
      const required = count * craft.requested;
      const held = inventory[item] ?? 0;
      return { item, required, held, missing: Math.max(0, required - held) };
    });
    if (!candidate.length || candidate.some(m => !Number.isSafeInteger(m.required))) continue;
    const deficit = candidate.reduce((sum, m) => sum + m.missing, 0);
    if (deficit < best) { best = deficit; materials = candidate; }
  }
  if (!materials) return {};
  const batches = [];
  for (const { item, missing } of materials) {
    if (!missing) continue;
    const recipe = recipes(item)?.find(([inputs, result]) =>
      Number.isSafeInteger(result.craftedCount) && result.craftedCount > 1 &&
      Object.keys(inputs).length && Object.entries(inputs).every(([name, n]) => (inventory[name] ?? 0) >= n));
    if (recipe) batches.push({ item, inputs: recipe[0], output: recipe[1].craftedCount });
  }
  return { materials, ...(batches.length ? { batches } : {}) };
}

export function craftSummary({ craft: c }) {
  const reason = { missing_materials: '材料不足', missing_table: '作業台不足', no_recipe: 'レシピなし' }[c.reason];
  const batches = (c.batches ?? []).map(({ item, inputs, output }) =>
    Object.entries(inputs).map(([name, n]) => `${name} ${n}個`).join(' + ') + ` → ${item} ${output}個`);
  const amounts = (c.materials ?? []).map(m => `${m.item} 必要${m.required}個・所持${m.held}個・不足${m.missing}個`);
  const totals = amounts.length ? `。${c.requested}回分の材料例：${amounts.join('、')}` : '';
  const unit = c.quantity && c.per_run ? `追加希望${c.quantity}個、1回で${c.per_run}個、` : '';
  const table = c.known_table ? `。見かけた作業台の位置 (${c.known_table.join(', ')})` : '';
  const details = batches.length ? `。製作1回分の例：${batches.join('、')}` : '';
  return `${c.item} の製作報告 ${unit}${c.reported ?? '不明'}/${c.requested}回${reason ? '、' + reason : ''}${table}${totals}${details}`;
}
