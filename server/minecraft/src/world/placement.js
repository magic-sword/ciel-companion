import { Vec3 } from 'vec3';
import { droppedItem } from './drops.js';
import { hasRoute } from './craft-route.js';
import { blockSources } from '../vendor/mindcraft/src/agent/library/skills.js';

const isDoor = name => name?.endsWith('_door');

// An open door's collision shape is along the side of the passage. Keep
// physical collisions in Minecraft, but allow planning through its centre.
function doorwayRoute(original) {
  const route = Object.create(original);
  route.safeToBreak = function (block) {
    return !isDoor(block.name) && original.safeToBreak.call(this, block);
  };
  route.getBlock = function (pos, dx, dy, dz) {
    const block = original.getBlock.call(this, pos, dx, dy, dz);
    if (isDoor(block.name) && block.getProperties().open && !this.blocksToAvoid.has(block.type)) {
      block.safe = true;
      block.physical = false;
      block.openable = false;
    }
    return block;
  };
  return route;
}

// Pathfinder.goto resolves on any empty path, including an unfinished search.
// Keep the same goal active across ticks until arrival, failure or cancellation.
async function approachPlacement(bot, goal, route, start) {
  const pf = bot.pathfinder;
  const listeners = {};
  try {
    await new Promise((resolve, reject) => {
      const fail = name => reject(Object.assign(new Error(name), { name }));
      listeners.goal_reached = reached => { if (reached === goal) resolve(); };
      listeners.goal_updated = next => { if (next !== goal) fail('GoalChanged'); };
      listeners.path_stop = () => fail('PathStopped');
      listeners.path_update = result => {
        if (pf.goal !== goal || pf.movements !== route) return;
        start.route_search = { status: result.status, steps: result.path.length };
        // A support face can be within click reach even when the goal is
        // unreachable. Preserve goto's direct attempt on a final empty path.
        if (!result.path.length && ['noPath', 'timeout'].includes(result.status)) return resolve();
        if (result.status === 'noPath') fail('NoPath');
        if (result.status === 'timeout') fail('Timeout');
      };
      for (const [event, listener] of Object.entries(listeners)) bot.on(event, listener);
      pf.setGoal(goal);
    });
  } finally {
    for (const [event, listener] of Object.entries(listeners)) bot.off(event, listener);
  }
}

// Observe only the movement phase. The subsequent intentional block edit is
// outside goto, so its target is not mistaken for a change along the route.
export function protectBuildingRoutes(bot, current, placed) {
  const pf = bot.pathfinder;
  if (!pf?.goto) return;
  const go = pf.goto.bind(pf);
  pf.goto = async (goal, ...args) => {
    const command = current();
    const start = command?.placementStart;
    if (!start && !command?.destination) return go(goal, ...args);
    const original = pf.movements;
    const fallback = doorwayRoute(original);
    const walk = Object.create(fallback);
    walk.canDig = false;
    walk.scafoldingBlocks = []; // Mineflayer-pathfinder's spelling.
    // A removed block can leave an unreachable waypoint in midair. Do not
    // excavate a route through the remaining structure to reach its drop.
    if (command.destination && placed?.targetsLooseDrop(command.destination)) command.pickupWalk = true;
    const route = start || command.pickupWalk || hasRoute(bot, walk, goal) ? walk : fallback;
    // For elevated placements use the same 4.5-block approach threshold as
    // placeBlock itself. An existing ledge may be just outside GoalNear(4).
    const approach = start && goal.rangeSq === 16 && goal.y > bot.entity.position.y &&
      start.target?.every((n, i) => n === [goal.x, goal.y, goal.z][i])
      ? Object.assign(Object.create(goal), { rangeSq: 4.5 ** 2 }) : goal;
    const changes = start && (start.route_changes ??= []);
    const observe = (before, after) => {
      if (!before || !after || before.name === after.name || changes.length >= 16) return;
      const { x, y, z } = after.position;
      changes.push({ target: [x, y, z], before: before.name, after: after.name });
    };
    pf.setMovements(route);
    if (start) {
      bot.on('blockUpdate', observe);
      delete start.route_search;
    }
    try {
      if (start) return await approachPlacement(bot, approach, route, start);
      return await go(approach, ...args);
    } finally {
      if (start) {
        bot.off('blockUpdate', observe);
      }
      if (pf.goal === approach) pf.setGoal(null);
      if (pf.movements === route) pf.setMovements(original);
    }
  };
}

