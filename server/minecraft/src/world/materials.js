import { canSee } from '../sight.js';

// Keep this view separate from resource discovery and its long-term location cache.
const MATERIAL = /(?:^|_)(?:bricks|planks|stairs|slab|door|glass|glass_pane|concrete|terracotta|wool)$/;

// findBlocks can skip nearby cells across multiple section boundaries.
// Precompute the 925 cells in a radius-six sphere, independent of chunk layout.
const offsets = [];
for (let x = -6; x <= 6; x++) {
  for (let y = -6; y <= 6; y++) {
    for (let z = -6; z <= 6; z++) {
      const distance2 = x * x + y * y + z * z;
      if (distance2 <= 36) offsets.push({ x, y, z, distance2 });
    }
  }
}
offsets.sort((a, b) => a.distance2 - b.distance2);

export function describeMaterials(bot) {
  if (!bot?.entity) return '';
  const origin = bot.entity.position.floored();
  const groups = new Map();
  let candidates = 0;
  let visible = 0;
  for (const { x, y, z } of offsets) {
    if (candidates === 48) break;
    const p = origin.offset(x, y, z);
    const block = bot.blockAt(p, false);
    if (!block || !MATERIAL.test(block.name)) continue;
    candidates++;
    if (!canSee(bot, p)) continue;
    if (!groups.has(block.name)) groups.set(block.name, []);
    groups.get(block.name).push(`(${p.x},${p.y},${p.z})`);
    if (++visible === 16) break;
  }
  if (!visible) return '';
  const parts = [...groups].map(([name, cells]) => name + ' ' + cells.join(' '));
  return '見える建材の位置（x,y,z）：' + parts.join('、') + '。';
}
