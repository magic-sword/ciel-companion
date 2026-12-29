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

export function collectionSummary(id, { collection: c, changed, output }) {
  const delta = changed === null ? '不明' : Object.entries(changed)
    .map(([name, n]) => `${name} ${n > 0 ? '+' : ''}${n}`).join('、') || 'なし';
  const reason = c.reason === 'missing_tool' ? `、道具不足（${c.tool ?? '種類不明'}）`
    : c.reason === 'no_nearby_block' ? '、周囲に対象なし' : '';
  return `操作 #${id}：${c.block} の採集報告 ${c.reported ?? '不明'}/${c.requested}${reason}。持ち物の増減：${delta}。\n${output}`;
}
