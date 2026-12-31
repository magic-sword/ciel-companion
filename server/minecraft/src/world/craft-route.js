// Only restrict movement when a complete path is available within one search slice.
export function hasRoute(bot, route, goal) {
  const plan = bot.pathfinder.getPathFromTo(route, bot.entity.position, goal,
    { timeout: 150, tickTimeout: 150, optimizePath: false }).next().value;
  return plan?.result?.status === 'success';
}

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
    const reserve = new Map(recipe.delta
      .filter(d => d.count < 0 && original.scafoldingBlocks.includes(d.id))
      .map(d => [d.id, -d.count * (craft[1] ?? 1)]));
    if (!reserve.size) return go(goal, ...args);

    // Keep all existing restrictions and avoid cutting through built structures.
    const route = Object.create(original);
    const available = type => Math.max(0, bot.inventory.count(type) - (reserve.get(type) ?? 0));
    route.countScaffoldingItems = () => route.scafoldingBlocks.reduce((n, type) => n + available(type), 0);
    route.getScaffoldingItem = () => {
      const type = route.scafoldingBlocks.find(id => available(id) > 0);
      return bot.inventory.items().find(item => item.type === type) ?? null;
    };
    route.exclusionAreasBreak = [...original.exclusionAreasBreak,
      block => ['stone', 'dirt', 'grass_block'].includes(block.name) ? 0 : 100];
    if (!hasRoute(bot, route, goal)) return go(goal, ...args);
    pf.setMovements(route);
    try {
      return await go(goal, ...args);
    } finally {
      if (pf.movements === route) pf.setMovements(original);
    }
  };
}
