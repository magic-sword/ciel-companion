// Mineflayer attaches close() after the initial slot packet. Until the window
// closes its player slots are live and bot.inventory still holds the old copy.
// Window.items() excludes the container, including fuel and unfinished output.
export function inventory(bot) {
  const window = bot?.currentWindow;
  const source = typeof window?.close === 'function' && typeof window.items === 'function'
    ? window : bot?.inventory;
  const counts = {};
  for (const item of source?.items() ?? []) counts[item.name] = (counts[item.name] ?? 0) + item.count;
  return counts;
}

// Observe the actual inventory. A timeout never implies delivery.
export function awaitInventoryGain(bot, item, target, signal, limitMs, maxMissing = Infinity) {
  if (signal.aborted) return;
  const window = bot.inventory;
  const count = () => window.items().reduce((n, i) => n + (i.name === item ? i.count : 0), 0);
  const initial = count();
  if (initial >= target || target - initial > maxMissing) return;
  const started = performance.now();
  return new Promise(resolve => {
    const finish = reason => {
      clearTimeout(timer);
      window.off('updateSlot', update);
      signal.removeEventListener('abort', abort);
      bot.off('end', abort);
      resolve({ item, initial, target, reason, ms: Math.round(performance.now() - started) });
    };
    const update = () => { if (count() >= target) finish('updated'); };
    const abort = () => finish('cancelled');
    const timer = setTimeout(() => finish('timeout'), limitMs);
    signal.addEventListener('abort', abort, { once: true });
    bot.once('end', abort);
    window.on('updateSlot', update);
  });
}
