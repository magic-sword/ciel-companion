// Mineflayer checks section.palette before scanning 4096 positions. Prismarine
// supplies it for mixed local sections, but leaves it undefined for singletons.
// Section.set replaces this hint with the real palette on a block change.
export function indexUniformSections(bot) {
  function index(column) {
    for (const section of column?.sections ?? []) {
      const data = section?.data;
      if (section?.palette == null && data?.constructor?.name === 'SingleValueContainer' &&
          Number.isInteger(data.value)) section.palette = [data.value];
    }
  }
  for (const { column } of bot.world?.getColumns?.() ?? []) index(column);
  bot.on('chunkColumnLoad', ({ x, z }) => index(bot.world.getColumn(x >> 4, z >> 4)));
}