// A placed cap can sit on a pre-existing post. Follow its material through
// exposed cells, including one embedded footing, without reserving a whole floor.
function reservePost(bot, cap, item, excluded) {
  let exposed = false;
  for (let p = cap.offset(0, -1, 0); p.distanceTo(bot.entity.position) <= 64; p = p.offset(0, -1, 0)) {
    const cell = [p.x, p.y, p.z];
    const key = cell.join(',');
    if (excluded.has(key)) break;
    const block = bot.blockAt(p);
    if (block?.name !== item || !block.position?.equals(p)) break;
    const open = (dx, dz) => bot.blockAt(p.offset(dx, 0, dz))?.name === 'air';
    const standing = (open(-1, 0) && open(1, 0)) || (open(0, -1) && open(0, 1));
    if (!standing && !exposed) break;
    excluded.set(key, cell);
    if (!standing) break;
    exposed = true;
  }
}

// Two exposed ends on a continuous footing can be a wall awaiting repair.
// Consider only the same material as the loose drop, within observation range.
function reserveWallEnds(bot, item, excluded) {
  const id = bot.registry?.blocksByName?.[item]?.id;
  if (!Number.isInteger(id) || !bot.findBlocks) return;
  const candidates = bot.findBlocks({ matching: id, maxDistance: 8, count: 64 });
  const open = p => bot.blockAt(p)?.name === 'air';
  const supported = p => bot.blockAt(p.offset(0, -1, 0))?.boundingBox === 'block';
  const ends = new Map();
  for (const p of candidates) {
    if (open(p.offset(0, 1, 0)) && supported(p)) ends.set(p.toString(), p);
  }
  for (const p of ends.values()) {
    for (const [dx, dz] of [[1, 0], [0, 1]]) {
      const other = ends.get(p.offset(2 * dx, 0, 2 * dz).toString());
      if (!other) continue;
      const gap = p.offset(dx, 0, dz);
      if (!open(gap) || !supported(gap)) continue;
      const exposed = pos => open(pos.offset(dz, 0, dx)) && open(pos.offset(-dz, 0, -dx));
      if (!exposed(p) || !exposed(other)) continue;
      for (const end of [p, other]) {
        const cell = [end.x, end.y, end.z];
        excluded.set(cell.join(','), cell);
      }
    }
  }
}

// Track confirmed placements and the latest direct removal. Mindcraft checks
// reserved boxes when choosing collection targets, not for explicit edits.
export class PlacedBlocks {
  cells = new Map();

  constructor(bot) {
    this.bot = bot;
    bot.on('respawn', () => {
      this.cells.clear();
      this.removal = null;
    });
    bot.on('blockUpdate', (old, next) => {
      const pos = next?.position ?? old?.position;
      if (!pos || !this.cells.size) return;
      const key = [pos.x, pos.y, pos.z].join(',');
      if (this.cells.get(key)?.item !== next?.name) this.cells.delete(key);
    });
  }

  record(report) {
    if (report.status === 'placed') this.cells.set(report.target.join(','), report);
  }

  rememberRemoval(target, drop) {
    this.removal = drop ? { center: new Vec3(...target), drop } : null;
  }

  nearbyRemoval() {
    if (!this.removal) return;
    const { center, drop } = this.removal;
    const bot = this.bot;
    if (bot.entities?.[drop.id] !== drop || drop.isValid === false) {
      this.removal = null;
      return;
    }
    if (drop.position.distanceTo(bot.entity.position) <= 8 && center.distanceTo(bot.entity.position) <= 8 &&
        bot.blockAt(center)?.name === 'air') return this.removal;
  }

  targetsLooseDrop(destination) {
    const removal = this.nearbyRemoval();
    if (!removal) return false;
    const cell = new Vec3(...destination).floored();
    return cell.equals(removal.center) || cell.equals(removal.drop.position.floored());
  }

  // While the removed item is still loose, also spare neighbouring caps
  // supported by exposed posts, even if they predate this connection.
  reserveNeighbours(sources, excluded) {
    const removal = this.nearbyRemoval();
    if (!removal) return;
    const { center, drop } = removal;
    const bot = this.bot;
    const item = droppedItem(drop)?.name;
    if (!sources.includes(item)) return;
    reserveWallEnds(bot, item, excluded);
    for (const [dx, dz] of [[-1, 0], [1, 0], [0, -1], [0, 1]]) {
      const cap = center.offset(dx, 0, dz);
      if (bot.blockAt(cap)?.name !== item) continue;
      const size = excluded.size;
      reservePost(bot, cap, item, excluded);
      if (excluded.size > size) {
        const cell = [cap.x, cap.y, cap.z];
        excluded.set(cell.join(','), cell);
      }
    }
  }

