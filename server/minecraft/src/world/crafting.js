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

// Match the example recipe printed by Mindcraft on missing materials. Only
// show one-step batch yields whose ingredients were already in the inventory.
export function ingredientBatches(craft, inventory, recipes) {
  if (!inventory || craft.status !== 'blocked' || craft.reason !== 'missing_materials') return [];
  const example = recipes(craft.item)?.[0];
  if (!example) return [];
  const batches = [];
  for (const [item, count] of Object.entries(example[0])) {
    if ((inventory[item] ?? 0) >= count * craft.requested) continue;
    const recipe = recipes(item)?.find(([inputs, result]) =>
      Number.isSafeInteger(result.craftedCount) && result.craftedCount > 1 &&
      Object.keys(inputs).length && Object.entries(inputs).every(([name, n]) => (inventory[name] ?? 0) >= n));
    if (recipe) batches.push({ item, inputs: recipe[0], output: recipe[1].craftedCount });
  }
  return batches;
}

export function craftSummary({ craft: c }) {
  const reason = { missing_materials: '材料不足', missing_table: '作業台不足', no_recipe: 'レシピなし' }[c.reason];
  const batches = (c.batches ?? []).map(({ item, inputs, output }) =>
    Object.entries(inputs).map(([name, n]) => `${name} ${n}個`).join(' + ') + ` → ${item} ${output}個`);
  const details = batches.length ? `。craftRecipe 1回分の例：${batches.join('、')}` : '';
  return `${c.item} の製作報告 ${c.reported ?? '不明'}/${c.requested}回${reason ? '、' + reason : ''}${details}`;
}
