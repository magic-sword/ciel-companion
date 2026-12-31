import { awaitInventoryGain } from './inventory-sync.js';
import { nearbyDrops } from './drops.js';

// The centre of a flush floor block is often hidden by the nearer floor.
function visibleInReach(bot, eye, block) {
  if (bot.canSeeBlock(block)) return true;
  const top = block.position.offset(0.5, 1, 0.5);
  if (eye.y <= top.y) return false;
  const hit = bot.world.raycast(eye, top.minus(eye).normalize(), 4.5);
  return hit?.position.equals(block.position);
}

// Mindcraft asks for one nearest candidate on each collection step. If that
// would undermine the bot, try the same safety/reservation filter in reach.
export function preferExposedBlocks(bot, current) {
  if (!bot.findBlocks) return;
  const find = bot.findBlocks.bind(bot);
  bot.findBlocks = options => {
    const nearest = find(options);
    const command = current();
    const item = command?.collection?.[0];
    if (!item || item === 'water' || item === 'lava' || !nearest.length ||
        options.count !== 1 || options.maxDistance !== 64 || options.point || typeof options.matching !== 'function') return nearest;
    const feet = bot.entity.position.floored();
    const below = p => p.x === feet.x && p.z === feet.z && p.y < feet.y;
    if (!below(nearest[0])) return nearest;

    const eye = bot.entity.position.offset(0, 1.62, 0);
    const alternative = find({
      ...options, maxDistance: 6,
      matching(block) {
        if (!block) return false;
        const pos = block.position;
        if (!pos) return options.matching(block);
        return !below(pos) && eye.distanceTo(pos.offset(0.5, 0.5, 0.5)) <= 4.5 &&
          options.matching(block) && bot.canDigBlock(block) && visibleInReach(bot, eye, block);
      }
    });
    if (!alternative.length) return nearest;
    command.exposedChoices = (command.exposedChoices ?? 0) + 1;
    return alternative;
  };
}

// Mindcraft reports blocks worked, not items picked up. Only recognize its pinned log lines.
export function collectionReport([block, requested], output) {
  const lines = typeof output === 'string' ? output.split(/\r?\n/) : [];
  const counts = lines.map(line => /^Collected (\d+) (\w+)\.$/.exec(line))
    .filter(match => match && match[2] === block);
  const count = counts.length === 1 ? Number(counts[0][1]) : null;
  const reported = Number.isSafeInteger(count) && count <= requested ? count : null;
  const missing = lines.find(line => line.startsWith(`Don't have right tools to harvest ${block}.`));
  const bucket = lines.includes(`Don't have bucket to harvest ${block}.`);
  const exhausted = lines.some(line => line === `No ${block} nearby to collect.` ||
    line === `No more ${block} nearby to collect.`);
  const reason = missing || bucket ? 'missing_tool' : exhausted ? 'no_nearby_block' : null;
  const tool = bucket ? 'bucket' : missing?.match(/It needs a (\w+) or better/)?.[1];
  const status = reported === null ? (reason ? 'blocked' : 'unknown')
    : reported === 0 ? 'none' : reported < requested ? 'partial' : 'complete';
  return { block, requested, reported, status, ...(reason && { reason }), ...(tool && { tool }) };
}

export function inventoryDelta(before, after) {
  if (!before || !after) return null;
  return Object.fromEntries([...new Set([...Object.keys(before), ...Object.keys(after)])]
    .map(k => [k, (after[k] ?? 0) - (before[k] ?? 0)]).filter(([, delta]) => delta !== 0));
}

// A last drop can spawn after dig() resolves. Do not move or retry the action.
// A single drop type is a hint, not proof of a one-to-one yield.
export function awaitLastPickup(bot, before, report, signal, limitMs = 700) {
  if (!before || !report.reported || signal.aborted) return;
  const drops = bot.registry?.blocksByName[report.block]?.drops;
  if (drops?.length !== 1) return;
  const item = bot.registry.items[drops[0]]?.name;
  if (!item) return;
  return awaitInventoryGain(bot, item, (before[item] ?? 0) + report.reported, signal, limitMs, 1);
}

