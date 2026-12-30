import { canSee } from '../sight.js';

// Keep this view separate from resource discovery and its long-term location cache.
const MATERIAL = /(?:^|_)(?:bricks|planks|stairs|slab|door|glass|glass_pane|concrete|terracotta|wool)$/;

export function describeMaterials(bot) {
  if (!bot?.entity) return '';
  const ids = Object.values(bot.registry.blocksByName).filter(b => MATERIAL.test(b.name)).map(b => b.id);
  const groups = new Map();
  let visible = 0;
  for (const p of bot.findBlocks({ matching: ids, maxDistance: 6, count: 48 })) {
    const block = bot.blockAt(p);
    if (!block || !MATERIAL.test(block.name) || !canSee(bot, p)) continue;
    if (!groups.has(block.name)) groups.set(block.name, []);
    groups.get(block.name).push(`(${p.x},${p.y},${p.z})`);
    if (++visible === 16) break;
  }
  if (!visible) return '';
  const parts = [...groups].map(([name, cells]) => name + ' ' + cells.join(' '));
  return '見える建材の位置（x,y,z）：' + parts.join('、') + '。';
}
