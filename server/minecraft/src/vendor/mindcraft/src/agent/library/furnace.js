// Mineflayer starts listening after openBlock resolves. The first burn-time
// packet can arrive earlier and may never be paired with a total duration.
export async function openForSmelting(bot, block, waitMs = 350) {
    if (block.getProperties?.().lit !== true)
        return { furnace: await bot.openFurnace(block), burning: 0 };

    const ticks = new Map();
    let notify;
    const update = packet => {
        if (packet.property !== 0) return;
        ticks.set(packet.windowId, packet.value);
        notify?.(packet.windowId);
    };
    bot._client.on('craft_progress_bar', update);
    try {
        const furnace = await bot.openFurnace(block);
        if (!ticks.has(furnace.id)) {
            await new Promise(resolve => {
                const finish = () => {
                    clearTimeout(timer);
                    furnace.off('close', finish);
                    resolve();
                };
                const timer = setTimeout(finish, waitMs);
                notify = id => { if (id === furnace.id) finish(); };
                furnace.once('close', finish);
            });
        }
        // Ordinary furnace: 200 ticks per item. Reserve ten ticks for inserting input.
        const left = ticks.get(furnace.id);
        const burning = Number.isInteger(left) ? Math.max(0, Math.floor((left - 10) / 200)) : 0;
        return { furnace, burning };
    } finally {
        bot._client.off('craft_progress_bar', update);
    }
}