export function nearFeet(bot, target) {
  const feet = bot.entity?.position;
  if (!feet || target?.length !== 3 || !target.every(Number.isInteger)) return false;
  return [feet.x, feet.y, feet.z].every((v, i) => Math.abs(target[i] - Math.floor(v)) <= 1);
}

// Direct breaks do not walk to the drop. Only wait near the feet, including
// the block just removed under the bot before it starts to fall.
export function awaitBreakPickup(bot, before, target, output, signal, limitMs = 700) {
  if (!nearFeet(bot, target) || typeof output !== 'string') return;
  const [x, y, z] = target;
  const location = ' at x:' + x.toFixed(1) + ', y:' + y.toFixed(1) + ', z:' + z.toFixed(1) + '.';
  const lines = output.split(/\r?\n/).filter(line => line.endsWith(location));
  const block = lines.length === 1 && /^Broke (\w+) at /.exec(lines[0])?.[1];
  if (block) return awaitLastPickup(bot, before, { block, reported: 1 }, signal, limitMs);
}

// Spawn coordinates may still be visible after the drop has fallen, or the
// destination can be the old spawn point while the entity is already below.
function fallingPickup(drops, feet, x, y, z) {
  const inColumn = (px, pz) => Math.floor(px) === Math.floor(x) && Math.floor(pz) === Math.floor(z);
  const height = y - feet.y;
  if (height < 0 || height > 3) return;
  const candidates = drops.filter(({ position: [dx, dy, dz], distance }) => {
    if (dy < feet.y || dy - feet.y > 3 || Math.hypot(dx - feet.x, dz - feet.z) > 1.5) return false;
    return (dy - feet.y > 1.5 && inColumn(dx, dz)) ||
      (height > 1.5 && inColumn(feet.x, feet.z) && distance <= 1.5);
  });
  if (candidates.length === 1) return candidates[0];
}

// An item at the requested destination can still be visible on the arrival tick.
export function awaitArrivalPickup(bot, before, [x, y, z], signal) {
  const feet = bot.entity?.position;
  if (!before || signal.aborted || !feet) return;
  // GoalNear can finish on the first tick of a fall through a newly opened floor.
  const descending = bot.entity.onGround === false && bot.entity.velocity?.y < 0 &&
    feet.y > y && feet.y - y <= 2 && Math.hypot(feet.x - x, feet.z - z) <= 1;
  const drops = nearbyDrops(bot).filter(d => d.item && d.count > 0);
  let drop = drops.find(d => (d.distance <= 1.5 || descending) &&
    Math.hypot(d.position[0] - x, d.position[1] - y, d.position[2] - z) <= 0.1);
  if (!drop && bot.entity.onGround) drop = fallingPickup(drops, feet, x, y, z);
  if (drop) return awaitInventoryGain(bot, drop.item, (before[drop.item] ?? 0) + 1, signal, descending ? 350 : 200, 1);
}

export function actionSummary(id, report, { changed, output }) {
  const delta = changed === null ? '不明' : Object.entries(changed)
    .map(([name, n]) => `${name} ${n > 0 ? '+' : ''}${n}`).join('、') || 'なし';
  return `操作 #${id}：${report}。持ち物の増減：${delta}。\n${output}`;
}

export function collectionSummary({ collection: c }) {
  const reason = c.reason === 'missing_tool' ? `、道具不足（${c.tool ?? '種類不明'}）`
    : c.reason === 'no_nearby_block' ? (c.protected_cells ? '、周囲に採集できる対象なし' : '、周囲に対象なし') : '';
  const protectedCells = c.protected_cells ? `、設置物とその支えのうち${c.protected_cells}マスを採集対象から除外` : '';
  return `${c.block} の採集報告 ${c.reported ?? '不明'}/${c.requested}${reason}${protectedCells}`;
}