  reserve(block) {
    const bot = this.bot;
    const sources = blockSources(block);
    const excluded = new Map();
    for (const [key, { item, target }] of this.cells) {
      if (item !== 'torch' && !sources.includes(item)) continue;
      const pos = new Vec3(...target);
      if (pos.distanceTo(bot.entity.position) > 64) continue;
      const current = bot.blockAt(pos);
      if (!current) continue;
      if (current.name !== item) {
        this.cells.delete(key);
        continue;
      }
      if (sources.includes(item)) {
        excluded.set(key, target);
        if (item !== 'torch') reservePost(bot, pos, item, excluded);
      }
      // Mining the block below a standing torch also breaks the torch.
      if (item === 'torch') {
        const below = pos.offset(0, -1, 0);
        if (sources.includes(bot.blockAt(below)?.name)) {
          const support = [below.x, below.y, below.z];
          excluded.set(support.join(','), support);
        }
      }
    }
    this.reserveNeighbours(sources, excluded);
    if (!excluded.size) return;
    const boxes = Array.from(excluded.values(), target => ({ min: target, max: target }));
    const original = bot.reserved;
    const combined = [...(original ?? []), ...boxes];
    bot.reserved = combined;
    return { count: boxes.length, release() {
      if (bot.reserved === combined) bot.reserved = original;
    } };
  }
}

// Observe the cell Mindcraft uses, including the floored position at placeHere execution.
function blockAt(bot, target) {
  if (!target) return null;
  try { return bot?.blockAt(new Vec3(...target)) ?? null; }
  catch { return null; }
}

// A right click returns before both door block states necessarily reach the client.
export function doorToggle(bot, coords) {
  const target = coords.map(Math.floor);
  const door = blockAt(bot, target);
  if (!isDoor(door?.name)) return;
  const { half, open } = door.getProperties();
  if (half === 'upper') target[1]--;
  const upper = [target[0], target[1] + 1, target[2]];
  const changed = () => [target, upper].every(pos => {
    const block = blockAt(bot, pos);
    return block?.name === door.name && block.getProperties().open === !open;
  });
  return (signal, limitMs = 350) => new Promise(resolve => {
    const started = Date.now();
    const finish = reason => {
      clearTimeout(timer);
      bot.off('blockUpdate', update);
      bot.off('end', cancel);
      signal.removeEventListener('abort', cancel);
      resolve({ reason, ms: Date.now() - started });
    };
    const update = () => { if (changed()) finish('confirmed'); };
    const cancel = () => finish('cancelled');
    const timer = setTimeout(() => finish('timeout'), limitMs);
    if (signal.aborted) return cancel();
    bot.on('blockUpdate', update);
    bot.once('end', cancel);
    signal.addEventListener('abort', cancel, { once: true });
    update();
  });
}

function blockCell(xyz) {
  return xyz.length === 3 && xyz.every(Number.isFinite) ? xyz.map(Math.floor) : null;
}

export function feetCell(bot) {
  const pos = bot?.entity?.position;
  return blockCell([pos?.x, pos?.y, pos?.z]);
}

export function beginPlacement(bot, [item, ...coords]) {
  const target = coords.length ? blockCell(coords) : feetCell(bot);
  const before = blockAt(bot, target)?.name ?? null;
  const start = { item, target, before };
  if (target && isDoor(item) && item !== before) {
    const [x, y, z] = target;
    const above = blockAt(bot, [x, y + 1, z]);
    if (above?.boundingBox === 'block') start.blocked_above = above.name;
  }
  return start;
}

// Mindcraft otherwise digs the target before testing whether placement succeeds.
export function placementObstacle({ before, item, blocked_above }) {
  if (before === item) return;
  if (['crafting_table', 'furnace', 'blast_furnace', 'smoker'].includes(before)) return 'occupied_station';
  if (isDoor(before)) return 'occupied_door';
  if (blocked_above) return 'door_clearance';
}

export function placementReport(bot, start, output) {
  const { item, target, before } = start;
  const after = blockAt(bot, target)?.name ?? null;
  const at = target && '(' + target.join(', ') + ')';
  let status = 'unknown', reason, required;
  const needed = ({ redstone_wire: 'redstone', water: 'water_bucket', lava: 'lava_bucket' })[item] ?? item;
  if (before && after) {
    if (after === item) status = before === after ? 'already_present' : 'placed';
    else if (before === after) {
      status = 'not_placed';
      reason = placementObstacle(start);
      if (!reason && String(output).split(/\r?\n/).includes(`Don't have any ${needed} to place.`)) {
        reason = 'missing_item';
        required = needed;
      }
      if (!reason && start.route_search?.status === 'noPath') reason = 'no_build_route';
      if (!reason && start.route_search?.status === 'timeout') reason = 'route_timeout';
      if (!reason && String(output).includes('Cannot place ' + item + ' at ' + at + ': nothing to place on.'))
        reason = 'no_support';
    }
    // Different item and block names (e.g. wall torches) need an independent check.
  }
  return { ...start, after, status, ...(reason ? { reason } : {}), ...(required ? { required_item: required } : {}) };
}

