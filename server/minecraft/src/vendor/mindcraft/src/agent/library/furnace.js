// The burning fuel has already left the fuel slot. Mineflayer needs both
// duration and remaining-time packets before fuelSeconds is meaningful.
export async function burningCapacity(furnace, block, waitMs = 350) {
    if (!furnace.fuelSeconds && block.getProperties?.().lit === true) {
        await new Promise(resolve => {
            const finish = () => {
                clearTimeout(timer);
                furnace.off('update', update);
                furnace.off('close', finish);
                resolve();
            };
            const update = () => { if (furnace.fuelSeconds > 0) finish(); };
            const timer = setTimeout(finish, waitMs);
            furnace.on('update', update);
            furnace.once('close', finish);
        });
    }
    // Ordinary furnace: ten seconds per item. Reserve half a second for
    // transferring the input and starting the first smelt.
    const seconds = furnace.fuelSeconds;
    return Number.isFinite(seconds) ? Math.max(0, Math.floor((seconds - 0.5) / 10)) : 0;
}
