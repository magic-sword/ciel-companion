import { Vec3 } from 'vec3';
import { blockSources } from '../vendor/mindcraft/src/agent/library/skills.js';

// Observe only the movement phase. The subsequent intentional block edit is
// outside goto, so its target is not mistaken for a change along the route.
export function protectPlacementRoute(bot, current) {
  const pf = bot.pathfinder;
  if (!pf?.goto) return;
  const go = pf.goto.bind(pf);
  pf.goto = async (goal, ...args) => {
    const start = current();
    if (!start) return go(goal, ...args);
    const original = pf.movements;
    const route = Object.create(original);
    route.canDig = false;
    route.scafoldingBlocks = []; // Mineflayer-pathfinder's spelling.
    // For elevated placements use the same 4.5-block approach threshold as
    // placeBlock itself. An existing ledge may be just outside GoalNear(4).
    const approach = goal.rangeSq === 16 && goal.y > bot.entity.position.y &&
      start.target?.every((n, i) => n === [goal.x, goal.y, goal.z][i])
      ? Object.assign(Object.create(goal), { rangeSq: 4.5 ** 2 }) : goal;
    const changes = start.route_changes ??= [];
    const observe = (before, after) => {
      if (!before || !after || before.name === after.name || changes.length >= 16) return;
      const { x, y, z } = after.position;
      changes.push({ target: [x, y, z], before: before.name, after: after.name });
    };
    pf.setMovements(route);
    bot.on('blockUpdate', observe);
    try {
      return await go(approach, ...args);
    } catch (error) {
      if (error.name === 'NoPath') start.route_blocked = true;
      throw error;
    } finally {
      bot.off('blockUpdate', observe);
      if (pf.goal === approach) pf.setGoal(null);
      if (pf.movements === route) pf.setMovements(original);
    }
  };
}

// Track only confirmed placements on the current connection. Mindcraft checks
// reserved boxes when choosing collection targets, not for explicit edits.
export class PlacedBlocks {
  cells = new Map();

  constructor(bot) {
    this.bot = bot;
    bot.on('respawn', () => this.cells.clear());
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

  reserve(block) {
    const bot = this.bot;
    const sources = blockSources(block);
    const boxes = [];
    for (const [key, { item, target }] of this.cells) {
      if (!sources.includes(item)) continue;
      const pos = new Vec3(...target);
      if (pos.distanceTo(bot.entity.position) > 64) continue;
      const current = bot.blockAt(pos);
      if (!current) continue;
      if (current.name !== item) this.cells.delete(key);
      else boxes.push({ min: target, max: target });
    }
    if (!boxes.length) return;
    const original = bot.reserved;
    const combined = [...(original ?? []), ...boxes];
    bot.reserved = combined;
    return { count: boxes.length, release() {
      if (bot.reserved === combined) bot.reserved = original;
    } };
  }
}

// Observe the cell Mindcraft uses, including the floored position at placeHere execution.
function blockName(bot, target) {
  if (!target) return null;
  try { return bot?.blockAt(new Vec3(...target))?.name ?? null; }
  catch { return null; }
}

export function beginPlacement(bot, [item, ...coords]) {
  const pos = bot?.entity?.position;
  const xyz = coords.length ? coords : [pos?.x, pos?.y, pos?.z];
  const target = xyz.length === 3 && xyz.every(Number.isFinite) ? xyz.map(Math.floor) : null;
  return { item, target, before: blockName(bot, target) };
}

// Mindcraft otherwise digs the occupied cell automatically. Removing a station
// requires a separate break command, while building materials remain replaceable.
export function protectsStation({ before, item }) {
  return before !== item && ['crafting_table', 'furnace', 'blast_furnace', 'smoker'].includes(before);
}

export function placementReport(bot, start, output) {
  const { item, target, before } = start;
  const after = blockName(bot, target);
  const at = target && '(' + target.join(', ') + ')';
  let status = 'unknown', reason;
  if (before && after) {
    if (after === item) status = before === after ? 'already_present' : 'placed';
    else if (before === after) {
      status = 'not_placed';
      if (protectsStation(start)) reason = 'occupied_station';
      else if (start.route_blocked) reason = 'no_build_route';
      else if (String(output).includes('Cannot place ' + item + ' at ' + at + ': nothing to place on.'))
        reason = 'no_support';
    }
    // Different item and block names (e.g. wall torches) need an independent check.
  }
  return { ...start, after, status, ...(reason ? { reason } : {}) };
}

export function placementSummary(p) {
  const state = { placed: '設置確認', already_present: '設置済み', not_placed: '未設置', unknown: '未確認' };
  const at = p.target ? '(' + p.target.join(', ') + ')' : '座標不明';
  return p.item + ' ' + at + ' ' + state[p.status] + '（' + (p.before ?? '不明') + ' → ' +
    (p.after ?? '不明') + '）' + (p.reason === 'occupied_station' ? '。設備を保持した' :
      p.reason === 'no_build_route' ? '。掘削や足場の追加なしで届く経路が見つからない' :
      p.reason === 'no_support' ? '。隣接する6面に支えがない' : '');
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
    + (p.status === 'unknown' ? ' 未確認' : p.reason === 'no_support' ? ' 支え不足' :
      p.reason === 'no_build_route' ? ' 設置位置への経路なし' :
      p.reason === 'occupied_station' ? ' 設備を保持（' + p.before + '）' : ' 未設置'));
  if (remaining.length > details.length) details.push('ほか' + (remaining.length - details.length) + '件');
  return { placement_review: review, observation_note:
    '技の中の設置記録：未設置' + missing + '件、未確認' + unknown + '件。' + details.join('、') + '。' };
}