function obstruction(p, brief = false) {
  if (p.reason === 'occupied_door') return 'ドアを保持した';
  if (p.reason === 'door_clearance') return 'ドアの上半分に必要なマスに ' + p.blocked_above + ' がある';
  if (p.reason === 'occupied_station') return brief ? '設備を保持（' + p.before + '）' : '設備を保持した';
  if (p.reason === 'missing_item') return '手持ちに ' + p.required_item + ' がない';
  if (p.reason === 'route_timeout') return '設置位置への経路探索が時間切れ';
  if (p.reason === 'no_build_route') return brief ? '設置位置への経路なし' : '掘削や足場の追加なしで届く経路が見つからない';
  if (p.reason === 'no_support') return brief ? '支え不足' : '隣接する6面に支えがない';
}

function placementState(p) {
  const state = { placed: '設置確認', already_present: '設置済み', not_placed: '未設置', unknown: '未確認' };
  const detail = obstruction(p);
  return state[p.status] + '（' + (p.before ?? '不明') + ' → ' +
    (p.after ?? '不明') + '）' + (detail ? '。' + detail : '');
}

export function placementSummary(p) {
  const at = p.target ? '(' + p.target.join(', ') + ')' : '座標不明';
  return p.item + ' ' + at + ' ' + placementState(p);
}

// Only the trail already prints the action arguments. Preserve any extra diagnostic.
function placedOutput(p) {
  return `Action output:\nPlaced ${p.item} at (${p.target.join(', ')}).`;
}

export function placementTrail(action, args, { placement: p, output, ok }) {
  if (action === 'placeBlockAt' && ok === true && p.status === 'placed' && Array.isArray(p.target) &&
      p.target.length === 3 && args.length === 4 && args[0] === p.item && p.target.every((v, i) => v === args[i + 1]) &&
      typeof output === 'string' && output.trim() === placedOutput(p)) {
    return placementState(p);
  }
  return placementSummary(p) + ' ' + (output ?? '');
}

// Keep the author's logs intact. Only shorten a complete, ordered set of echoed receipts.
export function placementLogView({ ok, logs, acts }, trail) {
  if (!ok || !logs?.length || logs.length > 10 || logs.length !== acts || acts !== trail.length) return {};
  const view = [];
  for (const [i, step] of trail.entries()) {
    const p = step.placement;
    if (!step.ok || step.action !== 'placeBlockAt' || p?.status !== 'placed' ||
        step.output !== placementState(p) || typeof logs[i] !== 'string') return {};
    const echo = placedOutput(p);
    const log = logs[i].trimEnd();
    if (!log.endsWith(echo)) return {};
    const prefix = log.slice(0, -echo.length);
    if (prefix && !prefix.endsWith(': ')) return {};
    if (prefix) view.push(prefix.slice(0, -2));
  }
  return { log_view: view };
}

// Summarize attempts inside one script, independently of its return value and short trail.
export function reviewPlacements(reports) {
  if (!reports.length) return {};
  const pending = new Map();
  let resolved = 0;
  for (const p of reports) {
    // Never merge unlocated attempts or infer that a different material fixed a miss.
    const key = p.target ? [p.item, ...p.target].join(':') : Symbol();
    if (p.status === 'placed' || p.status === 'already_present') {
      if (pending.delete(key)) resolved++;
    } else {
      pending.set(key, p);
    }
  }
  const remaining = [...pending.values()];
  const missing = remaining.filter(p => p.status === 'not_placed').length;
  const unknown = remaining.length - missing;
  const review = { attempts: reports.length, resolved, missing, unknown, pending: remaining.slice(0, 6) };
  if (!remaining.length) return { placement_review: review };
  const details = review.pending.map(p => p.item + ' ' + (p.target ? '(' + p.target.join(', ') + ')' : '座標不明')
    + ' ' + (p.status === 'unknown' ? '未確認' : obstruction(p, true) ?? '未設置'));
  if (remaining.length > details.length) details.push('ほか' + (remaining.length - details.length) + '件');
  return { placement_review: review, observation_note:
    '技の中の設置記録：未設置' + missing + '件、未確認' + unknown + '件。' + details.join('、') + '。' };
}
