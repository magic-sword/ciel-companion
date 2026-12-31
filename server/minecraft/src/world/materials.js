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

// Both comparison arms see the nearest visible furnace. The light is a block
// property, not an estimate of remaining fuel or a peek inside the container.
export function describeFurnace(bot, showLight) {
  if (!bot?.entity) return '';
  const origin = bot.entity.position.floored();
  for (const { x, y, z } of offsets) {
    const p = origin.offset(x, y, z);
    const block = bot.blockAt(p, false);
    if (block?.name !== 'furnace' || !canSee(bot, p)) continue;
    const lit = block.getProperties?.().lit;
    const state = showLight && typeof lit === 'boolean' ? (lit ? ' 点火中' : ' 消火中') : '';
    return `見えるかまど（x,y,z）：furnace (${p.x},${p.y},${p.z})${state}。`;
  }
  return '';
}

export function describeMaterials(bot, recent = null) {
  if (!bot?.entity) return '';
  const origin = bot.entity.position.floored();
  const visible = [];
  let candidates = 0;
  for (const { x, y, z } of offsets) {
    if (candidates === 48) break;
    const p = origin.offset(x, y, z);
    const block = bot.blockAt(p, false);
    if (!block || !MATERIAL.test(block.name)) continue;
    candidates++;
    const selected = recent && p.x === recent[0] && p.y === recent[1] && p.z === recent[2];
    if (selected) recent = null;
    // Keep the original nearest 16 unless the last target is still visible beyond them.
    if (visible.length === 16) {
      if (!selected) continue;
      if (canSee(bot, p)) visible[15] = { name: block.name, p };
      break;
    }
    if (canSee(bot, p)) visible.push({ name: block.name, p });
    if (!recent && visible.length === 16) break;
  }
  if (!visible.length) return '';
  const groups = new Map();
  for (const { name, p } of visible) {
    if (!groups.has(name)) groups.set(name, []);
    groups.get(name).push(`(${p.x},${p.y},${p.z})`);
  }
  const parts = [...groups].map(([name, cells]) => name + ' ' + cells.join(' '));
  return '見える建材の位置（x,y,z）：' + parts.join('、') + '。';
}
