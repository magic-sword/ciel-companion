import { droppedItem } from './drops.js';

// Mineflayer predicts air before the server sends the dropped entity. Mindcraft's
// in-reach path looks for nearby items immediately after dig() resolves.
export function syncDirectDig(bot, current, limitMs = 350) {
  if (typeof bot.dig !== 'function') return;
  const dig = bot.dig.bind(bot);
  bot.dig = (block, ...args) => {
    const command = current();
    const target = command?.collection?.[0];
    // The collectblock plugin already subscribes to drops and waits ten ticks.
    if (!target || !bot.collectBlock?.targets?.empty || !block?.position) return dig(block, ...args);
    const drops = bot.registry.blocksByName[block.name]?.drops;
    const item = drops?.length === 1 && bot.registry.items[drops[0]]?.name;
    if (!item || (target !== block.name && target !== item)) return dig(block, ...args);
    return waitForDrop(bot, command, item, block.position.offset(0.5, 0.5, 0.5),
      () => dig(block, ...args), limitMs);
  };
}

async function waitForDrop(bot, command, item, center, dig, limitMs) {
  const signal = command.token.signal;
  let finish, timer;
  const ready = new Promise(resolve => { finish = resolve; });
  const onDrop = entity => {
    if (entity.position?.distanceTo(center) <= 1 && droppedItem(entity)?.name === item) finish('appeared');
  };
  const cancel = () => finish('cancelled');
  bot.on('itemDrop', onDrop);
  bot.once('end', cancel);
  signal.addEventListener('abort', cancel, { once: true });
  try {
    const result = await dig();
    const start = performance.now();
    timer = setTimeout(() => finish('timeout'), limitMs);
    const reason = signal.aborted ? 'cancelled' : await ready;
    const stats = command.dropSync ??= { appeared: 0, timeout: 0, cancelled: 0, ms: 0 };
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
