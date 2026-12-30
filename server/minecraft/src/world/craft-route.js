// Prefer an existing or excavatable route that leaves ingredients for the table.
// Never impose a material restriction on unrelated movement or the only exit.
export function protectCraftMaterials(bot, crafting) {
  const pf = bot.pathfinder;
  if (!pf?.goto) return;
  const go = pf.goto.bind(pf);
  pf.goto = async (goal, ...args) => {
    const craft = crafting();
    const original = pf.movements;
    if (!craft || !original?.scafoldingBlocks?.length) return go(goal, ...args);
    const id = bot.registry.itemsByName[craft[0]]?.id;
    const recipe = id && bot.recipesFor(id, null, 1, true)[0];
    if (!recipe) return go(goal, ...args);
    const blocks = original.scafoldingBlocks.filter(type =>
      !recipe.delta.some(d => d.id === type && d.count < 0));
    if (blocks.length === original.scafoldingBlocks.length) return go(goal, ...args);

    // Keep all existing restrictions and avoid cutting through built structures.
    const route = Object.create(original);
    route.scafoldingBlocks = blocks;
    route.exclusionAreasBreak = [...original.exclusionAreasBreak,
      block => ['stone', 'dirt', 'grass_block'].includes(block.name) ? 0 : 100];
    const plan = pf.getPathFromTo(route, bot.entity.position, goal,
      { timeout: 150, tickTimeout: 150, optimizePath: false }).next().value;
    if (plan?.result?.status !== 'success') return go(goal, ...args);
    pf.setMovements(route);
    try {
      return await go(goal, ...args);
    } finally {
      if (pf.movements === route) pf.setMovements(original);
    }
  };
}
