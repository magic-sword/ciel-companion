// 世界の観測だけで事実を確かめる（docs/games/world-api-ja.md の check）。モデルの言葉は材料にしない。
// 確かめられないときは unknown。unknown を成功にも失敗にも読み替えない。
import { randomUUID } from 'node:crypto';
import { Vec3 } from 'vec3';
import { inventory } from './inventory-sync.js';

const ITEM = /^[a-z0-9_]{1,64}$/;
const NAME = /^[A-Za-z0-9_]{1,16}$/;
const num = v => typeof v === 'number' && Number.isFinite(v) && Math.abs(v) <= 30_000_000;
const round = v => Math.round(v * 10) / 10;

export const PREDICATES = {
  inventory_at_least: {
    forms: [{ item: 'string', count: 'integer' }],
    about: '持ち物に item が count 個以上ある',
    args: {item: "oak_log", count: 8},
    run(bot, a) {
      if (!ITEM.test(a.item ?? '') || !Number.isInteger(a.count) || a.count < 1 || a.count > 2304) return { error: 'bad_args' };
      const stock = inventory(bot);
      const have = Object.hasOwn(stock, a.item) ? stock[a.item] : 0;
      return { result: have >= a.count, observed: { item: a.item, count: have } };
    },
  },
  near_position: {
    forms: [{ x: 'number', y: 'number', z: 'number', distance: 'number' },
            { x: 'number', z: 'number', distance: 'number' }],
    about: '体が (x, y, z) から distance ブロック以内にいる。y を省くと高さを見ない',
    args: {x: 10, y: 64, z: -5, distance: 2},
    run(bot, a) {
      if (!num(a.x) || !num(a.z) || (a.y !== undefined && !num(a.y)) || !num(a.distance) || a.distance <= 0 || a.distance > 256) return { error: 'bad_args' };
      const p = bot.entity.position;
      const d = Math.hypot(p.x - a.x, a.y === undefined ? 0 : p.y - a.y, p.z - a.z);
      return { result: d <= a.distance, observed: { position: [round(p.x), round(p.y), round(p.z)], distance: round(d) } };
    },
  },
  near_player: {
    forms: [{ player: 'string', distance: 'number' }, { distance: 'number' }],
    about: '体がプレイヤー（省くと持ち主）から distance ブロック以内にいる。見えていなければ unknown',
    args: {player: "Hakase", distance: 3},
    run(bot, a, ctx) {
      const name = a.player ?? ctx.owner;
      if (!name || !NAME.test(name) || !num(a.distance) || a.distance <= 0 || a.distance > 256) return { error: 'bad_args' };
      const e = bot.players?.[name]?.entity;
      if (!e) return { result: 'unknown', observed: { player: name, visible: false } };
      const d = e.position.distanceTo(bot.entity.position);
      return { result: d <= a.distance, observed: { player: name, distance: round(d) } };
    },
  },
  block_at: {
    forms: [{ x: 'integer', y: 'integer', z: 'integer', name: 'string' }],
    about: '(x, y, z) のブロックが name である。読み込まれていない所は unknown',
    args: {x: 10, y: 64, z: -5, name: "crafting_table"},
    run(bot, a) {
      if (![a.x, a.y, a.z].every(v => Number.isInteger(v) && num(v)) || !ITEM.test(a.name ?? '')) return { error: 'bad_args' };
      const b = bot.blockAt?.(new Vec3(a.x, a.y, a.z));   // mineflayer は Vec3 だけを受け取る
      if (!b) return { result: 'unknown', observed: { loaded: false } };
      return { result: b.name === a.name, observed: { name: b.name } };
    },
  },
  height_at_least: {
    forms: [{ y: 'number' }],
    about: '体の足の高さ（y）が y 以上',
    args: {y: 80},
    run(bot, a) {
      if (!num(a.y)) return { error: 'bad_args' };
      const y = bot.entity.position.y;
      return { result: y >= a.y, observed: { y: round(y) } };
    },
  },
  health_at_least: {
    forms: [{ value: 'number' }],
    about: '体力が value 以上（最大20）',
    args: {value: 10},
    run(bot, a) {
      if (!num(a.value)) return { error: 'bad_args' };
      return { result: bot.health >= a.value, observed: { health: round(bot.health) } };
    },
  },
};

export function check(bot, request, ctx = {}) {
  const at = Date.now() / 1000;
  const predicate = request?.predicate;
  if (typeof predicate !== 'string' || !Object.hasOwn(PREDICATES, predicate)) return { error: 'unknown_predicate', predicates: Object.keys(PREDICATES) };
  const args = request.args ?? {};
  if (args === null || typeof args !== 'object' || Array.isArray(args)) return { error: 'bad_args' };
  if (!bot?.entity) return { check_id: randomUUID(), predicate, args, result: 'unknown', observed: { spawned: false }, at };
  const r = PREDICATES[predicate].run(bot, args, ctx);
  if (r.error) return r;
  return { check_id: randomUUID(), predicate, args, result: r.result, observed: r.observed, at };
}
