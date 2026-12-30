export function droppedItem(entity) {
  // Metadata can arrive after spawn. A missing observation must never interrupt a command.
  try { return entity.getDroppedItem?.(); } catch { return null; }
}

export function position(entity) {
  const p = entity?.position;
  return p ? [p.x, p.y, p.z].map(x => +x.toFixed(2)) : null;
}

export function nearbyDrops(bot) {
  if (!bot?.entity?.position || !bot.entities) return [];
  const nearby = [];
  for (const entity of Object.values(bot.entities)) {
    if (entity.name !== 'item' || !entity.position) continue;
    const distance = bot.entity.position.distanceTo(entity.position);
    if (distance > 8) continue;
    const item = droppedItem(entity);
    nearby.push({ id: entity.id, position: position(entity), distance: +distance.toFixed(2), item: item?.name ?? null, count: item?.count ?? null });
  }
  return nearby;
}

export function describeDrops(bot) {
  const drops = nearbyDrops(bot)
    .filter(d => d.item && d.count > 0)
    .sort((a, b) => a.distance - b.distance || a.id - b.id)
    .slice(0, 6);
  if (!drops.length) return '';
  const origin = position(bot.entity);
  const entries = drops.map(d => {
    const delta = d.position.map((v, i) => +(v - origin[i]).toFixed(1));
    return `${d.item} ×${d.count}（${delta.join(', ')}）［座標 ${d.position.join(', ')}］`;
  });
  return '近くに落ちているアイテム（体からの差 x, y, z）：' + entries.join('、') + '。';
}
