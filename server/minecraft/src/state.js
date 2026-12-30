// 体の様子を、会話サーバーへ送る形にまとめる（2 秒ごと、と頼まれたとき）。docs/games/minecraft/minecraft-design-ja.md の 4.2。
// ブロックと敵は、シエルの目から見えるものだけを入れる（sight.js。地中の鉱石を話して不自然だった。2026-11-06）
import { Vec3 } from 'vec3';
import { FLOWER_NAMES } from './names.js';
import { canSee, known, notices, remember } from './sight.js';
import { base as readBase } from './vendor/mindcraft/src/agent/library/base.js';

const NEAR = 16;          // 近くとみなす距離（ブロック）
const NIGHT_START = 13000;   // timeOfDay（0〜23999）。13000〜23000 は敵が湧く暗さ
const NIGHT_END = 23000;

export function isNight(timeOfDay) {
  return timeOfDay >= NIGHT_START && timeOfDay < NIGHT_END;
}

const round = (v) => Math.round(v * 10) / 10;
const BLOCKS_NEAR = 16;
// 足元のブロック（立っているブロックの名前）。木の上かどうかのような決まった場面の判断はしない（心が様子を見て決める。2026-11-07）
export function footing(bot) {
  if (!bot?.entity) return null;
  const below = bot.blockAt(bot.entity.position.floored().offset(0, -1, 0));
  return below ? { on: below.name } : null;
}
// 向いている方角（マイクラの yaw：0 が北、北から西へ回る。mineflayer の yaw はラジアン）
const DIRECTIONS = ['north', 'northwest', 'west', 'southwest', 'south', 'southeast', 'east', 'northeast'];
export function facing(bot) {
  if (!bot?.entity) return null;
  const turn = ((bot.entity.yaw / (2 * Math.PI)) % 1 + 1) % 1;
  return DIRECTIONS[Math.round(turn * 8) % 8];
}

const BLOCKS_COUNT = 256;
// 「何が見える？」「木を集めて」に答えるための、近くのブロック（原木・鉱石・草花・危ないもの・使えるもの）
const INTERESTING = /_log$|_ore$|^(lava|water|crafting_table|chest|furnace|ancient_debris)$/;
const interesting = (name) => INTERESTING.test(name) || FLOWER_NAMES.includes(name);

// 近くの、今見えるブロックの種類と数（重いので、呼ぶのは 10 秒に 1 回ほど。main.js）。見えたブロックは覚える（集めるときに使う）
export function nearbyBlocks(bot, onTable) {
  if (!bot?.entity) return {};
  const ids = Object.values(bot.registry.blocksByName).filter((b) => interesting(b.name)).map((b) => b.id);
  const counts = {};
  for (const p of bot.findBlocks({ matching: ids, maxDistance: BLOCKS_NEAR, count: BLOCKS_COUNT })) {
    const name = bot.blockAt(p)?.name;
    if (!name || !canSee(bot, p)) continue;
    remember(bot, p, name);
    if (name === 'crafting_table') onTable?.(p);
    counts[name] = (counts[name] ?? 0) + 1;
  }
  return counts;
}

// One World API claim. Refresh after walking a quarter of the scan radius,
// without polling the whole neighborhood on each stationary observation.
export class BlockView {
  tables = new Map();

  read(bot, now = performance.now()) {
    if (!bot?.entity) return {};
    const here = bot.entity.position;
    if (this.body !== bot.entity || this.dimension !== bot.game?.dimension) {
      this.tables.clear();
      this.body = bot.entity;
      this.dimension = bot.game?.dimension;
    } else if (now - this.scanned < 10000 && here.distanceTo(this.origin) < BLOCKS_NEAR / 4) {
      return this.blocks;
    }
    this.origin = here.clone();
    this.scanned = now;
    try {
      this.blocks = nearbyBlocks(bot, pos => {
        const key = pos.toString();
        this.tables.delete(key);
        this.tables.set(key, pos);
        if (this.tables.size > 8) this.tables.delete(this.tables.keys().next().value);
      });
    } catch {
      this.blocks = {};
    }
    return this.blocks;
  }

  nearestTable(bot) {
    if (!bot?.entity || bot.entity !== this.body || bot.game?.dimension !== this.dimension) return;
    const here = bot.entity.position;
    let nearest;
    for (const [key, pos] of this.tables) {
      if (!known(bot, pos) || bot.blockAt(pos)?.name !== 'crafting_table') this.tables.delete(key);
      else if (!nearest || here.distanceTo(pos) < here.distanceTo(nearest)) nearest = pos;
    }
    return nearest && [nearest.x, nearest.y, nearest.z];
  }
}

// 今の拠点（決めていなければ null）。道具の置き場は、読み込まれている所で別のブロックになっていたら gone に入れる
// （まだ読み込まれていない所は分からないので、あるものとして数える）。記録は書き換えない（使うときに base.js が直す）
export function baseSummary(bot) {
  const b = bot ? readBase(bot) : null;
  if (!b?.home) return null;
  const me = bot.entity?.position;
  const [x, y, z] = b.home;
  const kept = [], gone = [];
  for (const [name, at] of Object.entries(b.stations ?? {})) {
    const block = bot.blockAt?.(new Vec3(at[0], at[1], at[2]));   // mineflayer は Vec3 だけを受け取る
    (block && block.name !== name ? gone : kept).push(name);
  }
  const distance = me ? round(Math.hypot(me.x - x, me.y - y, me.z - z)) : null;
  return { home: b.home, distance, stations: kept, gone };
}

export function summarize(bot, doing, blocks = {}) {
  if (!bot || !bot.entity) return { connected: false, doing: doing ?? null };
  const me = bot.entity.position;
  const near = Object.values(bot.entities)
    .filter((e) => e !== bot.entity && e.position && e.position.distanceTo(me) <= NEAR)
    .map((e) => ({ e, distance: round(e.position.distanceTo(me)) }))
    .sort((a, b) => a.distance - b.distance);
  const inventory = {};
  for (const item of bot.inventory.items()) inventory[item.name] = (inventory[item.name] ?? 0) + item.count;
  const top = Object.entries(inventory).sort((a, b) => b[1] - a[1]);
  return {
    connected: true,
    pos: { x: round(me.x), y: round(me.y), z: round(me.z) },
    dimension: bot.game?.dimension ?? null,
    health: round(bot.health),
    food: bot.food,
    time: bot.time?.timeOfDay ?? null,
    night: bot.time ? isNight(bot.time.timeOfDay) : null,
    raining: Boolean(bot.isRaining),
    held: bot.heldItem?.name ?? null,
    inventory: Object.fromEntries(top),
    players: near.filter(({ e }) => e.type === 'player').map(({ e, distance }) => ({ name: e.username, distance })),
    hostiles: near.filter(({ e }) => e.type === 'hostile' && notices(bot, e)).map(({ e, distance }) => ({ name: e.name, distance })),
    blocks,
    footing: footing(bot),
    base: baseSummary(bot),
    doing: doing ?? null,
  };
}
