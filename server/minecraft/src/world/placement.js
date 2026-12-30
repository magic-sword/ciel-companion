import { Vec3 } from 'vec3';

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
      p.reason === 'occupied_station' ? ' 設備を保持（' + p.before + '）' : ' 未設置'));
  if (remaining.length > details.length) details.push('ほか' + (remaining.length - details.length) + '件');
  return { placement_review: review, observation_note:
    '技の中の設置記録：未設置' + missing + '件、未確認' + unknown + '件。' + details.join('、') + '。' };
}
